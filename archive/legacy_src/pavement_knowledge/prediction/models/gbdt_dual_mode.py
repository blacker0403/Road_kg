"""Configurable CPU gradient boosting for the five indices and dedicated PCI fallback."""

from __future__ import annotations

import numpy as np
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.inspection import permutation_importance
from sklearn.pipeline import make_pipeline

from ..panel_builder import CATEGORICAL_FEATURES, FEATURE_GROUPS
from . import MODE_INDICES, DualModeResidualRegressor


def _observed_columns(frame):
    return frame.columns[frame.notna().any()].tolist()


class _SeparateQuantiles:
    def __init__(self, estimators):
        self.estimators = estimators

    def fit(self, features, delta):
        for estimator in self.estimators:
            estimator.fit(features, delta)
        return self

    def predict(self, features):
        return np.column_stack([estimator.predict(features) for estimator in self.estimators])


class DualModeGBDT(DualModeResidualRegressor):
    def __init__(
        self, groups=("base",), *, backend="catboost", iterations=240, max_depth=5, learning_rate=0.05,
        threads=4, random_seed=42, quantiles: tuple[float, ...] | None = None,
    ):
        super().__init__(tuple(groups))
        if backend not in {"catboost", "hist_gbdt", "lightgbm"}:
            raise ValueError(f"Unknown GBDT backend: {backend}")
        self.backend = backend
        self.iterations = iterations
        self.max_depth = max_depth
        self.learning_rate = learning_rate
        self.threads = threads
        self.random_seed = random_seed
        self.quantiles = quantiles

    def feature_matrix(self, rows, mode):
        matrix = super().feature_matrix(rows, mode)
        if self.backend != "catboost":
            for column in matrix.columns.intersection(list(CATEGORICAL_FEATURES)):
                matrix[column] = matrix[column].astype("category")
        return matrix

    def make_estimator(self, columns):
        if self.backend == "catboost":
            from catboost import CatBoostRegressor

            loss = "RMSE" if self.quantiles is None else "MultiQuantile:alpha=" + ",".join(map(str, self.quantiles))
            return CatBoostRegressor(
                loss_function=loss, iterations=self.iterations, depth=self.max_depth, learning_rate=self.learning_rate,
                cat_features=[name for name in columns if name in CATEGORICAL_FEATURES], one_hot_max_size=32,
                random_seed=self.random_seed, thread_count=self.threads, allow_const_label=True,
                bootstrap_type="No", allow_writing_files=False, verbose=False,
            )
        if self.quantiles is None:
            return self._single_estimator(None)
        return _SeparateQuantiles([self._single_estimator(q) for q in self.quantiles])

    def _single_estimator(self, quantile):
        if self.backend == "hist_gbdt":
            # The histogram binner requires at least one observation in each numeric column.
            observed = ColumnTransformer(
                [("observed", "passthrough", _observed_columns)], verbose_feature_names_out=False,
            ).set_output(transform="pandas")
            estimator = HistGradientBoostingRegressor(
                loss="squared_error" if quantile is None else "quantile", quantile=quantile,
                max_iter=self.iterations, max_depth=self.max_depth, learning_rate=self.learning_rate,
                categorical_features="from_dtype", early_stopping=False, random_state=self.random_seed,
                l2_regularization=1.0,
            )
            return make_pipeline(observed, estimator)
        from lightgbm import LGBMRegressor

        loss = {"objective": "regression"} if quantile is None else {"objective": "quantile", "alpha": quantile}
        return LGBMRegressor(
            **loss, n_estimators=self.iterations, max_depth=self.max_depth, num_leaves=2 ** self.max_depth,
            learning_rate=self.learning_rate, n_jobs=self.threads, random_state=self.random_seed,
            deterministic=True, force_col_wise=True, verbosity=-1,
        )

    def feature_importance(self, validation, model_name):
        """Report fitted tree importance, or validation permutation importance for HistGBDT."""
        rows = []
        for mode, indicators in MODE_INDICES.items():
            columns = self.feature_names(mode)
            groups = {name: group for group in self.groups for name in FEATURE_GROUPS[group][mode]}
            cohort = validation[validation["input_mode"].eq(mode)]
            for indicator in indicators:
                estimator = self.estimators[mode, indicator]
                known = cohort[cohort[f"target_delta_{indicator}"].notna()]
                if mode == "full_5":
                    known = known[known["eval_target_full_5"]]
                n_val = None
                if self.backend == "catboost":
                    method, values = "catboost_prediction_values_change", estimator.get_feature_importance()
                elif self.backend == "lightgbm":
                    method, values = "lightgbm_gain", estimator.booster_.feature_importance(importance_type="gain")
                else:
                    sample = known.sample(n=min(1_500, len(known)), random_state=self.random_seed)
                    n_val = len(sample)
                    method = "validation_permutation_delta_mae"
                    values = permutation_importance(
                        estimator, self.feature_matrix(sample, mode), sample[f"target_delta_{indicator}"],
                        scoring="neg_mean_absolute_error", n_repeats=3, random_state=self.random_seed,
                    ).importances_mean
                rows.extend({
                    "model": model_name, "mode": mode, "indicator": indicator, "feature": name,
                    "feature_group": groups[name], "method": method, "importance": float(importance),
                    "n_validation_sample": n_val,
                } for name, importance in zip(columns, values))
        return rows
