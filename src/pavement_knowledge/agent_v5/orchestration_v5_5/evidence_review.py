"""Small, local, row-addressable decisions independent of the model's prose."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from .diagnosis import _score, _year
from .tabular import SCORES, _metrics, _number, _text
from .worksheet import _replay

_SITE = ("路线","管理段","方向","车道","起点m","终点m")
_BASIS = ("地区","技术等级","路面","构造物","长度m","检测单位","检测机构","检测方法","评分版本")
_ID = ("行号","原表行号","年份",*_SITE,*_BASIS)


def _record(row, fields):
    return {**{k:row[k] for k in _ID if k in row}, **{k:_score(row,k) for k in fields}}


def _yearly(data, fields, text, notes):
    groups = defaultdict(list)
    for r in data:
        groups[tuple(r.get(k) for k in _SITE)].append(r)
    result = []
    complete = True
    disrupted, changed, comparable = set(), set(), 0
    for key, rows in groups.items():
        years = Counter(map(_year,rows))
        interval = [_number(x) for x in key[-2:]]
        valid = bool(key[0] and key[2] and None not in interval and interval[0]<interval[1])
        ordered = sorted(rows,key=lambda r:_year(r) or 0)
        differences = [k for k in _BASIS if len({r.get(k) for r in rows})>1]
        changed.update(differences)
        observed = sorted(y for y in years if y is not None)
        missing = sorted(set(range(observed[0],observed[-1]+1))-set(observed)) if observed else []
        issues = []
        if not valid:
            issues.append("定位字段待核")
        if None in years or max(years.values())>1:
            issues.append("年度缺失或不唯一")
        if len(observed)<2:
            issues.append("缺同区间的其他年度")
        if missing:
            issues.append("缺年"+"、".join(map(str,missing)))
        if differences:
            issues.append("核查变更项"+"、".join(differences))
        if any(_number(r.get("长度m")) is None for r in rows):
            issues.append("原列长度待核")
        elif valid and any(abs(_number(r["长度m"])-(interval[1]-interval[0]))>1e-6 for r in rows):
            issues.append("长度与桩差不符")
        labels={_text(r.get("路面")) for r in rows}
        surface = "路面未标全" if "" in labels else "类型变更，分列" if len(labels)>1 else "路面类型一致"
        if "" in labels and "路面类型" in text:
            issues.append(surface)
        missing_fields = {k for k in fields if any(_score(r,k) is None for r in rows)}
        if missing_fields:
            issues.append("指标缺值"+"、".join(sorted(missing_fields)))
        for f in fields:
            if any(len({r.get(f+s) for r in rows})>1 for s in ("单位","口径")):
                issues.append(f+"量纲或口径变化")
        disrupted.update(issues)
        complete &= not issues
        comparable += int(not issues)
        previous = None
        for r in ordered:
            row = _record(r,fields)
            row["路面核对"] = surface
            row["对照结论"] = "，".join(issues) or "同范围、同长度，可作描述性纵向对照"
            row["本年缺项"] = "、".join(k for k in fields if _score(r,k) is None) or "无"
            if valid and len(observed)>1 and None not in years and max(years.values())==1:
                row.update(共有起点m=interval[0],共有终点m=interval[1],重叠长度m=round(interval[1]-interval[0],8))
            if previous and not issues:
                row.update(前期行号=previous.get("行号"),前期年份=_year(previous))
                for k in fields:
                    delta = round(_score(r,k)-_score(previous,k),8)
                    row[k+"变化分"] = delta
                    row[k+"带符号变化"] = f"{delta:+.8f}".rstrip("0").rstrip(".")
            previous = r
            result.append(row)
    notes.append(f"按路线、管理段、方向、车道与起终桩分开核对，共{len(groups)}个区间，"
                 f"{comparable}个区间可按表内同一范围逐年描述。")
    if disrupted:
        notes.append("待核事项包括"+"、".join(sorted(disrupted)[:6])+"。相关区间保留原值，不跨断点计算。")
    elif fields:
        notes.append("各年桩号和长度一致，所核分项在观测期内无中断，变化按本期减前期列示。")
    if "路面类型" in text:
        counts = Counter(r["路面核对"] for r in result)
        notes.append("按同址分组核路面类型，"+"、".join(f"{s}{n}条" for s,n in counts.items())+"。")
    if "地区" in changed:
        notes.append("地区标注变化不代表实物路段变化。先核管理移交和里程映射，再按相同评价范围配对。")
    if "折算" in text or "季节" in text or "温度" in text or "可比性" in text:
        target = re.findall(r"以(20\d\d)年[^，。；\n]{0,20}?为基准|向(20\d\d)年口径折算",text)
        if target:
            base = "".join(target[-1])
            notes.append(f"按委托以{base}年为目标口径。")
        notes.append("逐项核对评价版本、设备、季节、温度和交通组织。口径相同时保留原分。"
                     "口径不同时按稳定时段分段，须有同址同期配对样本并经独立验证才可折算。"
                     "不能用两期分差直接推定修正系数、真实劣化或改造效果。")
        complete = False
    return result, complete


def _measurement(text, notes):
    metric = "(?:" + "|".join(SCORES) + ")"
    metrics = rf"{metric}(?:(?:和|与|、|及){metric})*"
    text = re.sub(r"[ \t]", "", text.upper())
    rule = re.compile(rf"排他约定(?:已)?(?:涵盖|包括|包含|改为)({metrics})|({metric})为计量唯一依据")
    addition = re.compile(rf"(?:另加|新增|另增|增加|追加|附加(?:计量)?(?:条件|项)(?:调整为|改为|为))"
                          rf"(?:[\u4e00-\u9fff]{{0,8}}?指标)?({metrics})")
    allowed = requested = None
    for turn in text.splitlines():
        for clause in re.split("[，,。；;]", turn):
            match = rule.search(clause)
            if match:
                allowed = _metrics(match[1] or match[2])
            if "排他约定已撤回" in clause:
                allowed = []
            if "附加条件已撤回" in clause:
                requested = []
            new = addition.search(clause)
            if new:
                requested = None if clause[new.end():].startswith(("或", "还是")) else _metrics(new[1])
    if allowed:
        notes.append(f"原约定以{allowed[0]}为唯一计量依据。" if len(allowed)==1
                     else f"按末次约定，排他范围为{'、'.join(allowed)}。")
        if requested:
            inside = "、".join(k for k in requested if k in allowed)
            outside = "、".join(k for k in requested if k not in allowed)
            if inside:
                notes.append(f"{inside}已在范围内，再列同一要求属于重复条件，新增价款或扣款须另核。")
            if outside:
                notes.append(f"{outside}不在约定范围内，若另设独立计量条件则与排他范围冲突。")
        elif requested == []:
            notes.append("附加条件已撤回，不再按原附加项判冲突。")
        else:
            notes.append("新增项未明确，无法认定重复或冲突。")
        notes.append("仅作为质量核查的参考项不改变原计量条件。")
    elif allowed == []:
        notes.append("排他约定已撤回，须核有效范围后再判断附加条件。")
    notes.append("分项值可并列核查，不构成独立计量授权。核定有效合同、补充约定及工程量归属前不得重复计量。")


def review_records(question, rows, *, followups=(), instructions=""):
    result = dict(applicable=False,complete=False,rows=[],summary="",warnings=[],evidence={})
    changes = [re.sub(r"(?:取消|撤销|撤回)(附加条件|排他约定)(?=[。；，,;]|$)", r"\1已撤回", t)
               for t in followups or ()]
    text = _replay(question, changes)
    if not rows or len(rows)>256:
        return result
    yearly = any(x in text for x in ("纵向对比","纵向比较","可比性","指标中断","口径差异","季节性偏差",
                                    "跨年度同路段","路面类型归属","变化方向","带正负号","口径折算"))
    payment = "计量" in text and any(x in text for x in ("排他","计量唯一依据","并行计量"))
    bilateral = any(x in text for x in ("双向覆盖","双向同步","双向施工","两个方向的","上下行对照"))
    partition = "完成状态" in text or ("已完成" in text and "新增" in text and "验收依据" in text)
    notice = "补交通知" in text and any(t in text for t in ("都存在缺项","均存在缺项","所有路段均需补交"))
    if not any((yearly,payment,bilateral,partition,notice)):
        return result
    fields = [k for k in _metrics(text.upper()) if k in SCORES]
    if not fields and yearly and "路面类型归属" not in text:
        fields = [k for k in SCORES if any(_score(r,k) is not None for r in rows)]
    notes = []
    if yearly:
        records,complete = _yearly(rows,fields,text,notes)
    else:
        records,complete = [_record(r,fields) for r in rows], True
    if payment:
        _measurement(text,notes)
        for row in records:
            row["计量边界"] = "仅列原值，不能据此认定计量授权"
        complete = False
    if bilateral:
        lane = "车道" in text or any(_text(r.get("车道")) for r in records)
        def pair_key(r):
            year, route = _year(r), _text(r.get("路线"))
            start, end = (_number(r.get(k)) for k in ("起点m","终点m"))
            if not year or not route or None in (start,end) or start==end or (lane and not _text(r.get("车道"))):
                return None
            return year, route, r.get("管理段"), r.get("地区"), r.get("车道"), min(start,end), max(start,end)
        groups = defaultdict(set)
        for r in records:
            if (key := pair_key(r)) is not None:
                groups[key].add(r.get("方向"))
        for r in records:
            key = pair_key(r)
            if key is None or r.get("方向") not in ("上行","下行"):
                r["未见方向"] = "定位或方向待核"
            else:
                r["未见方向"] = "、".join(x for x in ("上行","下行") if x not in groups[key]) or "无"
        missing = sum(r["未见方向"]!="无" for r in records)
        notes.append(f"按同年同路线同桩号查双向记录，{missing}条缺方向对照。仅使用原表已列方向和车道，"
                     "不能用单向数据补齐另一方向，也不把全幅拆作双向。")
        complete &= not missing
    if notice:
        for r in records:
            r.update(补交范围="按委托列入",缺件名称="待逐项核对交接清单",复核回执="待核")
        notes.append(f"按委托补交范围覆盖全部{len(records)}条。先核各段交接清单与签认页，缺件名称未据指标推定。")
        complete = False
    if partition:
        statuses = defaultdict(set)
        for r in rows:
            statuses[tuple(r.get(k) for k in (*_SITE,"年份","行号"))].add(_text(r.get("完成状态")))
        for r in records:
            values = statuses[tuple(r.get(k) for k in (*_SITE,"年份","行号"))]
            state = next(iter(values)) if len(values)==1 else ""
            r.update(分区依据="完成状态",原表状态=state or "未提供或不唯一",状态标记=state if state in {"已完成","新增"} else "待核")
        pending = sum(r["状态标记"]=="待核" for r in records)
        notes.append(f"按原表完成状态分区，{pending}条待核。检测年份、指标等级均不能证明完工。"
                     "缺验收凭证与未通过验收分列，先按合同、项目编号、范围与验收批次核对前后版本，再查新增清单重叠。")
        complete &= not pending
    result.update(applicable=True, complete=complete, rows=records,summary="".join(notes),
                  evidence={"matched":len(rows),"returned":len(records)})
    return result
