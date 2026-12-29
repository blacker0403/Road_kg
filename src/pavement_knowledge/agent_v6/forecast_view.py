"""Local forecast views. All filters precede aggregation and pagination."""
from collections import Counter, defaultdict
import json
from math import fsum, isfinite


def v36_curves(result, metric):
    """Local rows retain both PQI bands. Only the first knot has interval evidence."""
    from ..agent_v5.workspace_manager import records
    from ..prediction_v3_6.contract import BANDS

    score = metric.lower()
    center = score + "_q50"
    fields = [*BANDS, "pqi_q10", "pqi_q90", "p_pqi_le90", "p_deg", "probability_calibrated", "obs_fallback_to_nat"]
    annual = {r["segment_id"]: r for r in records(result.annual[["segment_id", "model", center, *fields]])}
    if len(annual) != result.audit.roster_n:
        raise ValueError("同一预测项目内的单元编号必须唯一。")
    audit = result.audit
    compare = audit.scenario == "B2" or "non_stationary_jump_warning" in audit.warnings
    refs = {}
    if compare and not result.comparators.empty:
        keep = result.comparators.model.isin(("B1_persistence", "B4-H"))
        for row in records(result.comparators.loc[keep, ["segment_id", "model", center, *BANDS]]):
            refs[row["segment_id"], row["model"]] = row
    curves, bounds = defaultdict(list), defaultdict(list)
    columns = ["segment_id", "target_year", "horizon", "pqi_q50", "pqi_reconciliation_gap", "pqi_bound_lo", "pqi_bound_hi"]
    if center != "pqi_q50":
        columns.append(center)
    for row in records(result.paths[columns]):
        sid = row["segment_id"]
        year = row["target_year"]
        if row["pqi_q50"] is None:
            bounds[sid].append(dict(year=year, lower=row["pqi_bound_lo"], upper=row["pqi_bound_hi"]))
        if row[center] is None:
            continue
        point = dict(year=year, pqi_reconciliation_gap=row["pqi_reconciliation_gap"],
                     **{score: row[center], center: row[center]})
        if row["horizon"] == 1:
            a = annual[sid]
            point.update({k: a[k] for k in fields})
            if metric == "PQI" and a["pqi_q10_obs"] is not None:
                point.update(pqi_min=a["pqi_q10_obs"], pqi_max=a["pqi_q90_obs"])
            if compare:
                compared = {}
                for name in ("B4-H", "B1_persistence"):
                    reference = a if a["model"] == name else refs.get((sid, name))
                    if reference is not None:
                        compared[name] = {k: reference.get(k) for k in (center, *BANDS)}
                point["comparison"] = compared
        curves[sid].append(point)
    return {sid: values for sid, values in curves.items() if len(values) == audit.horizon}, dict(bounds)


def v36_summary(rows, score):
    """Recalculate matched annual means after the user's spatial and risk filters."""
    from .domain_adapter import _has_lengths
    weighted = _has_lengths(rows)
    pairs = []
    for row in rows:
        if row.get("reason") or not row.get("yearly"):
            continue
        comparison = row["yearly"][0].get("comparison", {})
        a, b = (comparison.get(k, {}).get(score + "_q50") for k in ("B4-H", "B1_persistence"))
        if a is not None and b is not None:
            pairs.append((a, b, row["end_m"] - row["start_m"] if weighted else 1))
    if not pairs:
        return None
    return dict(n=len(pairs), **{name: fsum(p[j]*p[2] for p in pairs) / fsum(p[2] for p in pairs)
                               for j, name in enumerate(("B4-H", "B1_persistence"))})


def score_ranges(rows, score):
    """A cross-sectional point range, distinct from an uncertainty interval."""
    values = defaultdict(list)
    for r in rows:
        if not r.get("reason"):
            for p in r.get("yearly", ()):
                if p.get(score) is not None and isfinite(p[score]):
                    values[p["year"]].append(p[score])
    return [dict(year=y, low=min(v), high=max(v)) for y, v in sorted(values.items())]


def by_section(rows, score, horizon, *, weighted):
    """Partition the forecast cohort without refitting or changing the weighting rule."""
    from ..decision_v4_1.engineering import route_identity
    groups = defaultdict(list)
    for r in rows:
        route = r.get("route") or ""
        code, name = route_identity(route, r.get("route_name") or r.get("section"), r.get("route_code"))
        groups[code, name, route].append(r)
    result = []
    for (code, name, route), subset in sorted(groups.items()):
        valid = [(r, r["end_m"]-r["start_m"] if weighted else 1) for r in subset
                 if not r.get("reason") and len(r.get("yearly") or ()) == horizon]
        def mean(column):
            pairs = [(value, w) for value, w in column if value is not None and isfinite(value)]
            return fsum(v*w for v,w in pairs)/fsum(w for _,w in pairs) if pairs else None
        result.append(dict(route_code=code, route_name=name, route=route, total=len(subset), count=len(valid),
                           evaluated_m=fsum(w for _, w in valid) if weighted else None,
                           baseline=mean((r.get("baseline_"+score),w) for r,w in valid),
                           means=[mean((r["yearly"][i].get(score),w) for r,w in valid) for i in range(horizon)]))
    return result


def select_forecast(rows, metadata, *, route_id=None, route_name=None, forecast_year=None,
                    risk=None, query="", sort_decline=False):
    from .domain_adapter import _forecast_cohort, _has_lengths

    origin, horizon = metadata.get("as_of_year"), metadata.get("horizon_years")
    if not origin or not horizon:
        raise ValueError("该历史成果缺少起报年或预测期，请重新预测后筛选。")
    score = (metadata.get("metric") or "PCI").lower()
    year = origin + 1 if forecast_year is None else forecast_year
    if not origin < year <= origin + horizon or risk not in (None, "drop80", "drop90"):
        raise ValueError("请选择预测期内的年份和有效的风险条件。")
    cutoff = {"drop80": 80, "drop90": 90}.get(risk)
    needle = query.strip().casefold()
    selected = []
    for i, row in enumerate(rows):
        if route_id and row.get("route") != route_id:
            continue
        if route_name and (row.get("route_name") or row.get("section")) != route_name:
            continue
        if needle and needle not in json.dumps(row, ensure_ascii=False).casefold():
            continue
        points = {p["year"]: p.get(score) for p in row.get("yearly", ())}
        previous = row.get("baseline_" + score) if year == origin+1 else points.get(year-1)
        current = points.get(year)
        comparable = (not row.get("reason") and previous is not None and current is not None
                      and isfinite(previous) and isfinite(current))
        if cutoff and not (comparable and current < cutoff <= previous):
            continue
        selected.append(dict(row, artifact_row_index=i, annual_decline=previous-current if comparable else None))
    if sort_decline:
        selected.sort(key=lambda r: (r["annual_decline"] is None, -(r["annual_decline"] or 0)))
    cohort = _forecast_cohort(selected, score, horizon)
    names = sorted({r.get("route_code") or r.get("route") for r in selected if r.get("route")})
    prefix = names[0] if len(names) == 1 and route_id else route_id
    scope = " ".join(x for x in (prefix, route_name) if x)
    filtered = bool(cutoff or needle or scope)
    counts = Counter(r["reason"] for r in selected if r.get("reason"))
    summary = dict(total_segments=len(selected), forecastable_segments=cohort["n"],
                   valid_values=cohort["n"]*horizon, missing_baseline_segments=counts["missing_baseline"],
                   aggregation_basis="length_m" if _has_lengths(selected) else "unit_count",
                   cohort_summary=cohort, missing_reasons=dict(counts), score_ranges=score_ranges(selected, score),
                   partial_pqi_count=sum("pqi_bounds" in r for r in selected),
                   persistence_review_count=sum("support_note" in r for r in selected),
                   filtered=filtered, scope_label=scope or ("筛选范围" if filtered else "全项目"),
                   forecast_year=year)
    summary["section_forecasts"] = by_section(selected, score, horizon, weighted=summary["aggregation_basis"] == "length_m")
    if metadata.get("forecast_release_version") == "v3_6":
        summary["forecast_comparison"] = v36_summary(selected, score)
    return selected, summary
