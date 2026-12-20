"""Audit the observed footprint; interpolation is a separate sensitivity calculation."""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from dataclasses import dataclass
import re

from .diagnosis import _basis, _score, _year
from .scenario_checks import _result
from .tabular import DIM, SCORES, _metrics, _missing_state, _number, _text
from .worksheet import _replay

TITLE = "空间覆盖与插补核查"
_GROUP = ("项目ID", "project_id", *DIM)
_SOURCE = ("资料号", "原表行号", "文件物理行号", "路面", "构造物", "技术等级")
_FILL = re.compile("插补|插值|内插|邻段推算|相邻段推断|邻段估算")
_SPACE = re.compile("桩号|起讫桩|路段|段落|评定单元|区间|空间|检测范围|检测里程|百米")
_GAP = re.compile("断档|断点|空档|空洞|空段|缺失路段|缺失区间|缺失段落|路段缺失|漏段|漏检|缺段|重叠|交叠|重复覆盖|不连续|覆盖缺口")
_ABSENT = re.compile("缺测|缺失|缺值|漏测|空白|未检测")
_UNKNOWN = {"", "未知", "待核", "不详", "未明确", "冲突"}


def _request(question, followups):
    # Preserve a withdrawal of the base request as an active change. Undo of
    # a turn, including undo of that withdrawal, belongs to the common replay.
    changes = [re.sub(r"(?:取消|撤回|撤销)(空间核查|插补|插值|内插)(?=[，,。；;]|$)", r"不做\1", t)
               for t in followups or ()]
    text = _replay(question, changes)
    audit = fill = False
    fields = []
    for turn in text.splitlines():
        if "不做空间核查" in turn:
            audit = fill = False
            continue
        named = [k for k in _metrics(turn.upper()) if k in SCORES]
        if named and (not fields or any(k in turn for k in ("只看", "只核", "改为", "仅对", "仅看"))):
            fields = named
        spatial = _SPACE.search(turn)
        if spatial and _GAP.search(turn) and not any(k in turn for k in ("合同", "作业面", "资金", "重复计量")):
            audit = True
        if (fields or spatial or "指标" in turn) and _ABSENT.search(turn) and any(k in turn for k in ("邻段", "相邻", "两侧", "空间", "类比", "可信度")):
            audit = True
        for clause in re.split("[，,。；;]", turn):
            if _FILL.search(clause) and (spatial or fields or audit or "指标" in turn):
                if (any(k in clause for k in ("是否", "能否", "可否", "可行性", "适用性"))
                        or "可信度" in clause and not re.search(r"(?:做|作|进行|试算|请)(?:线性)?(?:插值|插补|内插)",clause)):
                    audit = True
                    fill = False
                    continue
                fill = not any(k in clause for k in ("不做", "不要", "不允许", "不再", "无需", "禁止", "不得", "不插", "不补", "不进行", "不作", "不采用"))
    return audit, fill, fields


@dataclass(frozen=True)
class _Span:
    start: float
    end: float
    ref: str
    row: dict

    @property
    def mid(self):
        return (self.start + self.end) / 2


def _source(span):
    return {"行号": span.ref, "起点m": span.start, "终点m": span.end,
            **{k: span.row[k] for k in _SOURCE if k in span.row}}


def _footprint(spans, group, out):
    """Sweep half-open intervals. A triple intersection counts only once."""
    events = defaultdict(list)
    for i, span in enumerate(spans):
        events[span.start].append((i, True))
        events[span.end].append((i, False))
    active = OrderedDict()
    overlaps = set()
    covered = shared = 0.0
    last = spans[0].start
    left = None
    gaps = []
    for point in sorted(events):
        if point > last:
            if active:
                covered += point - last
                if len(active) > 1:
                    shared += point - last
                    # Every continuing interval was already marked when a
                    # second interval entered. Never enumerate all pairs.
                    indices = iter(active)
                    refs = [spans[next(indices)].ref, spans[next(indices)].ref]
                    out.append(dict(group, 核查项="覆盖重叠", 起点m=last, 终点m=point,
                                    重叠米=point-last, 同时覆盖数=len(active), 示例行号="、".join(refs)))
            else:
                right = next(i for i, entering in events[point] if entering)
                gaps.append((left, right))
        for i, entering in events[point]:
            if not entering:
                active.pop(i)
                left = i
        for i, entering in events[point]:
            if entering:
                if active:
                    overlaps.add(next(iter(active)))
                    overlaps.add(i)
                active[i] = True
        last = point
    out.append(dict(group, 核查项="覆盖并集", 起点m=spans[0].start, 终点m=last,
                    定位记录数=len(spans), 并集米=covered, 重叠米=shared,
                    内部空档米=sum(spans[j].start-spans[i].end for i,j in gaps),
                    空档数=len(gaps), 重叠记录数=len(overlaps)))
    return gaps, overlaps, covered, shared


def _neighbors(left, right, field):
    result = {}
    for name, span in (("左",left), ("右",right)):
        result[name+"行号"] = span.ref if span else None
        result[name+"中桩m"] = span.mid if span else None
        if field:
            result[name+"值"] = _score(span.row, field) if span else None
    return result


def _limit(triple, field, uncertain):
    if uncertain:
        return "位置、长度或分组待核"
    if any(s is None for s in triple):
        return "缺一侧邻段，不外推"
    left, target, right = triple
    if left.end != target.start or target.end != right.start:
        return "邻段不连续或有重叠"
    if any(_score(s.row,field) is None for s in (left,right)):
        return "邻段缺有效同项，不跨缺值借用"
    if any(_text(s.row.get("路面")) in _UNKNOWN for s in triple):
        return "路面材料待核"
    if any(_text(s.row.get(k)) in _UNKNOWN - {""} for s in triple
           for k in ("构造物", "技术等级", "检测方法", "评分版本", field+"口径")):
        return "存在未明确的材料或检测口径"
    if len({_basis(s.row, field) for s in triple}) != 1:
        return "材料、构造物、等级或检测评分口径不同"
    if any(s.row.get("knowledge_kind")=="model_prediction" for s in triple):
        return "模型推演不能替代原始检测"
    if any(_text(s.row.get(key)) for s in triple for key in ("养护记录","施工日期","处治完成日期")):
        return "需核养护范围及检测先后"
    return ""


def _linear(left, target, right, field):
    a, b = _score(left.row,field), _score(right.row,field)
    weight = (target.mid-left.mid)/(right.mid-left.mid)
    return {"情景估值": a + weight*(b-a), "右侧权重": weight,
            "算式": f"{a:g}+({b:g}−{a:g})×({target.mid:g}−{left.mid:g})/({right.mid:g}−{left.mid:g})",
            "性质": "中桩线性敏感性示例，非实测，不参与统计或判级"}


def analyze_spatial_gaps(question, rows, *, instructions="", followups=None):
    audit, fill, fields = _request(question, followups)
    if not rows or not (audit or fill):
        return _result([], [], [])
    fields = fields or [k for k in SCORES if any(k in r for r in rows)]
    out, groups, warnings = [], defaultdict(list), []
    if any(len({_text(r.get(k)) for r in rows if _text(r.get(k))}) > 1 for k in _GROUP[:2]):
        return _result([], [], ["项目标识不一致，须分项目核查。"])
    for index, row in enumerate(rows, 1):
        key = tuple(_year(row) if k=="年份" else _text(row.get(k)) for k in _GROUP)
        groups[key].append((_text(row.get("行号")) or str(index), row))
    validate=fill or any(word in _replay(question,followups) for word in ("插补","插值","可信度","类比"))
    missing = examples = gaps_n = invalid = checks = 0
    covered = shared = 0.0
    for key, members in groups.items():
        group = {k:v for k,v in zip(_GROUP,key) if k in DIM}
        spans = []
        uncertain = not (group["年份"] and group["路线"] not in _UNKNOWN and group["方向"] not in _UNKNOWN)
        uncertain |= group["车道"] in _UNKNOWN or all(group[k] in _UNKNOWN for k in ("地区","管理段"))
        for ref, row in members:
            a,b,length = (_number(row.get(k)) for k in ("起点m","终点m","长度m"))
            if a is None or b is None or not 0 <= a < b or row.get("_unit_missing") or row.get("_conflict"):
                invalid += 1
                uncertain = True
                out.append(dict(group, 核查项="定位待核", 行号=ref, 起点m=a, 终点m=b,
                                缺项="、".join(k for k in fields if _score(row,k) is None),
                                处理="先核原桩、单位与冲突字段，未纳入并集"))
                continue
            if (length is not None and abs(b-a-length)>1e-6) or (length is None and _text(row.get("长度m"))):
                uncertain = True
                out.append(dict(group, 核查项="长度待核", 行号=ref, 起点m=a, 终点m=b,
                                原长度米=length, 桩差米=b-a))
            spans.append(_Span(a,b,ref,row))
        if uncertain:
            warnings.append("部分分组缺定位维度或边界待核，仅列可定位记录的表内覆盖，不据此插补。")
        if not spans:
            continue
        spans.sort(key=lambda s:(s.start,s.end,s.ref))
        gaps, overlaps, length, overlap = _footprint(spans,group,out)
        covered += length
        shared += overlap
        gaps_n += len(gaps)
        for i,j in gaps:
            left,right = spans[i],spans[j]
            for field in fields or [""]:
                out.append(dict(group, 核查项="内部空档", 起点m=left.end, 终点m=right.start,
                                空档米=right.start-left.end, 指标=field, **_neighbors(left,right,field),
                                可信度="未见目标单元及材料记录，邻段仅供定位，先核调查范围和原表"))
        errors=defaultdict(list)
        for i, target in enumerate(spans):
            left = spans[i-1] if i else None
            right = spans[i+1] if i+1<len(spans) else None
            if i in overlaps:
                out.append(dict(group, **_source(target), 核查项="重叠来源", 处理="核批次与原记录，暂不剔并"))
            for field in fields:
                if (known:=_score(target.row,field)) is not None:
                    if (validate and not any(j in overlaps for j in (i-1,i,i+1))
                            and not _limit((left,target,right),field,uncertain)):
                        estimate=_linear(left,target,right,field)["情景估值"]
                        errors[field,_basis(target.row,field)].append((target,abs(estimate-known)))
                    continue
                missing += 1
                raw = target.row.get(field)
                state = target.row.get(field+"原始状态") or (_missing_state(raw) if field in target.row else "未提供列")
                limit = _limit((left,target,right),field,uncertain)
                if any(j in overlaps for j in (i-1,i,i+1)):
                    limit = "涉及重叠记录，需先核唯一性"
                if _number(raw) is not None or state not in ("空白","未检测","短横线","缺测","未提供"):
                    limit = "原值、单位或公式待核，不按空白插补"
                item = dict(group, **_source(target), 核查项="分项缺值", 指标=field, 原始状态=state,
                            中桩m=target.mid, **_neighbors(left,right,field),
                            可信度=limit or "两侧连续同类，仅支持条件类比，待同桩复测")
                if fill and not limit:
                    item.update(_linear(left,target,right,field))
                    examples += 1
                out.append(item)
        for (field,_),samples in errors.items():
            checks+=len(samples)
            start, end = samples[0][0], samples[-1][0]
            maximum=max(samples,key=lambda pair:pair[1])
            out.append(dict(group, 核查项="相邻留一核验", 指标=field, 起点m=start.start, 终点m=end.end,
                            行号=start.ref, 末行号=end.ref, 路面=start.row.get("路面"), 评分版本=start.row.get("评分版本"),
                            检验数=len(samples), 最大误差行号=maximum[0].ref,
                            最大绝对误差分=round(maximum[1],8),
                            平均绝对误差分=round(sum(e for _,e in samples)/len(samples),8),
                            性质="暂隐已知中段，用两邻段推回，仅作局部误差检查"))
    notes = [f"分{len(groups)}组按半开桩号求并集，组内覆盖合计{covered:g}米，重叠合计{shared:g}米，内部空档{gaps_n}处，定位待核{invalid}条，可定位记录缺项或不可用{missing}项。",
             "按年度、路线、管理范围、方向和车道分别计算，组间合计不作路线净里程。仅核表内首末桩之间，空档不证明漏检，重叠不证明重复采集。"]
    if validate:
        notes.append(f"相邻留一核验{checks}项。只在已有连续可比的三段中遮住中段实测值，再用两侧中桩线性推回。"
                     "不同三段可能共享邻段，误差仅描述表内可验证范围，不能换算缺段可信概率。")
    if gaps_n:
        notes.append("整段无记录时，缺失单元边界与材料尚待核，不能直接插补。先追调查计划和原表，跨材料、跨工点或连续空档优先补测。")
    if fill:
        notes.append(f"另列{examples}项中桩线性敏感性示例。假设同口径且沿程线性、无局部突变，左值加两侧值差乘中桩距离比例。")
        warnings.append("邻段不能替代实测，未验证误差或可信概率。先追原件，确需判级或处治时同桩补测。")
    return _result(out, notes, list(dict.fromkeys(warnings)))
