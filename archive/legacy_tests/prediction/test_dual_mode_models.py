import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import pytest
import pyarrow.parquet as pq
from pydantic import ValidationError

if not os.access(os.environ.get("MPLCONFIGDIR", ""), os.W_OK):
    mpl_config = TemporaryDirectory(prefix="roadkg-pred-mpl-")
    os.environ["MPLCONFIGDIR"] = mpl_config.name

pytest.importorskip("scipy")
pytest.importorskip("sklearn")

from threadpoolctl import threadpool_limits

from pavement_knowledge.prediction.conformal import (
    QUANTILES, EmpiricalResidualQuantiles, SplitConformalForecaster, conformal_adjustment,
)
from pavement_knowledge.prediction.evaluation import PERSISTENCE, evaluate_predictions, load_panel_split, validation_predictions
from pavement_knowledge.prediction.models import training_rows
from pavement_knowledge.prediction.models.baselines import M0aPersistence, M0bStratifiedDrift, M0cRidgeAR
from pavement_knowledge.prediction.models.gbdt_dual_mode import DualModeGBDT
from pavement_knowledge.prediction.normative import PREVENTIVE_THRESHOLDS, SUBINDICES, jtg_grade, synthesize_pqi
from pavement_knowledge.prediction.panel_builder import (
    CATEGORICAL_FEATURES, FEATURE_GROUPS, INDEX_COLUMNS, SHORT_NAMES, feature_columns,
)
from pavement_knowledge.prediction.schemas import IndexForecast, PredictionRequest
from scripts.prediction import run_pred_s1_validation
from scripts.prediction.run_pred_s1_validation import load_sealed_splits, mps_probe

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def sample():
    records = []
    columns = feature_columns("full_5", tuple(FEATURE_GROUPS)) + feature_columns("pci_fallback", ("k2",))
    for year in range(2020, 2025):
        for i in range(36):
            full = i % 3 != 0
            record = {
                name: "example" if name in CATEGORICAL_FEATURES else float(i % 4)
                for name in columns
            }
            record.update(
                panel_row_id=len(records), segment_id=f"s{i}", route_id="R", as_of_year=year, after_eval_year=year + 1,
                split={2023: "val", 2024: "test"}.get(year, "train"),
                is_frozen_test=year == 2024, spatial_block_id=f"R_KM{i // 6:04d}",
                eval_only_is_natural_regime=i % 5 != 0, eval_only_marker=9999,
                input_mode="full_5" if full else "pci_fallback",
                eval_target_full_5=full, source_record_id=f"SRC{i}_{year}", source_record_ids=[f"SRC{i}_{year}"],
                hist_prior_ref_row_ids_t=[5, 8], hist_pci_prior_ref_row_ids_t=[12],
                lane_code="A" if i % 2 else "C",
                is_main_driving_lane=bool(i % 2), direction_code="UP", service_age_years=(i % 7) + year - 2020,
                pci_standard_t_minus_2=np.nan,
            )
            for j, name in enumerate(SUBINDICES):
                value = 76.0 + (i + j) / 2 if full or j == 0 else np.nan
                change = (i % 6 - 3) * 0.35 + (0.10 * (year - 2020))
                record[f"{name}_t"] = value
                record[f"mask_{SHORT_NAMES[name]}_t"] = np.isfinite(value)
                record[f"target_{name}_t1"] = value + change
                record[f"target_delta_{name}"] = change if np.isfinite(value) else np.nan
            record["eval_only_pqi_t"] = synthesize_pqi(*(record[name] for name in INDEX_COLUMNS))
            record["target_pqi_t1"] = synthesize_pqi(*(record[f"target_{name}_t1"] for name in SUBINDICES))
            records.append(record)
    frame = pd.DataFrame(records)
    train = frame[frame["as_of_year"].le(2022)]
    return (
        train, train[train["as_of_year"].lt(2022)], train[train["as_of_year"].eq(2022)],
        frame[frame["split"].eq("val")], frame[frame["split"].eq("test")],
    )


def _model(name):
    if name == "persistence":
        return M0aPersistence()
    if name == "drift":
        return M0bStratifiedDrift([5, 10, 15])
    if name == "ridge":
        return M0cRidgeAR()
    return DualModeGBDT(("base", "k1", "k2"), backend=name, iterations=3, threads=2)


@pytest.mark.parametrize("name", ["persistence", "drift", "ridge", "hist_gbdt", "catboost"])
def test_dual_mode_outputs_are_bounded_provenanced_and_label_free(sample, name):
    train, subtrain, cal, val, _ = sample
    if name == "catboost":
        pytest.importorskip("catboost")
    if name in {"catboost", "hist_gbdt"}:
        quantiles = DualModeGBDT(("base", "k1", "k2"), backend=name, iterations=3, threads=2, quantiles=QUANTILES)
    else:
        quantiles = EmpiricalResidualQuantiles(_model(name))
    model = _model(name)
    with threadpool_limits(limits=2):
        forecaster = SplitConformalForecaster(model, quantiles).fit(train, subtrain, cal)
        feature_inputs = val.drop(columns=[
            col for col in val if col.startswith(("target_", "eval_", "delta_")) or col == "input_mode"
        ])
        forecasts = forecaster.predict_frame(feature_inputs)
        fallback_id, full_id = val.index[:2]
        assert len(forecasts.by_indicator["pci_standard"]) == len(val)
        assert len(forecasts.by_indicator["pqi"]) == val["input_mode"].eq("full_5").sum()

        fallback = forecasts.output_for(fallback_id)
        assert fallback.prediction_mode == "pci_fallback"
        assert fallback.pqi_forecast is None
        assert fallback.panel_row_id == val.loc[fallback_id, "panel_row_id"]
        assert set(fallback.unavailable_subindices) == set(SUBINDICES[1:])
        assert set(fallback.subindex_forecasts) == {"pci_standard"}
        full = forecasts.output_for(full_id)
        assert full.prediction_mode == "full_5"
        assert full.knowledge_kind == "model_prediction"
        assert full.target_year == 2024
        assert full.panel_row_id == val.loc[full_id, "panel_row_id"]
        assert full.source_record_ids == [f"SRC1_2023"]
        assert full.pqi_forecast.point == pytest.approx(synthesize_pqi(
            *(full.subindex_forecasts[metric].point for metric in SUBINDICES),
        ))
        assert full.unavailable_subindices == []
        for forecast in (*full.subindex_forecasts.values(), full.pqi_forecast, fallback.subindex_forecasts["pci_standard"]):
            assert 0 <= forecast.p10 <= forecast.point <= forecast.p90 <= 100
            assert forecast.p10 <= forecast.p50 <= forecast.p90
        if name == "persistence":
            assert full.subindex_forecasts["pci_standard"].point == val.loc[full_id, "pci_standard_t"]
        if name in {"catboost", "hist_gbdt"}:
            assert full.case_prior_ref_ids == [5, 8]
            assert fallback.case_prior_ref_ids == [12]
        else:
            assert full.case_prior_ref_ids == fallback.case_prior_ref_ids == []
        if name == "catboost":
            requests = PredictionRequest(
                segment_id="x", as_of_year=2023, pci_standard=88.0, rqi=92.0, rdi=91.0, pbi=100.0,
                source_record_ids=["measured_pci"], panel_row_id=36, case_prior_ref_ids=[12],
            )
            assert requests.prediction_mode == "pci_fallback"
            output = forecaster.predict(requests)
            assert output.pqi_forecast is None and output.unavailable_subindices == ["sri"]
            assert output.source_record_ids == ["measured_pci"]
            assert output.panel_row_id == 36 and output.case_prior_ref_ids == [12]
            complete = forecaster.predict(requests.model_copy(update={"sri": 95.0}))
            assert complete.prediction_mode == "full_5" and complete.pqi_forecast is not None

    for mode in ("full_5", "pci_fallback"):
        matrix = model.feature_matrix(val, mode)
        assert list(matrix) == model.feature_names(mode)
        assert all(not column.startswith(("eval_", "target_", "delta_")) for column in matrix)
        if mode == "pci_fallback":
            assert not any(f"{metric}_" in column for metric in SUBINDICES[1:] for column in matrix)
    assert len(training_rows(train, "pci_fallback", "pci_standard")) == len(train)


def test_normative_grade_boundary_and_forecast_schema():
    assert [jtg_grade(score) for score in (59.99, 60, 70, 80, 90)] == [
        "poor", "inferior", "fair", "good", "excellent",
    ]
    assert jtg_grade(91.99, expressway_pci=True) == "good"
    assert jtg_grade(92, expressway_pci=True) == "excellent"
    assert PREVENTIVE_THRESHOLDS == {"pci_standard": 90, "rdi": 85, "sri": 80, "pqi": 90}
    sample = IndexForecast.from_values("pci_standard", 91, 80, 90, 95)
    assert sample.grade_cn == "良" and sample.preventive_warning is False
    with pytest.raises(ValidationError):
        IndexForecast.from_values("pci_standard", 91, 80, 90, 90)
    with pytest.raises(ValidationError):
        PredictionRequest(segment_id="x", as_of_year=2023, pci_standard=101)


def test_conformal_is_finite_sample_and_chronological(sample):
    train, subtrain, cal, val, _ = sample
    quantiles = np.tile([40, 50, 60], (9, 1))
    assert conformal_adjustment(np.array([60, 60, 60, 60, 60, 61, 62, 63, 64]), quantiles) == (3, 9)
    forecaster = SplitConformalForecaster(M0aPersistence(), EmpiricalResidualQuantiles(M0aPersistence()))
    with pytest.raises(ValueError, match="Quantile training outcomes"):
        forecaster.fit(train, train, cal)
    forecaster.fit(train, subtrain, cal)
    with pytest.raises(ValueError, match="available by as_of_year"):
        forecaster.predict_frame(val.assign(as_of_year=2022))


def test_frozen_test_requires_explicit_authorization(sample):
    train, subtrain, cal, _, test = sample
    forecaster = SplitConformalForecaster(M0aPersistence(), EmpiricalResidualQuantiles(M0aPersistence()))
    with pytest.raises(ValueError, match="Frozen test"):
        load_panel_split(Path("unreadable"), "test")
    with pytest.raises(ValueError, match="Frozen test"):
        evaluate_predictions(test, {}, split="test")
    with pytest.raises(ValueError, match="Frozen test"):
        forecaster.fit(test, subtrain, cal)
    forecaster.fit(train, subtrain, cal)
    with pytest.raises(ValueError, match="Frozen test"):
        forecaster.predict_frame(test)
    forecasts = {PERSISTENCE: forecaster.predict_frame(test, allow_frozen_test=True)}
    metrics, _ = evaluate_predictions(test, forecasts, split="test", allow_frozen_test=True, repeats=10)
    assert set(metrics["split"]) == {"test"}


def test_validation_loader_verifies_hashes_without_loading_test(monkeypatch):
    original = pq.ParquetFile
    seen = []

    class RecordingParquetFile(original):
        def read_row_groups(self, groups, *args, **kwargs):
            seen.extend(groups)
            return super().read_row_groups(groups, *args, **kwargs)

    monkeypatch.setattr(pq, "ParquetFile", RecordingParquetFile)
    path = "data/prediction/asphalt_panel_v1.parquet"
    manifest = json.loads((ROOT / "data/prediction/panel_manifest_v1.json").read_text("utf-8"))
    digest, split_digests = manifest["sha256"][path], manifest["split_digests"]
    # Exercise the legacy mismatch branch with the sealed provenance digest without streaming the frozen payload.
    monkeypatch.setattr(run_pred_s1_validation, "sha256_file", lambda _: digest)
    with pytest.raises(ValueError, match="Parquet SHA-256 mismatch"):
        load_sealed_splits(ROOT / path, "0" * 64, split_digests)
    assert not seen
    splits = load_sealed_splits(ROOT / path, digest, split_digests)
    assert seen == [0, 1]
    val = splits["val"]
    assert len(val) == 11_706
    assert set(val["as_of_year"]) == {2023}
    with pytest.raises(ValueError, match="Panel split digest mismatch: val"):
        load_panel_split(ROOT / path, "val", expected_digest="0" * 64)
    assert seen == [0, 1, 1]


def test_unified_pci_keeps_full_mode_rows_with_partial_targets(sample):
    train, subtrain, cal, val, _ = sample
    broken_target_row = val.index[1]
    val = val.copy()
    val.loc[broken_target_row, ["target_rdi_t1", "target_pqi_t1"]] = np.nan
    val.loc[broken_target_row, "eval_target_full_5"] = False
    forecaster = SplitConformalForecaster(M0aPersistence(), EmpiricalResidualQuantiles(M0aPersistence()))
    forecaster.fit(train, subtrain, cal)
    forecast = forecaster.predict_frame(val)
    metrics, paired = evaluate_predictions(
        val, {PERSISTENCE: forecast, "M1-Base": forecast}, repeats=10,
    )
    pci = metrics[
        metrics["regime"].eq("all_operational") & metrics["indicator"].eq("pci_standard")
        & metrics["model"].eq(PERSISTENCE)
    ].set_index("mode")
    assert pci["n"].to_dict() == {"full_5": 23, "pci_fallback": 12, "unified_all_pci": 36}
    assert pci.at["unified_all_pci", "skill_mse_vs_persistence"] == 0
    assert len(paired) == 32 and paired["error_reduction"].eq(0).all()


def test_validation_prediction_rows_preserve_intervals_grades_and_provenance(sample, tmp_path):
    train, subtrain, cal, val, _ = sample
    forecaster = SplitConformalForecaster(M0aPersistence(), EmpiricalResidualQuantiles(M0aPersistence()))
    forecaster.fit(train, subtrain, cal)
    forecast = forecaster.predict_frame(val)
    rows = validation_predictions(val, {PERSISTENCE: forecast, "same_for_test": forecast})
    target = tmp_path / "predictions.parquet"
    rows.to_parquet(target, index=False)
    saved = pd.read_parquet(target)
    assert len(saved) == 2 * len(val)
    assert not saved.duplicated(["model", "panel_row_id"]).any()
    assert saved["knowledge_kind"].eq("model_prediction").all()
    assert saved["source_record_ids"].map(len).eq(1).all()
    assert saved["case_prior_ref_ids"].map(len).eq(0).all()
    assert saved["base_year"].eq(2023).all() and saved["target_year"].eq(2024).all()
    fallback = saved[saved["prediction_mode"].eq("pci_fallback")]
    assert fallback[["pqi_forecast", "pqi_conformal_p90", "pqi_grade_cn"]].isna().all().all()
    assert fallback["unavailable_subindices"].map(len).eq(4).all()
    full = saved[saved["prediction_mode"].eq("full_5")]
    np.testing.assert_allclose(full["pqi_forecast"], synthesize_pqi(*(full[f"{i}_forecast"] for i in SUBINDICES)))
    assert full["pqi_grade"].notna().all()
    for bound in ("raw_p10", "raw_p90", "conformal_p10", "conformal_p90"):
        assert saved[f"pci_standard_{bound}"].between(0, 100).all()


def test_mps_probe_timeout_is_nonfatal(monkeypatch, tmp_path):
    interpreter = tmp_path / "python"
    interpreter.touch()

    def timed_out(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timed_out)
    result = mps_probe(str(interpreter))
    assert result["status"] == "timed_out" and not result["mps_available"]
