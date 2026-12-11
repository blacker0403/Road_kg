"""Chronological split conformal calibration for bounded pavement scores."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Mapping

import numpy as np
import pandas as pd

from .case_priors import PRIOR_REF_COLUMNS
from .models import MODE_INDICES, input_modes, refuse_frozen_rows, require_fit_rows, training_rows
from .normative import SUBINDICES, synthesize_pqi
from .panel_builder import INDEX_COLUMNS, SHORT_NAMES
from .schemas import IndexForecast, PredictionOutput, PredictionRequest

QUANTILES = (0.10, 0.50, 0.90)


def ordered_quantiles(estimated) -> np.ndarray:
    values = np.clip(np.asarray(estimated, dtype=float), 0, 100)
    low = np.minimum(values[:, 0], values[:, 2])
    high = np.maximum(values[:, 0], values[:, 2])
    return np.column_stack((low, np.clip(values[:, 1], low, high), high))


def conformal_adjustment(labels, raw_quantiles, alpha: float = 0.20) -> tuple[float, int]:
    if not 0 < alpha < 1:
        raise ValueError("alpha must be in (0, 1)")
    labels = np.asarray(labels, dtype=float)
    values = ordered_quantiles(raw_quantiles)
    valid = np.isfinite(labels) & np.isfinite(values).all(axis=1)
    low, _, high = values[valid].T
    scores = np.maximum(low - labels[valid], labels[valid] - high)
    n = len(scores)
    if not n:
        raise ValueError("A conformal adjustment requires observed calibration labels")
    k = ceil((n + 1) * (1 - alpha))
    # An infinite adjustment at very small n corresponds to [0, 100] on this domain.
    return (100.0 if k > n else float(max(0, np.partition(scores, k - 1)[k - 1]))), n


class EmpiricalResidualQuantiles:
    """Baseline intervals from residual quantiles of the subtrain-fitted point model."""

    def __init__(self, subtrain_model):
        self.subtrain_model = subtrain_model
        self.offsets = {}

    def fit(self, subtrain: pd.DataFrame, *, allow_validation_in_train: bool = False):
        require_fit_rows(subtrain, allow_validation_in_train=allow_validation_in_train)
        fit_options = {"allow_validation_in_train": True} if allow_validation_in_train is True else {}
        self.subtrain_model.fit(subtrain, **fit_options)
        for mode, indicators in MODE_INDICES.items():
            for indicator in indicators:
                samples = training_rows(subtrain, mode, indicator)
                point = self.subtrain_model.predict_index(samples, mode, indicator)
                residual = samples[f"target_{indicator}_t1"].to_numpy() - point
                self.offsets[mode, indicator] = np.quantile(residual, QUANTILES)
        return self

    def predict_index(self, rows, mode, indicator):
        point = self.subtrain_model.predict_index(rows, mode, indicator)
        return point[:, None] + self.offsets[mode, indicator]


@dataclass(frozen=True)
class BatchForecast:
    metadata: pd.DataFrame
    by_indicator: dict[str, pd.DataFrame]

    def output_for(self, row_id) -> PredictionOutput:
        row = self.metadata.loc[row_id]
        forecasts = {}
        for name, frame in self.by_indicator.items():
            if row_id in frame.index:
                interval = frame.loc[row_id]
                forecasts[name] = IndexForecast.from_values(
                    name, interval["point"], interval["p10"], interval["p50"], interval["p90"],
                )
        return PredictionOutput(
            segment_id=row["segment_id"], as_of_year=row["as_of_year"], target_year=row["as_of_year"] + 1,
            prediction_mode=row["prediction_mode"], knowledge_kind=row["knowledge_kind"],
            subindex_forecasts={name: forecasts[name] for name in SUBINDICES if name in forecasts},
            pqi_forecast=forecasts.get("pqi"), unavailable_subindices=list(row["unavailable_subindices"]),
            source_record_ids=list(row["source_record_ids"]),
            panel_row_id=None if pd.isna(row["panel_row_id"]) else int(row["panel_row_id"]),
            case_prior_ref_ids=list(row["case_prior_ref_ids"]),
        )


class SplitConformalForecaster:
    """Fit point models on train and quantile models on the earlier subtrain fold."""

    def __init__(self, point_model, quantile_model, alpha: float = 0.20):
        self.point_model = point_model
        self.quantile_model = quantile_model
        self.alpha = alpha
        self.adjustments: dict[tuple[str, str], tuple[float, int]] = {}

    def _raw_quantiles(self, rows, mode):
        quantiles = {
            name: ordered_quantiles(self.quantile_model.predict_index(rows, mode, name))
            for name in MODE_INDICES[mode]
        }
        if mode == "full_5":
            quantiles["pqi"] = synthesize_pqi(*(quantiles[name] for name in SUBINDICES))
        return quantiles

    @staticmethod
    def _check_folds(point_train, subtrain, calibration, *, allow_validation_in_train: bool = False):
        for fold in (point_train, subtrain, calibration):
            require_fit_rows(fold, allow_validation_in_train=allow_validation_in_train)
            if fold.empty or not fold["after_eval_year"].eq(fold["as_of_year"] + 1).all():
                raise ValueError("Each training/calibration fold needs observed one-year transitions")
        if subtrain["after_eval_year"].max() > calibration["as_of_year"].min():
            raise ValueError("Quantile training outcomes must precede or coincide with the calibration base year")

    def fit(self, point_train, subtrain, calibration, *, allow_validation_in_train: bool = False):
        self._check_folds(point_train, subtrain, calibration, allow_validation_in_train=allow_validation_in_train)
        fit_options = {"allow_validation_in_train": True} if allow_validation_in_train is True else {}
        self.point_model.fit(point_train, **fit_options)
        self.quantile_model.fit(subtrain, **fit_options)
        return self._calibrate(point_train, subtrain, calibration)

    def calibrate(self, point_train, subtrain, calibration, *, allow_validation_in_train: bool = False):
        """Calibrate already-fitted components using their declared training folds."""
        self._check_folds(point_train, subtrain, calibration, allow_validation_in_train=allow_validation_in_train)
        return self._calibrate(point_train, subtrain, calibration)

    def _calibration_quantiles(self, calibration):
        modes = input_modes(calibration)
        for mode in MODE_INDICES:
            cohort = calibration.loc[modes.eq(mode)]
            if cohort.empty and mode == "pci_fallback":
                # Use an earlier PCI-observed transition cohort if the calibration year has all five channels.
                cohort = calibration
            if cohort.empty:
                raise ValueError(f"No calibration rows for {mode}")
            for name, quantiles in self._raw_quantiles(cohort, mode).items():
                observed = cohort[f"target_{name}_t1"]
                if name == "pqi":
                    observed = observed.where(cohort["eval_target_full_5"])
                yield (mode, name), observed, quantiles

    def _calibrate(self, point_train, subtrain, calibration):
        self.adjustments = {
            key: conformal_adjustment(observed, quantiles, self.alpha)
            for key, observed, quantiles in self._calibration_quantiles(calibration)
        }
        self.latest_observed_year_ = max(int(fold["after_eval_year"].max()) for fold in (point_train, subtrain, calibration))
        return self

    def predict_frame(self, rows: pd.DataFrame, *, allow_frozen_test: bool = False) -> BatchForecast:
        if allow_frozen_test is not True:
            refuse_frozen_rows(rows)
        if not self.adjustments or rows["as_of_year"].lt(self.latest_observed_year_).any():
            raise ValueError("Forecasts require a fitted forecaster whose training outcomes are available by as_of_year")
        if not rows.index.is_unique:
            raise ValueError("Forecast rows must have unique index keys")
        modes = input_modes(rows)
        metadata = rows[["segment_id", "as_of_year", "source_record_ids"]].assign(
            prediction_mode=modes, knowledge_kind="model_prediction", panel_row_id=rows.get("panel_row_id"),
        )
        metadata["unavailable_subindices"] = [
            tuple(name for name, missing in zip(SUBINDICES, flags) if missing)
            for flags in rows[INDEX_COLUMNS].isna().itertuples(index=False, name=None)
        ]
        metadata["case_prior_ref_ids"] = [[] for _ in range(len(rows))]
        if "k2" in self.point_model.groups:
            for mode, ref_column in PRIOR_REF_COLUMNS.items():
                if ref_column in rows:
                    eligible = modes.eq(mode)
                    metadata.loc[eligible, "case_prior_ref_ids"] = rows.loc[eligible, ref_column].map(list)
        forecasts: dict[str, list[pd.DataFrame]] = {}
        for mode, indicators in MODE_INDICES.items():
            cohort = rows.loc[modes.eq(mode)]
            if cohort.empty:
                continue
            raw_points = {name: self.point_model.predict_unclipped_index(cohort, mode, name) for name in indicators}
            points = {name: values.clip(0, 100) for name, values in raw_points.items()}
            if mode == "full_5":
                points["pqi"] = synthesize_pqi(*(points[name] for name in SUBINDICES)).clip(0, 100)
                raw_points["pqi"] = synthesize_pqi(*(raw_points[name] for name in SUBINDICES))
            for name, quantiles in self._raw_quantiles(cohort, mode).items():
                point = points[name]
                low, median, high = quantiles.T
                adjustment, _ = self.adjustments[mode, name]
                lower = np.minimum(low - adjustment, point).clip(0, 100)
                upper = np.maximum(high + adjustment, point).clip(0, 100)
                forecasts.setdefault(name, []).append(pd.DataFrame({
                    "point": point, "p10": lower, "p50": median.clip(lower, upper), "p90": upper,
                    "raw_p10": low, "raw_p90": high, "unclipped_point": raw_points[name],
                }, index=cohort.index))
        return BatchForecast(metadata, {name: pd.concat(frames).sort_index() for name, frames in forecasts.items()})

    def predict(self, request: PredictionRequest, as_of_features: Mapping | None = None) -> PredictionOutput:
        mode = request.prediction_mode
        quantile_model = self.quantile_model
        if isinstance(quantile_model, EmpiricalResidualQuantiles):
            quantile_model = quantile_model.subtrain_model
        columns = set(self.point_model.feature_names(mode) + quantile_model.feature_names(mode))
        supplied = as_of_features or {}
        row = {name: supplied.get(name, np.nan) for name in sorted(columns)}
        row.update({
            "segment_id": request.segment_id, "as_of_year": request.as_of_year,
            "source_record_ids": request.source_record_ids, "panel_row_id": request.panel_row_id,
            PRIOR_REF_COLUMNS[mode]: supplied.get(PRIOR_REF_COLUMNS[mode], request.case_prior_ref_ids),
            **{f"{name}_t": getattr(request, name) for name in SUBINDICES},
            **{f"mask_{SHORT_NAMES[name]}_t": getattr(request, name) is not None for name in SUBINDICES},
        })
        return self.predict_frame(pd.DataFrame([row])).output_for(0)
