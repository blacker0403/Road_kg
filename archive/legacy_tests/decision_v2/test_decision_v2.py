import json

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.decision_v2 import CFG, META, OUT, ROOT
from pavement_knowledge.decision_v2.dataset import UNIT, load_dataset, verify_inputs
from pavement_knowledge.decision_v2.pareto_portfolio import (
    CORRIDOR, COSTS, MCKP, METHODS, OBJECTIVES, RISK, ROBUST, prepare_options, solve,
)
from pavement_knowledge.decision_v2.smaa_mri import (
    FACTORS, PURE, SAME, TIER, UNIFIED, project_three, rank_draws, rank_matrix,
    replay_appendix_d, sample_weights,
)


@pytest.fixture(scope="module")
def data():
    u, o, _ = load_dataset()
    ranks = pd.read_csv(OUT / "smaa2_unit_rankings.csv")
    return u, prepare_options(u, o, ranks), ranks


@pytest.fixture(scope="module")
def frontier():
    return pd.read_csv(OUT / "pareto_budget_frontier.csv")


def test_appendix_d_table():
    rows = replay_appendix_d()["results"]
    assert [r["id"] for r in rows] == [10, 4, 6, 1, 9, 7, 2, 3, 8, 5]
    assert [float(r["from_displayed_parts"]) for r in rows] == [
        91.3, 81.0, 72.2, 60.8, 59.7, 42.4, 39.3, 34.3, 26.2, 17.3]


@pytest.mark.parametrize("regime", CFG["weight_regimes"])
def test_weight_simplex_and_permutations(regime):
    rng = np.random.default_rng(42)
    w = sample_weights(regime, rng, 10000)
    assert w.shape == (10000, 5) and w.min() >= 0
    np.testing.assert_allclose(w.sum(axis=1), 1, atol=1e-14)
    if regime == "W_ordinal":
        assert (np.diff(w, axis=1) <= 0).all() and w.min() >= .05
    if regime == "W_interval":
        for i, key in enumerate(FACTORS):
            lo, hi = CFG["weight_regimes"][regime]["w_"+key]
            assert np.all((lo <= w[:, i]) & (w[:, i] <= hi))
    three = project_three(w)
    np.testing.assert_allclose(three.sum(axis=1), 1)
    assert (np.diff(three[:, [0, 2, 3]], axis=1) <= 0).all() and not three[:, [1, 4]].any()
    scores = w @ rng.random((5, 37))
    scores[:, 1] = scores[:, 0]
    b = rank_matrix(rank_draws(scores, rng))
    np.testing.assert_allclose(b.sum(axis=0), 1)
    np.testing.assert_allclose(b.sum(axis=1), 1)


def test_preservation_and_traffic_intervals(data):
    u, o, _ = data
    assert u.segment_id.nunique() == len(u) == 388
    assert len(o) == 724 and o.segment_id.nunique() == 310
    assert not o.duplicated([UNIT, "treatment_id"]).any()
    assert o[["Bel", "Pl", "U", "region"]].notna().all().all()
    q = pd.read_csv(OUT / "dedicated_verification_queue_78.csv")
    assert len(q) == 78 and set(q.segment_id) == set(u.segment_id) - set(o.segment_id)
    missing = u[u.traffic_interval_uncertain]
    assert len(missing) == 5 and missing.natural_traffic_veh_per_day.isna().all()
    assert missing.route_id.value_counts().to_dict() == {"G80_GUANGYUN": 4, "S51_YUNLUO": 1}
    for row in missing.itertuples():
        t = u.loc[u.route_id.eq(row.route_id), "natural_traffic_veh_per_day"]
        assert (row.traffic_lo, row.traffic_hi) == (t.min(), t.max())
    assert u.cluster_id.ne("").sum() == 79 and u.priced_cluster_id.nunique() - 1 == 29
    assert not u.cluster_has_bridge.any() and not u.cluster_has_unpriced.any()


def test_all_ranking_pools_and_thresholds(data):
    _, _, r = data
    assert set(r.scope) == {TIER, SAME, PURE, UNIFIED}
    assert len(r) == 3984 and not r.duplicated(["scope", "weight_regime", UNIT]).any()
    for (scope, _), g in r.groupby(["scope", "weight_regime"]):
        n = 164 if scope == SAME else 388
        assert len(g) == n and g.expected_mri.between(0, 100).all()
        if scope == SAME:
            assert g.traffic_year.eq(2025).all()
        if scope == TIER:
            assert g.loc[g.safety_recheck, "rank_p95"].max() <= 95
            assert g.loc[~g.safety_recheck, "rank_p05"].min() >= 96
        assert g.expected_rank.sum() == pytest.approx(n*(n+1)/2)
        np.testing.assert_allclose(g.holistic_acceptability, (n-g.expected_rank)/(n-1), atol=1e-13)
        for k in (20, 50, 100):
            p = g[f"p_top{k}"]
            assert p.sum() == pytest.approx(k)
            if k >= 50:
                labels = g[f"stability_top{k}"]
                assert (labels.eq(f"CERTAIN_TOP{k}") == p.ge(.9)).all()
                assert (labels.eq(f"CERTAIN_DEFER_TOP{k}") == p.le(.1)).all()
        central = g.filter(regex="^central_weight_")
        assert central[g.p_top50 == 0].isna().all().all()
        np.testing.assert_allclose(central[g.p_top50 > 0].sum(axis=1), 1)
    summary = json.loads((OUT / "smaa2_stability_summary.json").read_text())
    assert len(summary["correlations"]) == 12 and summary["samples"] == 10000


def test_selection_replay_and_indivisibility(data, frontier):
    _, o, _ = data
    lookup = o.set_index("option_id")
    sizes = o.groupby("package").segment_id.nunique()
    eps = pd.read_csv(OUT / "epistemic_pareto_frontier.csv")
    assert len(frontier) == 180 and len(eps) == 20
    assert eps.feasible.all() and (eps.mean_bel >= eps.epsilon - 1e-9).all()
    for _, row in pd.concat([frontier, eps]).iterrows():
        picked = lookup.loc[json.loads(row.selected_option_ids)]
        assert len(picked) == picked.segment_id.nunique() == row.n_units
        assert picked[COSTS[row.cost_regime]].sum() <= row.budget_yuan + 1e-6
        for key in (*COSTS.values(), *OBJECTIVES):
            assert picked[key].sum() == pytest.approx(row[key])
        assert picked.Bel.mean() == pytest.approx(row.mean_bel)
        for method in METHODS:
            assert picked.treatment_id.eq(method).mean() == pytest.approx(row["share_"+method])
        assert row.worst_case_overrun_yuan == pytest.approx(max(0, row.cost_hi-row.budget_yuan))
        if row.strategy == CORRIDOR:
            counts = picked.package.value_counts()
            assert (counts == sizes.loc[counts.index]).all()
    assert eps.groupby("budget_yuan")[RISK].nunique().eq(1).all()


@pytest.mark.parametrize("objective", OBJECTIVES)
def test_exact_robust_optima_by_independent_integer_dp(data, frontier, objective):
    _, o, _ = data
    # Independent 0/1 recurrence on exact integer cents after minimizing cost
    # for each fixed unit. GCD compression preserves all attainable totals.
    items = o.groupby(UNIT).agg(cost_hi=("cost_hi", "min"), package=("package", "first"),
                               value=(objective, "first"))
    for strategy, frame in [(MCKP, items), (CORRIDOR, items.groupby("package").sum())]:
        costs = np.rint(frame.cost_hi.to_numpy()*100).astype(int)
        step = np.gcd.reduce(costs)
        budgets = np.array(CFG["budget_grid_yuan"]) * 100 // step
        dp = np.zeros(budgets.max()+1)
        for cost, value in zip(costs // step, frame.value):
            np.maximum(dp[cost:], dp[:-cost]+value, out=dp[cost:])
        rows = frontier[(frontier.strategy == strategy) & (frontier.objective == objective)]
        assert rows.budget_yuan.tolist() == CFG["budget_grid_yuan"] and rows.cost_regime.eq(ROBUST).all()
        np.testing.assert_allclose(rows[objective], dp[budgets], rtol=1e-11)
        assert rows.mip_gap.max() < 1e-9
        if strategy == MCKP:
            benchmarks = frontier[frontier.objective == "benchmark"].groupby("budget_yuan")[objective]
            assert benchmarks.size().eq(3).all()
            assert (rows[objective].to_numpy()+1e-6 >= benchmarks.max().to_numpy()).all()


def test_bel_can_bind_and_empty_portfolios_are_excluded(data):
    _, o, _ = data
    group = o[o.Bel < .6].iloc[0].segment_id
    choices = o[o.segment_id.eq(group)]
    selected, _ = solve(choices, 40000, eps=.70)
    assert len(selected) == 1 and selected.Bel.min() >= .70
    empty, gap = solve(choices, 40000, eps=.99)
    assert empty.empty and gap is None


def test_metadata_and_zero_drift():
    expected = dict(is_reference_cost_only=True, not_causal_lift=True,
                    not_administrative_approval=True, knowledge_kind="decision_analysis")
    manifest = json.loads((OUT / "manifest.json").read_text())
    assert META == expected == manifest["metadata"]
    assert json.loads((OUT / "smaa2_stability_summary.json").read_text())["metadata"] == expected
    for name, digest in manifest["outputs_sha256"].items():
        assert sha256(OUT / name) == digest
        if name.endswith(".csv"):
            frame = pd.read_csv(OUT / name, usecols=list(expected))
            assert all(frame[key].eq(value).all() for key, value in expected.items())
    for name, digest in manifest["code_sha256"].items():
        assert sha256(ROOT / name) == digest
    assert verify_all_protected_manifests(ROOT)["all_intact"]
    assert verify_inputs()["inputs_sha256"] == manifest["inputs_sha256"]


def test_risk_curves_and_mix_replay(data, frontier):
    _, options, _ = data
    choices = options.set_index("option_id")
    risk = frontier[frontier.objective.eq(RISK)]
    robust = risk[risk.strategy.eq(MCKP)].set_index("budget_yuan")
    low = risk[risk.cost_regime.eq("optimistic_cost")].set_index("budget_yuan")
    corridor = risk[risk.strategy.eq(CORRIDOR)].set_index("budget_yuan")
    for budget, row in robust.iterrows():
        a = choices.loc[json.loads(low.loc[budget, "selected_option_ids"])].set_index(UNIT)
        b = choices.loc[json.loads(row.selected_option_ids)].set_index(UNIT)
        common = a.index.intersection(b.index)
        flips = (a.loc[common, "treatment_id"] != b.loc[common, "treatment_id"]).mean()
        assert row.treatment_mix_flip_rate == pytest.approx(flips)
        package = corridor.loc[budget]
        assert package.risk_delta_pct == pytest.approx(100 * (package[RISK]/row[RISK]-1))
        assert package.isolated_100m_reduction_pct == pytest.approx(100 * (1-package.isolated_100m/row.isolated_100m))
    returns = np.diff(robust[RISK]) * 1e6 / np.diff(robust.index)
    np.testing.assert_allclose(robust.marginal_per_million.iloc[1:], returns, atol=1e-8)
    assert robust.knee_budget_yuan.eq(robust.kneedle_distance.idxmax()).all()
    assert robust.on_budget_frontier.tolist() == [True] + list(returns > 1e-8)
