import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_1 import SUBINDICES
from pavement_knowledge.prediction_v3_1.copula_joint_pqi import CopulaPQI
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter
from pavement_knowledge.prediction_v3_1.three_state_tail_model import Marginal
from pavement_knowledge.prediction_v3_3 import regime_copula as rc
from pavement_knowledge.prediction_v3_3.engineering_metrics import preventive_window


@pytest.fixture()
def sample():
    n = 24
    data = pd.DataFrame(dict(route_id="A", segment_id=[str(i) for i in range(n)], as_of_year=2023,
                             start_stake_m=np.arange(n)*1000, partition="prob", has_alligator_crack=0.,
                             has_non_patch_distress=0., after_eval_year=2024))
    for j, i in enumerate(SUBINDICES):
        data[f"{i}_t"] = np.where(np.arange(n) < 12, 100., 94.) if j == 0 else 94.
        data[f"target_{i}_t1"] = np.where(np.arange(n) < 12, 85 + np.arange(n), 89 + (np.arange(n)+j) % 10)
    rows = PanelForecastAdapter().adapt(data)
    vals = np.tile([80., 90., 98.], (n, 1))
    margins = {i: Marginal(rows[i+"_t"].to_numpy(float), np.array([.1, .5, .9]), vals.mean(1), vals)
               for i in SUBINDICES}
    return rows, margins


def test_regime_is_pre_outcome_and_calibration_is_prob_only(sample):
    rows, margins = sample
    copula = rc.RegimeCopula(samples=100).fit(rows, margins, cutoff=2024)
    expected = CopulaPQI().fit(rows, margins, cutoff=2024)
    np.testing.assert_allclose(copula.corr["global"], expected.corr)
    assert [copula.diagnostics[r]["n"] for r in ("intact", "damaged")] == [12, 12]
    rows.loc[0, "has_non_patch_distress"] = 1.
    rows.loc[1, "has_non_patch_distress"] = np.nan
    assert rc.regimes(rows)[:3].tolist() == ["damaged", "unknown", "intact"]
    with pytest.raises(ValueError, match="Ineligible"):
        copula.fit(rows.assign(partition="fit"), margins, cutoff=2024)
    with pytest.raises(ValueError, match="Ineligible"):
        copula.fit(rows, margins, cutoff=2023)
    with pytest.raises(ValueError, match="precedes"):
        next(copula.ensembles(rows, margins))


def test_common_marginal_antithetic_ranks(sample):
    rows, margins = sample
    model = rc.RegimeCopula(samples=200).fit(rows, margins, cutoff=2024)
    for family in rc.FAMILIES:
        rank = model.ranks(family, "damaged")
        np.testing.assert_array_equal(rank[:100]+rank[100:], 199)
        np.testing.assert_array_equal(np.sort(rank, axis=0), np.tile(np.arange(200)[:, None], (1, 5)))
        np.testing.assert_array_equal(rank, model.ranks(family, "damaged"))
    assert np.all(rank == rank[:, :1])
    assert not np.array_equal(model.ranks("regime_gaussian", "intact"), model.ranks("regime_gaussian", "damaged"))


def test_joint_thresholds_exclude_pbi_and_four_window_branches():
    a = np.array([[90, 90, 80, 74], [90, 85, 80, 95], [90, 85, 90, 74], [85, 85, 80, 90],
                  [95, 90, 80, 75], [91, 92, 90, 90], [92, 90, 90, 90]], float)
    events = rc._events(dict(zip(rc.ACTIVE, a.T), pbi=np.zeros(len(a))))
    np.testing.assert_array_equal(events["window"], preventive_window(*a.T))
    assert events["joint"][-2:].tolist() == [True, False]
    assert events["joint_v31"][-2:].tolist() == [False, False]


def test_complete_outcome_support_entry_risk_set_and_paired_bootstrap(sample):
    rows, margins = sample
    model = rc.RegimeCopula(samples=64).fit(rows, margins, cutoff=2024)
    query = rows.assign(as_of_year=2024, after_eval_year=2025)
    query.loc[0, "target_sri_t1"] = np.nan
    query.loc[1, "input_mode"] = "pci_fallback"
    query.loc[2, "sri_t"] = 70.
    margins["sri"].base = query.sri_t.to_numpy()
    scores = rc.score_ensembles(query, margins, model)
    assert scores.groupby("family").size().tolist() == [22]*5
    assert scores.loc[scores.panel_row_id.eq(2), "window_probability"].isna().all()
    assert scores.knowledge_kind.eq("model_prediction").all() and scores.advisory_only.all()
    negative = scores.joint_event.eq(0) & scores.family.eq("regime_gaussian")
    assert negative.any()
    scores.loc[negative, "joint_probability"] = 1.
    summary, tests = rc.summarize(scores, resamples=100)
    assert len(summary) == 10 and summary.loc[summary.stratum.eq("all"), "window_n"].eq(21).all()
    assert summary.query("stratum == 'all' and family == 'regime_gaussian'").joint_one_false_positives.item() == negative.sum()
    assert tests.paired_p_value.between(1/101, 1).all() and tests.seed.eq(42).all()
    assert set(tests.reference) == {"independent", "global_gaussian"}
    with pytest.raises(ValueError, match="Unpaired"):
        rc.summarize(scores.iloc[1:])
