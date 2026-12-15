"""Maximize observable coverage, one treatment per unit, with interval budgets."""
import json

import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csr_matrix

from . import CFG, META
from .dataset import METHOD, UNIT
from .smaa_mri import UNIFIED, deterministic_mri

RISK, URGENCY, DEFICIT = "risk_area_mitigated", "smaa_urgency_area", "conformal_deficit_area"
OBJECTIVES = (RISK, URGENCY, DEFICIT)
COSTS = {"optimistic_cost": "cost_lo", "midpoint_cost": "cost_mid", "worst_case_robust": "cost_hi"}
ROBUST = "worst_case_robust"
MCKP = "S3_robust_mckp_milp"
CORRIDOR = "S3_corridor_cluster_milp"
METHODS = ("TRT_HOT_IN_PLACE_RECYCLING", "TRT_NOVACHIP", "TRT_HIGH_TOUGHNESS_ULTRA_THIN")


def prepare_options(units, options, rankings):
    o = options.copy()
    base = rankings[(rankings.scope == UNIFIED) & (rankings.weight_regime == "W_ordinal")]
    o["expected_mri"] = o[UNIT].map(base.set_index(UNIT).expected_mri)
    o["appendix_mri"] = o[UNIT].map(dict(zip(units[UNIT], deterministic_mri(units))))
    o[RISK] = o.area_m2 * o.pci_standard_prob_lt90_cdf
    o[URGENCY] = o.area_m2 * o.expected_mri / 100
    o[DEFICIT] = o.area_m2 * (90 - o.pci_standard_conformal_lo).clip(lower=0)
    o["efficiency"] = o[URGENCY] / o.cost_mid
    o["package"] = o.priced_cluster_id.where(o.priced_cluster_id.ne(""), o[UNIT])
    assert np.isfinite(o[list(OBJECTIVES)]).all().all() and set(o[METHOD]) == set(METHODS)
    return o


def cheapest(o, cost):
    return o.sort_values([cost, "cost_hi", METHOD]).drop_duplicates(UNIT)


def solve(o, budget, objective=RISK, cost="cost_hi", *, corridor=False, eps=None):
    """MILP over all options or one binary per contiguous, cheapest-high-cost package."""
    upper = 1
    if corridor:
        assert cost == "cost_hi" and eps is None
        best = cheapest(o, cost)
        variables = best.groupby("package")[[cost, objective]].sum()
        constraints = []
    else:
        variables = o
        if eps is None:
            # Exact dominance fixing: a more expensive option cannot improve
            # any unit-level objective. Bel constraints can break this dominance.
            upper = o.index.isin(cheapest(o, cost).index).astype(float)
        codes, ids = pd.factorize(o[UNIT])
        incidence = csr_matrix((np.ones(len(o)), (codes, np.arange(len(o)))), shape=(len(ids), len(o)))
        constraints = [LinearConstraint(incidence, 0, 1)]
    if eps is not None:
        constraints.extend([LinearConstraint(o.Bel.to_numpy() - eps, 0, np.inf),
                            LinearConstraint(np.ones(len(o)), 1, np.inf)])
    constraints.append(LinearConstraint(variables[cost].to_numpy(), 0, budget))
    result = milp(-variables[objective].to_numpy(), integrality=1, bounds=Bounds(0, upper),
                  constraints=constraints, options={"mip_rel_gap": 0.0})
    if result.status == 2 and eps is not None:
        return o.iloc[:0], None
    assert result.success and result.mip_gap < 1e-9, result
    chosen = variables[result.x > .5]
    if corridor:
        chosen = best[best.package.isin(chosen.index)]
    elif eps is not None:
        # A cost tie-break for fixed selected units must preserve the Bel floor.
        low = cheapest(o[o[UNIT].isin(chosen[UNIT])], cost)
        if low.Bel.mean() >= eps - 1e-10:
            chosen = low
    assert chosen[UNIT].is_unique and chosen[cost].sum() <= budget + 1e-6
    assert eps is None or chosen.Bel.mean() >= eps - 1e-9
    np.testing.assert_allclose(chosen[objective].sum(), -result.fun, rtol=1e-10, atol=1e-7)
    return chosen, result.mip_gap


def _greedy(ordered, budget):
    selected = []
    for idx, cost in ordered.cost_hi.items():
        if cost <= budget:
            selected.append(idx)
            budget -= cost
    return ordered.loc[selected]


def _isolated(chosen):
    ordered = chosen.sort_values(["route_id", "direction", "lane", "start_m"])
    run = ordered.groupby(["route_id", "direction", "lane"])
    isolated = (ordered.start_m.ne(run.end_m.shift()) & ordered.end_m.ne(run.start_m.shift(-1)))
    return int(isolated.sum()), int((isolated & (ordered.end_m - ordered.start_m).eq(100)).sum())


def _record(chosen, budget, strategy, regime, objective, gap=None):
    isolated, isolated_100 = _isolated(chosen)
    hi = chosen.cost_hi.sum()
    counts = chosen[METHOD].value_counts()
    return dict(budget_yuan=budget, strategy=strategy, cost_regime=regime, objective=objective,
                feasible=bool(len(chosen)), n_units=len(chosen), mip_gap=gap,
                **{k: chosen[k].sum() for k in (*COSTS.values(), *OBJECTIVES)},
                worst_case_overrun_yuan=max(0, hi-budget), worst_case_overrun_pct=100*max(0, hi-budget)/budget,
                mean_bel=chosen.Bel.mean(), isolated_units=isolated, isolated_100m=isolated_100,
                **{"share_"+k: counts.get(k, 0)/len(chosen) if len(chosen) else np.nan for k in METHODS},
                selected_option_ids=json.dumps(sorted(chosen.option_id), separators=(",", ":")), **META)


def _curve_metrics(table):
    table["on_budget_frontier"] = pd.Series(pd.NA, index=table.index, dtype="boolean")
    for (_, _, objective), group in table.groupby(["strategy", "cost_regime", "objective"]):
        if objective not in OBJECTIVES:
            continue
        x, y = group.budget_yuan, group[objective]
        table.loc[group.index, "on_budget_frontier"] = y > y.cummax().shift(fill_value=-np.inf) + 1e-8
        table.loc[group.index, "marginal_per_million"] = y.diff() * 1e6 / x.diff()
        # Discrete Kneedle on a concave increasing curve, using the sampled grid.
        distance = (y - y.min()) / (y.max() - y.min()) - (x - x.min()) / (x.max() - x.min())
        table.loc[group.index, "kneedle_distance"] = distance
        table.loc[group.index, "knee_budget_yuan"] = int(x.loc[distance.idxmax()])
    return table


def run_portfolios(o):
    rows, epistemic = [], []
    high = cheapest(o, "cost_hi")
    greedy = {
        "S0_static_pqi_greedy": high.sort_values(["observed_pqi", UNIT]),
        "S1_appendix_d_greedy": high.sort_values(["appendix_mri", UNIT], ascending=[False, True]),
        "S2_smaa_efficiency_greedy": cheapest(o, "cost_mid").sort_values(["efficiency", UNIT], ascending=[False, True]),
    }
    for budget in CFG["budget_grid_yuan"]:
        benchmarks = [_record(_greedy(order, budget), budget, name, ROBUST, "benchmark")
                      for name, order in greedy.items()]
        rows.extend(benchmarks)
        for objective in OBJECTIVES:
            choices, records = {}, {}
            for regime, cost in COSTS.items():
                selected, gap = solve(o, budget, objective, cost)
                if objective == RISK and regime == ROBUST:
                    risk_optimum, risk_gap = selected, gap
                choices[regime] = selected.set_index(UNIT)[METHOD]
                strategy = MCKP if regime == ROBUST else "S3_mckp_milp"
                records[regime] = _record(selected, budget, strategy, regime, objective, gap)
            a, b = choices["optimistic_cost"].align(choices[ROBUST], join="inner")
            for row in records.values():
                row.update(common_units=len(a), treatment_mix_flip_rate=(a != b).mean() if len(a) else np.nan)
            rows.extend(records.values())
            base = records[ROBUST]
            assert all(base[objective] + 1e-6 >= r[objective] for r in benchmarks)
            package, gap = solve(o, budget, objective, corridor=True)
            row = _record(package, budget, CORRIDOR, ROBUST, objective, gap)
            assert row[objective] <= base[objective] + 1e-6
            row["price_of_contiguity_pct"] = 100 * (1 - row[objective] / base[objective])
            row["risk_delta_pct"] = 100 * (row[RISK] / base[RISK] - 1)
            if base["isolated_100m"]:
                row["isolated_100m_reduction_pct"] = 100 * (1 - row["isolated_100m"] / base["isolated_100m"])
            rows.append(row)
        if budget in (2000000, 4000000, 6000000, 8000000):
            for eps in CFG["epistemic_bel_grid"]:
                # A feasible unconstrained optimum certifies the tightened optimum.
                if risk_optimum.Bel.mean() >= eps:
                    selected, gap = risk_optimum, risk_gap
                else:
                    selected, gap = solve(o, budget, eps=eps)
                row = _record(selected, budget, "S3_epsilon_milp", ROBUST, RISK, gap)
                row["epsilon"] = eps
                epistemic.append(row)
    return _curve_metrics(pd.DataFrame(rows)), pd.DataFrame(epistemic)
