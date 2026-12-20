"""Bounded evidence for comparison. No source strings, keys, coordinates or raw rows."""

from __future__ import annotations

import math
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

# Only generated statistics may pass this projection, never arbitrary numeric columns.
_COUNTS = ("记录数", "长度有效数", "长度m", "长度km", "长度分母m", "长度分母km",
           "长度占比%", "同区间多记录数", "长度均值m","长度均值km",
           "筛选均值","命中数","命中长度有效数","命中长度m","命中长度km")
_STATS = ("有效数", "缺测数", "缺测占比%", "均值", "中位数", "有效长度km", "有效长度m",
          "加权有效数", "加权均值", "最小值", "最大值", "优良数", "等级有效数", "等级待核数", "优良率%", "优良长度占比%")
_IDENTITY = ("路线", "管理段", "地区", "方向", "车道", "起点m", "终点m")
_LIMIT = 12


def _describe(rows, field):
    points = [(i, r[field]) for i, r in enumerate(rows, 1) if r.get(field) is not None]
    if not points:
        return {"valid": 0}
    lo = min(points, key=lambda p: p[1])
    hi = max(points, key=lambda p: p[1])
    # Indices refer to the filtered input order, never public or source row IDs.
    mean = sum(Decimal(str(v)) for _, v in points) / len(points)
    return {"valid": len(points), "min": lo[1], "max": hi[1],
            "mean": float(mean.quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)),
            "min_index": lo[0], "max_index": hi[0]}


def _trend(rows, fields):
    """Require one unambiguous spatial unit and a single observation per year."""
    if len(rows) < 2 or any(rows[0].get(k) is None for k in ("起点m", "终点m")):
        return {}
    years = {r.get("年份") for r in rows}
    if len(years) != len(rows) or not all(type(y) is int and 1900 <= y <= 2200 for y in years):
        return {}
    if any(len({r.get(k) for r in rows}) > 1 for k in (*_IDENTITY, "构造物", "路面")):
        return {}
    observations = sorted(rows, key=lambda r: r["年份"])
    result = {}
    for f in fields:
        if len({r.get(f.removesuffix("原列") + "单位") for r in rows}) > 1:
            continue
        if f == "PCI" and len({r.get("PCI口径") for r in rows}) > 1:
            continue
        valid = [r for r in observations if r.get(f) is not None]
        if len(valid) < 2:
            continue
        a, b = valid[0], valid[-1]
        gap = b["年份"] - a["年份"]
        delta = b[f] - a[f]
        signs = [1 if new[f] > old[f] else -1 for old, new in zip(valid, valid[1:]) if new[f] != old[f]]
        result[f] = {"constant": not signs, "direction_changes": sum(x != y for x,y in zip(signs,signs[1:])),
                     "start_year": a["年份"], "end_year": b["年份"], "start": a[f],
                     "end": b[f], "change": round(delta, 8), "annual_change": round(delta / gap, 6),
                     "missing_years": gap + 1 - len(valid)}
    return result


def build_evidence(data, fields, aggregates, returned):
    """A bounded, numeric projection; fields are from the caller's fixed vocabulary."""
    valid = {f: sum(r.get(f) is not None for r in data) for f in fields}
    result = {"matched": len(data), "returned": returned, "groups": len(aggregates), "valid": valid}
    if len(data) <= 32:
        result["metrics"] = {
            f: _describe(data, f) for f in fields
            if (f != "PCI" or len({r.get("PCI口径") for r in data}) == 1)
            and len({r.get(f.removesuffix("原列") + "单位") for r in data}) == 1
        }
        trend = _trend(data, fields)
        if trend:
            result["trend"] = trend
    if not aggregates:
        return result
    allowed = set(_COUNTS).union(f + suffix for f in fields for suffix in _STATS)
    codes = defaultdict(dict)
    stats = []
    for group in aggregates[:_LIMIT]:
        projection = {k: v for k, v in group.items()
                      if k in allowed and type(v) in (int, float) and math.isfinite(v)}
        projection["scope"] = {"年度汇总":"annual", "地区明细":"region"}.get(group["类型"], "group")
        year = group.get("年份")
        if type(year) is int and 1900 <= year <= 2200:
            projection["year"] = year
        for name, key, prefix in (("方向", "direction_code", "D"), ("车道", "lane_code", "L"),
                                  ("路线", "route_code", "R"), ("管理段", "section_code", "S"),
                                  ("地区", "region_code", "A"),
                                  ("路面", "surface_code", "P"), ("PCI口径", "basis_code", "B")):
            if name in group:
                lookup = codes[name]
                projection[key] = lookup.setdefault(group[name], prefix + str(len(lookup) + 1))
        stats.append(projection)
    result["statistics"] = stats
    result["groups_omitted"] = max(0, len(aggregates) - _LIMIT)
    return result
