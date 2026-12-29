"""T12–T20. Regression probes for calibrated age curves and natural tails."""

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_6 import guarded_decay as decay

K = "pci_standard"
FIVE = [*decay.CORE, "pbi"]


def sample(n=80, a1=0.2):
    t = 1.0 + np.arange(n) % 8
    x = decay.alt.modified_s_age(t, 0.1, a1)
    y = decay.alt.modified_s_age(t + 1, 0.1, a1)
    pairs = pd.DataFrame(
        {
            "pavement_age": t,
            "route_id": "A",
            "segment_id": np.arange(n),
            "end_year": 2021,
            "natural_weight": 1.0,
        }
    )
    for k in FIVE:
        pairs[k], pairs[k + "_end"] = x, y
    cur = pairs[["segment_id", "route_id", *FIVE]].assign(
        pavement_age=t + 1,
        evaluation_year=2021,
        segment_length_m=100.0,
        spatial_block_1km_id=np.arange(n) // 10,
    )
    return pairs, cur


@pytest.mark.parametrize("ages", [[6], [6, 9], [6, 6.5, 7.99]])
def test_t12_reject_narrow_age_or_span(ages):
    pairs, cur = sample()
    pairs["pavement_age"] = np.resize(ages, len(pairs))
    pairs[K + "_end"] = pairs[K] - 0.4
    path, audit = decay.fit_guarded_modified_s(pairs, cur, K, 3)
    assert audit["guarded_fallback_reason"] == "narrow_age_support"
    assert audit["method"] == "Local_Markov"
    assert np.allclose(path, cur[K].to_numpy()[:, None] - 0.4 * np.arange(1, 4))


def test_t13_three_distinct_ages_span_exactly_two_and_bounded_slope():
    pairs, cur = sample(a1=0.6)
    pairs = pairs.loc[pairs.pavement_age <= 3]
    path, audit = decay.fit_guarded_modified_s(pairs, cur, K, 5)
    assert audit["unique_ages"] == 3 and audit["span"] == 2
    assert audit["method"] == "guarded_modified_s"
    assert 0 <= audit["params"]["a1"] <= 0.35
    assert audit["step_limit"] == 8
    assert np.all(np.diff(path, axis=1) <= 0)
    assert np.max(-np.diff(path, axis=1)) <= audit["step_limit"]


def test_t14_weighted_q95_reject_excessive_steps():
    pairs, cur = sample()
    # A large unweighted 10% minority has less than 5% effective mass.
    pairs[K + "_end"] = pairs[K] - 0.01
    pairs.loc[:7, K + "_end"] -= 6
    pairs.loc[:7, "natural_weight"] = 0.1
    _, audit = decay.fit_guarded_modified_s(pairs, cur, K, 3)
    assert audit["weighted_q95_obs_loss"] == pytest.approx(0.01)
    assert audit["step_limit"] == pytest.approx(0.03)
    assert audit["max_step_loss"] > audit["step_limit"]
    assert audit["guarded_fallback_reason"] == "excessive_step_loss"


def test_t15_constant_start_no_loss_and_zero_training_mass():
    pairs, cur = sample()
    path, audit = decay.fit_guarded_modified_s(
        pairs.assign(pci_standard=100.0), cur, K, 2
    )
    assert audit["guarded_fallback_reason"] == "constant_start"
    assert audit["method"] == "Local_Markov"
    for frame in (
        pairs.assign(pci_standard_end=pairs[K]),
        pairs.assign(natural_weight=0.0),
    ):
        path, audit = decay.fit_guarded_modified_s(frame, cur, K, 2)
        assert audit["method"] == "persistence"
        assert np.allclose(path, cur[K].to_numpy()[:, None])


@pytest.mark.parametrize(
    "n,declines,carry", [(32, 19, True), (41, 20, True), (32, 20, False)]
)
def test_t16_pbi_minimum_declines_and_median_rule(n, declines, carry):
    pairs, cur = sample(n)
    pairs.loc[declines:, "pbi_end"] = pairs.pbi
    path, audit = decay.fit_guarded_modified_s(pairs, cur, "pbi", 2)
    assert audit["declines"] == declines
    if carry:
        assert audit["guarded_fallback_reason"] == "sparse_pbi_declines"
        assert np.allclose(path, cur.pbi.to_numpy()[:, None])
    else:
        assert audit["method"] == "guarded_modified_s"
        assert np.all(path[:, 0] < cur.pbi)


def test_t17_eb_truncates_multiplier_and_rechecks_peak_before_use():
    pairs, cur = sample(4000)
    group = pairs.index < 160
    pairs.loc[group, "route_id"] = cur.loc[group, "route_id"] = "B"
    pairs.loc[group, K + "_end"] = pairs.loc[group, K] - 18
    drop, diag, _, mark = decay.strict_tail(pairs, cur, 5)
    fit = diag[K]["params"]
    raw = decay.Hierarchical_Modified_S(pairs, cur, K, fit, 5)
    t = cur.pavement_age.to_numpy()
    annual = decay.alt.modified_s_age(t, **fit) - decay.alt.modified_s_age(t + 1, **fit)
    multiplier = raw[:, 0] / annual
    assert multiplier.max() == pytest.approx(2.5)
    assert multiplier.min() >= 0.25
    reject = np.diff(raw, axis=1, prepend=0).max(axis=1) > diag[K]["step_limit"]
    assert diag[K]["hierarchy_rejected_rows"] == reject.sum() > 0
    assert np.allclose(drop[~reject, 0], raw[~reject])
    assert np.allclose(
        drop[reject, 0], cur.loc[reject, K].to_numpy()[:, None] - mark[reject, 0]
    )


@pytest.mark.parametrize("missing", [0.5, 1.0])
def test_t18_missing_age_uses_markov_for_those_rows_only(missing):
    pairs, cur = sample()
    ix = cur.index < len(cur) * missing
    cur.loc[ix, "pavement_age"] = np.nan
    pairs.loc[ix, "pavement_age"] = np.nan
    drop, diag, guard, mark = decay.strict_tail(pairs, cur, 3)
    assert drop.shape == (len(cur), 4, 3)
    assert guard.shape == (len(cur), 5, 3)
    assert np.allclose(guard[ix, :4], mark[ix])
    assert np.allclose(
        drop[ix], cur.loc[ix, decay.CORE].to_numpy()[:, :, None] - mark[ix]
    )
    assert diag[K]["missing_age"] == ix.sum()
    if missing == 0.5:
        assert diag[K]["method"] == "guarded_modified_s"
        assert diag[K]["missing_method"] == "Local_Markov"
    else:
        assert diag[K]["method"] == "Local_Markov"


def test_t19_two_stage_exact_anchor_increments_and_roster_order():
    from pavement_knowledge.prediction_v3_6.dual_calibration import point

    _, cur = sample()
    anchor = point(cur, cur[decay.CORE].to_numpy() - 0.5)
    tail = np.broadcast_to([1.0, 3.0, 6.0], (len(cur), 4, 3))
    path = decay.build_two_stage_path(anchor, tail, cur)
    assert path[0] is anchor
    for i, increment in enumerate((0.0, 2.0, 5.0)):
        for k in decay.NAMES[:4]:
            assert np.allclose(path[i][k + "_q50"], anchor[k + "_q50"] - increment)
        # The PBI component carries its 10% weight unchanged.
        assert np.allclose(path[i].pqi_q50, anchor.pqi_q50 - 0.9 * increment)
    with pytest.raises(ValueError, match="roster order"):
        decay.build_two_stage_path(anchor.iloc[::-1], tail, cur)
    with pytest.raises(ValueError, match="nondecreasing"):
        decay.build_two_stage_path(anchor, tail[:, :, ::-1], cur)


def test_t20_exclude_treatment_before_every_tail_statistic_and_reject_future_endpoint():
    pairs, cur = sample()
    treatment = pairs.assign(natural_weight=0.0, route_id="C", pavement_age=40)
    for k in FIVE:
        treatment[k + "_end"] = 0.0
    contaminated = pd.concat([pairs, treatment], ignore_index=True)
    clean = decay.strict_tail(pairs, cur, 3)
    actual = decay.strict_tail(contaminated, cur, 3)
    assert clean[1] == actual[1]
    for i in (0, 2, 3):
        assert np.array_equal(clean[i], actual[i])
    with pytest.raises(ValueError, match="endpoint"):
        decay.strict_tail(pairs.assign(end_year=2022), cur, 3)
    with pytest.raises(ValueError, match="natural_weight"):
        decay.strict_tail(pairs.drop(columns="natural_weight"), cur, 3)


def test_t20_workbench_start_alias_does_not_override_actual_endpoints():
    pairs, cur = sample()
    aliases = pairs.assign(
        pci_standard_t=pairs[K], service_age_years=pairs.pavement_age
    )
    expected = decay.strict_tail(pairs, cur, 3)
    actual = decay.strict_tail(aliases, cur, 3)
    np.testing.assert_allclose(actual[0], expected[0])
    assert actual[1][K]["n_age"] == len(pairs)
    assert np.all(actual[0][:, 0, 2] > actual[0][:, 0, 0])
