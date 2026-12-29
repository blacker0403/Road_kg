"""Quota-based treatment of below-threshold PQI, measured in lane metres."""
from collections import defaultdict
from math import fsum, inf

from . import rolling_unified_planner as p


def opening_stock(units, cutoff):
    return {i for i, u in enumerate(units) if not u.quarantined and u.input_mode != "pci_fallback"
            and u.pavement_type == "asphalt" and u.pqi_t is not None and u.pqi_t < cutoff}


def select(units, eligible, series, assignments, cfg, req, t, opening, cap, remaining, safety_remaining):
    """Serve new shortfalls, then meet the cumulative opening-stock quota at minimum cost."""
    threshold = req.gradient_pqi_cutoff
    def metres(ids):
        return fsum(units[i].length_m for i in ids)
    scores = {i: p._pqi_at(u, series[i], t, cfg) for i, u in enumerate(units)
              if not u.quarantined and u.input_mode != "pci_fallback"}
    poor = {i for i, v in scores.items() if v is not None and v < threshold}
    new, first_seen = set(), set()
    for i in poor:
        prior = p._pqi_at(units[i], series[i], t-1, cfg) if t else units[i].pqi_t
        if prior is None:
            first_seen.add(i)
        elif prior >= threshold:
            new.add(i)
    quota = metres(opening)*(t+1)/req.horizon_years
    recovered = {i for i in opening if scores.get(i) is not None and scores[i] >= threshold}
    need = max(0., quota-metres(recovered))
    offers = defaultdict(list)
    for i in eligible:
        if i in poor and i not in assignments:
            for method in p._allowed_methods(units[i], cfg, req):
                offers[0, method].append(i)
    model = p._section_model(units, offers, cfg, req)
    work, costs, count = {}, {}, 0
    if model.offers:
        limits = model.limits(remaining, [cap], req.safety_budget_cap_ratio, safety_remaining=safety_remaining)
        locked = limits + model.preempt(limits)
        restored = {}
        for x, item in model.offers.items():
            i = item.unit
            after = p.treated_component_series(series[i], t, cfg["treatments"][item.method], t+1,
                                               req.decay_model, req.post_decay_mode, cfg, req.life_case, req.freeze_non_pci)
            value = p._pqi_at(units[i], after, t, cfg)
            if value is not None and value >= threshold:
                restored[x] = units[i].length_m
        # Unmet new demand carries forward. A short run or cap can leave a visible residual.
        for ids, target in ((poor-opening, metres(poor-opening)), (poor & opening, need)):
            if not target:
                continue
            terms = {x: m for x, m in restored.items() if model.offers[x].unit in ids}
            slack = model.variable(upper=target)
            locked.append((terms | {slack: 1.}, target, inf))
            trial = model.solve({slack: 1.}, locked)
            locked.append(({slack: 1.}, -inf, trial.fun+1e-7))
        work, costs, count = p._annual_choices(model, model.solve(model.cost, locked))
    return work, costs, count, dict(poor_opening_m=metres(opening), poor_new_m=metres(new),
                                    poor_first_observed_m=metres(first_seen), poor_before_m=metres(poor),
                                    poor_quota_m=round(quota, 3), trigger_pqi=threshold,
                                    summary=f"PQI＜{threshold:g}，期初累计处治目标 {quota/1000:.3f} 车道公里，新增当年消化")
