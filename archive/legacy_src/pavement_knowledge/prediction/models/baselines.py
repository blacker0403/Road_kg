"""Persistence, service-age/lane drift, and autoregressive ridge."""

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from ..panel_builder import CATEGORICAL_FEATURES
from . import DualModeResidualRegressor


class M0aPersistence(DualModeResidualRegressor):
    def feature_names(self, mode):
        return []

    def make_estimator(self, columns):
        return DummyRegressor(strategy="constant", constant=0.0)


class _StratifiedDrift:
    def __init__(self, age_cutoffs):
        self.age_cutoffs = age_cutoffs

    def _strata(self, features):
        age = features["service_age_years"].to_numpy()
        bins = np.where(np.isnan(age), -1, np.searchsorted(self.age_cutoffs, age, side="right"))
        lanes = features["is_main_driving_lane"].fillna(-1).to_numpy(dtype=int)
        return pd.MultiIndex.from_arrays((bins, lanes), names=("service_age_bin", "main_lane"))

    def fit(self, features, delta):
        index = self._strata(features)
        self.drift = pd.Series(delta, index=index).groupby(level=[0, 1]).mean()
        self.mean_delta = float(np.mean(delta))
        return self

    def predict(self, features):
        return self.drift.reindex(self._strata(features)).fillna(self.mean_delta).to_numpy()


class M0bStratifiedDrift(DualModeResidualRegressor):
    def __init__(self, age_cutoffs):
        super().__init__()
        if list(age_cutoffs) != sorted(set(age_cutoffs)):
            raise ValueError("Service age cutoffs must be strictly increasing")
        self.age_cutoffs = age_cutoffs

    def feature_names(self, mode):
        return ["service_age_years", "is_main_driving_lane"]

    def make_estimator(self, columns):
        return _StratifiedDrift(self.age_cutoffs)


class M0cRidgeAR(DualModeResidualRegressor):
    def __init__(self, alpha: float = 10.0):
        super().__init__()
        self.alpha = alpha

    def make_estimator(self, columns):
        categorical = [name for name in columns if name in CATEGORICAL_FEATURES]
        numeric = [name for name in columns if name not in CATEGORICAL_FEATURES]
        preprocessing = ColumnTransformer([
            ("numeric", make_pipeline(
                SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
                StandardScaler(),
            ), numeric),
            ("categorical", OneHotEncoder(handle_unknown="ignore", sparse_output=False), categorical),
        ])
        return make_pipeline(preprocessing, Ridge(alpha=self.alpha))
