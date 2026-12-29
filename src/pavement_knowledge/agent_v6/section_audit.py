"""Read-only checks of all rows in one saved trial, independent of chat and page size."""
from collections import defaultdict
import csv
from io import StringIO
from math import fsum, isfinite

from ..agent_v5.library_store import csv_cell
from ..decision_v4_1.rolling_unified_planner import format_stake


def _number(x):
    return type(x) in (int, float) and isfinite(x)


def _total(group, key):
    values = [r.get(key) for r in group]
    return round(fsum(values), 2) if all(_number(v) for v in values) else None


def _lane(r):
    return r.get("route_id"), r.get("direction"), r.get("lane")


def _located(r):
    return (all(_lane(r)) and _number(r.get("start_m")) and _number(r.get("end_m"))
            and r["start_m"] < r["end_m"])


def _overlaps(lanes):
    """Sweep both ways to mark every affected unit, including nested intervals.

    Compare half-open stations across the entire term. Keep two extreme
    physical records per year, so a valid renewal never hides an unrelated
    overlap. Adjacent endpoints are legal. A repeated station with
    ambiguous branch identity is a candidate for review, never a forced merge.
    """
    overlap, cross_year = set(), set()
    for group in lanes.values():
        ordered = sorted(group, key=lambda pair: pair[1]["start_m"])
        # In increasing start order, compare with the largest earlier end.
        # In reverse *start* order, compare with the smallest later start.
        # A containing interval may be first in both start and reverse-end order.
        for forward, sequence in ((True, ordered), (False, reversed(ordered))):
            extremes = {}
            for i, row in sequence:
                year = row["scheduled_year"]
                edge = row["start_m"] if forward else -row["end_m"]
                physical = row.get("_renewal_group", i)
                for y, records in extremes.items():
                    if any(limit > edge and key != physical for key,limit in records.items()):
                        overlap.add(i)
                        if y != year:
                            cross_year.add(i)
                            break
                candidate = row["end_m"] if forward else -row["start_m"]
                records = extremes.setdefault(year,{})
                records[physical] = max(records.get(physical, candidate), candidate)
                if len(records)>2:
                    del records[min(records, key=records.get)]
    return overlap, cross_year


def check(rows):
    from .rolling_revision import event_rows
    scheduled, physical_count, renewals = [], 0, set()
    for index, row in enumerate(rows):
        events = [r for r in event_rows([row]) if r.get("scheduled_year") is not None]
        if not events:
            continue
        physical_count += 1
        # Only explicit, non-overlapping actions from the very same stored row
        # are a renewal. Unknown lifetimes and other records remain reviewable.
        expires = len(events)>1 and all(
            _number(prev.get("service_life_years")) and prev["service_life_years"] >= 1
            and prev["scheduled_year"]+prev["service_life_years"] <= nxt["scheduled_year"]
            for prev,nxt in zip(events,events[1:]))
        for n, event in enumerate(events):
            if expires and n:
                renewals.add(len(scheduled))
            scheduled.append(event | {"_renewal_group": (index,0 if expires else n)})
    lanes, sections = defaultdict(list), defaultdict(list)
    located = set()
    for i, row in enumerate(scheduled):
        if _located(row):
            lanes[_lane(row)].append((i, row))
            located.add(i)
        identifier = row.get("construction_section_id")
        if identifier:
            sections[int(row["scheduled_year"]), str(identifier)].append(i)
    overlaps, cross_year = _overlaps(lanes)
    identical = defaultdict(list)
    for i in located:
        entry = scheduled[i]
        identical[(*_lane(entry),entry["start_m"],entry["end_m"])].append(entry["_renewal_group"])
    duplicates = sum(len(records) for records in identical.values() if len(set(records)) > 1)
    items = []
    for (year, code), ids in sorted(sections.items()):
        group = [scheduled[i] for i in ids]
        first = group[0]
        geometry = all(i in located for i in ids)
        one_lane = len({_lane(r) for r in group}) == 1
        methods = {r.get("scheduled_method_id") or r.get("scheduled_method_name") for r in group}
        consistent = one_lane and len(methods) == 1 and None not in methods and (
            len({r.get("route_name") for r in group}) == len({r.get("management_unit") for r in group}) == 1)
        geometry &= one_lane
        gap = internal = False
        start = end = None
        if geometry:
            group.sort(key=lambda r: r["start_m"])
            start, end = group[0]["start_m"], group[0]["end_m"]
            for row in group[1:]:
                gap |= row["start_m"] > end
                internal |= row["start_m"] < end
                end = max(end, row["end_m"])
        complete = geometry and consistent and not gap and not internal
        work_m = _total(group, "length_m")
        if complete and (work_m is None or abs(work_m - (end-start)) > .0051 * len(group)):
            consistent = complete = False
        special = sum(bool(r.get("special_kind") or r.get("is_special")) for r in group)
        pending = sum(r.get("l2_verified") is not True for r in group)
        issues = [label for flag, label in (
            (not geometry, "位置不全或跨车道"), (not consistent, "段内信息不一致"),
            (gap, "段内断点"), (internal, "段内重叠"), (cross_year.intersection(ids), "跨年重叠"),
            (overlaps.intersection(ids), "同车道桩号重叠"), (special, "含特殊构造物")) if flag]
        items.append(dict(year=year, section=code, route=first.get("route_code") or first.get("route_id"),
                          name=first.get("route_name"), direction=first.get("direction"), lane=first.get("lane"),
                          start=format_stake(start), end=format_stake(end), method=first.get("scheduled_method_name"),
                          length_m=round(end-start, 3) if complete else None, work_m=work_m,
                          units=len(group), renewals=len(renewals.intersection(ids)),
                          area_m2=_total(group, "area_m2"), setup=_total(group, "setup_yuan"),
                          cash=_total(group, "total_spend_yuan"), mobilizations=_total(group, "mobilizations"),
                          gap=gap, inconsistent=not consistent, issues="、".join(issues), pending=pending,
                          special=special))
    shortest = min((r for r in items if r["length_m"] is not None), key=lambda x: x["length_m"], default=None)
    return dict(rows=len(rows), scheduled=len(scheduled), positioned=len(located), sections=len(items),
                physical_scheduled=physical_count, renewal_actions=len(renewals),
                unassigned_units=len(scheduled)-sum(r["units"] for r in items),
                pending_units=sum(r.get("l2_verified") is not True for r in scheduled),
                overlap_units=len(overlaps), cross_year_units=len(cross_year), duplicate_units=duplicates,
                special_units=sum(bool(r.get("special_kind") or r.get("is_special")) for r in scheduled),
                nonstandard_units=sum(scheduled[i]["end_m"]-scheduled[i]["start_m"] != 100 for i in located),
                gap_sections=sum(r["gap"] for r in items), inconsistent_sections=sum(r["inconsistent"] for r in items),
                continuous_sections=sum(r["length_m"] is not None for r in items), shortest=shortest,
                cash=_total(scheduled, "total_spend_yuan"), setup=_total(scheduled, "setup_yuan"),
                area_m2=_total(scheduled, "area_m2"), items=items)


def page(result, query="", offset=0, limit=20):
    needle = query.strip().casefold()
    items = [r for r in result["items"] if not needle or any(needle in str(r[k] or "").casefold() for k in
             ("section", "year", "route", "name", "direction", "lane", "start", "end", "method", "issues"))]
    return result | dict(matches=len(items), offset=offset, items=items[offset:offset+limit])


def export(result):
    names = dict(year="实施年", section="连续施工段编号", route="路线编码", name="管养分段",
                 direction="方向", lane="车道", start="起点", end="终点", method="工法", units="拟安排单元数",
                 length_m="已核连续长度（米）", work_m="逐行长度之和（米）", area_m2="面积（平方米）",
                 mobilizations="进场次数", setup="进场费（元）", cash="名义支出（元）",
                 pending="待项目级复核单元数", special="特殊构造物单元数", issues="区间核查提示")
    output = StringIO(newline="")
    if result.get("renewal_actions"):
        names["renewals"] = "寿命到期后再次处治单元数"
    writer = csv.writer(output)
    writer.writerow(names.values())
    for item in result["items"]:
        writer.writerow(csv_cell(item[key]) for key in names)
    return output.getvalue().encode("utf-8-sig")

