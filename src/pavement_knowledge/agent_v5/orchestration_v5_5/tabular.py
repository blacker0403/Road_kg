"""Local, pure tabulation. Only the bounded evidence object may leave the project."""
from __future__ import annotations

import math
import re
from statistics import median
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from .tabular_checks import (
    check_means, direction_checks, direction_field, field_checks, paired_thresholds, precision_columns, precision_plan,
)
from .tabular_evidence import build_evidence
from .tabular_requests import mean_fields, site_mean, missing_note, score_distances, plan_interval, plan_coverage
from .tabular_plan import (
    annotate_completeness, compile_plan, dimensions, geometry_counts, missing_lengths, operation_text,
    rank_rows, requested_pair, summarize_operations, column_selection, full_comparison,
)
from .tabular_comparisons import (
    COMMON_BASIS, basis_keys, cumulative, describe_comparisons, explain_results, ledger_requested,
    mixed_basis, structure_ledger, supplemental_details,
)

from .scope import declared_interval
from .review_scope import completed_projects, observation_text
from .row_selection import OPS as _OPS, compile_selection
from .station_anchors import FIELDS as STATION_FIELDS
from .score_limits import named_limit
from .tabular_scope import year_direction_pairs
from .tabular_spatial import check_extent, adjacent_screen, bridge_scenario, local_window, partially_weighted, ramp_comparison, coverage_gaps

SCORES = ("PQI", "PCI", "RQI", "RDI", "PBI", "SRI", "PSSI", "PWI", "MQI")
RAW = ("IRI", "RD", "横缝", "纵缝", "坑槽", "弯沉", "抗滑系数")
ALIASES = {
    "年份": ("year", "年度", "检测年份", "检测年度", "eval_year", "survey_year"),
    "路线": ("route_id", "route", "路线编号", "路线编码", "路线代码", "route_code"),
    "管理段": ("section", "section_id", "管理区段"), "地区": ("region",),
    "方向": ("direction", "行车方向", "direction_id"), "车道": ("lane", "lane_id", "车道号"),
    "路面": ("surface", "路面类型", "pavement_type", "surface_type"),
    "构造物": ("structure", "构造物类型", "structure_type"),
    "行号": ("row_id", "source_row", "序号", "记录号"), "原表行号": ("source_row_number",), "文件物理行号": (),
    "起点m": ("start_m", "start_chainage_m", "起点桩号m", "起桩m"),
    "终点m": ("end_m", "end_chainage_m", "终点桩号m", "止桩m"),
    "长度m": ("length_m", "segment_length_m", "路段长度m", "检测长度m"),
    "路面等级": (), "完工状态": ("项目状态", "施工状态"),
    "技术等级": ("technical_grade",), "签认状态": ("签认记录",),
    **{name: () for name in STATION_FIELDS},
    "交通延误车时": ("交通延误（车时）","延误车时"),
    "温度": ("检测温度",), "车速": ("检测车速",), "标定状态": ("仪器标定状态",),
    **{"原表" + f + "等级": (f + "等级",) for f in SCORES},
    "规划方向": ("养护规划方向", "plan_direction"), "现场核实病害": ("核实后病害类型", "现场病害类型"),
    "资料号": ("source_id",), "病害类型": ("distress_type", "病害名称"),
    "养护记录": ("maintenance_record", "养护标注"),
    **{k: () for k in COMMON_BASIS},
    **{f+"口径": (f+"_basis", f+"_definition", f+"计算口径") for f in (*SCORES, *RAW)},
    **{f+k: () for f in (*SCORES, *RAW) for k in ("检测方法", "评分版本")},
    **{name: (name + "值",) for name in SCORES},
    **{name + "原列": (name, name + "密度") for name in RAW},
}
DIST = ("起点m", "终点m", "长度m")
DIM = ("年份", "路线", "管理段", "地区", "方向", "车道")
FIELDS = (*SCORES, *(s + "原列" for s in RAW))


UNITS = {f: f.removesuffix("原列") + "单位" for f in FIELDS}
ALIASES.update({unit: (f.removesuffix("原列") + "_unit",) for f, unit in UNITS.items()})
UNSCALED = {"起点": "起点m", "起点桩号": "起点m", "终点": "终点m", "终点桩号": "终点m",
            "长度": "长度m", "路段长度": "长度m", "检测长度": "长度m"}


def _key(name):
    return re.sub(r"[\s（）()\[\]\ufeff]", "", str(name)).lower().replace("公里", "km").replace("千米", "km").replace("米", "m")


NAMES = {_key(alias): (name, 1) for name, aliases in ALIASES.items() for alias in (name, *aliases)}
NAMES.update({k[:-1] + "km": (v, 1000) for k, (v, _) in list(NAMES.items()) if v in DIST})


def _text(value):
    s = "" if value is None else str(value).strip()
    return "" if s.lower() in {"", "-", "--", "—", "–", "空白", "未检测", "未提供", "缺测", "nan", "null", "n/a", "none", "/"} else s


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) and abs(n) < 1e15 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _round(value, places=2):
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def _missing_state(value):
    raw = str(value).strip() if value is not None else ""
    if raw in {"未检测", "未提供", "缺测", "空白", "公式结果不可用"}:
        return raw
    if raw in {"-", "--", "—", "–", "－", "短横线"}:
        return "短横线"
    return "空白" if not raw else "不可用"


def _normalize(source, index, columns, precision=()):
    row = {}
    for key, val in source.items():
        if key not in columns:
            columns[key] = NAMES.get(_key(key))
        mapping = columns[key]
        if not mapping:
            if key not in UNSCALED:
                continue
            field = UNSCALED[key]
            station = re.fullmatch(r"[Kk](\d+)\+(\d{1,3}(?:\.\d+)?)", str(val).strip())
            if field != "长度m" and station:
                val = int(station[1]) * 1000 + float(station[2])
                mapping = (field, 1)
            else:
                unit = _key(source.get("长度单位" if field == "长度m" else "桩号单位", ""))
                if unit not in ("m", "km"):
                    row["_unit_missing"] = True
                    continue
                mapping = (field, 1000 if unit == "km" else 1)
        field, scale = mapping
        if field in STATION_FIELDS:
            row.setdefault("_station", {})[field] = _text(val)
            continue
        if field in DIST or field in FIELDS:
            origin = val
            if field in precision:
                row.setdefault("_raw", {})[field] = str(val).strip() if val is not None else None
            val = _number(val)
            if val is None:
                row[field + "原始状态"] = _missing_state(origin)
            if val is not None:
                val = round(val * scale, 9)
        else:
            val = _text(val)
            if field == "年份" and (n := _number(val)) is not None and n.is_integer():
                val = int(n)
        if field in row and row[field] != val:
            row[field] = None
            row["_conflict"] = True
            row.setdefault("_conflict_fields", []).append(field)
        else:
            row[field] = val
    row["行号"] = row.get("行号") or row.get("原表行号") or str(index)
    return row


def _scope(filters):
    checks = []
    for key, value in (filters or {}).items():
        if value is None or value == "":
            continue
        name, scale = NAMES.get(_key({"years": "year", "directions": "direction", "lanes": "lane",
                                     "route_ids": "route_id"}.get(key, key)), ("", 1))
        if name in DIST[:2]:
            if (bound := _number(value)) is None:
                raise ValueError
            checks.append((name, bound * scale))
        elif name in (*DIM, "路面", "构造物", "行号"):
            values = value if isinstance(value, (list, set, tuple)) else [value]
            checks.append((name, {_text(v) for v in values}))
        else:
            raise ValueError
    bounds = {k: v for k, v in checks if k in DIST}
    if bounds.get("起点m", -math.inf) >= bounds.get("终点m", math.inf):
        raise ValueError

    def matches(row):
        for key, value in checks:
            if key in DIST:
                a, b = row.get("起点m"), row.get("终点m")
                if a is None or b is None or (max(a, b) <= value if key == "起点m" else min(a, b) >= value):
                    return False
            elif _text(row.get(key)) not in value:
                return False
        return True
    return matches


def _requested_scope(question):
    """Consume explicit restrictions; plans, forecasts and budgets do not scope observations."""
    q = re.sub(r"\s+", "", question)
    marker = r"(?:仅查|只查|只看|仅看|只算|仅算|仅限|只取|仅取|只统计|仅统计|限定为|筛选|限于|(?<!上)(?<!下)限)"
    scope = {}
    year_spec = r"20\d{2}年?(?:(?:至|到|—|-|~|、|和|与|及)20\d{2}年?)*"
    for match in re.finditer(marker + r"(?:检测年度|年份|年度)?[:：]?(" + year_spec + ")", q):
        if re.match("度?(?:养护)?(?:预算|规划|计划|投资|预测|情景|施工|外推)", q[match.end():]):
            continue
        years = [int(y) for y in re.findall(r"20\d{2}", match[1])]
        for start, end, sep in zip(years, years[1:], re.findall("[至到—~、和与及-]", match[1])):
            if sep in "至到—~-":
                if end < start:
                    raise ValueError
                scope.setdefault("years", []).extend(range(start + 1, end))
        scope.setdefault("years", []).extend(years)
    # Bind the direction/lane to the same explicit filter, or a separate filter clause.
    lead = marker + r"(?:" + year_spec + r")?"
    directions = re.findall(lead + r"(?:方向[:：]?)?(上行|下行|全幅)(?!(?:和|与|、)(?:上行|下行))", q)
    if directions:
        scope["direction"] = directions
    lanes = re.findall(lead + r"(?:(?:上行|下行|全幅)(?:方向)?)?([A-Z]|第?[一二三四五六七八九1-9])车道", q)
    if lanes:
        scope["lane"] = [name for lane in lanes for name in (lane, lane + "车道")]
    routes = re.findall(marker + r"(?:路线(?:编号|编码)?)?[:：]?([GS]\d{1,6})(?![0-9])", q)
    if routes:
        scope["route_id"] = routes
    return scope


def _validate_grain(rows, text, warnings):
    # Never infer an absent length from chainage. A declared length remains a
    # distinct measurement, even if its discrepancy requires reconciliation.
    groups = _group(rows, (*DIM[:5], *DIST[:2]))
    for key, members in groups.items():
        if None not in key[-2:] and len({bool(r.get("车道")) for r in members}) > 1:
            warnings.add("同区间同时出现分车道与未标车道记录，不宜解释为去重覆盖长度。")
            break
    if not re.search("长度|加权|里程|闭合", text):
        return
    for r in rows:
        a, b, length = (r.get(k) for k in DIST)
        if None not in (a, b, length) and not math.isclose(abs(b - a), length, rel_tol=0, abs_tol=1e-6):
            warnings.add("部分记录的长度与起终桩差不一致，暂按原列长度列报，需核对。")
            break


def _group(rows, keys):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row.get(key) for key in keys)].append(row)
    return groups


def _metrics(text):
    matches = [(m.start(), s if s in SCORES else s + "原列") for s in (*SCORES, *RAW)
               if (m := re.search(r"(?<![A-Z])" + s + r"(?![A-Z])", text))]
    return [s for _, s in sorted(matches)]


def _length(row):
    length = row.get("长度m")
    return length if length is not None and length > 0 else None


def _distance(value, scale, digits):
    if value is None:
        return None
    scaled = value / scale
    rounded = _round(scaled, digits if scale == 1000 else 6)
    return rounded if rounded or not scaled else scaled


_LENGTH_MEAN = re.compile(r"长度(?:做|求|的|取|计算)?(?:算术)?平均|平均(?:路段)?长度|长度均值")
_MEAN_FILTER = re.compile(r"(低于|高于|小于|大于)(?:该|本|同组|组内|年度|本组|该组)*(?:平均值|均值)")


def _mean_filter(text, fields):
    match = _MEAN_FILTER.search(text)
    if not match or not re.search("筛|找出|挑出|列出|累计长度", text):
        return None
    targets = _metrics(text[:match.start()])
    if not targets or targets[-1] not in fields:
        return None
    return targets[-1], match[1] in ("低于", "小于")


def _grade_share(record, group, field, weighted, warnings, unit, scale, digits):
    """Classified records, positive lengths and scored measurements have distinct denominators."""
    key = "原表"+field+"等级"
    classified = [row for row in group if row.get(key) in {"优", "良", "中", "次", "差"}]
    good = [row for row in classified if row[key] in {"优", "良"}]
    n = len(classified)
    record[field+"等级有效数"] = n
    record[field+"等级待核数"] = len(group)-n
    record[field+"优良数"] = len(good)
    record[field+"优良率%"] = _round(Decimal(100*len(good))/n, digits) if n else None
    if n != len(group):
        warnings.add(f"部分{field}原表等级缺失、冲突或不属于优良中次差，已从等级分母中排除。")
    if weighted:
        denominator = sum((Decimal(str(_length(r))) for r in classified if _length(r)), Decimal())
        numerator = sum((Decimal(str(_length(r))) for r in good if _length(r)), Decimal())
        record[field+"等级有效长度"+unit] = _round(denominator/scale, digits) if denominator else None
        record[field+"优良长度"+unit] = _round(numerator/scale, digits) if denominator else None
        record[field+"优良长度占比%"] = _round(100*numerator/denominator, digits) if denominator else None
        if any(not _length(r) for r in classified):
            warnings.add("等级长度占比只用原等级有效且长度为正的记录。")


def _grade_requested(text):
    return "优良率" in text or ("优良记录" in text and "有效分级" in text) or "优良长度占比" in text


def _grade_fields(text, fields):
    """Attach each rate to its own metric list, independently of requested score means."""
    if not _grade_requested(text):
        return set(),set()
    possible = set(fields).intersection(SCORES)
    targets,weighted = set(),set()
    previous = set()
    for clause in re.split(r"[。；;\n]", text):
        for match in re.finditer("优良率|优良记录|优良长度占比", clause):
            head = re.split(r"均值|合计|最[大小]值|中位数|优良率", clause[:match.start()])[-1]
            current = possible.intersection(_metrics(head)) or previous or possible
            targets.update(current)
            if "优良长度" in match[0] or re.search("按(?:实际|有效|检测|路段|实测)*长度", head):
                weighted.update(current)
            previous = current
    return targets, weighted


def _basis_columns(fields, rows):
    columns = dict.fromkeys(k for f in fields for k in basis_keys(f))
    present = set()
    for row in rows:
        present.update(row)
    return [k for k in columns if k in present]


def _aggregate(rows, text, fields, warnings, *, annual=False, view="default"):
    grade_fields,weighted_grades = _grade_fields(text, fields)
    plan = compile_plan(text, fields)
    surface_group = re.search("按路面|各路面类型|每类|各类路面|分类型", text)
    if view == "default" and not annual:
        # This changes reporting grain only. Route, management section, year,
        # direction and metric basis still come from the scoped input rows.
        direct = re.search(r"整条(?:指定)?路线|整条线路|全路线|全线|整条[GS]\d+|按路线(?:编码)?[、和与]?年度?分方向", text)
        commission = "附带统计要求" in text and re.search("各年所有方向|逐年各方向|各年各方向", text)
        if ((direct or commission) and "方向" in text and all(r.get("路线") for r in rows)
                and any(r.get("地区") for r in rows)
                and not re.search("仅按地区|只按地区|不跨地区|禁止合并地区", text)):
            totals = _aggregate(rows, text, fields, warnings, view="route")
            totals.extend(_aggregate(rows, text, fields, warnings, view="region"))
            return totals
        # A share of the supplied segments has one denominator per year,
        # route and management section. Region is optional in this view.
        selected = (surface_group or re.search("按路线|各路线|分路线", text)
                    or ("占" in text and re.search("这几段|所选路段|全部路段|所附路段", text)))
        regional = re.search("按地区|分地区|各地区|不跨地区|禁止合并地区|按地市|各地市|分地市|地区分别|地区和|地区、", text)
        if selected and not regional and all(r.get("路线") for r in rows):
            view = "selection"
    whole_group = view == "default" and ("该组总条数" in text or "全部记录合计" in text)
    keys = ["路线", "管理段"] if whole_group else ["年份", "路线", "管理段"]
    if view not in {"route", "selection"}:
        keys.append("地区")
    base = len(keys)
    route_year = re.search("按(?:年度?|年份)[和、与]路线|按路线[和、与](?:年度?|年份)", text)
    if not annual and (not route_year or "方向" in dimensions(text) or re.search("双向|分方向|按方向|各方向|所有方向|路线[、和与]方向", text)) and re.search("方向|双向|上下行|上行|下行|全幅", text):
        keys.append("方向")
    if "车道" in dimensions(text) or re.search("按车道|各车道|分车道|不同车道|方向和车道|方向、车道", text):
        keys.append("车道")
    if surface_group:
        keys.append("路面")
    basis = _basis_columns(fields, rows)
    keys.extend(basis)
    groups = _group(rows, keys)
    denominator_keys = [*keys[:base], *basis]
    for dimension in ("方向", "车道"):
        if dimension in keys and re.search(r"(?:本|各|该|同一|相应|所在)" + dimension + r"(?:内|的)?(?:总|合计|全部|检测|长度)", text):
            denominator_keys.append(dimension)
    populations = _group(rows, denominator_keys)
    totals = {k: math.fsum(_length(r) or 0 for r in rs) for k, rs in populations.items()}
    weighted = "加权" in text
    equal = "等权" in text or "算术" in text or (not weighted and re.search("平均|均值", text))
    midpoint = "中位数" in text
    mean_filter = _mean_filter(text, fields) if not annual and view != "region" else None
    km = bool(re.search("按公里|以公里|千米列报|长度KM|单位(?:为|用|是|：)?(?:公里|千米|KM)|(?:公里|千米)数|(?:合计|总长|长度)(?:为|用|按)?[（(]?(?:公里|千米)", text))
    unit, scale = ("km", 1000) if km else ("m", 1)
    digits = 1 if "一位小数" in text else 2
    results = []
    for key, group in sorted(groups.items(), key=lambda x: str(x[0])):
        values = {k: v for k, v in zip(keys, key) if v not in ("", None)}
        lengths = [_length(r) for r in group if _length(r) is not None]
        length = math.fsum(lengths) if lengths else None
        record = {"类型": "年度汇总" if annual else "地区明细" if view == "region" else "分组统计", **values, "行号": "、".join(r["行号"] for r in group),
                  "记录数": len(group), "长度有效数": len(lengths),
                  "长度" + unit: _distance(length, scale, digits)}
        if plan.geometry_counts:
            geometry_counts(record, group, text)
        if plan.grade_gap:
            population = populations[tuple(group[0].get(k) for k in denominator_keys)] if "全线" in text else group
            denom = math.fsum(_length(r) for r in population) if all(_length(r) for r in population) else None
            missing_lengths(record, group, unit, scale, _distance, digits, denom)
            record["缺项长度分母"+unit] = _distance(denom,scale,digits)
        if _LENGTH_MEAN.search(text):
            record["长度均值" + unit] = _distance(length / len(lengths), scale, digits) if lengths else None
        units = _group(group, (*DIM, *DIST[:2]))
        duplicates = sum(len(rs) for k, rs in units.items() if len(rs) > 1 and None not in k[-2:])
        if duplicates:
            record["同区间多记录数"] = duplicates
        if len(lengths) < len(group) and (weighted or "长度" in text):
            warnings.add("缺失或非正长度未参与长度统计及加权。")
        if "占" in text and "长度" in text and (not grade_fields or re.search(r"(?<!优良)长度占比", text)):
            denominator = totals[tuple(group[0].get(k) for k in denominator_keys)]
            record["长度分母" + unit] = _distance(denominator, scale, digits) if denominator else None
            record["长度占比%"] = _round(length / denominator * 100, digits) if length and denominator else None
        for field in fields:
            valid = [r for r in group if r.get(field) is not None]
            nums = [r[field] for r in valid]
            if field in grade_fields:
                _grade_share(record, group, field, field in weighted_grades, warnings, unit, scale, digits)
            record[field + "有效数"] = len(nums)
            record[field + "缺测数"] = len(group) - len(nums)
            record[field + "缺测占比%"] = _round(100 * (1 - len(nums) / len(group)), digits)
            if "极差" in text:
                record[field + "极差"] = _delta(max(nums), min(nums)) if nums else None
            if field.endswith("原列") and re.search("合计|加总|总和|求和", text):
                record[field + "合计"] = _round(math.fsum(nums), 8) if nums else None
            if equal:
                record[field + "均值"] = _round(math.fsum(nums) / len(nums), digits) if nums else None
            if midpoint:
                record[field + "中位数"] = _round(median([Decimal(str(n)) for n in nums]), digits) if nums else None
            if weighted or "有效长度" in text or "检测长度" in text:
                pairs = [(r[field], _length(r)) for r in valid if _length(r)]
                weight = math.fsum(w for _, w in pairs)
                record[field + "有效长度" + unit] = _distance(weight, scale, digits) if pairs else None
                if weighted:
                    record[field + "加权有效数"] = len(pairs)
                    record[field + "加权均值"] = _round(math.fsum(x * w for x, w in pairs) / weight, digits) if weight else None
                    if not weight:
                        warnings.add("部分组无有效加权分母。")
            if "最小" in text:
                record[field + "最小值"] = min(nums, default=None)
            if "最大" in text:
                record[field + "最大值"] = max(nums, default=None)
            if mean_filter and field == mean_filter[0]:
                # Avoid selection on a rounded display value. Compare products exactly.
                operands = [(r, _length(r) if weighted else 1) for r in valid]
                operands = [(r, Decimal(str(w))) for r,w in operands if w]
                denominator = sum(w for _,w in operands)
                if denominator:
                    numerator = sum(Decimal(str(r[field])) * w for r,w in operands)
                    hits = []
                    for r in valid:
                        delta = Decimal(str(r[field])) * denominator - numerator
                        if (delta < 0 if mean_filter[1] else delta > 0):
                            r["组均值"] = float(numerator / denominator)
                            hits.append(r)
                    record["筛选均值"] = float(numerator / denominator)
                    record["命中数"] = len(hits)
                    available = [_length(r) for r in hits if _length(r)]
                    record["命中长度有效数"] = len(available)
                    record["命中长度" + unit] = (_distance(math.fsum(available), scale, digits)
                                                  if available or not hits else None)
            if not nums and (equal or midpoint or "最小" in text or "最大" in text):
                warnings.add("部分组无可用指标值，所需统计量不能计算。")
        results.append(record)
    if (not annual and view != "region" and "方向" in keys and re.search("所有方向|全方向|各年整体|年度整体|年度合计", text)
            and not re.search("禁止合并方向|方向不(?:要)?合并|不合并方向|仅分方向|不要汇总", text)):
        # A second view over the source, never an average of directional averages.
        annual_keys = [k for k in keys if k != "方向"]
        for group in _group(rows, annual_keys).values():
            if len({r.get("方向") for r in group if r.get("方向")}) > 1:
                results.extend(_aggregate(group, text, fields, warnings, annual=True, view=view))
    return results


def _delta(a, b):
    return _round(a - b, 8) if a is not None and b is not None else None


def _change_direction(value):
    return "待核" if value is None else "上升" if value > 0 else "下降" if value < 0 else "持平"


def _annotate(rows, text, fields, warnings):
    """Keep original observations, including duplicates. Only join unambiguous keys."""
    basis = _basis_columns(fields, rows)
    if re.search("重复|同桩|同起点|起点.*冲突|起点.*矛盾|查重", text):
        for key, group in _group(rows, (*DIM[:4], "起点m")).items():
            differences = [f for f in ("方向", "车道", "终点m", *fields, *basis)
                           if len({r.get(f) for r in group}) > 1]
            for r in group:
                if key[-1] is not None and len(group) > 1:
                    r["同起点差异"] = "、".join(differences) or "无"
                r["同起点数"] = len(group) if key[-1] is not None else None
                r["核查"] = "起点缺失" if key[-1] is None else "同起点" if len(group) > 1 else "起点唯一"
        for key, group in _group(rows, (*DIM, *DIST[:2])).items():
            if len(group) > 1 and None not in key[-2:]:
                different = [f for f in (*FIELDS, "路面", "构造物", "长度m", *basis) if len({r.get(f) for r in group}) > 1]
                for r in group:
                    r["核查"] = "同区间冲突：" + "、".join(different) if different else "同区间重复"
    if _GEOMETRY.search(text):
        for group in _group(rows, DIM).values():
            last = None
            signs = {1 if r["终点m"] > r["起点m"] else -1 for r in group
                     if r.get("起点m") is not None and r.get("终点m") is not None}
            if len(signs) > 1:
                warnings.add("同组桩号增减方向不一致，衔接需复核。")
            sign = -1 if signs == {-1} else 1
            for r in sorted(group, key=lambda row: sign * row["起点m"] if row.get("起点m") is not None else math.inf):
                a, b = r.get("起点m"), r.get("终点m")
                span = _delta(b, a)
                r["桩差m"] = span
                r["长度闭合差m"] = _delta(r.get("长度m"), abs(span) if span is not None else None)
                if span is None or _length(r) is None:
                    warnings.add("部分记录缺少可用起终点或长度，不能核对闭合。")
                if not r.get("方向"):
                    r["方向核查"] = "未提供"
                if last:
                    gap = _delta(a, last.get("终点m"))
                    gap = gap * sign if gap is not None and len(signs) == 1 else None
                    r["与前段间距m"] = gap
                    r["衔接"] = "未知" if gap is None else "连续" if gap == 0 else "重叠" if gap < 0 else "断开"
                    if _ADJACENT.search(text):
                        r["前段行号"] = last["行号"]
                        for f in fields:
                            comparable = all(r.get(k) == last.get(k) for k in basis_keys(f))
                            r[f + "相邻差"] = _delta(r.get(f), last.get(f)) if gap == 0 and comparable else None
                            r[f + "相邻方向"] = _change_direction(r[f + "相邻差"])
                last = r
    if re.search("相邻年度|相邻年份|年度间|跨年|逐年|年度变化|变化|退化|衰减|衰变|趋势|断裂|突变|历年|两年|两期|劣化|下降|降幅|上升|增幅|年度衔接", text):
        for key, group in _group(rows, (*DIM[1:], *DIST[:2])).items():
            if None in key[-2:]:
                warnings.add("桩号不全的记录未跨年配对。")
                continue
            if re.search("累计劣化|累计退化|退化速率|衰减速率", text):
                cumulative(group, fields, warnings)
            previous = None
            years = _group(group, ["年份"])
            for (year,), annual in sorted(years.items(), key=lambda item: str(item[0])):
                if len(annual) != 1 or not isinstance(year, int):
                    previous = None
                    warnings.add("同段同年多条记录或年份不明，未强行配对。")
                    continue
                r = annual[0]
                if previous:
                    gap = year - previous["年份"]
                    r["前期行号"] = previous["行号"]
                    r["前期年份"] = previous["年份"]
                    r["年度衔接"] = "相邻年度" if gap == 1 else f"间隔{gap}年"
                    if gap > 1:
                        r["缺失年份"] = ("、".join(map(str, range(previous["年份"] + 1, year))) if gap < 30
                                        else f"{previous['年份']+1}至{year-1}")
                    changed = [f"{k}{previous.get(k) or '未给出'}→{r.get(k) or '未给出'}"
                               for k in ("技术等级", "路面", "构造物", *basis) if previous.get(k) != r.get(k)]
                    if changed:
                        r["属性变更"] = "、".join(changed)
                        r["可比性"] = "属性变化，指标差仅作描述，逐项核对测评口径和变更依据后再归因"
                    for f in fields:
                        if any(r.get(k) != previous.get(k) for k in ("路面", "构造物", *basis_keys(f))):
                            r["年度衔接"] = "口径或路段属性变化，待核对"
                            warnings.add("属性或口径变化的指标未算差值。")
                            continue
                        change = _delta(r.get(f), previous.get(f))
                        r["前期"+f] = previous.get(f)
                        r[f + "变化"] = change
                        if re.search("下降|降幅|降低",text):
                            r[f+"降幅"] = -change if change is not None else None
                        r[f + "变化方向"] = _change_direction(change)
                        r[f + "年均变化"] = _round(change / gap, 6) if change is not None and gap > 0 else None
                previous = r


_ADJACENT = re.compile(r"相邻(?!年度|年份|年|期)|连续段间|梯度")
_GEOMETRY = re.compile(_ADJACENT.pattern + r"|桩号连续|长度闭合|长度换算|桩号衔接|终点.{0,10}起点|起点.{0,10}终点.{0,8}衔接")
_SCORE_PATTERN = "(" + "|".join(SCORES) + ")"
_PAIR = re.compile(_SCORE_PATTERN + r"\s*(?:与|和|减|或|、|-|跟)\s*" + _SCORE_PATTERN)
_SUBTRACT = re.compile(_SCORE_PATTERN + r"\s*(?:减去|减|-)\s*" + _SCORE_PATTERN)
_OP = "(" + "|".join(map(re.escape,sorted(_OPS, key=len, reverse=True))) + ")"
_LIMIT = re.compile(_OP + r"\s*(\d+(?:\.\d+)?)")
_PREDICATE = re.compile(_SCORE_PATTERN + r"值?\s*" + _OP + r"\s*(?:该|规定的?)?(" +
                        "|".join(SCORES) + r"|阈值|\d+(?:\.\d+)?)")
_GRADE = re.compile(_SCORE_PATTERN + r"等级(?:栏)?(?:为|是|等于)?[“「]?([优良中次差])?")
_SCREEN = re.compile("筛|列出|找出|挑出|清单|只统计|仅统计|挑出来")


def observation_rows(question, rows):
    """Share explicit population restrictions with downstream evidence and review tools.

    Keep source dictionaries intact. A condition named for one option cannot
    narrow the data for every other alternative.
    """
    plan = compile_selection(observation_text(question).upper(), _PREDICATE)
    if plan.issue or plan.pending:
        return []
    if not plan.restricted or plan.owner:
        return rows
    columns = {}
    return [row for i, row in enumerate(rows, 1) if plan.state(_normalize(row, i, columns)) is True]


def _row_predicates(text, warnings):
    """Compile explicit comparisons. Missing operands cannot establish a match."""
    if not _SCREEN.search(text) or "不筛选" in text:
        return []
    predicates = []
    for match in _PREDICATE.finditer(text):
        left,op,right = match.groups()
        if right == "阈值":
            limit = named_limit(text, left)
            if limit is None:
                warnings.add(f"{left}筛选阈值未提供，所列为待核原值，不能认定命中。")
                predicates.append((left,op,None))
                continue
            right = str(limit.value)
        predicates.append((left,op,right if right in SCORES else float(right)))
    return predicates


def _matches(row, predicates, warnings, use_any):
    checks = []
    for left, op, right in predicates:
        a = row.get(left)
        if right is None:
            row["筛选结论"] = "阈值待核"
            continue
        if isinstance(right, str):
            if row.get(UNITS[left]) != row.get(UNITS[right]):
                warnings.add("两项指标单位不一致或未同时注明，未计算跨指标差值。")
                return False
            b = row.get(right)
            row[left+"-"+right] = _delta(a,b)
        else:
            b = right
        checks.append(a is not None and b is not None and _OPS[op](a,b))
    return not checks or (any if use_any else all)(checks)


def _detail(rows, text, fields, warnings, *, selected=None):
    completion = completed_projects(text)
    plan = compile_plan(text, fields)
    presence = column_selection(text, FIELDS)
    if plan.all_valid and presence:
        for row in rows:
            value = presence.status(row)
            row["完整性"] = "合格" if value else "缺测" if value is False else "待核"
            row["缺项"] = "无" if value else presence.field
    elif plan.all_valid or plan.grade_gap:
        annotate_completeness(rows, plan, text)
    ledger = ledger_requested(text)
    if not ledger:
        _annotate(rows, text + (" 相邻段" if plan.divergence else ""), fields, warnings)
    pair = requested_pair(text, _SUBTRACT, _PAIR)
    diff = "差值" in text or "差额" in text or bool(_SUBTRACT.search(text))
    if "桥梁" in text and "路基" in text and diff:
        pair = None
    missing = not (presence or plan.all_valid or plan.geometry_counts or plan.grade_gap) and re.search(
        r"为空的|为空白的|缺测[^，。]*单独|仅摘录缺测|筛出[^，。]*空|空白[^，。]*筛|筛[^，。]*缺失", text)
    missing_clause = next((m for clause in re.split("[，。；：]", text)
                           if (m := re.match(r"(.*?)(均|都|全部|同时)?(?:为空白?|缺失|缺测)", clause))
                           and _metrics(m[1])), None)
    missing_fields = (_metrics(missing_clause[1]) if missing_clause else []) or fields
    require_all = bool(missing_clause and missing_clause[2])
    candidates = []
    prefix = ""
    text = re.sub(r"(?:等于|为)零(?=的|[，。]|$)", "等于0", text)
    condition = _LIMIT.search(text)
    if condition:
        prefix = re.split("[，。；：]", text[:condition.start()])[-1]
        candidates = _metrics(prefix)
    # A difference is a filter operand only if the comparison applies to that
    # difference. A later request for a difference is an independent output.
    filter_delta = bool(pair and condition and pair.end() <= condition.start()
                        and re.search(r"(?:差值|差额|之差|绝对差)\s*$",prefix))
    if plan.divergence:
        pair = None
    if condition and (not candidates or not _SCREEN.search(text) or "不筛选" in text):
        condition = None
    revised = re.findall(r"(?:阈值|界限|标准)?(?:改为|更正为|调整为)\s*" + _LIMIT.pattern, text)
    predicates = _row_predicates(text, warnings)
    if diff and full_comparison(text, pair, predicates):
        predicates = []
    # Independent threshold sets are decisions on the same observation, not
    # one global conjunction that hides rows satisfying just one policy.
    policies = {}
    if "双重" in text and "阈值" in text:
        for label, clause in re.findall(r"(应急|常规)[^，。；\n]{0,8}阈值([^，。；\n]+)",text):
            tests = _row_predicates("筛选"+clause,warnings)
            if tests and all(isinstance(test[2],float) for test in tests):
                policies[label] = tests
    if len(policies)==2:
        predicates,condition = [],None
        for r in rows:
            for label,tests in policies.items():
                r[label+"判定"] = ("待核" if any(r.get(f) is None for f,_,_ in tests) else
                                   "满足" if _matches(r,tests,warnings,False) else "不满足")
    if predicates and any(isinstance(b,str) and not any(r.get(a) is not None and r.get(b) is not None for r in rows)
                          for a,_,b in predicates):
        warnings.add("所比较指标没有同一行的有效值对，无法判定筛选条件。")
    if revised or (len(predicates)==1 and condition and len(candidates)>1 and
                   (filter_delta or _PAIR.search(prefix) or "均" in prefix or "都" in prefix)):
        predicates = []
    if predicates:
        condition = None
    use_any = bool(re.search(_LIMIT.pattern + r"分?(?:或|或者)" + _SCORE_PATTERN, text))
    grade = _GRADE.search(text)
    grade_key = "原表"+grade[1]+"等级" if grade else None
    check_signoff = "签认" in text and bool(re.search("缺测|缺项|未附|未归档|空白|齐备",text))
    if condition:
        op, val = revised[-1] if revised else condition.groups()
        threshold = float(val)
    delta = re.search(r"(年均)?(下降|降幅|降低|退化|衰减|劣化|上升|增幅|变化绝对值|绝对变化|变化)(?:量|幅度|值)?\s*$",prefix) if condition else None
    adjacent_years = delta and re.search(r"相邻(?:两|的)?年|连续两年|同比",text)
    output = []
    point_scores = set(dict(plan.references))
    if re.search(r"\d分",text):
        point_scores.update(candidates)
        point_scores.update(left for left,_,_ in predicates)
    precision = precision_plan(text, fields) if any("_raw" in row for row in rows) else {}
    for r in rows:
        if presence:
            if not presence.matches(r):
                continue
            r[presence.field+"填报"] = "已填" if presence.filled else "未填"
        if completion:
            status = r.get("完工状态")
            if status and status not in ("已完工", "完工", "已竣工", "竣工"):
                continue
            r["完工核查"] = "已完工" if status else "待核"
        if precision:
            precision_columns(r, precision)
        score_fields = {key for key in point_scores if key in SCORES and r.get(UNITS[key])}
        invalid_units = {key for key in score_fields if r[UNITS[key]] not in ("分","百分制","分值","点","分数")}
        if invalid_units:
            warnings.add("分值阈值与原列单位不一致，未据此计算差值或判定命中。")
            if condition or predicates:
                continue
        if predicates and not _matches(r,predicates,warnings,use_any):
            continue
        if grade_key:
            if grade[2] and _SCREEN.search(text) and r.get(grade_key) != grade[2]:
                continue
            r[grade_key+"填报"] = "已填" if r.get(grade_key) else "未填"
        if check_signoff and not r.get("签认状态"):
            r["有值待核签认"] = "、".join(f for f in fields if r.get(f) is not None) or "无"
            r["签认核查"] = "未见签认依据，核原始记录和归档页，不能据此认定未签认"
        omitted = [s for s in fields if r.get(s) is None]
        if missing and not (all if require_all else any)(r.get(f) is None for f in missing_fields):
            continue
        if plan.all_valid and not presence and r.get("完整性")!="合格":
            if re.search("标注|标明|注明|标记|逐行|逐条|缺在哪", text):
                output.append({**{k:v for k,v in r.items() if not k.startswith("_") and
                               (k not in FIELDS or k in fields)}, "类型":"缺项复核"})
            continue
        if "均不缺测" in text and omitted:
            continue
        compare = [r.get(f) for f in candidates] if condition else []
        if pair:
            left, right = pair.groups()
            pair_values = [r.get(left), r.get(right)]
            if diff:
                a_unit, b_unit = r.get(UNITS[left]), r.get(UNITS[right])
                if a_unit != b_unit:
                    warnings.add("两项指标单位不一致或未同时注明，未计算跨指标差值。")
                    v = None
                else:
                    v = _delta(*pair_values)
                r[left + "-" + right] = v
                r["绝对差"] = abs(v) if v is not None else None
                r[left + "高于" + right] = None if v is None else ("是" if v > 0 else "否")
                if filter_delta:
                    compare = [r["绝对差"]]
        if plan.references:
            if len({value for _,value in plan.references})==1:
                r["比较阈值"] = plan.references[0][1]
            if len(predicates)>1:
                r["阈值规则"] = "任一条件命中" if use_any else "全部条件命中"
            elif condition and len(candidates)>1:
                r["阈值规则"] = "全部条件命中" if "均" in prefix or "都" in prefix else "任一条件命中"
            else:
                r["阈值规则"] = "逐项核对"
            for f,limit in plan.references:
                r[f+"比较阈值"] = limit
                r[f+"距阈值"] = None if f in invalid_units else _delta(r.get(f), limit)
        if condition:
            if delta:
                if adjacent_years and (r.get("前期年份") is None or r["年份"]-r["前期年份"]!=1):
                    continue
                axis = "年均变化" if delta[1] else "变化"
                compare = [r[f+axis] for f in candidates if r.get(f+axis) is not None]
                if "绝对" in delta[2]:
                    compare = [abs(x) for x in compare]
                elif delta[2] in ("下降","降幅","降低","退化","衰减","劣化"):
                    compare = [-x for x in compare if x<=0]
                elif delta[2] in ("上升","增幅"):
                    compare = [x for x in compare if x>=0]
                if not compare:
                    continue
            matches = [x for x in (compare or [r.get(f) for f in fields]) if x is not None]
            if ("均" in prefix or "都" in prefix) and len(candidates)>1 and not filter_delta:
                if len(matches)!=len(candidates) or not all(_OPS[op](x,threshold) for x in matches):
                    continue
            elif not any(_OPS[op](x,threshold) for x in matches):
                continue
        if selected is not None:
            selected.append(r)
        record = {"类型": "逐行核查", **{k: v for k, v in r.items()
                                        if k not in FIELDS and not k.startswith("_")
                                        and (not k.endswith("原始状态") or k[:-4] not in FIELDS or k[:-4] in fields)}}
        record.update({f: r.get(f) for f in fields})
        if omitted or "缺" in text:
            record.setdefault("缺项", "、".join(omitted) or "无")
        if omitted and re.search("缺失|缺项|空白", text) and "影响" in text:
            record["缺失影响"] = "、".join(omitted) + "无法作本段同期核对，相关指标从有效分母中排除。"
        if "方向字段" in text and any(k in text for k in ("填写","规范","缺失","完整","合规","空白")):
            direction_field(r,record)
        output.append(record)
    if ledger:
        return structure_ledger(output, DIM, fields, warnings)
    if "桥梁" in text and "路基" in text and diff:
        pairs = []
        for group in _group(output, DIM).values():
            bridges = [r for r in group if "桥" in str(r.get("构造物"))]
            bases = [r for r in group if "路基" in str(r.get("构造物"))]
            if len(bridges) * len(bases) > 10000:
                warnings.add("桥梁与路基组合较多，需指定对照段，已保留原值。")
                return output
            for bridge in bridges:
                for base in bases:
                    row = {**bridge, "类型": "桥梁减路基", "对照行号": base["行号"],
                           "对照起点m": base.get("起点m"), "对照终点m": base.get("终点m")}
                    for f in fields:
                        row["对照" + f] = base[f]
                        comparable = all(bridge.get(k) == base.get(k) for k in basis_keys(f))
                        row[f + "差值"] = _delta(bridge[f], base[f]) if comparable else None
                        if row[f + "差值"] is not None:
                            row[f + "算式"] = f"{bridge[f]:g}−{base[f]:g}={row[f + '差值']:g}"
                    pairs.append(row)
        if pairs:
            return pairs
        warnings.add("没有可对照的同年同方向同车道桥梁和路基记录。")
    if plan.order:
        output = rank_rows(output, plan.order, text, UNITS)
    if re.search("变化幅度最大|最大变动|最大变化|变动最大", text):
        for f in fields:
            peak = max((abs(r[f + "变化"]) for r in output if r.get(f + "变化") is not None), default=None)
            if peak is not None:
                for r in output:
                    if r.get(f + "变化") is not None:
                        r[f + "最大变化"] = "是" if abs(r[f + "变化"]) == peak else "否"
    return output


def analyze_table(question: str, rows: list[dict], *, instructions: str = "", filters: dict | None = None, bound_scope: bool = False,
                  bound_interval: tuple[float, float] | None = None, provisional: bool = False) -> dict:
    """Tabulate already-authorized rows. Spatial filters select overlapping whole records."""
    selection = compile_selection(observation_text(question).upper(), _PREDICATE)
    q = selection.text
    # Later corrections replace an earlier operation, while contextual follow-ups add constraints.
    lines = [line.strip() for line in q.splitlines() if line.strip()]
    if len(lines) > 1 and re.search("更正为|改为|改按|改成", lines[-1]) and re.search("升序|降序", lines[-1]) and _metrics(lines[-1]):
        q = lines[-1]
    note = "\n".join(line for line in instructions.upper().splitlines() if "|" not in line)
    supplement = note.split("附带统计要求")[-1] if "附带统计要求" in note else (note if _metrics(note) and re.search("加权的均值|等权的均值|有效记录数", note) else "")
    text = q + "\n" + note
    operations = operation_text(re.sub(r"不(?:做|计算|要简单取)(?:均值|平均值)(?:或加权)?", "", q))
    stats = bool(supplement or _grade_requested(operations) or _LENGTH_MEAN.search(operations) or re.search("统计(?!口径)|加权|等权|均值|平均值|中位数|占比|百分比|长度汇总|汇总.{0,15}长度|有效记录数|长度.*合计|长度.*汇总|长度.*加总|分组汇总|最小值|最大值|(?:有值|缺测|缺失)(?:记录)?条数", operations))
    window = local_window(q)
    # A share of the inventory does not assign part of a row's length.
    partial_bridge = partially_weighted(q) and bool(re.search(r"加权|半段|[%％]\s*(?:的)?长度|长度(?:的)?\s*\d", q))
    ramp = "匝道" in q and "主线" in q and "相邻" in q
    if partial_bridge or ramp or (window is not None and not supplement):
        stats = False
    grade_request = _GRADE.search(q)
    fields = _metrics(supplement or _GRADE.sub("",q))
    plan = compile_plan(q, fields)
    period_range = "极差" in operations and bool(re.search("相邻年|逐年变化|历年变化", operations))
    if not supplement and (plan.geometry_counts or ("极差" in operations and not period_range) or
                           (any(f.endswith("原列") for f in fields) and re.search("合计|总和|求和",operations))):
        stats = True
    if re.search("不做(?:其他)?统计|只要原始", q) or (not supplement and "距离关联" in q):
        stats = False
    interval = bound_interval if bound_scope else None
    if not bound_scope:
        for line in reversed(lines):
            if re.search("不限桩号|全部桩号|取消桩号限制", line):
                break
            if interval := declared_interval(line):
                break
    presence = column_selection(q, FIELDS)
    applicable = bool(selection.restricted or selection.issue or presence or plan.order or interval or window is not None or stats or fields or grade_request or _GEOMETRY.search(q) or ledger_requested(q)
                      or ("覆盖" in q and "补测" in q) or re.search(
        "已完工|双向|路面等级|桩号|方向字段|原表|摘录|核对.*重复|重复检测|逐段|逐条|查表|检测记录|检测数据|衰变趋势|技术状况数据", q))
    result = dict(applicable=applicable, complete=False, rows=[], evidence={}, warnings=[], summary="")
    if not applicable:
        return result
    if selection.issue:
        return {**result,"summary":selection.issue,"warnings":[selection.issue]}
    try:
        matches = _scope(filters)
        requested = {} if bound_scope else _requested_scope(q)
        pairs = frozenset() if bound_scope else year_direction_pairs(q)
        if pairs:
            requested.pop("years", None)
            requested.pop("direction", None)
        if interval and not bound_scope:
            requested.update(start_m=interval[0], end_m=interval[1])
        within = _scope(requested)
    except ValueError:
        return {**result, "summary": "筛选条件无效，未扩大查询范围。", "warnings": ["请核对筛选字段或区间。"]}
    columns = {}
    precision = precision_plan(q, fields) if not supplement else {}
    data = [r for i, source in enumerate(rows, 1) if matches(r := _normalize(source, i, columns, precision)) and within(r)
            and (not pairs or (r.get("年份"), r.get("方向")) in pairs)]
    if not data:
        return {**result, "summary": "授权范围内无匹配记录。", "warnings": ["无可供核对的记录。"], "evidence": {"matched": 0}}
    warnings = set()
    _validate_grain(data, text if supplement else q, warnings)
    present = {col[0] for col in columns.values() if col}
    for dim, pattern in (("方向", "按方向|分方向|各方向|所有方向"), ("车道", "按车道|分车道|各车道"),
                         ("年份", "逐年|分年度|按年|各年"), ("路线", "按路线|分路线|各路线"),
                         ("地区", "按地区|分地区|各地区")):
        if re.search(pattern, text if supplement else q) and any(not r.get(dim) for r in data):
            warnings.add(f"部分记录缺少{dim}，无法确认所属组。")
    if presence and presence.field not in present:
        warnings.add(f"未提供{presence.field}列，不能核实该列逐行的填报状态。")
    if grade_request and "原表"+grade_request[1]+"等级" not in present:
        warnings.add(f"未提供原表{grade_request[1]}等级列，不能按评分补填。")
    if not fields and not stats and not presence and not grade_request and not _GEOMETRY.search(q) and not re.search("不涉及指标|仅核对桩号|仅查方向|方向字段|病害类型", q):
        fields = [f for f in FIELDS if f in present]
    if not fields and ledger_requested(q):
        fields = [f for f in FIELDS if f in present]
    if "各分项指标数值" in q and not supplement:
        fields = list(dict.fromkeys([*fields, *(f for f in SCORES if f in present)]))
    absent = [f for f in fields if f not in present]
    if absent:
        warnings.add("未提供字段：" + "、".join(absent) + "。")
    if any(r.get("_unit_missing") for r in data):
        warnings.add("桩号或长度缺少明确单位，未推定为米或公里。")
    for f in fields:
        if len({r.get(UNITS[f]) for r in data}) > 1:
            warnings.add(f"{f}的计量单位存在差异，分开列示。")
        elif mixed_basis(data, f):
            warnings.add(f"{f}的检测或评分口径存在差异，分开列示。")
    if any(r.get("_conflict") for r in data):
        warnings.add("同一字段存在不同来源值，冲突值未参与统计。")
    if re.search("单位是否|单位统一|核实.{0,8}单位|计量单位|单位一致", q) and any(not r.get(UNITS[f]) for r in data for f in fields):
        warnings.add("指标原列未提供可独立核验的计量单位，不据此认定单位统一。")
    if "病害类型" in q and "病害类型" not in present and "现场核实病害" not in present:
        warnings.add("原表未给出病害类型，不能仅凭综合指数确定现场病害或更正记录。")
    if re.search("维修记录|养护记录", q) and "衔接" in q and "养护记录" not in present:
        warnings.add("仅能核对检测序列，缺少独立养护记录，不能推定未养护。")
    if "按路面" in q and "路面" not in present:
        warnings.add("缺少路面类型，无法完成分类。")
    population = data
    selection_note = ""
    whole_population = False
    if selection.restricted and not provisional and not selection.pending:
        whole_population = bool(stats and (supplement or compile_plan(q, fields, len(data)).whole))
        data = [row for row in population if selection.state(row) is True]
        selection_note = selection.describe(population, data, warnings)
        if not data and not whole_population:
            return {**result, "complete": not warnings, "summary": selection_note,
                    "evidence": build_evidence([], fields, [], 0), "warnings": sorted(warnings)}
    # A missing predicate is neither a successful match nor an empty hit set.
    pending = [*selection.pending, *(field for field, _, value in _row_predicates(q,warnings) if value is None)]
    if selection.pending:
        warnings.add("分值筛选阈值缺失或有歧义，未按命中移交。")
    if pending and not provisional and not supplement:
        preview = _detail(data,"",fields,warnings)
        for row in preview:
            row.update(筛选结论="阈值待核",范围状态="候选原值，未筛选")
        names = "、".join(dict.fromkeys(pending))
        return {**result,"rows":preview,"evidence":{"provisional":True,"candidate_count":len(preview)},
                "summary":f"{names}筛选阈值未给出或不唯一。表内{len(preview)}条为候选原值，不能认定命中。"
                          "请提供该指标的分值界线及适用口径后再筛选。",
                "warnings":sorted(warnings)}
    if provisional:
        # The candidate interval is a lookup aid only. Do not promote it to a
        # population, including in the numeric evidence passed on to the model.
        preview = _detail(data, "", fields, warnings)
        for row in preview:
            row["范围状态"] = "桩号单位待核"
        return {**result, "rows": preview, "evidence": {"provisional": True},
                "summary": "仅列候选原表明细。委托区间待确认，统计分母未定，暂不汇总。",
                "warnings": sorted(warnings)}
    # Project a long-form extract before detail enrichment, in source and
    # requested metric order. A missing label is data on this sheet.
    if (fields and not stats and not supplement and not grade_request
            and all(k in q for k in ("行号","指标名称","指标值"))
            and any(k in q for k in ("抄录","摘录","转录"))
            and not any(k in q for k in ("只取有效","筛选","筛出","仅取","仅列有效","降序","升序"))):
        output=[]
        for r in data:
            for f in fields:
                v=r.get(f)
                if v is None:
                    v="未提供列" if f not in present else r.get(f+"原始状态","冲突待核")
                output.append({"行号":r["行号"],"指标名称":f.removesuffix("原列"),"指标值":v})
        return {**result, "complete":not warnings, "rows":output,
                "summary":f"按原表行序和指定的指标次序摘录，共{len(output)}项。缺项保留原始状态。",
                "evidence":build_evidence(data,fields,[],len(output)), "warnings":sorted(warnings)}
    overall = mean_fields(q, fields) if stats and not supplement else []
    bounds = plan_interval(q, warnings)
    target_scores = [f for f in fields if f in SCORES] if re.search(r"满分[^，。]{0,5}\d", q) else []
    mean_filter = _mean_filter(q, fields) if stats else None
    plan = compile_plan(q, fields, len(data))
    details = not stats or whole_population or (not supplement and (plan.order or plan.all_valid or plan.grade_gap or
               re.search("逐段|逐条|各段.*值|逐行|降序|升序|列出各段|列出[^，。]*行号", q)))
    # An independently requested attachment summary retains its original denominator.
    subset = (stats and not mean_filter and not supplement and window is None and not partial_bridge
              and (presence or plan.all_valid or (re.search(r"筛出|筛选|找出|列出|仅统计|只统计|命中记录|选中记录", q)
              and re.search(r"低于|高于|超过|小于|大于|等于|[<>≥≤]|为空|(?:缺失|缺测|空白)的(?!(?:记录)?条数)|等级为", q)))
              and not (plan.whole or plan.geometry_counts or plan.grade_gap))
    if overall and re.search("缺测|缺失|为空", q):
        subset = False
    if whole_population:
        subset = False
        selection_note += f"另列全表统计，按范围内{len(population)}条核对有效分母。"
    selected = population if whole_population else [] if subset else data
    output = []
    detail_rows = None
    comparison_note = ""
    if (details or subset) and not mean_filter and window is None and not partial_bridge:
        detail_rows = _detail(data, q, fields, warnings, selected=selected if subset else None)
        if details:
            output = list(detail_rows)
            # All-record comparisons and a separate list of hits have different populations.
            # Reuse the validated pair arithmetic on a projection independent of the filter.
            if (_SCREEN.search(q) and re.search(r"逐(?:行|条|段|单元)|各段", q)
                    and re.search("单独列|另列|另行列|单列|分别列出", q) and "差值" in q
                    and (pair := requested_pair(q, _SUBTRACT, _PAIR)) and not plan.divergence):
                left,right = pair.groups()
                key = left+"-"+right
                base = _detail([r.copy() for r in data], f"{left}与{right}差值", [left,right], warnings)
                hits = {r["行号"] for r in detail_rows if r.get("类型")=="逐行核查"}
                for r in base:
                    value = r.get(key)
                    r.update(类型="逐行差值", 差值算式=(f"{r[left]}−{r[right]}={value}" if value is not None else None),
                             联筛结果="命中" if r["行号"] in hits else "差值待核" if value is None else "未命中")
                output = base + output
                comparison_note = f"逐行差值保留{len(base)}条，筛选命中{len(hits)}条，命中清单另列。"
    aggregates = _aggregate(selected, text if supplement else operations, fields, warnings) if stats else []
    if mean_filter:
        hits = [r for r in data if "组均值" in r]
        output.extend(_detail(hits, "", fields, warnings))
    mean_notes = check_means(q,selected,aggregates,fields,warnings) if stats and not supplement else []
    output.extend(aggregates)
    checks, extra_note = paired_thresholds(q, data, fields, warnings)
    output.extend(checks)
    derived = {}
    if window is not None:
        measured = [f for f in FIELDS if f in present] if "各项" in q or not _metrics(q) else _metrics(q)
        extra, extra_note, derived["screening"] = adjacent_screen(data, window, measured, DIM, UNITS, warnings)
        output.extend(extra)
    elif partial_bridge:
        output, extra_note, derived["bridge_scenario"] = bridge_scenario(data, q, fields, DIM, UNITS, warnings)
    elif ramp:
        extra_note, derived["interval_comparison"] = ramp_comparison(output, q, fields, DIM, warnings)
    elif supplement or re.search("桩号(?:编码)?(?:对照|映射|起算基准)|连续.{0,8}(?:区段边界|桩号边界|段落边界)|划出区段|相邻.{0,8}合并成连续|重复检测", q):
        measured = [f for f in FIELDS if f in present] if "突变" in q else fields
        extra, extra_note = supplemental_details(data, q, DIM, measured, warnings)
        output.extend(extra)
    gaps, coverage_note = coverage_gaps(q, data, DIM, warnings)
    if coverage_note:
        output.extend(gaps)
        extra_note += coverage_note
    if overall or bounds or target_scores:
        observed = [r for r in output if r.get("类型") == "逐行核查"]
        if not observed or (bounds and len(observed) != len(data)):
            observed = _detail(data, "", fields, warnings)
            output = [r for r in output if r.get("类型") != "逐行核查"]
            output.extend(observed)
        if overall:
            comparable = [f for f in overall if not mixed_basis(selected, f)]
            annual_rows, annual_note = site_mean(selected, q, comparable, DIM, UNITS, warnings) if selected and comparable else ([], "")
            output.extend(annual_rows)
            extra_note += annual_note + missing_note(q, data, fields)
        if target_scores:
            extra_note += score_distances(q, observed, target_scores, warnings)
        if bounds:
            union, coverage_note = plan_coverage(observed, bounds, DIM, warnings)
            output.extend(union)
            extra_note += coverage_note
    if not output and fields and all(all(r.get(f) is None for f in fields) for r in data):
        warnings.add("所查指标均无可用值，筛选条件无法判定。")
    evidence_fields = [f for f in FIELDS if f in present] if "突变" in q else fields
    evidence = build_evidence(selected, evidence_fields, aggregates, len(output))
    evidence.update(derived)
    if paired := [r for r in output if r.get("类型") == "桩号对照"]:
        evidence["mapping"] = {"records":len(paired), "candidate_pairs":sum(r["匹配状态"]=="同桩候选" for r in paired),
                               "missing_before":sum(r["匹配状态"]=="缺前期" for r in paired),
                               "missing_after":sum(r["匹配状态"]=="缺后期" for r in paired),
                               "requires_origin_check":True}
    summary = [selection_note, f"范围内 {len(data)} 条，" + (f"分 {len(aggregates)} 组。" if stats else f"结果 {len(output)} 条。")]
    observed = [r for r in output if r.get("类型") == "逐行核查"]
    if presence:
        key = presence.field
        if key in present:
            states = [presence.status(r) for r in data]
            filled, blank, pending = (states.count(state) for state in (True, False, None))
            summary.append(f"{key}已填{filled}条、未填{blank}条，按{'已填' if presence.filled else '未填'}筛选。")
            if pending:
                warnings.add(f"{key}另有{pending}条缺列、冲突或不可用，未当作空白或已填。")
        else:
            summary.append(f"未提供{key}列，不能认定各行均为空白。")
    if comparison_note:
        summary.append(comparison_note)
    summary.extend(mean_notes)
    summary.extend(field_checks(q, data, observed, fields, present, warnings))
    if precision and observed:
        summary.append("原值按表保留，各列直接从原值四舍五入，缺值不补零。")
    if "双向" in q.replace("双向通行","").replace("双向行驶","") and (observed or aggregates):
        summary.append(direction_checks(observed or selected, fields, DIM, UNITS, warnings))
    if any(f+"优良率%" in g for g in aggregates for f in fields):
        summary.append("记录优良率按原表优、良条数除以有效分级条数计算，不按分值补级。")
        if any(f+"优良长度占比%" in g for g in aggregates for f in fields):
            summary.append("优良长度占比单列，分母为具备有效等级和正长度的记录总长。")
    if any(f+"均值" in g for g in aggregates for f in fields):
        summary.append("等权均值以组内各指标有效记录数为分母，零值计入。")
    if any(f+"加权均值" in g for g in aggregates for f in fields):
        summary.append("长度加权均值以各指标有值且长度为正的有效长度之和为分母。")
    if period_range:
        for f in fields:
            trend = evidence.get("trend", {}).get(f)
            if not trend:
                warnings.add(f"{f}缺少同一可比区间的年度序列。")
                continue
            nums = [r[f] for r in data if r.get(f) is not None]
            changes = [r[f+"变化方向"] for r in observed if r.get(f+"变化") is not None]
            consistent = "一致" if len(set(changes)) == 1 else "不一致"
            if len(changes) != len(data)-1 or len(changes)<2 or trend["missing_years"]:
                consistent = "待核"
            summary.append(f"观测期{f}极差{_delta(max(nums), min(nums)):g}分，逐年变化方向{consistent}。")
    if subset:
        summary.append(f"筛选命中{len(selected)}条，按命中记录统计。")
    if not whole_population and plan.whole and details and stats and detail_rows is not None and (n_hits:=sum(r.get("类型")=="逐行核查" for r in detail_rows)) < len(data):
        summary.append(f"筛选命中{n_hits}条。统计仍取范围内{len(data)}条，各指标按有效数作分母。")
    if mean_filter:
        summary.append("以有效记录的未舍入组均值筛选。长度为组内总长，命中长度仅累计满足条件的记录。")
        if mean_filter[0] == "RQI" and "承载" in q:
            summary.append("RQI反映行驶质量，不能认定承载力偏低。")
    if grade := _GRADE.search(q):
        label = "原表"+grade[1]+"等级"
        filled = sum(bool(r.get(label)) for r in data)
        if label in present:
            summary.append(f"{label}已填{filled}条、未填{len(data)-filled}条。等级沿用原列，不由评分反推。")
        else:
            summary.append(f"未提供{label}列，不能按评分补填。")
            for r in observed:
                r[label+"填报"] = "未提供列"
    if any(r.get("签认核查") for r in output):
        summary.append("有值未见签认页的先核归档，空白项先查是否实测，再决定补测。")
    if any("应急判定" in r for r in output):
        hits = [r for r in output if r.get("应急判定")==r.get("常规判定")=="满足"]
        summary.append(f"应急与常规各自按所列阈值逐项核对，同时满足{len(hits)}条。")
        for r in output[:6]:
            if "应急判定" in r:
                summary.append(f"{r['行号']}应急{r['应急判定']}、常规{r['常规判定']}。")
    summary.extend(check_extent("" if coverage_note else q, interval, data, DIM, warnings))
    for g in aggregates[:8]:
        title = " ".join(str(g[k]) for k in (*DIM, "路面", "PCI口径") if k in g)
        items = [f"{k}={v if v is not None else '无有效值'}" for k, v in g.items()
                 if k not in (*DIM, "类型", "行号", "路面", "PCI口径", "长度有效数") and ("占" in q or not k.endswith("缺测占比%"))]
        label = "" if g["类型"] == "分组统计" else g["类型"] + " "
        summary.append(label + title + " " + "，".join(items) + "。")
    if any(g["类型"] == "年度汇总" for g in aggregates):
        summary.append("年度汇总与分方向结果来自同一批记录，不可相加。")
    if any("路面" in g for g in aggregates):
        for surface in ("水泥", "沥青"):
            if surface in q and not any(surface in str(g.get("路面")) for g in aggregates):
                summary.append(f"{surface}路面无记录，不能计算该类均值。")
    if any("长度闭合差m" in r for r in output):
        breaks = sum(r.get("衔接") == "断开" for r in output)
        overlaps = sum(r.get("衔接") == "重叠" for r in output)
        inconsistent = sum(r.get("长度闭合差m") not in (None, 0) for r in output)
        unknown = sum("长度闭合差m" in r and r["长度闭合差m"] is None for r in output)
        summary.append(f"断开{breaks}处、重叠{overlaps}处、长度不闭合{inconsistent}条、无法核对闭合{unknown}条。")
    if any("同起点数" in r for r in output):
        repeat = sum((r.get("同起点数") or 0) > 1 for r in output)
        summary.append(f"同起点多记录涉及{repeat}条，按年度、路线和管理范围核对。")
    if any(g["类型"] == "地区明细" for g in aggregates):
        summary.append("路线分方向统计按原始记录计算，地区明细为同一批记录的分解，两者不可相加。")
    if aggregates and any("地区" not in g for g in aggregates) and any(
            len({r.get("地区") for r in group}) > 1
            for group in _group(selected, ("年份","路线","管理段")).values()):
        summary.append("同年度、路线和管理段内跨地区汇总，按所选原始记录计算。")
    if aggregates and any(len(group) > 1 and None not in key[-2:]
                          for key, group in _group(selected, (*DIM,*DIST[:2])).items()):
        summary.append("同年同方向同车道同区间有多条原始记录，按记录计，未去重。")
    if not stats and any("前段行号" in r for r in output):
        summary.append("相邻差按后段减前段计算。")
    if not stats and any("年度衔接" in r for r in output) and not ("差值" in q and "变化" not in q):
        summary.append("变化按本期减前期计算，年均变化按实际间隔年数折算。")
        if len(data)>=3 and re.search("趋势|持续劣化|跃变",q):
            for f,trend in evidence.get("trend",{}).items():
                changes = [r[f+"变化"] for r in output if r.get(f+"变化") is not None]
                if len(changes)!=len(data)-1 or trend["missing_years"]:
                    continue
                if all(c<0 for c in changes):
                    summary.append(f"{f}连续下降，累计变化{trend['change']:+g}。")
                elif sum(c<0 for c in changes)==1 and max(changes)==0:
                    summary.append(f"{f}仅一次下降，其余年度持平。")
                elif trend["direction_changes"]:
                    summary.append(f"{f}变化方向反转{trend['direction_changes']}次，不能视为持续劣化。")
            if re.search("偏差|误差|检测方法|口径变更",q):
                summary.append("仅凭年度序列不能归因于检测偏差，需核方法版本、校准记录与同桩复测。")
    if fields and not stats:
        summary.append("、".join(f"{f}未提供字段" if f in absent else f"{f}有效{v}条"
                                for f, v in evidence["valid"].items()) + "。")
    if extra_note:
        summary.append(extra_note)
    if (not stats or "距离" in q) and window is None and not partial_bridge:
        summary.extend(describe_comparisons(output, fields, q, warnings))
    if window is None and not partial_bridge:
        summary.extend(explain_results(q, data, output, fields, evidence, warnings))
    if not supplement and window is None and not partial_bridge:
        summary.extend(summarize_operations(plan, q, data, output, fields, warnings))
    return {**result, "complete": not warnings, "rows": output, "evidence": evidence,
            "summary": "".join(summary), "warnings": sorted(warnings)}
