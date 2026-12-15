from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v2.models_v2 import ALIGNED, STAGES, PCI, INDICES, SUBINDICES
from pavement_knowledge.prediction_v3 import CFG, DATA_V2, verify_inputs
from pavement_knowledge.prediction_v3.asymmetric_cqr import AsymmetricJointCQR, EmpiricalCDF, weighted_quantile, MODES
from pavement_knowledge.prediction_v3.evaluation_v3 import (
    align_v2, downside_upside_miss_rates, equal_width_coverage_curve, historical_selection, interval_metrics,
    pinball_loss, quantile_crps, split_history, winkler_score,
)
from pavement_knowledge.prediction_v3.three_state_model import (
    ZeroInflatedThreeStateModel, mixture_quantiles, mixture_cdf_left, probabilities, qname,
)


def test_manifest_integrity():
    assert verify_inputs()["protected"]["all_intact"]


@pytest.fixture(scope="module")
def history():
    return pd.read_parquet(DATA_V2/"asphalt_panel_v2.parquet", filters=[("after_eval_year", "<=", 2024)])


@pytest.mark.parametrize("year", CFG["origins"])
def test_disjoint_causal_partitions(history, year):
    parts = split_history(history, year)
    assert all(p.after_eval_year.max() <= year for p in parts)
    for j, p in enumerate(parts):
        for other in parts[:j]:
            assert set(p.spatial_block_id).isdisjoint(other.spatial_block_id)


def test_invalid_block_and_model_selection(history):
    rows = history.head(300).copy()
    rows["spatial_block_id"] = "same"
    with pytest.raises(AssertionError):
        split_history(rows, 2022)
    with pytest.raises(AssertionError):
        historical_selection([dict(as_of_year=y) for y in CFG["origins"]], "anything")


def test_boundary_atom_inverse_and_strict_cdf():
    base = np.array([100., 90., 89., 91.])
    p = probabilities(np.zeros((4, 3)), base, .8)
    assert p[0, 2] == 0
    np.testing.assert_allclose(p.sum(axis=1), 1.)
    p[0] = [.3, .7, 0]
    magnitude = np.full((4, 9), 1.)
    grid = np.array([.01, .10, .30, .5, .8, .99])
    q = mixture_quantiles(base, p, magnitude, magnitude, grid)
    assert (np.diff(q) >= 0).all()
    np.testing.assert_array_equal(q[:, 3], base)
    # At 90 the zero atom is excluded. At 89, the atom at gain=1 is also excluded.
    np.testing.assert_allclose(mixture_cdf_left(base, p, magnitude, magnitude), [0., 1/3, .7, 0.])
    assert q[0, 2] == 100


def test_exact_weighted_quantiles():
    # Isolate the rank calculation from the production minimum mass.
    assert weighted_quantile([7, 1, 4], [.5, 1., .5], .5, min_neff=0) == 4
    assert weighted_quantile([7, 1, 4], [.5, 1., .5], .2, min_neff=0) is None
    assert weighted_quantile(np.arange(9), np.ones(9), .1, min_neff=0) == 8
    assert weighted_quantile([2, -1, -2], [1, 1, 1], .5, min_neff=0) == -1
    assert weighted_quantile(np.arange(25), np.ones(25), .02) is None


def test_decayed_child_falls_back_to_finite_parent():
    assert weighted_quantile(np.arange(25), .25*np.ones(25), .2) is None
    assert weighted_quantile(np.arange(25), np.r_[50., np.ones(24)], .2) is None
    cal = AsymmetricJointCQR(SimpleNamespace(used_blocks=set()), gamma=.5)
    cal.year, cal.cuts = 2024, {"pci_fallback": [1, 2]}
    cal.cdfs = {i: EmpiricalCDF([0., 1.]) for i in SUBINDICES}
    risk = np.repeat([0., 1.5, 3.], [25, 79, 80])
    origin = np.where(risk == 0, 2021, 2023)
    scores = pd.DataFrame(dict(mode="pci_fallback", risk=risk, baseline_tier=1, as_of_year=origin,
                               after_eval_year=origin+1, partition="interval", spatial_block_id="held",
                               panel_row_id=np.arange(len(risk)), pci_standard=np.where(risk == 0, 9., 1.)))
    scores[list(INDICES[1:])] = np.nan
    cal.calibrate(scores, "forward_nexcp_weighted")
    key = ("pci_fallback",)
    assert (PCI, key+("low",)) not in cal.radii
    assert cal.radii[PCI, key][0] == 1.
    assert (PCI, key+("mid", 1)) not in cal.radii
    assert (PCI, key+("mid",)) in cal.radii
    assert (PCI, key+("high", 1)) in cal.radii


@pytest.mark.parametrize("scores", [[0.]*50, [-2., 0., 0., 0., 7.], [1., 2., 3.]])
def test_empirical_cdf_invertible_with_ties_and_tails(scores):
    cdf = EmpiricalCDF(scores)
    u = np.r_[1e-8, np.linspace(.001, .999, 200), 1-1e-8]
    x = cdf.inverse(u)
    assert np.isfinite(x).all() and (np.diff(x) > 0).all()
    np.testing.assert_allclose(cdf.cdf(x), u, atol=1e-12)
    np.testing.assert_allclose(cdf.inverse(cdf.cdf(scores)), scores)
    assert cdf.cdf(np.median(scores)) == pytest.approx(.5)


def test_joint_calibration_takes_max_after_transform_and_inverts_per_indicator():
    cal = AsymmetricJointCQR(SimpleNamespace(used_blocks=set()), min_neff=1)
    cal.year, cal.cuts = 2024, {"full_5": [1, 2]}
    ranks = np.arange(1., 10.)
    scales = dict(zip(SUBINDICES, [1., 10., 2., .01, 5.]))
    cal.cdfs = {i: EmpiricalCDF(ranks*scale) for i, scale in scales.items()}
    scores = pd.DataFrame(dict(mode="full_5", risk=0., baseline_tier=2, as_of_year=2023, after_eval_year=2024,
                               partition="interval", spatial_block_id="held", panel_row_id=ranks, pqi=ranks))
    for i, scale in scales.items():
        scores[i] = (ranks[::-1] if i == "rqi" else ranks)*scale
    cal.calibrate(scores, "forward_pooled")
    # Marginal rank 8. Opposite rankings give joint ranks 5,6,6,7,7,8,8,9,9.
    assert cal.radii[PCI, ("full_5",)][0] == 8.
    u = cal.radii["joint_5", ("full_5",)][0]
    assert u == pytest.approx(8.5/9)
    for i, scale in scales.items():
        assert cal.cdfs[i].inverse(u) == pytest.approx(9*scale)


def test_one_sided_q20_and_indicator_floors():
    cal = AsymmetricJointCQR(None, alpha_lo=.08, alpha_hi=.12)
    rows, point = {}, {}
    for i in INDICES:
        rows[i+"_t"] = [100., 99.]
        rows[f"target_{i}_t1"] = [100., 88.]
        for tau, value in [(.08, 90.), (.2, 94.), (.5, 98.), (.88, 99.)]:
            point[qname(i, tau)] = [100., 100.] if i == "pbi" else [value, value]
    point["pci_standard_p_recover"] = [0., 0.]
    rows, point = pd.DataFrame(rows), pd.DataFrame(point)
    lo, hi, minus, plus, boundary = cal.raw(rows, point)
    np.testing.assert_array_equal(lo[:, 0], [94., 90.])
    np.testing.assert_array_equal(hi[:, 0], [100., 99.])
    np.testing.assert_array_equal(minus[:, 0], [4., 8.])
    assert boundary.sum() == 1 and boundary[0, 0]
    assert (minus[:, 3] == .02).all() and (plus[:, 3] == .02).all()
    errors = cal.errors(rows, point)
    np.testing.assert_allclose(errors[:, 0], [-1.5, .25])
    assert errors[0, 1] == 1.  # Continuous RQI retains its upper term at a baseline of 100.


def test_scores():
    y = np.array([1., 4., 8.])
    np.testing.assert_allclose(winkler_score(y, 2, 6), [14, 4, 24])
    np.testing.assert_allclose(pinball_loss(y, 4, .1), [2.7, 0, .4])
    np.testing.assert_allclose(quantile_crps(y, np.full((3, 3), 4.), [.1, .5, .9]), abs(y-4))
    assert downside_upside_miss_rates(y, 2, 6) == (1/3, 1/3)


def test_id_alignment_requires_same_population():
    rows = pd.DataFrame(dict(panel_row_id=[2, 1], target_pci_standard_t1=[93., 94.]))
    v2 = rows.iloc[::-1].assign(model="v2")
    assert align_v2(rows, v2, "v2").target_pci_standard_t1.tolist() == [93., 94.]
    with pytest.raises(AssertionError):
        align_v2(rows, v2.head(1), "v2")


def test_model_intervals_censoring_and_mask(history):
    fit, prob, interval = split_history(history, 2022)
    cfg = dict(CFG, catboost=dict(CFG["catboost"], iterations=3))
    model = ZeroInflatedThreeStateModel(STAGES[ALIGNED], cfg).fit(fit, prob)
    score = history[history.as_of_year == 2022].iloc[::9]
    pred = model.predict(score)
    full = score.input_mode.eq("full_5")
    assert full.any() and (~full).any()
    capped = score.pci_standard_t == 100
    assert capped.any() and pred.loc[capped, "pci_standard_p_recover"].eq(0).all()
    atom = (pred.pci_standard_p_degrade < .5) & (pred.pci_standard_p_recover < .5)
    assert atom.any()
    np.testing.assert_array_equal(pred.pci_standard_median_forecast[atom], score.pci_standard_t[atom])
    for i in INDICES:
        grid = pred[[qname(i, t) for t in CFG["quantile_grid"]]]
        assert (np.diff(grid[full], axis=1) >= -1e-12).all()
        if i != PCI:
            assert grid[~full].isna().all().all()
    assert pred.loc[~full, "pqi_risk_status"].eq("unavailable_pci_only").all()
    cal = AsymmetricJointCQR(model, alpha_lo=.08, alpha_hi=.12).fit_bins(prob, 2022)
    with pytest.raises(AssertionError):
        cal.fit_bins(prob, 2021)
    with pytest.raises(AssertionError):
        cal.fit_bins(prob.assign(spatial_block_id=fit.spatial_block_id.iloc[0]), 2022)
    with pytest.raises(AssertionError):
        cal.scores(prob)
    scores = cal.scores(interval)
    with pytest.raises(AssertionError):
        cal.calibrate(scores.assign(after_eval_year=2023), MODES[-1])
    for mode in MODES:
        bounds = cal.calibrate(scores, mode).predict(score, pred)
        assert bounds.loc[capped, "pci_standard_conformal_hi"].eq(100.).all()
        assert bounds.loc[full & capped, "pci_standard_joint_hi"].eq(100.).all()
        assert bounds.loc[~full, "pci_standard_joint_hi"].isna().all()
        for name in (*INDICES, "joint_5"):
            valid = bounds[name+"_depth"].notna()
            minimum = np.where(bounds.loc[valid, name+"_depth"] == 3, 80, 25)
            assert (bounds.loc[valid, name+"_neff"] >= minimum).all()
            assert (bounds.loc[valid, name+"_weight_sum"] >= minimum).all()
        for i in SUBINDICES:
            np.testing.assert_allclose(cal.cdfs[i].cdf(bounds.loc[full, i+"_joint_radius"]),
                                       bounds.loc[full, "joint_5_u_star"], atol=1e-12)
        for lo in bounds.filter(regex="_lo$"):
            hi = lo[:-2]+"hi"
            use = np.ones(len(score), bool) if lo == "pci_standard_conformal_lo" else full
            assert (bounds[lo][use] <= bounds[hi][use]).all()
            assert bounds[hi][use].le(100).all() and bounds[lo][use].ge(0).all()
            if lo != "pci_standard_conformal_lo":
                assert bounds.loc[~full, [lo, hi]].isna().all().all()


def test_equal_width_preserves_boundary_mass():
    rows = pd.DataFrame(dict(eval_target_full_5=[True, False], input_mode=["full_5", "pci_fallback"]))
    pred = pd.DataFrame(index=rows.index)
    for i in INDICES:
        rows[f"target_{i}_t1"] = 100.
        for kind in ("conformal", "joint"):
            pred[f"{i}_{kind}_lo"] = 95.
            pred[f"{i}_{kind}_hi"] = 100.
    curve = equal_width_coverage_curve(rows, {"v3": pred}, "v3")
    assert len(curve) == 21
    assert all(row["coverage"] == 1 and abs(row["width"]-row["target_width"]) < 1e-6 for row in curve)


def test_historical_selection_joint_grid_and_no_eligible_fallback():
    models = ["ThreeState-K1", "ThreeState-K1+K2abcd"]
    records = []
    for name in models:
        for split in CFG["alpha_splits"]:
            for gamma in [1., *CFG["gammas"]]:
                pooled = gamma == 1.
                for year in (2022, 2023):
                    for mode, label in [("full_5", "joint_5"), ("pci_fallback", PCI)]:
                        records.append(dict(model=name, as_of_year=year, mode=mode, indicator=label, gamma=gamma,
                                            calibration="forward_pooled" if pooled else "forward_nexcp_weighted",
                                            alpha_split=split, coverage=(.80 if year == 2022 else .76) if pooled else .77,
                                            winkler=2. if pooled else 1.))
    frame = pd.DataFrame(records)
    best = (frame.model == models[0]) & (frame.alpha_split == "downside_priority") & (frame.gamma == 1.)
    frame.loc[best, "winkler"] = 1.5
    ranking = historical_selection(frame, models)
    assert len(ranking) == 16 and ranking.eligible.sum() == 4
    winner = ranking.iloc[0]
    assert (winner.model, winner.calibration, winner.alpha_split) == (models[0], "forward_pooled", "downside_priority")
    frame["coverage"] -= .1
    frame.loc[frame.gamma == .7, "coverage"] = .77
    assert historical_selection(frame, models).iloc[0].gamma == .7
    with pytest.raises(AssertionError):
        historical_selection(frame.iloc[1:], models)


def test_tail_metrics_apply_one_pci_mask_to_entire_joint_region():
    rows = pd.DataFrame(dict(input_mode=["full_5", "full_5", "pci_fallback", "pci_fallback"],
                             eval_target_full_5=[True, True, False, False], pci_standard_t=[91., 90., 89., 94.]))
    pred = pd.DataFrame(index=rows.index)
    for i in INDICES:
        rows[f"target_{i}_t1"] = [89., 90., 88., 91.]
        for kind in ("conformal", "joint"):
            pred[f"{i}_{kind}_lo"] = 89.
            pred[f"{i}_{kind}_hi"] = 92.
    pred.loc[0, "sri_joint_lo"] = 90.
    records = interval_metrics(rows, pred)
    joint = next(row for row in records if row["indicator"] == "joint_5")
    fallback = next(row for row in records if row["mode"] == "pci_fallback")
    assert joint["low_n"] == joint["jump_n"] == fallback["low_n"] == fallback["jump_n"] == 1
    assert joint["coverage_pci_lt90"] == joint["coverage_abs_delta_ge2"] == 0.
    assert fallback["coverage_pci_lt90"] == 0. and fallback["coverage_abs_delta_ge2"] == 1.
