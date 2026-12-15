"""Conditional raw quantiles and held-block, locally scaled marginal and joint regions."""
import math

import numpy as np
import pandas as pd
from catboost import CatBoostRegressor

from . import CFG, META
from .models_v2 import INDICES, SUBINDICES, PARAMS, PCI, values


def strata(rows):
    tier = np.select([rows.pci_standard_t < 90, rows.pci_standard_t < 96], ["<90", "90-96"], default=">=96")
    return pd.DataFrame({"mode": rows.input_mode, "tier": tier,
                         "history": np.where(rows.history_length_years == 1, "1", ">=2")}, index=rows.index)


def radius(scores, alpha):
    n = len(scores)
    rank = math.ceil((n+1)*(1-alpha))
    return float(np.partition(scores, rank-1)[rank-1]) if rank <= n else np.inf


class StratifiedConformal:
    def __init__(self, model, alpha=CFG["alpha"]):
        self.model, self.alpha = model, alpha
        self.quantiles, self.radii = {}, {}

    def raw(self, rows):
        x = self.model.features.transform(rows)
        result, scales = {}, {}
        for i in INDICES:
            base = rows[i+"_t"].to_numpy(float)
            raw = np.sort(self.quantiles[i].predict(x), axis=1) + base[:, None]
            low, high = np.clip(raw, 0, 100).T
            if i != PCI:
                low[rows.input_mode != "full_5"] = high[rows.input_mode != "full_5"] = np.nan
            result[i+"_raw_p10"], result[i+"_raw_p90"] = low, high
            scales[i] = np.maximum((high-low)/2, 0.5)
        return result, scales

    def fit(self, train, calibration, probability_blocks):
        reserved = set(calibration.spatial_block_id)
        if reserved & (set(train.spatial_block_id) | set(probability_blocks)):
            raise ValueError("Interval calibration blocks must be held out")
        x = self.model.features.transform(train)
        for i in INDICES:
            base, y = values(train, i)
            ok = np.isfinite(base+y)
            if i != PCI:
                ok &= train.input_mode.eq("full_5").to_numpy()
            self.quantiles[i] = CatBoostRegressor(loss_function="MultiQuantile:alpha=0.1,0.9",
                                                  **PARAMS).fit(x[ok], (y-base)[ok])
        return self.calibrate(self.scores(calibration))

    def scores(self, calibration):
        pred = self.model.predict(calibration)
        _, scales = self.raw(calibration)
        scores = {i: abs(values(calibration, i)[1]-pred[i+"_forecast"].to_numpy())/scales[i] for i in INDICES}
        scores["joint_5"] = np.max([scores[i] for i in SUBINDICES], axis=0)
        return strata(calibration).assign(**scores, as_of_year=calibration.as_of_year,
                                          panel_row_id=calibration.panel_row_id)

    def calibrate(self, groups):
        self.radii = {}
        scores = {i: groups[i].to_numpy() for i in (*INDICES, "joint_5")}
        for cols in (["mode"], ["mode", "tier"], ["mode", "tier", "history"]):
            for key, idx in groups.groupby(cols).indices.items():
                key = key if isinstance(key, tuple) else (key,)
                for i, s in scores.items():
                    valid = s[idx][np.isfinite(s[idx])]
                    if len(valid) >= 25 or (len(key) == 1 and len(valid)):
                        self.radii[i, key] = (radius(valid, self.alpha), len(valid))
        return self

    def predict(self, rows, forecasts=None):
        if forecasts is None:
            forecasts = self.model.predict(rows)
        out, scales = self.raw(rows)
        groups = strata(rows)
        radii = {i: np.full(len(rows), np.nan) for i in (*INDICES, "joint_5")}
        for key, idx in groups.groupby(["mode", "tier", "history"]).indices.items():
            for i, dest in radii.items():
                if i != PCI and key[0] != "full_5":
                    continue
                dest[idx] = next(self.radii[i, key[:j]][0] for j in (3, 2, 1) if (i, key[:j]) in self.radii)
        for i in INDICES:
            point = forecasts[i+"_forecast"].to_numpy()
            for label, r in [("conformal", radii[i]), ("joint", radii["joint_5"])]:
                if i == "pqi" and label == "joint":
                    continue
                out[f"{i}_{label}_lo"] = np.maximum(0, point-r*scales[i])
                out[f"{i}_{label}_hi"] = np.minimum(100, point+r*scales[i])
        return pd.DataFrame({**out, **META, "regime_tag": rows.regime_tag, "prediction_mode": rows.input_mode},
                            index=rows.index)
