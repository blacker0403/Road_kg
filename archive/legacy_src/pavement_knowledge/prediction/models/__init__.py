"""Shared fitting and prediction for the two residual forecasting modes."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..normative import SUBINDICES
from ..panel_builder import CATEGORICAL_FEATURES, INDEX_COLUMNS, feature_columns
from ..schemas import PredictionMode

MODE_INDICES = {"full_5": SUBINDICES, "pci_fallback": ("pci_standard",)}


def refuse_frozen_rows(rows: pd.DataFrame) -> None:
    if ("split" in rows and rows["split"].eq("test").any()) or (
        "is_frozen_test" in rows and rows["is_frozen_test"].any()
    ):
        raise ValueError("Frozen test rows require explicit Pred-S3 authorization")


def require_fit_rows(
    rows: pd.DataFrame, *, allow_validation_in_train: bool = False,
    split_error: str = "Fitting and calibration require train rows unless validation is explicitly authorized",
) -> None:
    refuse_frozen_rows(rows)
    ceiling = {"as_of_year": 2023, "after_eval_year": 2024}
    if any(name in rows and rows[name].gt(year).any() for name, year in ceiling.items()):
        raise ValueError("Pred-S3 fitting requires base years through 2023 and outcomes through 2024")
    authorized = allow_validation_in_train is True
    allowed = ("train", "val") if authorized else ("train",)
    if ("split" not in rows or not rows["split"].isin(allowed).all()
            or not all(name in rows and rows[name].le(year if authorized else year - 1).fillna(False).all()
                       for name, year in ceiling.items())):
        raise ValueError(split_error)


def input_modes(rows: pd.DataFrame) -> pd.Series:
    if rows["pci_standard_t"].isna().any():
        raise ValueError("An observed base-year PCI_standard is required")
    modes = rows[INDEX_COLUMNS].notna().all(axis=1).map({True: "full_5", False: "pci_fallback"})
    if "input_mode" in rows and not modes.eq(rows["input_mode"]).all():
        raise ValueError("The stored mode does not match base-year availability")
    return modes


def training_rows(rows: pd.DataFrame, mode: PredictionMode, indicator: str) -> pd.DataFrame:
    # The fallback is trained on every observed PCI transition.
    eligible = rows[f"target_delta_{indicator}"].notna()
    if mode == "full_5":
        eligible &= input_modes(rows).eq("full_5")
    return rows.loc[eligible]


class DualModeResidualRegressor:
    """Fit one residual predictor per available output in each mode."""

    def __init__(self, groups: tuple[str, ...] = ("base",)):
        self.groups = groups
        self.estimators = {}

    def feature_names(self, mode: PredictionMode) -> list[str]:
        return feature_columns(mode, self.groups)

    def feature_matrix(self, rows: pd.DataFrame, mode: PredictionMode) -> pd.DataFrame:
        columns = self.feature_names(mode)
        frame = rows[columns].copy()
        for column in columns:
            if column in CATEGORICAL_FEATURES:
                frame[column] = frame[column].astype("string").fillna("<missing>").astype(object)
            else:
                frame[column] = frame[column].astype(float)
        return frame

    def fit(self, rows: pd.DataFrame, *, allow_validation_in_train: bool = False):
        require_fit_rows(rows, allow_validation_in_train=allow_validation_in_train)
        input_modes(rows)
        fitted = {}
        for mode, indicators in MODE_INDICES.items():
            for indicator in indicators:
                eligible = training_rows(rows, mode, indicator)
                if eligible.empty:
                    raise ValueError(f"No observed transitions for {mode}/{indicator}")
                matrix = self.feature_matrix(eligible, mode)
                estimator = self.make_estimator(list(matrix.columns))
                estimator.fit(matrix, eligible[f"target_delta_{indicator}"].to_numpy(dtype=float))
                fitted[mode, indicator] = estimator
        self.estimators = fitted
        return self

    def make_estimator(self, columns: list[str]):
        raise NotImplementedError

    def predict_unclipped_index(self, rows: pd.DataFrame, mode: PredictionMode, indicator: str) -> np.ndarray:
        delta = np.asarray(self.estimators[mode, indicator].predict(self.feature_matrix(rows, mode)))
        current = rows[f"{indicator}_t"].to_numpy(dtype=float)
        return current + delta if delta.ndim == 1 else current[:, None] + delta

    def predict_index(self, rows: pd.DataFrame, mode: PredictionMode, indicator: str) -> np.ndarray:
        return self.predict_unclipped_index(rows, mode, indicator).clip(0, 100)
