"""Time-split loading, scoring and one-kilometre paired cluster bootstrap."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from sklearn.metrics import f1_score, r2_score

from pavement_knowledge.evaluation.research_support import group_bootstrap_ci, paired_group_bootstrap

from .conformal import BatchForecast
from .normative import GRADE_LABELS, GRADES_ASCENDING, PREVENTIVE_THRESHOLDS, SUBINDICES, grade_codes
from .panel_builder import split_content_sha256

PERSISTENCE = "M0a-Persistence"
COMPARISONS = (
    ("M1-Base", PERSISTENCE),
    ("M1+K1", "M1-Base"),
    ("M1+K1+K2", "M1+K1"),
    ("M1+K1+K2", "M1-Base"),
    ("M1+K1+K2", PERSISTENCE),
)


def _authorize(split: str, allow_frozen_test: bool) -> None:
    if split == "test" and allow_frozen_test is not True:
        raise ValueError("Frozen test scoring requires allow_frozen_test=True, reserved for Pred-S3")


def read_panel_footer(path: Path) -> pq.FileMetaData:
    """Read the exact footer range, avoiding a buffered read of the preceding row group."""
    with Path(path).open("rb", buffering=0) as source:
        trailer_start = source.seek(-8, 2)
        trailer = source.read(8)
        size = int.from_bytes(trailer[:4], "little")
        if trailer[4:] != b"PAR1" or not 0 < size <= trailer_start - 4:
            raise ValueError("Invalid sealed panel Parquet footer")
        source.seek(trailer_start - size)
        footer = source.read(size)
    return pq.read_metadata(pa.BufferReader(b"PAR1" + footer + trailer))


def panel_row_groups(metadata: pq.FileMetaData) -> dict[str, dict[int, int]]:
    """Get row-group IDs and counts for each homogeneous split using footer statistics."""
    column = metadata.schema.names.index("split")
    layout: dict[str, dict[int, int]] = {}
    for i in range(metadata.num_row_groups):
        group = metadata.row_group(i)
        stats = group.column(column).statistics
        if (not stats or not stats.has_min_max or stats.min != stats.max or stats.null_count != 0
                or stats.min not in {"train", "val", "test"}):
            raise ValueError("The panel must store splits in distinct, homogeneous row groups")
        layout.setdefault(stats.min, {})[i] = group.num_rows
    return layout


def load_panel_split(
    path: Path, split: str, *, allow_frozen_test: bool = False, expected_digest: str | None = None,
) -> pd.DataFrame:
    """Read only the named split's homogeneous Parquet row groups."""
    _authorize(split, allow_frozen_test)
    if split not in {"train", "val", "test"}:
        raise ValueError(f"Unknown panel split: {split}")
    metadata = read_panel_footer(path)
    eligible = list(panel_row_groups(metadata).get(split, {}))
    if not eligible:
        raise ValueError(f"No row group found for {split}")
    with pq.ParquetFile(path, metadata=metadata, pre_buffer=False, page_checksum_verification=True) as parquet:
        table = parquet.read_row_groups(eligible)
    if expected_digest is not None and split_content_sha256(table) != expected_digest:
        raise ValueError(f"Panel split digest mismatch: {split}")
    rows = table.to_pandas().set_index("panel_row_id", drop=False)
    if not rows["split"].eq(split).all() or not rows["is_frozen_test"].eq(split == "test").all():
        raise ValueError("Loaded rows disagree with the declared split")
    if not rows.index.is_unique:
        raise ValueError("Loaded panel rows must have unique IDs")
    return rows


def validation_predictions(
    rows: pd.DataFrame, forecasts: dict[str, BatchForecast], *, split: str = "val", allow_frozen_test: bool = False,
) -> pd.DataFrame:
    """One row per model and scoring transition, with sub-index columns left null when unavailable."""
    rows = select_scoring_rows(rows, split, allow_frozen_test=allow_frozen_test)
    keys = ["panel_row_id", "segment_id", "route_id", "spatial_block_id", "as_of_year",
            "eval_only_is_natural_regime", "source_record_id", "source_record_ids"]
    base = rows[keys].rename(columns={"as_of_year": "base_year"}).assign(target_year=rows["as_of_year"] + 1)
    output_columns = {
        "point": "forecast", "raw_p10": "raw_p10", "raw_p90": "raw_p90", "p50": "p50",
        "p10": "conformal_p10", "p90": "conformal_p90",
    }
    grade_names = np.array(GRADES_ASCENDING)
    frames = []
    for model, forecast in forecasts.items():
        _check_forecasts(rows, forecast)
        values = {}
        for name in (*SUBINDICES, "pqi"):
            estimates = forecast.by_indicator.get(name)
            if estimates is None:
                estimates = pd.DataFrame(np.nan, index=base.index, columns=list(output_columns))
            else:
                estimates = estimates.reindex(base.index)
            values.update({f"{name}_{suffix}": estimates[column] for column, suffix in output_columns.items()})
            point = estimates["point"]
            grade = grade_names[grade_codes(point.to_numpy(), expressway_pci=name == "pci_standard")]
            values[f"{name}_grade"] = pd.Series(grade, index=base.index).where(point.notna())
            values[f"{name}_grade_cn"] = values[f"{name}_grade"].map(GRADE_LABELS)
        metadata = forecast.metadata[[
            "prediction_mode", "knowledge_kind", "unavailable_subindices", "case_prior_ref_ids",
        ]]
        frames.append(pd.concat([base.assign(model=model), metadata, pd.DataFrame(values, index=base.index)], axis=1))
    ordered = ["model", *(name for name in frames[0].columns if name != "model")]
    return pd.concat(frames, ignore_index=True)[ordered]


def select_scoring_rows(
    panel: pd.DataFrame, split: str = "val", *, allow_frozen_test: bool = False,
) -> pd.DataFrame:
    _authorize(split, allow_frozen_test)
    if split not in {"val", "test"}:
        raise ValueError("Scoring requires a validation or authorized test split")
    rows = panel[panel["split"].eq(split)]
    if rows.empty or not rows["is_frozen_test"].eq(split == "test").all():
        raise ValueError("Scoring rows must match the declared split and freeze flag")
    return rows


def _cohorts(rows):
    for regime, subset in (
        ("all_operational", rows), ("natural_evolution", rows[rows["eval_only_is_natural_regime"]]),
    ):
        full = subset[subset["eval_target_full_5"] & subset["input_mode"].eq("full_5")]
        fallback = subset[subset["input_mode"].eq("pci_fallback")]
        for indicator in (*SUBINDICES, "pqi"):
            yield regime, "full_5", indicator, full
        yield regime, "pci_fallback", "pci_standard", fallback
        yield regime, "unified_all_pci", "pci_standard", subset


def _skill(error: float, reference_error: float) -> float | None:
    return float(1 - error / reference_error) if reference_error > 0 else None


def _grade_metrics(observed, point, *, expressway_pci=False):
    actual = grade_codes(observed, expressway_pci=expressway_pci)
    prediction = grade_codes(point, expressway_pci=expressway_pci)
    return float(np.mean(actual == prediction)), float(f1_score(actual, prediction, average="macro", zero_division=0))


def interval_metrics(observed, low, high, alpha):
    width = high - low
    penalty = 2 / alpha * (np.maximum(low - observed, 0) + np.maximum(observed - high, 0))
    return {"picp": float(np.mean((low <= observed) & (observed <= high))), "mpiw": float(np.mean(width)),
            "winkler": float(np.mean(width + penalty))}


def _metrics(cohort, prediction, persistence, indicator, regime, alpha):
    observed = cohort[f"target_{indicator}_t1"].to_numpy(dtype=float)
    current = cohort["eval_only_pqi_t" if indicator == "pqi" else f"{indicator}_t"].to_numpy(dtype=float)
    point = prediction["point"].to_numpy()
    unclipped = prediction["unclipped_point"].to_numpy()
    residual = point - observed
    baseline_error = persistence["point"].to_numpy() - observed
    mse = np.mean(residual ** 2)
    tail = (current < 90) | (np.abs(observed - current) >= 2.0)
    results = {
        "n": len(observed), "n_spatial_blocks": cohort["spatial_block_id"].nunique(),
        "mae": float(np.mean(np.abs(residual))), "rmse": float(np.sqrt(mse)),
        "r2": float(r2_score(observed, point)) if len(observed) > 1 and np.ptp(observed) else None,
        "skill_mse_vs_persistence": _skill(mse, np.mean(baseline_error ** 2)),
        "bias": float(np.mean(residual)),
        "n_tail": int(tail.sum()), "mae_tail": None, "skill_tail": None, "skill_mse_tail": None,
        "positive_jump_gt_1_rate": None, "positive_jump_gt_2_rate": None,
        "out_of_bounds_rate": float(np.mean((point < 0) | (point > 100))),
        "unclipped_out_of_bounds_rate": float(np.mean((unclipped < 0) | (unclipped > 100))),
        "warning_f1": None, "warning_recall": None, "warning_positive_count": None,
        "grade_accuracy_expressway_pci": None, "grade_macro_f1_expressway_pci": None,
    }
    if tail.any():
        tail_mae = np.mean(np.abs(residual[tail]))
        results.update(
            mae_tail=float(tail_mae), skill_tail=_skill(tail_mae, np.mean(np.abs(baseline_error[tail]))),
            skill_mse_tail=_skill(np.mean(residual[tail] ** 2), np.mean(baseline_error[tail] ** 2)),
        )
    results["grade_accuracy"], results["grade_macro_f1"] = _grade_metrics(observed, point)
    if indicator == "pci_standard":
        results["grade_accuracy_expressway_pci"], results["grade_macro_f1_expressway_pci"] = _grade_metrics(
            observed, point, expressway_pci=True,
        )
    if threshold := PREVENTIVE_THRESHOLDS.get(indicator):
        warning_actual = observed < threshold
        warning_pred = point < threshold
        true_positives = (warning_actual & warning_pred).sum()
        n_actual = int(warning_actual.sum())
        n_called = int(warning_pred.sum())
        results.update(
            warning_f1=float(2 * true_positives / (n_actual + n_called)) if n_actual + n_called else None,
            warning_recall=float(true_positives / n_actual) if n_actual else None,
            warning_positive_count=n_actual,
        )
    if regime == "natural_evolution":
        results.update(
            positive_jump_gt_1_rate=float(np.mean(point - current > 1)),
            positive_jump_gt_2_rate=float(np.mean(point - current > 2)),
        )
    for name, low, high in (
        ("raw", prediction["raw_p10"].to_numpy(), prediction["raw_p90"].to_numpy()),
        ("conformal", prediction["p10"].to_numpy(), prediction["p90"].to_numpy()),
    ):
        results.update({f"{metric}_{name}": value for metric, value in interval_metrics(observed, low, high, alpha).items()})
    return results, residual


def _check_forecasts(rows: pd.DataFrame, forecasts: BatchForecast) -> None:
    metadata = forecasts.metadata
    if not metadata.index.equals(rows.index) or not metadata["prediction_mode"].eq(rows["input_mode"]).all():
        raise ValueError("Every evaluation row must have a forecast in its base-year input mode")
    is_full = metadata["prediction_mode"].eq("full_5")
    if not metadata["knowledge_kind"].eq("model_prediction").all():
        raise ValueError("Forecasts must be tagged model_prediction")
    if not metadata["unavailable_subindices"].map(bool).eq(~is_full).all():
        raise ValueError("Fallback must declare unavailable sub-indices")
    for name in (*SUBINDICES, "pqi"):
        expected = rows.index if name == "pci_standard" else rows.index[is_full]
        frame = forecasts.by_indicator.get(name)
        if frame is None and expected.empty:
            continue
        if frame is None or not frame.index.is_unique or set(frame.index) != set(expected):
            raise ValueError(f"Wrong forecast availability for {name}")
        interval = frame[["p10", "p50", "p90", "point"]].to_numpy()
        lower, median, upper, point = interval.T
        if not ((0 <= lower) & (lower <= median) & (median <= upper) & (upper <= 100)
                & (lower <= point) & (point <= upper)).all():
            raise ValueError(f"Invalid bounded interval for {name}")


def evaluate_predictions(
    panel: pd.DataFrame, forecasts: dict[str, BatchForecast], *, split: str = "val",
    allow_frozen_test: bool = False, repeats: int = 2_000, seed: int = 42,
    comparisons: tuple[tuple[str, str], ...] = COMPARISONS,
    alpha: float = 0.20, absolute_mae_ci: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = select_scoring_rows(panel, split, allow_frozen_test=allow_frozen_test)
    return score_forecasts(rows, forecasts, allow_frozen_test=allow_frozen_test, repeats=repeats, seed=seed,
                           comparisons=comparisons, alpha=alpha, absolute_mae_ci=absolute_mae_ci)


def score_forecasts(
    rows: pd.DataFrame, forecasts: dict[str, BatchForecast], *, allow_frozen_test: bool = False,
    repeats: int = 2_000, seed: int = 42, comparisons: tuple[tuple[str, str], ...] = (),
    alpha: float = 0.20, absolute_mae_ci: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Score a single chronological cohort, including a train-year rolling-origin holdout."""
    splits = rows["split"].unique()
    if len(splits) != 1 or splits[0] not in {"train", "val", "test"}:
        raise ValueError("Scoring requires one nonempty panel split")
    split = splits[0]
    _authorize(split, allow_frozen_test)
    if not rows["is_frozen_test"].eq(split == "test").all():
        raise ValueError("Scoring rows must match the declared split and freeze flag")
    for model_forecasts in forecasts.values():
        _check_forecasts(rows, model_forecasts)
    metrics, bootstrap = [], []
    for regime, mode, indicator, cohort in _cohorts(rows):
        cohort = cohort[cohort[f"target_{indicator}_t1"].notna()]
        if cohort.empty:
            continue
        residuals = {}
        keys = {"split": split, "regime": regime, "mode": mode, "indicator": indicator}
        persistence = forecasts[PERSISTENCE].by_indicator[indicator].loc[cohort.index]
        for name, forecast in forecasts.items():
            score, residuals[name] = _metrics(
                cohort, forecast.by_indicator[indicator].loc[cohort.index], persistence, indicator, regime, alpha,
            )
            if absolute_mae_ci:
                stats = group_bootstrap_ci(list(zip(cohort["spatial_block_id"], np.abs(residuals[name]))),
                                           repeats=repeats, seed=seed)
                score.update(mae_ci_low=stats["ci_low"], mae_ci_high=stats["ci_high"])
            metrics.append({**keys, "model": name, **score})
        for method, reference in comparisons:
            if method not in residuals or reference not in residuals:
                continue
            for error, power in (("mae", 1), ("mse", 2)):
                baseline_errors = np.abs(residuals[reference]) ** power
                method_errors = np.abs(residuals[method]) ** power
                stats = paired_group_bootstrap(
                    list(zip(cohort["spatial_block_id"], baseline_errors, method_errors)),
                    repeats=repeats, seed=seed,
                )
                bootstrap.append({
                    **keys, "model": method, "reference": reference, "error": error,
                    "n": stats["n_paired"], "n_spatial_blocks": stats["groups"], "repeats": repeats, "seed": seed,
                    "reference_error": stats["mean_a"], "model_error": stats["mean_b"],
                    "error_reduction": stats["mean_diff"], "ci_low": stats["ci_low"], "ci_high": stats["ci_high"],
                })
    return pd.DataFrame(metrics), pd.DataFrame(bootstrap)
