"""The legacy and clean panels have different row-number namespaces."""

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_3.annual_model_v3_3 import PRED_S3_PATH, ROOT, align_pred_s3


@pytest.fixture(scope="module")
def clean():
    return pd.read_parquet(
        ROOT / "data/prediction_v2/asphalt_panel_v2.parquet",
        columns=["panel_row_id", "segment_id", "target_pci_standard_t1"],
        filters=[("as_of_year", "=", 2024)]).iloc[::-1]


def test_two_id_namespaces_and_separate_heads(clean):
    result = align_pred_s3(clean)
    assert result.groupby("model").size().tolist() == [11_052] * 11
    assert not result.duplicated(["model", "panel_row_id"]).any()
    assert result.advisory_only.all() and result.knowledge_kind.eq("model_prediction").all()
    for _, group in result.groupby("model"):
        np.testing.assert_array_equal(group.panel_row_id, clean.panel_row_id)
        assert group.panel_row_id.eq(group.archive_panel_row_id).sum() == 4_448
    for model, mae, rmse in [("M3-KG-STMTN", 1.677839, 2.487589), ("M3+M1-Hybrid", 1.573125, 2.489553)]:
        rows = result[result.model.eq(model)]
        y = rows.target_pci_standard_t1
        assert (rows.q50 - y).abs().mean() == pytest.approx(mae, abs=1e-6)
        assert np.sqrt(((rows.native_point - y) ** 2).mean()) == pytest.approx(rmse, abs=1e-6)
        assert rows.mean_kind.eq("quantile_integral_approximation").all()
        np.testing.assert_allclose(rows["mean"], .30 * rows.q10 + .40 * rows.q50 + .30 * rows.q90)
    tree = result[result.model.eq("M1+K1")]
    np.testing.assert_array_equal(tree["mean"], tree.native_point)


def test_swapped_archived_ids_are_rejected_even_with_matching_segments(clean):
    raw = pd.read_parquet(PRED_S3_PATH, columns=[
        "model", "panel_row_id", "segment_id", "route_id", "source_record_id", "target_source_record_id",
        "base_year", "target_year", "pci_standard_forecast", "pci_standard_p50",
        "pci_standard_raw_p10", "pci_standard_raw_p90"])
    raw.loc[[0, 1], "panel_row_id"] = raw.loc[[1, 0], "panel_row_id"].to_numpy()
    with pytest.raises(ValueError, match="alignment"):
        align_pred_s3(clean, raw)
