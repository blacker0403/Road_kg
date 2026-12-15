import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_2 import CFG, KEYS
from pavement_knowledge.prediction_v3_2.decay_model import fit_decay, retention
from pavement_knowledge.prediction_v3_2.evidence import as_of, build_evidence
from pavement_knowledge.prediction_v3_2.intervention_model import Treatment, build_registry, fit_treatments
from pavement_knowledge.prediction_v3_2.observation_model import GRID, Observation, anchor, forward_filter
from pavement_knowledge.prediction_v3_2.simulator import simulate
from pavement_knowledge.prediction_v3_2.validation import MAIN, predict_arm, query_at


@pytest.fixture(scope="module")
def fitted():
    p, l, _ = build_evidence()
    h = as_of(p, 2024)
    w, _, _ = retention(h, 2024)
    obs = Observation(anchor(h)["sigma"])
    decay = fit_decay(h, w[MAIN], 2024, obs)
    treatments = fit_treatments(build_registry(p, l), h)[0]
    return p, h, decay, obs, treatments


@pytest.mark.parametrize("family", ["normal", "student"])
def test_rounded_observation_conserves_mass_at_both_limits(family):
    law = Observation(2., family)
    y = np.arange(10001)[:, None]/100
    x = np.array([0., 85., 99.5, 100.])
    p = law.probability(y, x)
    np.testing.assert_allclose(p.sum(axis=0), 1., atol=1e-10)
    assert p[-1, -1] == 1. and p[-1, -2] > .1 and p[0, 0] > .5
    assert np.all(law.read(np.full(500, 100.), np.random.default_rng(77)) == 100)


def test_hurdle_and_single_inspection_external_unit(fitted):
    _, h, m, obs, _ = fitted
    q = pd.DataFrame(dict(route_id=["external"], segment_id=["external-1"], as_of_year=[2025],
                          pci_standard_t=[92.3], tau_crit=[85.], input_mode=["pci_fallback"]))
    mass, n, resets = forward_filter(q, h, m, obs)
    assert n[0] == 1 and resets[0] == 0 and abs((mass @ GRID)[0]-92.3) < .1
    mat = m.loss_kernel(GRID).toarray()
    np.testing.assert_allclose(mat.sum(axis=1), 1.)
    assert not np.triu(mat, 1).any() and 0 < m.hazard(100., 0) < 1
    assert m.hazard(100., 0) != m.hazard(99.9, 0)
    out = simulate(q, mass, m, obs)[0]
    assert out.x_mean.is_monotonic_decreasing and not any(c.startswith("pqi") for c in out)
    with pytest.raises(ValueError):
        simulate(q.assign(traffic_year=2026), mass, m, obs)


def test_online_gate_does_not_double_count_adjacent_years(fitted):
    _, h, m, obs, _ = fitted
    q = query_at(2024).iloc[:1]
    hist = h[h.segment_id.eq(q.segment_id.iloc[0])].copy()
    hist["online_lane_ids"] = ["", "same", "same", ""]
    hist["suspected_routine_patch"] = False
    hist["conflict_year"] = np.nan
    _, steps, gates = forward_filter(q, hist, m, obs)
    assert steps[0] == 5 and gates[0] == 1


@pytest.mark.parametrize("timing", ["pre_inspection", "post_inspection"])
@pytest.mark.parametrize("method,assumption", [("TRT_NOVACHIP", None), ("TRT_NOVACHIP", .6),
                                              (CFG["policy_method"], None)])
def test_crn_by_path_and_by_quantile(fitted, timing, method, assumption):
    p, _, m, obs, tr = fitted
    q = query_at(2025).query("pci_standard_t < 90").iloc[:2]
    post = forward_filter(q, as_of(p, 2025), m, obs)[0]
    req = Treatment(treatment_id=method, segment_id=q.segment_id.iloc[0], treatment_year=2027,
                    timing=timing, user_assumption=assumption)
    ref, alt, receipts, checks, samples = simulate(q, post, m, obs, requests=[req], treatment_model=tr, paths=True)
    assert checks["x_rises"] == checks["post_rises"] == checks["before_diff"] == 0
    assert checks["y_rises"] > 0
    before = ref.target_year < req.effective_year
    pd.testing.assert_frame_equal(ref[before], alt[before])
    if method == "TRT_NOVACHIP" and assumption is None:
        pd.testing.assert_frame_equal(ref, alt)
        assert receipts[0]["point_estimate"] is None
    else:
        assert alt.x_mean[~before].iloc[0] > ref.x_mean[~before].iloc[0]
    for year, (x, y, xt, yt) in enumerate(samples, 2026):
        np.testing.assert_array_equal(x[1], xt[1])
        if year < req.effective_year:
            np.testing.assert_array_equal(x, xt)
            np.testing.assert_array_equal(y, yt)
        if year > req.effective_year:
            assert (xt <= previous).all()
        previous = xt
    one = simulate(q.iloc[:1], post[:1], m, obs)[0]
    pd.testing.assert_frame_equal(one, ref[ref.segment_id.eq(req.segment_id)].reset_index(drop=True))


def test_future_mutation_leaves_earlier_predictions_bit_identical(fitted):
    p, _, _, _, _ = fitted
    altered = p.copy()
    future = altered.after_eval_year.gt(2023)
    for col in ["target_pci_standard_t1", "target_delta_pci_standard", "trans_crack_m_t1",
                "trans_patch_m_t1", "neighbor_mean_delta", "first_lane_year"]:
        altered.loc[future, col] = 0
    altered.loc[future, "suspected_routine_patch"] = True
    altered.loc[future, "online_lane_ids"] = "future"
    altered.loc[altered.as_of_year.gt(2023), "heavy_vehicle_veh_per_day"] = 123456.
    q = query_at(2023).iloc[::151]

    def replay(panel):
        rows = as_of(panel, 2023)
        weights, _, _ = retention(rows, 2023)
        law = Observation(anchor(rows)["sigma"])
        _, result = predict_arm(q, rows, weights[MAIN], law, horizon=2)
        return result[0]

    pd.testing.assert_frame_equal(replay(p), replay(altered), check_exact=True)
    with pytest.raises(ValueError):
        fit_decay(p, np.ones(len(p)), 2024, None)


def test_constrained_exposure_and_unseen_route_intercept(fitted):
    _, h, m, _, _ = fitted
    assert (m.coefficients[-2:] >= 0).all()
    assert set(m.route_effects) == set(h.route_id.unique())
    q = pd.DataFrame({"route_id": ["held-out"], "service_age_years": [m.medians[0]],
                      "heavy_vehicle_veh_per_day": [m.medians[1]]})
    np.testing.assert_allclose(m.exposure(q), np.mean(list(m.route_effects.values())))
    assert m.exposure(q, 4, .05)[0] >= m.exposure(q, 4, .03)[0] >= m.exposure(q, 4, 0.)[0]


def test_traffic_paths_stay_ordered_across_loss_band_crossings(fitted):
    p, _, m, obs, tr = fitted
    q = query_at(2025).iloc[::97].reset_index(drop=True)
    post = forward_filter(q, as_of(p, 2025), m, obs)[0]
    req = Treatment(treatment_id="TRT_NOVACHIP", segment_id=q.segment_id.iloc[0],
                    treatment_year=2027, timing="pre_inspection")
    paths = [simulate(q, post, m, obs, scenario, requests=[req], treatment_model=tr, paths=True)[-1]
             for scenario in ("baseline", "medium", "high")]
    for base, medium, high in zip(*paths, strict=True):
        for b, mid, hi in zip(base, medium, high, strict=True):
            assert (hi <= mid).all() and (mid <= b).all()
    assert (paths[2][-1][0] < paths[0][-1][0]).any()
