import json

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import cohen_kappa_score

from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span
from pavement_knowledge.knowledge_v4_2.normative_corpus import CORPUS
from pavement_knowledge.prediction_v3_3.engineering_metrics import (
    deterioration_capture, engineering_metrics, grade_metrics, paired_block_bootstrap,
    preventive_window, window_entry_metrics,
)


def test_exact_table_anchors_and_review_scope():
    expected = {("JTG 5210-2018", "表4.0.2"): "pending_review",
                ("JTG/T 5310-2026", "表5.3.2-1"): "approved"}
    with CORPUS.open(encoding="utf-8") as stream:
        for line in stream:
            if "表4.0.2" in line or "表5.3.2-1" in line:
                row = json.loads(line)
                key = row["standard_code"], row["clause_number"]
                if key in expected:
                    assert row["review_status"] == expected.pop(key)
                    assert check_span(row["source_locator"], row["raw_text"])
    assert not expected


def test_table_body_boundaries_and_expressway_note():
    scores = [100, 90, 89.99, 80, 79.99, 70, 69.99, 60, 59.99, 0, np.nan]
    g = grade_metrics(scores, scores)
    np.testing.assert_array_equal(g["confusion_matrix"], np.eye(5)*2)
    assert g["quadratic_weighted_kappa"] == 1 and g["missing"] == 1
    off = grade_metrics([99, 85, 75, 65, 55], [99, 90, 75, 55, 80])
    assert off["quadratic_weighted_kappa"] == pytest.approx(
        cohen_kappa_score(range(5), [0, 0, 2, 4, 1], weights="quadratic"))
    assert grade_metrics([92], [90], expressway_pci=True)["confusion_matrix"][0][1] == 1
    with pytest.raises(ValueError):
        grade_metrics([101], [85])


def test_window_four_branches_partial_evidence_and_strict_upper_bounds():
    window = preventive_window([90, 90, 90, 85, 95, 90, 90, 84],
                               [90, 85, 85, 85, 90, 88, np.nan, np.nan],
                               [80, 80, 90, 80, 80, 90, np.nan, np.nan],
                               [74, np.nan, 74, np.nan, 75, 75, np.nan, np.nan])
    assert list(window[:6]) == [True, True, True, True, False, False]
    assert pd.isna(window[6]) and not window[7]


def test_window_entry_excludes_existing_candidates_and_counts_abstentions():
    m = window_entry_metrics([False]*5 + [True, None], [True, False, True, True, None, True, True],
                             [True, True, False, None, False, True, True])
    assert (m["n"], m["tp"], m["fp"], m["fn"]) == (3, 1, 1, 1)
    assert m["abstentions"] == m["abstained_events"] == m["unknown_t"] == m["unknown_t1"] == 1
    assert m["f1"] == m["recall"] == .5 and "5.3.2-1" in m["threshold_source"]


def test_top_k_drops_use_current_level_and_uniform_cutoff_ties():
    current = np.linspace(95, 75, 20)
    after = current - np.arange(20)
    perfect = deterioration_capture(current, after, after)
    assert [s["k"] for s in perfect.values()] == [1, 2, 4]
    assert [s["lift"] for s in perfect.values()] == [20, 10, 5]
    tied = deterioration_capture(current, after, current)
    assert [s["lift"] for s in tied.values()] == pytest.approx([1, 1, 1])


def test_paired_bootstrap_random_denominators_exact_sign_and_recomputed_rmse():
    blocks = ["A", "A", "B", "C", "D", "E"]
    old, new = np.array([2, 2, 2, 2, 2, 1]), np.array([0, 0, 1, 1, 1, 1])
    m = paired_block_bootstrap(blocks, old, new, metric="rmse")
    assert m["blocks"] == 5 and m["non_tied_blocks"] == 4 and m["p_exact_sign"] == 2/16
    draws = np.random.default_rng(42).multinomial(5, [.2]*5, size=2000)
    den = draws @ [2, 1, 1, 1, 1]
    delta = np.sqrt((draws @ [0, 1, 1, 1, 1])/den) - np.sqrt((draws @ [8, 4, 4, 4, 1])/den)
    assert [m["ci_low"], m["ci_high"]] == pytest.approx(np.quantile(delta, [.025, .975]))
    assert m["delta"] == pytest.approx(np.sqrt(np.mean(new**2))-np.sqrt(np.mean(old**2)))
    assert m["p_bootstrap"] == (1+sum(abs(delta-m["delta"]) >= abs(m["delta"])))/2001


def test_paired_panel_heads_and_route_scoped_kilometres():
    rows = pd.DataFrame(dict(panel_row_id=[1, 2, 3], route_id=["A", "A", "B"], start_stake_m=[1, 20, 1]))
    pred = rows[["panel_row_id"]].copy()
    for i in ("pci_standard", "rqi", "rdi", "sri"):
        rows[f"{i}_t"] = 95.
        rows[f"target_{i}_t1"] = [95., 86., 85.]
        pred[f"{i}_q50"] = 95.
    pred["pci_standard_mean_forecast"] = rows["target_pci_standard_t1"]
    out = engineering_metrics(rows, pred, reference=rows.pci_standard_t, reference_mean=rows.pci_standard_t)
    assert out["paired"]["mae"]["delta"] == 0
    assert out["paired"]["rmse"]["delta"] < 0 and out["paired"]["rmse"]["blocks"] == 2
    with pytest.raises(ValueError, match="Unpaired"):
        engineering_metrics(rows, pred.iloc[::-1])


def test_pci_only_keeps_grades_and_both_rankings_with_aligned_reference():
    rows = pd.DataFrame(dict(panel_row_id=[7, 8, 9], spatial_block_id=["a", "b", "c"],
                             pci_standard_t=[95, 94, 93], target_pci_standard_t1=[80, 93, 92]))
    pred = pd.DataFrame(dict(panel_row_id=[7, 8, 9], pci_standard_q50=[95, 94, 93], predicted_drop=[11, 2, 2]))
    ref = rows.set_index("panel_row_id").pci_standard_t.iloc[::-1]
    out = engineering_metrics(rows, pred, reference=ref)
    assert out["paired"]["mae"]["delta"] == 0
    assert out["window_entry"]["unknown_t"] == out["grades"]["n"] == 3
    assert out["deterioration"]["0.05"]["lift"] == 1
    assert out["deterioration_expected_drop"]["0.05"]["lift"] == 3
    with pytest.raises(ValueError, match="reference"):
        engineering_metrics(rows, pred, reference=ref.rename(index={7: 77}))
