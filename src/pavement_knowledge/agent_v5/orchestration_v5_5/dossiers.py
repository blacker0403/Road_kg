"""Local, read-only dossier drafts. Only keyed, role-specific fields supply a second side."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from .diagnosis import _score, _year
from .reconcile import _register_turns
from .review import _KEY, _match, _supplement
from .routing import _TABLE_ONLY
from .tabular import SCORES, _metrics, _number, _text

TITLE = "逐段资料核对与回执草稿"


@dataclass(frozen=True)
class Dossier:
    name: str
    fields: tuple[str, ...]
    owner: str
    originals: str
    note: str


_APPLICATION = Dossier("申请与评定", ("申请路面类型", "申请构造物类型"), "申报单位",
    "变更申请原表及新增段清单", "逐段核对申请与评定的同名属性，评定原值不能兼作申请填报值。")
_PATROL = Dossier("巡查与评定", ("巡查病害标记", "评定病害标记"), "巡查及评定单位",
    "同期间逐段巡查日志、病害明细和评定对应表", "只将巡查明确标有、评定明确标无的记录列作差异。缺分或有评分都不能代判有无病害。")
_FIELD = Dossier("病害位置", ("现场病害类型", "现场方向", "现场起点m", "现场终点m"), "调查及现场复核单位",
    "分病害原始调查及同段现场复核表", "原表区间只作检索范围。横缝、纵缝及综合评分不能代替网裂记录，全幅不能拆作上下行。")
_VERSION = Dossier("档案版本", ("档案编号", "归档版本", "应有版本"), "资料室及档案编制单位",
    "归档目录、技术档案版本页、现行有效版本清单", "逐段核目录和有效版本。查无随附目录不代表档案缺失，版本不同还须核查修订和生效记录。")
_STORAGE = Dossier("归档粒度", ("档案编号", "归档粒度", "归档方向", "归档车道"), "资料室",
    "归档索引、旧版原件、拆分映射和源记录", "检测表的方向和车道只能说明摘录粒度。整幅资料保留原件，按路线、年度、方向、车道及桩号回查源记录后建关联索引，不复制整幅指标。")
_RECEIPT = Dossier("登记回执草稿", ("登记编号", "接收日期"), "收件登记岗",
    "登记单原件、收件簿及编号和日期依据", "只核摘录的填列情况。登记单原件及收件簿由收件岗复核，未生成编号或接收日期，未签发或转档。")
_ORIGIN = Dossier("来源分类拟稿", ("出具单位标识", "报告编号", "抽检委托依据"), "工程科复核岗",
    "出具单位盖章报告、自检记录、监督抽检委托及抽样清单", "原标识与补充说明分列，待核项单列交负责人审阅。独立性须核出具主体、委托和抽样记录。")
_ACCEPT = Dossier("验收与变更", ("项目编号", "验收批次", "验收凭证", "验收依据状态", "前版状态", "后版状态", "变更原因"),
    "项目经办及验收资料岗", "已完及新增分项清单、前后版计划、验收签认页与变更单",
    "按同址核项目、内容、批次和时间。跨年检测不能证明施工或重复计列，未见验收凭证也不能判为新增或未通过验收。")
_CYCLES = Dossier("跨周期维修", ("上期周期", "本期周期", "上期项目编号", "本期项目编号", "上期维修分项", "本期维修分项", "应治理分项"),
    "养护计划及施工资料岗", "同址相邻周期计划、分项维修记录、项目和病害编号及验收清单",
    "按同址对照前后周期及应治理分项。相邻桩号不能代替相邻周期，同项再现须查工程量和病害是否复发，未列项须查治理范围。")
_CASES = (_APPLICATION, _PATROL, _FIELD, _VERSION, _STORAGE, _RECEIPT, _ORIGIN, _ACCEPT, _CYCLES)
DOSSIER_FIELDS = frozenset(k for case in _CASES for k in case.fields) | {
    "网裂原列", "网裂", "完成状态", "病害类型", "原表PQI等级",
}
_CLASSES = {"施工单位自检": "施工自检", "施工自检": "施工自检", "自检": "施工自检",
            "项目监督抽检": "监督抽检", "监督抽检": "监督抽检"}


def _tasks(text):
    def has(*terms):
        return any(w in text for w in terms)

    if has("变更申请", "申请表", "申请单") and has("评定", "台账", "路面类型", "构造物"):
        yield _APPLICATION
    if has("巡查", "巡检") and has("评定", "成果") and has("标记", "病害", "差异"):
        yield _PATROL
    if has("现场复核表", "现场核对表") and has("病害", "网裂", "方向", "桩号"):
        yield _FIELD
    if has("归档", "档案") and has("拆分", "存储", "粒度", "分车道"):
        yield _STORAGE
    if has("归档", "档案") and has("版本", "过旧", "归档目录", "待补充档案", "技术档案"):
        yield _VERSION
    if has("登记回执", "登记编号", "接收日期") or ("登记单" in text and "回执" in text):
        yield _RECEIPT
    if has("出具单位", "来源分类", "来源归类", "自检", "独立来源") and has("抽检", "来源", "出具单位"):
        yield _ORIGIN
    if has("验收依据", "验收凭证", "验收资料") and has("已完", "新增", "齐全", "变更", "补件"):
        yield _ACCEPT
    if has("相邻周期", "跨周期", "养护周期") and has("维修记录", "重复立项", "遗漏治理"):
        yield _CYCLES


def _read(value):
    value = _text(value)
    return "" if value in {"待核", "未知", "未见", "未核实", "公式结果不可用"} else value


def _merge(case, original, index, counts, record):
    label = _text(original.get("行号"))
    values = {k: original.get(k) for k in case.fields}
    docs = index.get(label, ())
    if not docs:
        return values, ""
    if len(docs) != 1 or counts[label] != 1:
        return values, "同键多条，随件待核"
    line, doc = docs[0]
    for key in (*_KEY, "项目编号", *case.fields):
        a, b = _read(original.get(key)), _read(doc.get(key))
        if a and b and not (_match(a, b) if key in {"年份", "起点m", "终点m"} else a == b):
            return values, "随件关联键或字段冲突"
    supplied = {k: doc[k] for k in case.fields if _read(doc.get(k))}
    if supplied:
        record.update(随件合并行号=line, 随件字段="、".join(supplied))
        values.update(supplied)
    return values, ""


def _corrections(turns, rows):
    """Only explicit, row-addressed statements can annotate a draft. No positional fallback."""
    refs = defaultdict(set)
    for row in rows:
        label = _text(row.get("行号"))
        refs[label.removeprefix("摘")].add(label)
    changes = {}
    for turn in turns:
        for sentence in re.split(r"[。；;\n]", turn):
            if any(t in sentence for t in ("假设", "如果", "方案", "？", "?")):
                continue
            for clause in re.split(r"[，,：:]", sentence):
                match = re.fullmatch(
                    r"(?:其中|更正|补充)?((?:行号|摘)\d+(?:(?:和|及|、|至|到|[-—])(?:行号|摘)?\d+)*)"
                    r"的?(?:出具单位标识|来源标识|记录来源|来源)(?:实际为|确认为|更正为|为|是)(.+)", clause.strip())
                if not match or match[2] not in _CLASSES:
                    continue
                ids = re.findall(r"\d{1,9}", match[1])
                if any(len(n) > 9 for n in re.findall(r"\d+", match[1])):
                    continue
                if re.search(r"[至到—-]", match[1]):
                    if len(ids) != 2 or not 0 <= int(ids[1])-int(ids[0]) < len(rows):
                        continue
                    ids = [str(i) for i in range(int(ids[0]), int(ids[1])+1)]
                if all(len(refs[k]) == 1 for k in ids):
                    for k in ids:
                        changes[next(iter(refs[k]))] = _CLASSES[match[2]]
    return changes


def _pair(record, a, b, field):
    state = "待核" if not (_read(a) and _read(b)) else "一致" if _read(a) == _read(b) else "不一致"
    record[field+"对照"] = state
    return state


def _receipt(row, out, text):
    metrics = [k for k in _metrics(text.upper()) if k in SCORES]
    if not metrics and "指标" in text:
        metrics = [k for k in SCORES if k in row]
    fields = ["年份", "方向", "起点m", "终点m", "长度m", *metrics]
    bad = [k for k in fields if not _read(row.get(k))]
    if _year(row) is None:
        bad.append("年份")
    start, end, length = (_number(row.get(k)) for k in fields[2:5])
    if None in (start, end, length) or end <= start or abs(end-start-length) > 1e-6:
        bad.append("桩号与长度")
    if not metrics and "指标" in text:
        bad.append("指标清单")
    bad.extend(k for k in metrics if _score(row, k) is None)
    out.update({k: row.get(k) for k in metrics})
    out.update(摘录核查="待核" if bad else "所核字段已填且长度闭合", 缺项或异常="、".join(dict.fromkeys(bad)) or "无",
               办理状态="内部草稿，未签发、未转档")
    return "登记原件待核"


def _check(case, row, out, values, text, correction):
    def val(key):
        return _read(values.get(key))

    if case == _RECEIPT:
        return _receipt(row, out, text)
    if case == _APPLICATION:
        states = [_pair(out, row.get(k), val("申请"+k+"类型"), k) for k in ("路面", "构造物")]
        return "不一致" if "不一致" in states else "待核" if "待核" in states else "一致"
    if case == _PATROL:
        marks = {"有": True, "是": True, "1": True, "有病害": True, "无": False, "否": False, "0": False, "无病害": False}
        x, y = (marks.get(val(k)) for k in case.fields)
        if x is None or y is None:
            return "待核"
        return "巡查有、评定无" if x and not y else "一致" if x == y else "巡查无、评定有"
    if case == _FIELD:
        target = next((k for k in ("网裂", "横缝", "纵缝", "坑槽") if k in text), None)
        kind = _read(row.get("病害类型"))
        if target:
            amount = _number(row.get(target+"原列", row.get(target)))
            if amount is not None:
                out[target+"原列"] = amount
            if amount is not None and amount > 0:
                kind = target
            elif kind != target or amount == 0:
                out["发生依据"] = "原列为零" if amount == 0 else "未见指定病害明细"
                return "非确认发生段"
        if not kind:
            return "待核"
        out["摘录病害"] = kind
        states = [_pair(out, kind, val("现场病害类型"), "病害"),
                  _pair(out, row.get("方向"), val("现场方向"), "方向")]
        for k in ("起点m", "终点m"):
            states.append(_pair(out, _number(row.get(k)), _number(val("现场"+k)), k))
        return "不一致" if "不一致" in states else "待核" if "待核" in states else "一致"
    if case == _VERSION:
        a, b = val("归档版本"), val("应有版本")
        if not (a and b and val("档案编号")):
            return "待核"
        if a == b:
            return "版本标记一致"
        if all(re.fullmatch(r"[Vv]\d{1,8}", x) for x in (a, b)) and int(a[1:]) < int(b[1:]):
            return "归档版次较低，核生效依据"
        return "版本标记不同，核顺序"
    if case == _STORAGE:
        out["摘录粒度"] = "方向及车道可追溯" if _read(row.get("方向")) and _read(row.get("车道")) else "方向或车道待核"
        if val("归档粒度") in {"全幅", "整幅", "整幅路"}:
            return "整幅归档，待按源记录拆分"
        if val("归档粒度") in {"分车道", "车道级", "车道"}:
            states = [_pair(out, row.get(k), val("归档"+k), k) for k in ("方向", "车道")]
            return "不一致" if "不一致" in states else "待核" if "待核" in states else "一致"
        return "待核"
    if case == _ORIGIN:
        source = _CLASSES.get(val("出具单位标识"))
        if correction:
            out["用户更正"] = correction
        conflict = bool(correction and val("出具单位标识") and source != correction)
        out["来源分类"] = "存疑" if conflict else source or correction or "待核"
        out["归类依据"] = "原标识与补充冲突" if conflict else "出具单位标识" if source else "用户补充，原件待核" if correction else "标识缺失或存疑"
        return out["来源分类"]
    if case == _ACCEPT:
        out["原表完成状态"] = _read(row.get("完成状态")) or "待核"
        _pair(out, val("前版状态"), val("后版状态"), "版本状态")
        if "齐全归已完成" in text and "不齐全归新增" in text:
            out["委托口径试分"] = {"齐全": "已完成", "不齐全": "新增"}.get(val("验收依据状态"), "待核")
        return "查验收原件" if val("验收凭证") else "验收凭证待补核"
    _pair(out, val("上期项目编号"), val("本期项目编号"), "项目编号")
    _pair(out, val("上期维修分项"), val("本期维修分项"), "维修分项")
    _pair(out, val("应治理分项"), val("本期维修分项"), "应治理与本期")
    if not val("上期周期") or not val("本期周期") or val("上期周期") == val("本期周期"):
        return "相邻周期待核"
    if out["维修分项对照"] == "一致":
        return "同项再现，查重复或复发"
    return "核分项覆盖及遗漏"


def analyze_dossiers(question, rows, *, followups=(), instructions=""):
    """Compare original fields and identifiable counterpart records; never register or dispatch."""
    result = dict(applicable=False, complete=False, rows=[], summary="", warnings=[], evidence={})
    turns = [question, *_register_turns(followups)]
    start = max((i for i, turn in enumerate(turns) if _TABLE_ONLY.search(turn)), default=0)
    text = "\n".join(turns[start:])
    tasks = list(_tasks(text))
    if not rows or not tasks:
        return result
    counts = Counter(_text(row.get("行号")) for row in rows)
    updates = _corrections(turns[1:], rows) if _ORIGIN in tasks else {}
    summaries = []
    for case in tasks:
        index = _supplement(instructions, case.fields)
        group = []
        for row in rows:
            output = {"核查事项": case.name, **{k: row[k] for k in (*_KEY, "长度m", "路面", "构造物") if k in row}}
            if case == _PATROL:
                output.update({k: row.get(k) for k in ("PQI", "原表PQI等级", "PCI", "RQI")})
            values, issue = _merge(case, row, index, counts, output)
            output.update(values)
            label = _text(row.get("行号"))
            status = _check(case, row, output, values, text, updates.get(label) if counts[label] == 1 else None)
            missing = [k for k, v in values.items() if not _read(v)]
            output.update(核对状态=issue or status, 待补字段="、".join(missing) or "无",
                          建议核实岗位=case.owner, 应核原件=case.originals)
            group.append(output)
        result["rows"].extend(group)
        states = Counter(r["核对状态"] for r in group)
        summaries.append(f"{case.name}共{len(group)}条，"+"、".join(f"{s}{n}条" for s, n in states.items())+"。"+case.note)
        if case == _RECEIPT:
            summaries.append(f"其中{sum(r['缺项或异常']=='无' for r in group)}条摘录所核字段已填且长度闭合。")
        if case == _ORIGIN and "自检" in text and "抽检" in text:
            confirmed = states["监督抽检"]
            pending = len(group)-confirmed-states["施工自检"]
            summaries.append(f"若将待核项全作自检，监督抽检账面覆盖{confirmed}条，可能漏计抽检。"
                             f"若全作监督抽检则为{confirmed+pending}条，可能虚增覆盖并压低后续抽查频次。实际频次还须核批次和应检基数。")
    records = result["rows"]
    pending = sum(r["待补字段"] != "无" or r["核对状态"] not in {"一致", "版本标记一致"} for r in records)
    result.update(applicable=True, complete=not pending, summary="".join(summaries),
                  evidence=dict(matched=len(rows), returned=len(records), pending_items=pending,
                                comparisons=sum(r["核对状态"] in {"一致", "不一致", "巡查有、评定无", "巡查无、评定有"} for r in records)))
    if pending:
        result["warnings"].append("逐段待核事项见台账，未提供的材料不据此判定为不存在。")
    return result
