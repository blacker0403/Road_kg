"""Joint minimum nominal expenditure under annual group-specific PQI floors.

A unit is assigned at most once. Each alternative contributes its own retained
component path to every later year. Unknown support never enters an assessed
denominator and remains in the separate network coverage envelope.
"""
from collections import defaultdict
from math import fsum, inf, isfinite

from . import rolling_unified_planner as p


def _requirements(units, natural, cfg, req):
    groups, scores, floors = [], [], {}
    contributors = defaultdict(list)
    for i, (u, paths) in enumerate(zip(units, natural, strict=True)):
        group = p._target_group(u, cfg)
        groups.append(group)
        spec = cfg["kpi_targets"].get(group)
        valid = spec and not u.quarantined and u.input_mode != "pci_fallback" and u.length_m > 0
        scores.append([p._pqi_at(u, paths, t, cfg) if valid else None for t in range(req.horizon_years)])
        if spec and not u.quarantined:
            contributors[group].append(i)
    for group, ids in contributors.items():
        spec = cfg["kpi_targets"][group]
        rate = req.target_rate_pct if req.target_rate_pct is not None else spec.get("PQI")
        mean = req.target_mean_pqi if req.target_mean_pqi is not None else spec.get("PQI_mean")
        for t in range(req.horizon_years):
            measured = [(units[i].length_m, scores[i][t]) for i in ids if scores[i][t] is not None]
            metres = fsum(length for length, _ in measured)
            for kind, target in (("rate", rate), ("mean", mean)):
                if target is None:
                    continue
                base = fsum(length * (_contribution(kind, score, spec["cutoff"])) for length, score in measured)
                floors[group, t, kind] = dict(year=req.as_of_year+t+1, group=group, measure=kind, target=float(target),
                    cutoff=float(spec["cutoff"]) if kind == "rate" else None, evaluated_m=metres,
                    baseline=base/metres if metres else None, need=metres*target-base,
                    attainable=None, ceiling_exact=False, gap=None)
    return groups, scores, floors


def _contribution(kind, score, cutoff):
    return (100. if score >= cutoff else 0.) if kind == "rate" else score


def _ceiling(row, gain, exact):
    if not row["evaluated_m"]:
        return
    value = min(100., row["baseline"] + gain/row["evaluated_m"])
    row.update(attainable=round(value, 8), ceiling_exact=bool(exact), gap=round(max(0., row["target"]-value), 8))


def _joint_model(units, eligible, natural, cfg, req, groups, scores, floors, caps):
    offers = defaultdict(list)
    required = {g for (g, _, _), row in floors.items() if row["need"] > 1e-7}
    relevant = {i for i in eligible if units[i].safety_recheck or
                (groups[i] in required and any(x is not None for x in scores[i]))}
    for i in eligible:
        methods = p._allowed_methods(units[i], cfg, req)
        for t, value in enumerate(natural[i]["pci"]):
            if value is not None:
                for method in methods:
                    offers[t, method].append(i)
    model = p._section_model(units, offers, cfg, req, relevant=relevant)
    if not model.offers:
        for row in floors.values():
            _ceiling(row, 0., True)
        return {}, "infeasible" if required else "minimum_verified", 0., 0.
    limits = model.limits(req.total_budget_yuan, caps, req.safety_budget_cap_ratio)
    fixed = limits + model.preempt(limits)
    gains = {k: {} for k in floors}
    for x, offer in model.offers.items():
        i, k = offer.unit, offer.year
        if not any(s is not None for s in scores[i][k:]):
            continue
        after = p.treated_component_series(natural[i], k, cfg["treatments"][offer.method], req.horizon_years,
                                           req.decay_model, req.post_decay_mode, cfg, req.life_case, req.freeze_non_pci)
        for t in range(k, req.horizon_years):
            before = scores[i][t]
            if before is None:
                continue
            post = p._pqi_at(units[i], after, t, cfg)
            if post is None:
                continue
            for kind in ("rate", "mean"):
                key = groups[i], t, kind
                if key in gains:
                    cutoff = floors[key]["cutoff"]
                    gain = units[i].length_m * (_contribution(kind, post, cutoff) - _contribution(kind, before, cutoff))
                    if abs(gain) > 1e-10:
                        gains[key][x] = gain
    constraints = [(gains[k], row["need"], inf) for k, row in floors.items()
                   if row["evaluated_m"] and (row["need"] > 1e-7 or any(g < 0 for g in gains[k].values()))]
    limit = max(10., min(90., len(model.upper)/350.))
    result = model.solve(model.cost, fixed + constraints, infeasible_ok=True, time_limit=limit)
    if result is not None:
        assigned = model.assignments(result)
        bill = fsum(c for _, _, c in assigned.values())
        dual = min(bill, max(0., float(result.mip_dual_bound)))
        certified = result.status == 0 and bill-dual < .005
        return assigned, "minimum_verified" if certified else "feasible_bound", dual, max(0., bill-dual)
    # Maximise each missed floor independently. A jointly infeasible pair
    # may have attainable individual goals. Never call their maxima simultaneous.
    shortfalls = defaultdict(dict)
    for k, row in floors.items():
        if row["need"] <= 1e-7:
            continue
        terms = gains[k]
        maximum = model.solve({j: -v for j, v in terms.items()}, fixed, time_limit=limit)
        _ceiling(row, -maximum.mip_dual_bound, not maximum.status and maximum.mip_gap < 1e-10)
        slack = model.variable(upper=inf)
        fixed.append((terms | {slack: 1.}, row["need"], inf))
        shortfalls[k[2]][slack] = 1./row["evaluated_m"]
    for label in ("rate", "mean"):
        if shortfalls[label]:
            best = model.solve(shortfalls[label], fixed, time_limit=limit)
            fixed.append((shortfalls[label], -inf, best.fun+1e-7))
    result = model.solve(model.cost, fixed, time_limit=limit)
    constrained = req.total_budget_yuan is not None or any(cap is not None for cap in caps)
    return model.assignments(result), "cap_infeasible" if constrained else "infeasible", None, None


def solve(units, eligible, natural, cfg, req, caps):
    groups, scores, floors = _requirements(units, natural, cfg, req)
    active = [k for k, row in floors.items() if row["need"] > 1e-7]
    unbounded = req.total_budget_yuan is None and all(v is None for v in caps)
    if (unbounded and len(active) <= 1 and req.post_decay_mode == "nonlinear_retention" and
            all(all(v is not None for v in natural[i]["pci"]) for i in eligible)):
        from .section_frontier import optimize
        key = active[0] if active else None
        answer = optimize(units, eligible, natural, cfg, req, groups, scores, key, floors.get(key), _ceiling)
    else:
        answer = _joint_model(units, eligible, natural, cfg, req, groups, scores, floors, caps)
    assigned, status, lower, gap = answer
    if not floors or any(not row["evaluated_m"] for row in floors.values()):
        status, lower, gap = "not_evaluable", None, None
    bill = round(fsum(c for _, _, c in assigned.values()), 2)
    return assigned, dict(funding_status=status, minimum_required_yuan=bill if status == "minimum_verified" else None,
        funding_lower_bound_yuan=round(lower, 2) if lower is not None and isfinite(lower) else None,
        funding_gap_yuan=round(gap, 2) if gap is not None and isfinite(gap) else None,
        funding_constraints=[{k: v for k, v in row.items() if k != "need"} for row in floors.values()])


def verify_annual_floors(audit, units, scores_by_year, cfg, req, yearly):
    """Independently check the integer assignment on unrounded score-metres."""
    totals = defaultdict(list)
    for t, scores in enumerate(scores_by_year):
        for u, score in zip(units, scores, strict=True):
            if not u.quarantined and u.input_mode != "pci_fallback" and score is not None:
                totals[req.as_of_year+t+1, p._target_group(u, cfg)].append((u.length_m, score))
    for panel in yearly:
        checks = []
        for row in audit["funding_constraints"]:
            if row["year"] != panel["year"]:
                continue
            values = totals[row["year"], row["group"]]
            if not values or not row["evaluated_m"]:
                checks.append(None)
                continue
            value = fsum(d*_contribution(row["measure"], x, row["cutoff"]) for d, x in values)/row["evaluated_m"]
            row.update(achieved=round(value, 9), shortfall=round(max(0., row["target"]-value), 9))
            checks.append(value >= row["target"]-1e-9)
        panel["evaluated_target_met"] = (False if False in checks else
                                          True if checks and None not in checks else None)
        if panel["evaluated_target_met"] is not True and audit["funding_status"] in ("minimum_verified", "feasible_bound"):
            raise ValueError("反求方案经逐年复核未达到指定目标，未发布最低资金。")
