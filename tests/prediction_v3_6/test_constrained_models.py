from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
import torch

from pavement_knowledge.prediction_v3_6 import constrained_models as cm
from pavement_knowledge.prediction_v3_6._shared import CORE, KEY, ds
from pavement_knowledge.prediction_v3_6.api import (
    ForecastRequest,
    inspect_project,
    natural_paths_for_planning,
    run_unified_forecast,
)
from pavement_knowledge.prediction_v3_6.contract import MEDIANS
from pavement_knowledge.prediction_v3_6.profile import build_vintage


@pytest.mark.parametrize("engine", ["B3", "B4", "Ensemble(B3-H,B4-H)"])
def test_t09_nonpositive_medians_and_upper_freedom(panel, engine):
    f = panel(cycles=1)
    f.loc[f.evaluation_year.eq(2021), CORE + ["pqi"]] += 1.3
    v = build_vintage(f, 2021)
    raw, _, _ = cm.fit_hard_tabular(
        v.pairs, v.origin_roster, engine, observed_pairs=v.pairs
    )
    now = v.origin_roster[CORE + ["pqi"]].to_numpy(float)
    delta = raw[MEDIANS].to_numpy() - now
    assert np.isfinite(delta).all() and (delta > 0).mean(axis=0).max() == 0
    assert (raw.pci_q90 > now[:, 0]).any()
    assert raw.p_deg.eq(0).all()


def test_t10_objective_gradient_positive_curvature_and_ensemble(panel):
    f = np.array([-50.0, -3.0, 0.0, 7.0])
    y = np.array([0.0, 0.5, -1.0, -3.0])
    _, g, h = cm.derivatives(f, y, "H")
    numeric = (
        cm.derivatives(f + 1e-5, y, "H")[0] - cm.derivatives(f - 1e-5, y, "H")[0]
    ) / 2e-5
    np.testing.assert_allclose(g, numeric, atol=1e-8)
    assert (h >= 1e-3).all()
    v = build_vintage(panel(cycles=1), 2021)
    a, b, e = [
        cm.fit_hard_tabular(v.pairs, v.origin_roster, engine)
        for engine in ("B3", "B4", "Ensemble(B3-H,B4-H)")
    ]
    for i in range(3):
        for k in ["pqi_q10_raw", "pqi_q50", "pqi_q90_raw", "p_deg"]:
            np.testing.assert_allclose(e[i][k], (a[i][k] + b[i][k]) / 2)
    assert e[0].p_deg.nunique() > 1


def test_t11_boundaries_and_pqi_clamp(panel):
    p = panel(cycles=1)
    p.loc[p.evaluation_year.eq(2021) & p.segment_id.lt(3), "pci_standard"] = [
        0.0,
        30.0,
        100.0,
    ]
    p.loc[p.evaluation_year.eq(2021) & p.segment_id.eq(4), "pqi"] = 20.0
    result = run_unified_forecast(ForecastRequest(p, 2021, 3))
    assert result.annual.pci_q50.iloc[0] == 0
    assert result.annual.pci_q50.iloc[1] <= 30
    assert result.annual.pci_q50.iloc[2] <= 100
    assert result.annual.pqi_q50.iloc[4] <= 20
    assert result.annual.pqi_reconciliation_gap.iloc[4] > 0
    assert result.paths[MEDIANS].min().min() >= 0
    assert result.paths[MEDIANS].max().max() <= 100


def test_t21_zero_mass_excluded_before_scaling_and_risk_training(panel):
    v = build_vintage(panel(cycles=1), 2021)
    g = v.pairs.copy()
    g.loc[g.segment_id.lt(12), "natural_weight"] = 0
    raw = cm.fit_hard_tabular(g, v.origin_roster)[0]
    g.loc[g.segment_id.lt(12), ["d_pci_standard", "rqi", "pavement_age", "z_deg"]] = 999
    after = cm.fit_hard_tabular(g, v.origin_roster)[0]
    pd.testing.assert_frame_equal(raw, after, check_exact=True)
    with pytest.raises(ValueError, match="future label"):
        cm.fit_hard_tabular(g.assign(end_year=2022), v.origin_roster)


def test_t22_roster_retention_exclusions_and_read_only_planning(panel, tmp_path):
    p = panel(cycles=1)
    p.attrs["events"] = tuple(
        (i, "R0", 2020, "batch", "unknown", True, 2021) for i in range(15)
    )
    p.loc[p.evaluation_year.eq(2021) & p.segment_id.eq(2), "pci_standard"] = np.nan
    req = ForecastRequest(p, 2021, 3, cache_dir=tmp_path / "fresh", exclusions=("b2",))
    profile, route = inspect_project(req)
    assert 100 <= profile.natural_pairs < 145 and route.model == "TwoStage(B4-H)"
    paths = natural_paths_for_planning(req)
    assert not req.cache_dir.exists()
    assert len(paths) == 480 and paths.groupby(KEY).size().eq(3).all()
    assert not {"pqi_q10", "pqi_q10_obs", "pqi_q90_nat", "treatment"} & set(paths)
    result = run_unified_forecast(req)
    assert set(result.annual.segment_id) == set(range(160))
    assert result.annual.loc[result.annual.segment_id.eq(2), "pci_q50"].isna().all()
    warm = run_unified_forecast(replace(req, cache_read_only=True))
    pd.testing.assert_frame_equal(paths, warm.paths)
    pd.testing.assert_frame_equal(result.annual, warm.annual)
    assert warm.audit == result.audit
    for level in ("L1", "L2", "L3"):
        assert list((req.cache_dir / "prediction_v3_6" / level).glob("*.zip"))


def test_t23_independent_conditional_n2(panel):
    # Distinct, explicitly labelled C2 cohort. Exercise real N2 with a short test fit.
    v = build_vintage(panel(cycles=1), 2021)
    action = next(iter(ds.FAMILY))
    g = v.pairs.copy()
    g.loc[g.segment_id.lt(40), ["data_subclass", "raw_measure_name"]] = [ds.C2, action]
    g.loc[g.segment_id.lt(40), ["natural_weight", "maint_weight"]] = [0.0, 1.0]
    no_support = cm.fit_conditional_head(g.iloc[:29], v.origin_roster, v.panel, action)
    assert no_support.empty
    before = cm.fit_hard_tabular(g, v.origin_roster)[0]
    initial = torch.random.get_rng_state()
    cond = cm.fit_conditional_head(
        g, v.origin_roster, v.panel, action, seeds=(42,), epochs=1
    )
    assert torch.equal(initial, torch.random.get_rng_state())
    assert len(cond) == len(v.origin_roster) and cond.scenario_only.all()
    assert cond.treatment.eq(action).all() and cond.model.eq("N2").all()
    after = cm.fit_hard_tabular(g, v.origin_roster)[0]
    pd.testing.assert_frame_equal(before, after, check_exact=True)


def test_t22_high_jump_side_by_side_has_independent_intervals(panel):
    f = panel(cycles=1)
    f.loc[f.evaluation_year.eq(2021), CORE + ["pqi"]] += 1.6
    out = run_unified_forecast(ForecastRequest(f, 2021))
    assert "non_stationary_jump_warning" in out.audit.warnings
    ref = out.comparators.loc[out.comparators.model.eq("B1_persistence")]
    assert len(ref) == len(out.annual)
    for frame in (out.annual, ref):
        assert frame.pqi_q10.equals(frame.pqi_q10_obs) and frame.pqi_q90.equals(
            frame.pqi_q90_obs
        )
        assert (
            frame[["pqi_q10_obs", "pqi_q90_obs", "pqi_q10_nat", "pqi_q90_nat"]]
            .notna()
            .all()
            .all()
        )


def test_t08_real_rich_panel_switches_between_a_b1_and_twostage(panel):
    p = panel(routes=3).assign(
        traffic_year=2020,
        traffic_available_year=2020,
        natural_traffic_veh_per_day=1000.0,
    )
    p.attrs["events"] = ((0, "R0", 2020, "T", "1cm超级微表", False, 2020),)
    request = ForecastRequest(p, 2022)
    rich = run_unified_forecast(request)
    assert (rich.audit.model, rich.audit.feature) == ("B4-F1-H", "F1")
    sparse = run_unified_forecast(
        replace(request, panel=p.drop(columns="traffic_available_year"))
    )
    assert sparse.audit.model == "Ensemble(B3-H,B4-H)"
    multi = run_unified_forecast(replace(request, horizon=2))
    assert multi.audit.model == "TwoStage(B4-H)" and multi.audit.feature == "F0"
    assert multi.annual.model.eq("B4-H").all()
    np.testing.assert_allclose(
        multi.annual[MEDIANS], multi.paths.query("horizon==1")[MEDIANS]
    )


def test_t21_unsupported_maintenance_keeps_natural_head_identical(panel):
    req = ForecastRequest(panel(cycles=1), 2021, 2)
    natural = run_unified_forecast(req)
    scenario = run_unified_forecast(replace(req, treatment="unknown"))
    assert (
        scenario.conditional.empty
        and "conditional_support_unavailable" in scenario.audit.warnings
    )
    pd.testing.assert_frame_equal(natural.paths[MEDIANS], scenario.paths[MEDIANS])
