"""Intersect declared work areas with the union of measured station ranges, not nominal output."""
from __future__ import annotations

from decimal import Decimal
import re

from .scope import _INTERVAL, _station

_KEYS=("管理段","路线","地区","方向","车道")


def _merge(spans):
    merged=[]
    for left,right in sorted(spans):
        if not merged or merged[-1][1]<left:
            merged.append([left,right])
        else:
            merged[-1][1]=max(merged[-1][1],right)
    return merged


def _length(spans):
    return sum((b-a for a,b in spans),Decimal())


def _declared(name,points):
    matches=[m for m in _INTERVAL.finditer(name.upper()) if m[2] or m[4] or "K" in m[1] or "+" in m[1]]
    if len(matches)!=1:
        return
    l,u,h,v=matches[0].groups()
    if not (u or v or (all("+" in k for k in (l,h)) or all(re.fullmatch(r"K\d{4,9}",k) for k in (l,h)))):
        return
    compact = not (u or v) and any(re.fullmatch(r"K\d{4,5}",k) for k in (l,h))
    if compact:
        if not all(re.fullmatch(r"K\d{4,5}",k) for k in (l,h)):
            return
        raw=tuple(Decimal(k[1:]) for k in (l,h))
        candidates=[(a,b) for a,b in (raw,tuple(k*1000 for k in raw)) if a in points and b in points]
        if len(candidates)!=1:
            return
        left,right=candidates[0]
    else:
        try:
            left,right=[Decimal(str(_station(k,unit))) for k,unit in ((l,u or v),(h,v or u))]
        except ValueError:
            return
    if left<right:
        return left,right


def named_overlaps(body,data):
    """Normalize declared intervals once before any option can join the efficient frontier."""
    if not data or len({tuple(r.get(k) for k in _KEYS) for r in data})!=1:
        return set()
    points={Decimal(str(r[k])) for r in data for k in ("起点m","终点m")
            if re.fullmatch(r"\d{1,12}(?:\.\d{1,12})?",str(r.get(k)))}
    spans={record[0]:_declared(record[1],points) for record in body}
    return {frozenset((i,j)) for i,x in spans.items() for j,y in spans.items()
            if i<j and x and y and max(x[0],y[0])<min(x[1],y[1])}


def declared_coverage(options,data):
    """One identified corridor only. A reference by itself never sets the extent of a job."""
    if not data or len({tuple(r.get(k) for k in _KEYS) for r in data})!=1:
        return ""
    if not data[0].get("路线") or not data[0].get("方向"):
        return ""
    spans=[(Decimal(str(r["起点m"])),Decimal(str(r["终点m"]))) for r in data]
    measured=_merge(spans)
    total=_length(measured)
    points={v for pair in spans for v in pair}
    declared={r["组合"]:_declared(r["工作"],points) for r in options
              if "+" not in r["组合"] and r["原表已配对"]}
    if not any(declared.values()):
        return ""
    for row in options:
        assigned=[declared.get(k) for k in row["组合"].split("+")]
        if not all(assigned):
            continue
        planned=_merge(assigned)
        common=sum((min(b,y)-max(a,x) for a,b in planned for x,y in measured if a<y and x<b),Decimal())
        row.update(指定区间并集米=_length(planned),指定区间交集米=common,
                   指定范围未覆盖米=total-common,指定区间无原表米=_length(planned)-common,
                   指定范围口径="按工作名称的半开桩号与原表并集求交，非施工实绩")
    return "指定范围未覆盖米按原表并集减指定区间交集计算，单列指定区间无原表米。两者均与假设工作量分开。"
