"""Read-only review of a forecast and untreated planning path. No re-fitting, pricing or model calls."""
from collections import defaultdict
from math import fsum, isfinite

from pydantic import Field

from .schemas import ArtifactID, Strict

SOURCE_TOOLS = {"forecast": ("run_performance_forecast", "model_prediction"),
                "plan": ("generate_maintenance_plan", "decision_analysis")}


class BaselineCheck(Strict):
    artifact_ids: list[ArtifactID] = Field(min_length=2, max_length=2)
    location: str = Field("", max_length=500)


def descriptor(meta):
    """Summaries contain enough to select an artifact, never its original question or rows."""
    m = meta.key_metrics
    if (meta.status not in ("complete", "partial")
            or SOURCE_TOOLS.get(meta.artifact_kind) != (meta.tool_name, meta.knowledge_kind)):
        return None
    forecast = meta.artifact_kind == "forecast"
    if forecast and m.get("metric") not in ("PCI", "PQI"):
        return None
    return dict(artifact_id=meta.artifact_id, kind=meta.artifact_kind,
                year=m.get("as_of_year") or m.get("origin") or meta.scope_summary.get("as_of_year"),
                horizon=m.get("horizon_years"), route=meta.scope_summary.get("route"),
                metric=m.get("metric"), model=m.get("model") if forecast else m.get("forecast_model"),
                sections=m.get("scheduled_sections"), turn=meta.created_turn)


def _valid(v):
    return type(v) in (int, float) and isfinite(v) and 0 <= v <= 100


def _location(r):
    return (r.get("segment_id"), r.get("route_id") or r.get("route"), r.get("direction"), r.get("lane"),
            r.get("start_m"), r.get("end_m"))


def _selected(key, row, scope):
    _, rid, direction, lane, start, end = key
    if any(name in scope and scope[name] != value for name, value in (
        ("route", rid), ("direction", direction), ("lane", lane), ("section", row.get("route_name")))):
        return False
    return (("start_m" not in scope or end is not None and end > scope["start_m"])
            and ("end_m" not in scope or start is not None and start < scope["end_m"]))


def _per_year(rows):
    indexed = {}
    for row in rows or ():
        year = row.get("year")
        if type(year) is int:
            indexed[year] = row if year not in indexed else {}
    return indexed


def reconcile(forecasts, plans, metric, scope):
    """Use the selected forecast as the denominator. Never join duplicate or partial geometries."""
    sides = []
    for rows in (forecasts, plans):
        index = defaultdict(list)
        for row in rows:
            key = _location(row)
            if _selected(key, row, scope):
                index[key].append(row)
        sides.append(index)
    source, target = sides
    size = sum(map(len, source.values()))
    years = {y for rows in source.values() for row in rows for y in _per_year(row.get("yearly"))}
    if not size:
        raise ValueError("预测成果中没有匹配单元，请核对路线、方向、车道和桩号范围。")
    samples = defaultdict(list)
    unit, paired = None, 0
    score = metric.lower()
    for key, matches in source.items():
        if len(matches) != 1 or len(target.get(key, ())) != 1:
            continue
        sid, route, direction, lane, start, end = key
        if not sid or not route or None in (start,end) or not isfinite(end-start) or end <= start:
            continue
        f, p = matches[0], target[key][0]
        if f.get("route_name") and p.get("route_name") and f["route_name"] != p["route_name"]:
            continue
        paired += 1
        before, untreated = _per_year(f.get("yearly")), _per_year(p.get("yearly"))
        years.update(untreated)
        if size == 1:
            unit = {field:p.get(field) for field in ("route_name","scheduled_year","baseline_pci","baseline_pqi",
                    "baseline_sri","baseline_pwi","safety_status","safety_review_years","skid_review_limit","source_locator")}
            unit.update(route=route,direction=direction,lane=lane,start_m=start,end_m=end,segment_id=sid,
                        forecast_baseline=f.get("baseline_"+score))
        for year in before.keys() | untreated.keys():
            trial = untreated.get(year, {})
            a = before.get(year, {}).get(score)
            b = trial.get("natural_"+score)
            comparable = (_valid(a) and _valid(b) and not p.get("quarantined") and not f.get("reason"))
            samples[year].append((end-start, a, b, trial, comparable))
    annual = []
    for year in sorted(years):
        items = samples[year]
        valid = [item for item in items if item[-1]]
        length = fsum(item[0] for item in valid)
        def value(index):
            if size == 1 and items and _valid(items[0][index]):
                return items[0][index]
            return fsum(item[0]*item[index] for item in valid)/length if length else None
        row = dict(year=year, comparable=len(valid), unpaired=size-len(valid), length_m=round(length, 3),
                   forecast=value(1), natural=value(2),
                   max_gap=max((abs(a-b) for _, a, b, _, _ in valid), default=None))
        if size == 1 and items:
            trial = items[0][3]
            row.update(post=trial.get("post_"+score), natural_sri=trial.get("natural_sri"),
                       natural_pwi=trial.get("natural_pwi"))
        annual.append(row)
    return dict(metric=metric, scope_count=size, paired=paired, unit=unit, annual=annual,
                fully_matched=bool(annual) and all(not y["unpaired"] and y["max_gap"] <= 1e-9 for y in annual))

