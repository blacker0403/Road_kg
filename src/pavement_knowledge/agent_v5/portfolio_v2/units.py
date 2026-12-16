"""Retain the source assessment intervals and the finest observed carriageway key."""
import numpy as np
import pandas as pd

from ..quality_targets import GROUP, lengths, mean_weights, rate, target

DIVIDED = {"expressway": "高速公路", "class_1": "一级公路"}
UNDIVIDED = {"class_2", "class_3", "class_4"}
COMBINED = {"全幅", "全路幅", "双向", "双向合计", "上下行", "上下行合计", "不分上下行", "不分方向", "合计", "BOTH"}
DIRECTIONS = {"UP":"上行", "DOWN":"下行", "上行线":"上行", "下行线":"下行", "上":"上行", "下":"下行"}


def directions(frame):
    source = frame.reindex(columns=["direction_code"]).direction_code.astype("string").str.strip()
    code = source.str.upper()
    return code.map(DIRECTIONS).fillna(source).mask(source.eq("") | code.isin(COMBINED))


def decision_groups(frame, policy, scores, length):
    """Compare like road classes and evaluate each direction at its own measured origin."""
    names, keys = [], {}
    classes = {"national":"普通国道","provincial":"普通省道","rural":"农村公路"}
    separate = policy.planning_region or policy.road_class != "auto" or any(r.road_class for r in policy.planning_requirements)
    data = frame.reindex(columns=["route_id","highway_grade","lane_code"]).assign(direction=directions(frame))
    for route, grade, lane, direction in data.itertuples(index=False, name=None):
        group = GROUP.get(grade, "技术等级待核")
        name = DIVIDED.get(grade) or {"class_2":"二级公路", "class_3":"三级公路", "class_4":"四级公路"}.get(grade, group)
        road = None
        if grade != "expressway" and separate:
            road = policy.road_class
            if road == "auto":
                road = {"G":"national","S":"provincial"}.get(route[:1].upper()) if route[1:].isdigit() else None
            if road:
                name += " · " + classes[road]
        if grade in DIVIDED:
            name += " · " + (str(direction) if pd.notna(direction) else "方向待核")
            if pd.notna(lane):
                name += " · " + str(lane)
        keys[name] = (grade,group,road)
        names.append(name)
    names, rules = np.array(names), {}
    for name, (grade, group, road) in sorted(keys.items()):
        mask = names == name
        weights = mean_weights(policy.metric, scores[mask], length[mask], data.route_id[mask])
        baseline = rate(scores[mask], length[mask], target(group, policy)["cutoff"], weights)
        rule = target(group, policy, grade=grade, road_class=road, current=baseline["percent"],
                      current_mean=baseline["mean"])
        rules[name] = rule | dict(group=name, target_group=group, current_coverage=baseline["coverage_percent"])
    return names, rules


def overlaps(frame, present):
    """A direction aggregate intersects its lanes. A two-way aggregate intersects both directions."""
    valid = present[["start_m", "end_m"]].all(axis=1)
    fields = ["route_id", "start_m", "end_m", "lane_code"]
    ordered = frame.loc[valid].reindex(columns=fields).assign(direction=directions(frame)).sort_values(fields[:3])
    active, bad, previous = [], set(), None
    for i, route, start, end, lane, direction in ordered.itertuples(name=None):
        if route != previous:
            active, previous = [], route
        lane = lane if present.at[i,"lane_code"] else None
        direction = None if pd.isna(direction) else direction
        active = [(j,z,l,d) for j,z,l,d in active if z > start+1.e-6]
        for j, _, other, d in active:
            if direction is None or d is None or (direction == d and (lane is None or other is None or lane == other)):
                bad.update((j,i))
        active.append((i,end,lane,direction))
    return bad


def assessment_lengths(frame):
    """Retain the raw intervals for review, with neither overlapping record counted twice."""
    from ..data_onboarding import field_presence
    length = lengths(frame)
    if not {"route_id","start_m","end_m"} <= set(frame):
        return length, set()
    units = frame.reset_index(drop=True)
    bad = overlaps(units, field_presence(units))
    length[list(bad)] = 0.
    return length, bad
