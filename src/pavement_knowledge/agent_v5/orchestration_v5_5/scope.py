"""Resolve the user's actual project slice before computing or asking the model for advice."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .tabular import _requested_scope

_ROUTE = re.compile(r"(?<![A-Z0-9])([GS]\d{1,6})(?!\d)", re.I)
_DIRECTION = re.compile(r"上行|下行|全幅")
_LANE = re.compile(r"([A-Z]|第?[一二三四五六七八九1-9])车道", re.I)
_MARK = re.compile(r"(?:实际(?:为|是|需要更正的区段是)|改为|更正为|换成|改查|请按|应为)")
_INTERVAL = re.compile(r"(?:仅查|只看|只查|区间限定为|范围改为|按桩号筛选|改为|改查|更正为)\s*"
                       r"([kK]?\d+(?:\+\d+|\.\d+)?)\s*(?:至|到|[-—~])\s*"
                       r"([kK]?\d+(?:\+\d+|\.\d+)?)\s*(公里|千米|km|米|m)?", re.I)


def _station(value, unit):
    if value[:1].upper() == "K" or "+" in value:
        km, _, m = value.lstrip("kK").partition("+")
        if float(m or 0) >= 1000:
            raise ValueError("公里桩的尾数须小于一千米。")
        return float(km)*1000 + float(m or 0)
    if not unit:
        raise ValueError("请明确筛选区间的桩号单位。")
    return float(value)*(1000 if unit.lower() in ("公里", "千米", "km") else 1)


_YEAR_QUERY = re.compile(
    r"(?:计算|统计|核算|查一下|列出|查看|对比|查询|比较)\s*(20\d{2})年?"
    r"(?:(至|到|—|-|~|、|和|与)(20\d{2})年?)?(?:的)?"
    r"(?=(?:检测(?:表|结果|指标|记录|数值|原表|数据)|[PRSM][A-Z]{1,3}(?:的)?(?:值|均值|平均|最|缺|有效|数据|明细|原值)))"
)
_YEAR_ADD = re.compile(r"(?:纳入|加入|补入|加上|补查|增加|追加|同时查)(20\d{2})年?(?!度?(?:预算|投资|规划|养护|计划|情景))"
                       r"|(20\d{2})年(?:的检测记录|数据)?(?:也|一并|同时)?(?:纳入|加入|加进|计入)")
_PLACE = re.compile(r"(?:只看|只查|仅查|仅看|换成|改查|仅统计|只统计|限定为)([^，。,、；\s]{1,32})")
_NAMES = {"direction":"方向","route_id":"路线","lane":"车道","years":"年份","region":"地区","section":"管理段"}


def _places(q,rows):
    """Explicit locations match complete labels. In a nested name, prefer the longest match."""
    result={}
    for clause in _PLACE.findall(q):
        for key,suffix in (("section","管理段"),("region","地区")):
            raw=clause.removeprefix(suffix).lstrip("：:")
            values={str(r[_NAMES[key]]).strip() for r in rows if r.get(_NAMES[key])}
            matches=[v for v in values if raw.startswith(v) and raw[len(v):].startswith(
                (suffix,"上行","下行","全幅","的","段","统计","核查","列出")) or raw==v]
            if matches:
                result[key]=[max(matches,key=len)]
            elif suffix in raw and not raw.startswith(("全部","所有","各")):
                name=raw.partition(suffix)[0]
                if name:
                    result[key]=[name]
    return result


def _filter(text, follow):
    q = text.upper()
    spec = _requested_scope(q)
    # When correcting a typo use the part after the correction, not the rejected value.
    parts = _MARK.split(q)
    tail = q
    if follow and len(parts) > 1:
        tail = next((s for s in reversed(parts[1:]) if _ROUTE.search(s) or _DIRECTION.search(s)
                     or _LANE.search(s)), q)
    update = re.search(r"(?:(?:检测)?年[度份](?:改为|更正为|换成)|改查)\s*(20\d{2})(?!\d)", q)
    if update:
        spec["years"] = [int(update[1])]
    if not spec.get("years"):
        years=[]
        for first,join,last in _YEAR_QUERY.findall(re.sub(r"\s+","",q)):
            if last and join in ("至","到","—","-","~"):
                if int(last)<int(first):
                    raise ValueError("检测年份范围的起年不得晚于末年。")
                years.extend(range(int(first),int(last)+1))
            else:
                years.extend(int(y) for y in (first,last) if y)
        if years:
            spec["years"]=sorted(set(years))
    routes = set(_ROUTE.findall(tail))
    if routes:
        spec["route_id"] = sorted(routes)
    directions = set(_DIRECTION.findall(tail))
    if len(directions) == 1 and (follow or not re.search("各方向|所有方向|不同方向|分方向|上下行", q)):
        spec["direction"] = sorted(directions)
    if "上下行" in tail or "所有方向" in tail:
        spec["direction"] = []
    lanes = _LANE.findall(tail)
    if len(set(lanes)) == 1:
        value = lanes[0].removeprefix("第")
        names = [value, value+"车道"]
        for n, digit in enumerate("一二三四五六七八九", 1):
            if value in (str(n), digit):
                names.extend(label for v in (str(n), digit)
                             for label in (v, v+"车道", "第"+v+"车道", "第"+v))
        spec["lane"] = list(dict.fromkeys(names))
    if follow:
        for key,label in _NAMES.items():
            if any(tag+label in q for tag in ("全部","所有","不限")) or label+"不限" in q:
                spec[key]=[]
        if any(tag in q for tag in ("全车道","所有车道","各车道均")):
            spec["lane"]=[]
        if any(tag in q for tag in ("不限桩号","全部桩号","取消桩号限制")):
            spec["interval"]=None
    match = _INTERVAL.search(q)
    if match and (match[3] or "K" in match[0] or "+" in match[0]):
        lo = _station(match[1], match[3])
        hi = _station(match[2], match[3])
        if lo >= hi:
            raise ValueError("所选桩号范围的起点须小于终点。")
        spec["interval"] = (lo, hi)
    return spec


@dataclass
class Selection:
    rows: list[dict]
    constraints: dict
    description: str
    active: list[str]
    missing_years: list[int]


def select(requests, rows):
    filters = {}
    active = [requests[0]]
    for message in requests[1:]:
        cmd = message.strip("。 ")
        if cmd in {"恢复原始条件", "撤销全部变更", "恢复原方案"}:
            active = [requests[0]]
        elif re.fullmatch(r"(?:撤销|取消|撤回)(?:上次|上一轮|刚才|上一次)(?:变更|修改|调整|补充)?", cmd):
            if len(active) > 1:
                active.pop()
        else:
            active.append(message)
    requested_years=set()
    original_years=None
    for i, text in enumerate(active):
        current = _filter(text, bool(i))
        current.update(_places(text,rows))
        if i and "原始年份" in text:
            current["years"]=original_years or []
        if "years" in current:
            requested_years=set(current["years"])
        if not i:
            original_years=current.get("years")
        extra={int(a or b) for a,b in _YEAR_ADD.findall(text)}
        if extra:
            requested_years.update(extra)
            if current.get("years") or filters.get("years"):
                current["years"]=sorted(requested_years)
        for field, values in current.items():
            if values:
                filters[field] = values
            else:
                filters.pop(field, None)
    names = _NAMES
    selected, labels = list(rows), []
    for key, choices in filters.items():
        if key == "interval":
            lo, hi = choices
            selected = [r for r in selected if r.get("起点m") is not None and r.get("终点m") is not None
                        and min(r["起点m"], r["终点m"]) < hi and max(r["起点m"], r["终点m"]) > lo]
            labels.append(f"与 [{lo:g}, {hi:g}) 米重叠的完整记录")
        elif key in names:
            column = names[key]
            valid = {str(k).casefold() for k in choices}
            selected = [r for r in selected if str(r.get(column, "")).casefold() in valid]
            labels.append(column+" "+ "、".join(map(str, choices[:1] if key == "lane" else choices)))
    # Apply scope exactly once. Retain the operation and the user's latest constraints.
    seen={str(r.get("年份")) for r in selected}
    missing=sorted(y for y in requested_years if str(y) not in seen)
    return Selection(selected, filters, "，".join(labels), active, missing)
