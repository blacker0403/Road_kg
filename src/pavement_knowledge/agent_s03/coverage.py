"""Measure occupied intervals once per lane, substituting coarser coverage only in gaps."""
from collections import Counter, defaultdict


def _extent(facts):
    events = defaultdict(lambda: defaultdict(Counter))
    for fact in facts:
        if fact["state"] != "observed":
            continue
        scope = (fact["section"], fact["route"])
        grain = (fact["direction"], fact["lane"])
        events[scope][fact["start_m"]][grain] += 1
        events[scope][fact["end_m"]][grain] -= 1
    result = []
    for (section, route), boundaries in sorted(events.items(), key=lambda item: str(item[0])):
        active = Counter()
        start = None
        for end, changes in sorted(boundaries.items()):
            if active:
                directions = {direction for direction, _ in active if direction}
                lanes = {direction for direction, lane in active if lane}
                grains = [(d, lane) for d, lane in active
                          if (d or not directions) and (lane or d not in lanes)]
                scope = dict(section=section, route=route, grains=[list(g) for g in sorted(grains, key=str)])
                if result and result[-1]["end_m"] == start and result[-1]["scope"] == scope:
                    result[-1]["end_m"] = end
                else:
                    result.append(dict(scope=scope, start_m=start, end_m=end))
            active.update(changes)
            active = +active
            start = end
    return result


def coverage(facts):
    annual = defaultdict(list)
    for fact in facts:
        annual[fact["year"]].append(fact)
    groups, rows = defaultdict(list), []
    for year, items in sorted(annual.items()):
        segments = _extent(items)
        length = sum((r["end_m"] - r["start_m"]) * len(r["scope"]["grains"]) for r in segments)
        rows.append(dict(year=year, effective_m=round(length, 6), ranges=segments))
        if segments:
            groups[str(segments)].append(year)
    return dict(years=sorted(annual), coverage=rows, effective_m=round(sum(i["effective_m"] for i in rows), 6),
                coverage_basis="按年、管理段、路线拆分桩号区间。优先计各方向车道并集，汇总仅补空缺，跨年累加。",
                comparable_years=[years for years in groups.values() if len(years) > 1])
