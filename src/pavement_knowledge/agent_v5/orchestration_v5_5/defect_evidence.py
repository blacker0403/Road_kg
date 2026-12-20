"""Local, non-destructive checks of event assertions and survey-unit incidence."""
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP

from .scenario_checks import _result
from .worksheet import _num, _replay

_SCOPE = ("项目ID", "project_id", "路线", "管理段", "地区", "方向", "车道")
_FIELDS = (*_SCOPE, "行号", "原表行号", "文件物理行号", "年份", "起点m", "终点m",
           "病害位置m", "部位", "病害编号", "事件ID", "事件编号", "病害类型", "损坏类型",
           "发生单元数", "调查单元数", "发生率阈值%", "检测日期", "处治完成日期", "PCI", "PQI", "RQI")


def _value(row, *keys):
    values = {str(row[k]).strip() for k in keys if row.get(k) is not None}
    values -= {"", "-", "—", "空白", "未知", "未提供"}
    return next(iter(values)) if len(values) == 1 else ""


def _number(row, key, integer=False):
    try:
        return _num(row.get(key), integer=integer)
    except ValueError:
        return None


def _rounded(value):
    return value.quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)


def analyze_defect_evidence(question, rows, *, followups=(), instructions=""):
    """One local output per source line. No inferred IDs or implicit denominators."""
    text = _replay(question, followups)
    rates = "发生率" in text
    events = any(word in text for word in ("重复", "核重", "去重", "复发", "重复计列", "重报"))
    if not (events or rates) or not any(k in text for k in ("病害", "裂缝", "坑槽", "车辙", "损坏")):
        return _result([], [], [])
    out, keys = [], []
    count, starts, ends = Counter(), defaultdict(set), defaultdict(set)
    locations, history, surveys = defaultdict(set), defaultdict(set), defaultdict(set)
    for i, source in enumerate(rows, 1):
        row = {k: source[k] for k in _FIELDS if k in source}
        out.append(row)
        year = _number(row, "年份", True)
        start, end, point = (_number(row, k) for k in ("起点m", "终点m", "病害位置m"))
        scope = tuple(_value(row, k) for k in _SCOPE)
        kind = _value(row, "病害类型", "损坏类型")
        event = _value(row, "病害编号", "事件ID", "事件编号")
        missing = [k for k in ("路线", "方向", "车道") if not _value(row, k)]
        if not _value(row, "管理段"):
            missing.append("管理段")
        if not year or not 1900 <= year <= 2200:
            missing.append("年份")
        if start is None or end is None or start >= end:
            missing.append("有效起终桩")
        valid = not missing
        group = (scope, year)
        if valid:
            starts[group, start].add(end)
            ends[group, end].add(start)
        if not kind:
            missing.append("病害类型")
        unit = (scope, start, end, kind)
        survey_ok = not missing
        if events and (point is None or not valid or not start <= point < end):
            missing.append("区间内病害位置m")
        site = (unit, point, _value(row, "部位"))
        if events and not missing:
            history[site].add(year)
        else:
            site = None
        if events and not event:
            missing.append("病害编号")
        identity = (group, event, site) if event and site else None
        if identity:
            count[identity] += 1
            locations[group, event].add(site)
        rate = None
        if rates:
            numerator, denominator = (_number(row, k, True) for k in ("发生单元数", "调查单元数"))
            if numerator is None or not denominator or numerator > denominator:
                missing.append("有效发生单元数与调查单元数")
            else:
                rate = Decimal(numerator) * 100 / denominator
            if survey_ok:
                surveys[unit, year].add((numerator, denominator))
            threshold = _number(row, "发生率阈值%")
            if threshold is None or threshold > 100:
                missing.append("发生率阈值%")
                comparison = "阈值待核"
            elif rate is None:
                comparison = "发生率待核"
            else:
                comparison = "低于阈值" if rate < threshold else "高于阈值" if rate > threshold else "等于阈值"
            row.update({"发生率%": _rounded(rate) if rate is not None else None, "阈值对照": comparison,
                        "变化百分点": None})
        row.update(核查项="病害证据核查", 输入序号=i, 待补字段="、".join(missing))
        keys.append((group, unit, site, identity, valid, survey_ok, rate))

    for row, (group, unit, site, identity, valid, survey_ok, rate) in zip(out, keys):
        _, year = group
        _, start, end, _ = unit
        status = []
        adjacent = len(ends[group, start]) + len(starts[group, end]) if valid else None
        row.update(相邻区间数=adjacent, 同事件候选数=count[identity] if identity else None, 上次同址年份=None)
        if adjacent:
            status.append("空间相邻")
        if identity:
            if count[identity] > 1:
                status.append("重复断言候选")
            if len(locations[group, identity[1]]) > 1:
                status.append("同年同编号冲突")
        if site:
            previous = max((y for y in history[site] if y < year), default=None)
            if previous:
                row["上次同址年份"] = previous
                status.append("跨年同址，持续或复发待核")
        if rates and survey_ok:
            prior = surveys.get((unit, year - 1), set())
            if len(surveys[unit, year]) > 1 or len(prior) > 1:
                status.append("同年调查计数冲突")
            elif prior and rate is not None:
                a, b = next(iter(prior))
                if a is not None and b and a <= b:
                    row["变化百分点"] = _rounded(rate - Decimal(a) * 100 / b)
            if row["变化百分点"] is None and rate is not None:
                status.append("无可比上年计数")
        if row["待补字段"]:
            status.append("缺证待核")
        row["核对状态"] = "、".join(status) or "未见冲突"
        if events:
            row["剔并意见"] = ("先查编号冲突，保留各行" if "同年同编号冲突" in status else
                              "先核原件，确认重复后仅计一次并保留原记录" if count[identity]>1 else
                              "缺少同一事件的重复证据，保留原行")
    notes = [f"逐行保留{len(out)}条。同分或相邻不证明重复。"]
    if events:
        notes.append(f"可核实同年同址同类同编号多次记录的候选共{sum(n > 1 for n in count.values())}组，先查原始记录与图像，未核实前不剔并。"
                     "跨年同址还需核处治完成、恢复及再检时序，不能直接认定复发。")
    if rates:
        notes.append("发生率按发生单元数除以调查单元数计算，按同段同类相邻年相减，单位为百分点。"
                     "记录条数不代替调查分母，未给阈值不判超限。")
    warnings = []
    if not out:
        warnings.append("无可核记录。")
    elif any(r["待补字段"] or "编号冲突" in r["核对状态"] or "计数冲突" in r["核对状态"] for r in out):
        warnings.append("部分记录缺证或冲突，见逐行核查。")
    if rates and "跨年" in text and not any(r["变化百分点"] is not None for r in out):
        warnings.append("缺同址同类连续两年的可比计数。")
    return _result(out, notes, warnings)
