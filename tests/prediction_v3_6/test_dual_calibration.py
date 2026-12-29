import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_6 import constrained_models as cm
from pavement_knowledge.prediction_v3_6 import dual_calibration as dc
from pavement_knowledge.prediction_v3_6._shared import FIVE
from pavement_knowledge.prediction_v3_6.api import ForecastRequest, run_unified_forecast
from pavement_knowledge.prediction_v3_6.profile import build_vintage


def test_t24_shift_order_negative_and_fallback_boundary():
    x = np.arange(20.0) - 30
    assert dc.compute_conformal_shifts(x, -x) == (-12.0, 29.0, 20)
    assert dc.compute_conformal_shifts([np.nan, 1, 2], [1, 2, np.nan]) == (1.0, 2.0, 1)
    assert dc.compute_conformal_shifts([], []) == (0.0, 0.0, 0)
    for n in [9, 10]:
        nat, obs, fallback = dc.dual_shifts(x, -x, np.ones(n), np.zeros(n))
        assert fallback == (n == 9)
        assert obs[2] == n and (obs[:2] == nat[:2]) == fallback


def test_t25_dual_track_independence_and_anchor():
    raw = pd.DataFrame(
        {
            "pqi_q10_raw": [80.0, 91.0],
            "pqi_q50": [90.0, 90.0],
            "pqi_q90_raw": [95.0, 89.0],
            "p_pqi_le90": [0.2, 0.7],
        }
    )
    a = dc.apply_dual_cqr(raw, (1, 2, 20), (3, 4, 10))
    b = dc.apply_dual_cqr(raw, (1, 2, 20), (8, 9, 10))
    c = dc.apply_dual_cqr(raw, (5, 6, 20), (3, 4, 10))
    assert a.pqi_q10_nat.equals(b.pqi_q10_nat) and not a.pqi_q10_obs.equals(
        b.pqi_q10_obs
    )
    assert a.pqi_q90_obs.equals(c.pqi_q90_obs) and not a.pqi_q90_nat.equals(
        c.pqi_q90_nat
    )
    assert a.pqi_q10.equals(a.pqi_q10_obs) and a.pqi_q90.equals(a.pqi_q90_obs)
    assert a.p_pqi_le90.equals(raw.p_pqi_le90) and not a.probability_calibrated.any()
    small = dc.apply_dual_cqr(raw, (-20, -20, 30), (10, 10, 9))
    assert (
        small.attrs["obs_fallback_to_nat"]
        and small.pqi_q10.eq(90).all()
        and small.pqi_q90.eq(90).all()
    )


def test_t26_prequential_only_mature_preceding_labels(panel):
    p = panel()
    v = build_vintage(p, 2021)
    raw = cm.fit_hard_tabular(v.pairs, v.origin_roster)[0]
    a, b, c, d, years = dc.collect_prequential_residuals([(2021, raw)], p, 2022)
    assert years == [2022] and len(a) == len(b) == len(c) == len(d) == 160
    with pytest.raises(ValueError, match="future"):
        dc.collect_prequential_residuals([(2022, raw)], p, 2022)
    with pytest.raises(ValueError, match="future"):
        dc.collect_prequential_residuals([(2021, raw)], p, 2021)
    p.loc[p.evaluation_year.eq(2022), "pqi"] = 0
    v2 = build_vintage(p, 2021)
    pd.testing.assert_frame_equal(
        raw, cm.fit_hard_tabular(v2.pairs, v2.origin_roster)[0]
    )


def test_t27_donor_inner_holdout(panel, monkeypatch):
    p = panel(180, routes=3)
    observed = []
    fit = cm.fit_hard_tabular

    def spy(g, cur, *args, **kwargs):
        assert set(g.route_id).isdisjoint(cur.route_id)
        assert g.end_year.max() <= cur.evaluation_year.min() < 2022
        observed.extend(cur.route_id.unique())
        return fit(g, cur, *args, **kwargs)

    monkeypatch.setattr(cm, "fit_hard_tabular", spy)
    *errors, years = dc.collect_donor_loro_cross_year_residuals(
        p, 2022, held_routes=("elsewhere",)
    )
    assert sorted(observed) == ["R0", "R1", "R2"]
    assert years == [2022] and all(len(e) == 180 for e in errors)
    with pytest.raises(ValueError, match="held route"):
        dc.collect_donor_loro_cross_year_residuals(p, 2022, held_routes=("R1",))


def test_t29_pit_copula_spd_quantiles_and_determinism():
    q = np.array([79.0, 85.0, 96.0])
    np.testing.assert_allclose(dc.gaussian_quantile([0.1, 0.5, 0.9], q), q)
    np.testing.assert_allclose(dc.pit(q, q), [0.1, 0.5, 0.9])
    assert dc.pit(0, [0, 0, 0]) == dc.pit(100, [100, 100, 100]) == 0.5
    rng = np.random.default_rng(42)
    cal = pd.DataFrame({k + "_end": rng.normal(87, 3, 130) for k in FIVE + ["pqi"]})
    cal["pbi"] = 85.0
    values = np.tile(q, (130, 4, 1))
    a, b = [dc.fit_joint_distribution(cal, values) for _ in range(2)]
    assert a.u.shape == (2000, 5) and np.linalg.eigvalsh(a.corr).min() > 0
    np.testing.assert_allclose(a.u[:1000] + a.u[1000:], 1.0)
    draws = a.sample(values, cal.pbi.to_numpy())
    np.testing.assert_array_equal(draws, b.sample(values, cal.pbi.to_numpy()))
    assert (draws >= 0).all() and (draws <= 100).all() and (draws[:, 4] <= 1).all()


def test_t30_partial_components_are_bounded_not_filled(panel):
    x = panel(cycles=1)
    x.loc[(x.segment_id == 0) & (x.evaluation_year == 2021), ["sri", "pbi"]] = np.nan
    result = run_unified_forecast(ForecastRequest(x, 2021))
    first = result.annual.iloc[0]
    assert (
        np.isnan(first.pqi_q50)
        and np.isnan(first.p_pqi_le90)
        and np.isfinite(first.pci_q50)
    )
    assert first.pqi_bound_hi - first.pqi_bound_lo == pytest.approx(20.0)
    assert first.pqi_bound_lo == pytest.approx(
        0.35 * first.pci_q50 + 0.30 * first.rqi_q50 + 0.15 * first.rdi_q50
    )


def test_t27_skipping_unused_holdout_draws_preserves_prior_predictions(panel):
    v = build_vintage(panel(cycles=1), 2021)
    for engine in ("B4", "Ensemble(B3-H,B4-H)"):
        a, _, _ = cm.fit_hard_tabular(v.pairs, v.origin_roster, engine)
        b, _, _ = cm.fit_hard_tabular(
            v.pairs, v.origin_roster, engine, current_only=True
        )
        pd.testing.assert_frame_equal(a, b, check_exact=True)
