"""Additional calculations over already scoped records. Never alter source values."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import re
import math

from .scope import _INTERVAL, _station


def mean_fields(q, fields):
    """A separate missing-list request must not filter a mean's denominator."""
    if not re.search("均值|平均值", q) or re.search("加权|移动平均|滚动|不计算|不合并|不要合并", q):
        return []
    if not re.search("该路段|这个路段|此路段|同址|同桩|同一路段|跨年|历年整体|各年合并", q):
        return []
    if re.search("逐年|各年(?!.*分别为)|分年|按年|分别(?!为|是)|每年", q) and not re.search("整体|跨年|合并|总体", q):
        return []
    if re.search("筛出|筛选|高于|低于|超过|大于|小于|仅统计|只统计|[<>≥≤]", q):
        return []
    clauses = [s for s in re.split("[，,。；;\n]", q) if re.search("均值|平均值", s)]
    wanted = [f for f in fields if any(f in s for s in clauses)]
    return wanted or ([fields[0]] if len(fields) == 1 else [])


def site_mean(data, q, fields, dimensions, units, warnings):
    years = {r.get("年份") for r in data}
    if len(years) < 2 and "跨年" not in q:
        return [], ""
    keys = (*dimensions[1:], "起点m", "终点m", "路面", "构造物")
    site = {k: data[0].get(k) for k in keys}
    if (len(years) < 2 or not all(isinstance(y, int) and 1900 <= y <= 2200 for y in years)
            or not site["路线"] or not site["方向"] or site["起点m"] is None or site["终点m"] is None
            or site["起点m"] >= site["终点m"]
            or any(r.get(k) != site[k] for k in keys for r in data)):
        warnings.add("跨年整体均值须有同一方向、车道及桩号区间的可比年度记录，暂不合并。")
        return [], ""
    result = dict(site, 类型="同址跨年统计", 记录数=len(data), 年份列表="、".join(map(str, sorted(years))),
                  行号="、".join(r["行号"] for r in data))
    notes = []
    for f in fields:
        basis = [units[f]] + (["PCI口径"] if f == "PCI" else [])
        if any(len({r.get(k) for r in data}) > 1 for k in basis) or any(r.get("_conflict") for r in data):
            warnings.add(f"{f}单位、口径或原值冲突，未计算跨年均值。")
            continue
        result.update({k: site_value for k in basis if (site_value := data[0].get(k))})
        nums = [Decimal(str(r[f])) for r in data if r.get(f) is not None]
        mean = float((sum(nums) / len(nums)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)) if nums else None
        result.update({f+"有效数": len(nums), f+"缺测数": len(data)-len(nums), f+"均值": mean})
        notes.append(f"{f}跨年整体均值{'无有效值' if mean is None else mean}，有效记录{len(nums)}条。")
    if not notes:
        return [], ""
    if len(years) < len(data):
        notes.append("同年多条按原始记录等权计入，不按年度均值再平均。")
    return [result], "".join(notes)


def missing_note(q, data, fields):
    notes = []
    for f in fields:
        if re.search(rf"{f}(?:指标)?(?:缺测|缺失|为空)", q):
            hits = [r for r in data if r.get(f) is None]
            examples = "、".join(f"{r['年份']}年{r['起点m']:g}至{r['终点m']:g}米"
                                for r in hits[:6] if all(r.get(k) is not None for k in ("年份","起点m","终点m")))
            notes.append(f"{f}缺测{len(hits)}条" + ("，" + examples if examples else "") + "。")
    return "".join(notes)


def score_distances(q, details, fields, warnings):
    bases = {Decimal(v) for v in re.findall(r"满分(?:基准)?(?:为|按|是|取|改为|调整为)?\s*(\d+(?:\.\d+)?)", q)}
    if not bases or not fields:
        return ""
    if len(bases) != 1 or min(bases) <= 0 or not math.isfinite(float(min(bases))):
        warnings.add("满分基准不唯一或无效，未计算差额。")
        return ""
    basis_clauses = [s for s in re.split("[，,。；;\n]", q) if re.search(r"满分[^，。]{0,5}\d", s)]
    named = [f for f in fields if any(f in s.partition("满分")[0] for s in basis_clauses)]
    if named and not re.search("各(?:分项|指标)|均按|共同满分", q):
        fields = named
    base = next(iter(bases))
    for row in details:
        row["满分基准"] = float(base)
        for f in fields:
            value = row.get(f)
            gap = base - Decimal(str(value)) if value is not None else None
            if gap is not None and not 0 <= gap <= base:
                warnings.add(f"{f}超出委托量表，差额待核。")
                gap = None
            row[f+"距满分"] = float(gap) if gap is not None else None
    return f"按委托满分{base}减各分项原值，缺测不计算。分差不能反推病害扣分明细或重复扣分。"


def plan_interval(q, warnings):
    if "计划" not in q or "覆盖" not in q:
        return None
    bounds = set()
    for m in _INTERVAL.finditer(q):
        prefix = re.split("[，,。；;\n]", q[:m.start()])[-1]
        if "计划" not in prefix or not (m[2] or m[4] or "K" in m[1] or "+" in m[1]):
            continue
        try:
            bounds.add((_station(m[1], m[2] or m[4]), _station(m[3], m[4] or m[2])))
        except ValueError:
            warnings.add("计划区间单位或桩号待核。")
            return None
    if not bounds:
        return None
    if len(bounds) != 1 or any(a >= b for a,b in bounds):
        warnings.add("计划覆盖区间不唯一或起终点无效。")
        return None
    return bounds.pop()


def plan_coverage(details, bounds, dimensions, warnings):
    """Clip only the derived intersections, retaining the full source intervals."""
    lo, hi = bounds
    groups = defaultdict(list)
    for row in details:
        groups[tuple(row.get(k) for k in dimensions)].append(row)
    output, notes = [], []
    for key, rows in groups.items():
        scope = dict(zip(dimensions, key))
        spans = []
        unknown = 0
        for r in rows:
            a,b = r.get("起点m"), r.get("终点m")
            if a is None or b is None or a >= b:
                unknown += 1
                r["计划范围核查"] = "原桩待核"
                continue
            x,y = max(a,lo), min(b,hi)
            r["计划交集m"] = round(max(0, y-x), 9)
            r["计划范围核查"] = "范围外" if x >= y else "完整纳入" if (a,b)==(x,y) else "部分相交"
            if x < y:
                spans.append((x,y))
        cursor, gaps = lo, []
        for x,y in sorted(spans):
            if x > cursor:
                gaps.append((cursor,x))
            cursor = max(cursor,y)
        if cursor < hi:
            gaps.append((cursor,hi))
        covered = round(hi-lo-sum(y-x for x,y in gaps), 9)
        if unknown:
            warnings.add("部分原桩待核，缺口仅按已知区间列出。")
        output.append(dict(scope, 类型="计划覆盖核对", 计划起点m=lo, 计划终点m=hi, 计划长度m=round(hi-lo,9),
                           覆盖并集m=covered, 有效区间数=len(rows)-unknown, 缺口数=len(gaps),
                           行号="、".join(r["行号"] for r in rows)))
        output.extend(dict(scope, 类型="计划覆盖缺口", 起点m=x, 终点m=y, 长度m=round(y-x,9)) for x,y in gaps)
        if len(notes) < 6:
            title = " ".join(str(k) for k in key if k is not None)
            notes.append(f"{title}计划范围内已核并集{covered:g}米，缺口{len(gaps)}处。")
    return output, "".join(notes)
