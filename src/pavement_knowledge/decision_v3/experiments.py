"""Matched comparisons, epsilon constraints, and the frozen historical reference."""
from copy import deepcopy
from itertools import product
import json

import numpy as np
import pandas as pd

from . import METHOD, ROOT, UNIT
from .lcca_catalog import AREA, LEGACY, OBJECTIVES, RISK, SCORE, URGENCY, eligible, price_options
from .sectional_milp import TOL, SectionalMILP
from .smaa_full_archive import run_smaa
from .tiered_queues import SafetyPreemptionQueue

OPT = "Sectional-LCCA-MILP"
GREEDY = ("Corridor-Greedy", "Unit-Greedy")
REPLAY = "decision_v2_objective_replay"


def _keys(d):
    return json.dumps(list(zip(d[UNIT], d[METHOD])), ensure_ascii=False, separators=(",", ":"))


def fragments(d):
    """The legacy isolation statistic ignores changes of treatment on a touching lane."""
    ids = set(d[UNIT])
    isolated = ~(d.predecessor_id.isin(ids) | d.successor_id.isin(ids)) & np.isclose(d.length_m, 100, rtol=0, atol=1e-6)
    return dict(isolated_100m=int(isolated.sum()), exempt_isolated_100m=int((isolated & d.length_exempt).sum()),
                non_exempt_isolated_100m=int((isolated & ~d.length_exempt).sum()))


def frozen_replay(network, cfg, catalog):
    spec = cfg["local"]
    old = pd.read_csv(ROOT/spec["legacy"]/"pareto_budget_frontier.csv")
    choices = pd.read_csv(ROOT/spec["h3"]/"options.csv").set_index("互斥备选ID")
    if not choices.index.is_unique:
        raise ValueError("Duplicate H3 option ID")
    limits = {k: v["min_length_m"] for k, v in catalog["treatments"].items()}
    exemptible = {k for k, v in catalog["treatments"].items() if v.get("pocket_exempt_allowed", False)}
    rows = []
    for r in old[old.strategy.isin(["S3_robust_mckp_milp", "S3_corridor_cluster_milp"])
                 & old.objective.eq("risk_area_mitigated")].itertuples():
        selected = choices.loc[json.loads(r.selected_option_ids)]
        d = network.network.set_index(UNIT).loc[selected.单元ID].copy()
        d[UNIT] = d.index
        d[METHOD] = selected.工法ID.to_numpy()
        d["length_exempt"] = (d[METHOD].isin(exemptible) & d.physical_pocket
                              & d.corridor_length_m.lt(d[METHOD].map(limits)-TOL))
        counts = fragments(d)
        if (not d[UNIT].is_unique or len(d) != r.n_units or counts["isolated_100m"] != r.isolated_100m
                or not np.isclose(selected.主体试算上限元.sum(), r.cost_hi, rtol=0, atol=1e-5)):
            raise ValueError("Frozen H3/v2 selection does not reconcile")
        rows.append(dict(strategy=r.strategy, budget_yuan=r.budget_yuan, n_units=r.n_units,
                         risk_area_mitigated=r.risk_area_mitigated, main_only_hi_yuan=r.cost_hi,
                         selected_keys=_keys(d), **counts,
                         **{"share_"+k: d[METHOD].eq(k).mean() for k in limits}))
    return pd.DataFrame(rows)


def record(queue, plan, mode, strategy=OPT):
    m = queue.model
    row = dict(gap_mode=mode, budget_yuan=queue.budget, strategy=strategy, policy=queue.policy,
               safety_cap_ratio=queue.ratio if queue.limit else 0., priority_cap_yuan=queue.limit,
               route_cap_yuan=queue.route_limit, priority_commitment_yuan=queue.reserve.spend,
               priority_gap=queue.reserve.gap, feasible=plan is not None)
    if plan is None:
        return row
    d = m.selected(plan)
    x = d.loc[~d.is_transition]
    start = d.is_start
    safe = d.safety_recheck & d.restores_skid
    paid = d.var_cost_yuan + d.charged_setup_yuan
    if not np.isclose(paid.sum(), plan.spend, rtol=0, atol=1e-5):
        raise ValueError("Selected ledger disagrees with model spend")
    z = d.groupby("section_id").agg(length=("length_m", "sum"), minimum=("min_length_m", "first"),
                                    pocket=("length_exempt", "first"), units=(UNIT, "size"))
    short = z.length.lt(z.minimum-1e-6)
    if (short & ~z.pocket).any():
        raise ValueError("Non-exempt work zone shorter than its treatment minimum")
    return dict(**row, n_units=len(d), n_candidates=len(x), n_transitions=len(d)-len(x),
                n_sections=len(z), n_exempt_sections=int((short & z.pocket).sum()),
                non_exempt_short_sections=int((short & ~z.pocket).sum()),
                single_100m_sections=int((z.units.eq(1) & np.isclose(z.length, 100, rtol=0, atol=1e-6)).sum()),
                awarded_length_m=d.length_m.sum(), awarded_area_m2=d.area_m2.sum(),
                safety_prioritized=int(sum(m.safe[i] for i in queue.reserve.chosen)),
                safety_covered=int(safe.sum()), safety_high_pci_covered=int((safe & d.pci_standard_t.ge(90)).sum()),
                var_cost_yuan=d.var_cost_yuan.sum(), setup_yuan=d.charged_setup_yuan.sum(),
                total_cost_yuan=plan.spend, cost_basis=m.o.cost_basis.iloc[0] if m.n else m.o.attrs.get("cost_basis"),
                max_route_spend_yuan=paid.groupby(d.route_id).sum().max() if len(d) else 0.,
                lcca_pvc_yuan=d.lcca_pvc_yuan.sum()+d.loc[start, "setup_pvc_yuan"].sum(),
                lcca_euac_yuan=d.lcca_euac_yuan.sum()+d.loc[start, "setup_euac_yuan"].sum(),
                mip_gap=plan.gap, selected_keys=_keys(d), priority_keys=_keys(m.selected(queue.reserve)),
                **fragments(d), **{k: m.value(plan, k) for k in (*OBJECTIVES, SCORE, LEGACY)},
                **{"share_"+k: d[METHOD].eq(k).mean() if len(d) else 0. for k in sorted(m.o[METHOD].unique())})


def epsilon_grid(queue, mode, fractions):
    ideal = {k: queue.model.value(queue.solve(objective=k), k) for k in OBJECTIVES}
    rows = []
    for a, b in product(fractions, repeat=2):
        floors = {RISK: a*ideal[RISK], URGENCY: b*ideal[URGENCY]}
        plan = queue.solve(objective=AREA, floors=floors)
        rows.append(dict(**record(queue, plan, mode), risk_fraction=a, urgency_fraction=b,
                         risk_floor=floors[RISK], urgency_floor=floors[URGENCY],
                         **{"ideal_"+k: v for k, v in ideal.items()}))
    # A grid samples the Pareto surface. It does not certify global non-dominance between grid cells.
    feasible = [r for r in rows if r["feasible"]]
    for r in rows:
        r["nondominated_on_grid"] = r["feasible"] and not any(
            all(other[k] >= r[k]-1e-7 for k in OBJECTIVES) and any(other[k] > r[k]+1e-7 for k in OBJECTIVES)
            for other in feasible)
    return rows


def budget_grid(options, cfg, mode):
    m = SectionalMILP(options, cfg["mip_rel_gap"])
    duel, epsilon, safety, details, equal_spend = [], [], [], [], []
    snapshot = None
    for budget in cfg["budget_grid_yuan"]:
        q = SafetyPreemptionQueue(m, budget, cfg)
        winner = q.solve()
        primary = record(q, winner, mode)
        matched = [primary]
        for strategy in GREEDY:
            matched.append(record(q, q.greedy(strategy), mode, strategy))
        # Reoptimize the old treatment-independent objective on exactly the same feasible set.
        old = q.solve(objective=LEGACY)
        cheap = q.solve(objective="min_cost", floors={LEGACY: m.value(old, LEGACY)})
        if cheap is None:
            raise ValueError("Legacy replay failed to reproduce its attainable floor")
        replay = record(q, cheap, mode, REPLAY)
        replay["legacy_objective_gap"] = old.gap
        matched.append(replay)
        best = max((row for row in matched if row["strategy"] in GREEDY),
                   key=lambda row: (row[SCORE], -row["total_cost_yuan"]))
        greedy_best = best[SCORE]
        # Stronger test: keep the same priority core, cap the optimiser at the actual greedy bill.
        limit = best["total_cost_yuan"]
        tight = m.solve(limit, fixed=q.reserve.chosen, route_limit=q.route_limit)
        equal_spend.append(dict(**record(q, tight, mode), reference_strategy=best["strategy"],
                                greedy_spend_yuan=limit, greedy_score=greedy_best,
                                gain_at_greedy_spend_pct=100*(m.value(tight)/greedy_best-1)
                                if greedy_best > 0 else np.nan))
        if primary[SCORE] + abs(primary[SCORE])*m.gap + 1e-6 < greedy_best:
            raise ValueError("Greedy score exceeds MILP certificate")
        for row in matched:
            row["optimized_objective"] = LEGACY if row["strategy"] == REPLAY else SCORE
            row["best_greedy_score"] = greedy_best
            row["gain_vs_best_greedy_pct"] = 100*(row[SCORE]/greedy_best-1) if greedy_best > 0 else np.nan
        duel.extend(matched)
        epsilon.extend(epsilon_grid(q, mode, cfg["epsilon_fractions"]))
        safety.append(primary)
        for ratio in cfg["safety"]["sensitivity_grid"]:
            if ratio != q.ratio:
                other = SafetyPreemptionQueue(m, budget, cfg, ratio=ratio)
                safety.append(record(other, other.solve(), mode))
        free = SafetyPreemptionQueue(m, budget, cfg, policy=cfg["safety"]["ablation"])
        safety.append(record(free, free.solve(), mode))
        result = m.selected(winner)
        result["gap_mode"], result["budget_yuan"] = mode, budget
        result["priority_commitment"] = result.index.isin(q.reserve.chosen)
        details.append(result)
        if budget == cfg["ledger_budget_yuan"]:
            snapshot = q, winner, result
    if snapshot is None:
        raise ValueError("Select a ledger budget from the configured grid")
    return duel, epsilon, safety, pd.concat(details, ignore_index=True), snapshot, equal_spend


def sensitivities(network, pool, rankings, options, cfg, catalog, mode, rank_cache):
    """One-factor comparisons at the ledger budget, plus a crossed region/belief grid."""
    rows = []
    main = eligible(options, cfg)
    budget = cfg["ledger_budget_yuan"]

    def run(frame, group, setting, *, route_cap=1., **meta):
        model = SectionalMILP(frame, cfg["mip_rel_gap"])
        q = SafetyPreemptionQueue(model, budget, cfg, route_cap=route_cap)
        result = record(q, q.solve(), mode)
        rows.append(dict(group=group, setting=str(setting), input_options=len(frame),
                         input_units=frame[UNIT].nunique(), **meta, **result))

    for cap in cfg["route_equity_cap_grid"]:
        run(main, "route_cap", cap, route_cap=cap)
    for region in ("eligible_regions", "strict_pos_regions"):
        for threshold in cfg["epistemic"]["bel_eff_thresholds"]:
            frame = eligible(options, cfg, regions=cfg["epistemic"][region], threshold=threshold)
            run(frame, "evidence", region, bel_eff_threshold=threshold)
    for case in ("unit", "long"):
        run(eligible(options, cfg, length_case=case, catalog=catalog), "minimum_length", case)
    run(main.assign(setup_yuan=0., setup_euac_yuan=0., setup_pvc_yuan=0., setup_penalty_m2=0.), "setup", 0)
    run(main[main.price_proxy.eq("")], "price_proxy", "direct_only")
    for key, grid in (("gamma", cfg["gamma_green_grid"]), ("discount", cfg["discount_grid"]),
                      ("life_case", ["lo", "hi"]), ("cost_basis", ["lo", "mid", "hi"])):
        for value in grid:
            frame, _ = price_options(pool, rankings, cfg, catalog, **{key: value})
            run(eligible(frame, cfg), key, value)
    for idx, bound in enumerate(("lo", "hi")):
        scenario_catalog = deepcopy(catalog)
        for spec in scenario_catalog["treatments"].values():
            if "recovery_ci" in spec:
                spec["recovery"]["pci"] = spec["recovery_ci"][idx]
        frame, _ = price_options(pool, rankings, cfg, scenario_catalog)
        run(eligible(frame, cfg), "recovery_ci", bound)
    for boundary, scenario in product(cfg["boundary_conventions"], cfg["anomaly"]["scenarios"]):
        other = network.select(boundary, scenario, mode)
        cache_key = boundary, scenario
        if cache_key not in rank_cache:
            regime = cfg["primary_regime"]
            settings = cfg | {"weight_regimes": {regime: cfg["weight_regimes"][regime]}}
            rank_cache[cache_key] = run_smaa(other.candidates, settings).primary(cfg)
        frame, _ = price_options(other, rank_cache[cache_key], cfg, catalog)
        run(eligible(frame, cfg), "network", f"{boundary}/{scenario}",
            n_pool=len(other.candidates), n_pending=len(other.pending))
    return rows
