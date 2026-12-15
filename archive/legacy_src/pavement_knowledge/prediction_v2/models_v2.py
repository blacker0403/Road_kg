"""Frozen feature ladder, calibrated binary heads and conditional residual regression."""
import numpy as np
import pandas as pd
from catboost import CatBoostClassifier, CatBoostRegressor
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import precision_recall_curve

from pavement_knowledge.prediction.normative import SUBINDICES, synthesize_pqi
from pavement_knowledge.prediction.panel_builder import K1_COLUMNS, HISTORY_SUFFIXES, CATEGORICAL_FEATURES
from . import CFG, META
from .panel_v2 import INDICES

PCI = SUBINDICES[0]
BASE = [f"{i}_{s}" for i in SUBINDICES for s in ("t", *HISTORY_SUFFIXES)] + ["history_length_years"]
PLAIN = ["pci_repaired_t", "pssi_t", "distress_item_count_t", "dr_standard_pct_t",
         "surface_thickness_cm", "base_thickness_cm", "total_thickness_cm", "service_age_years",
         "design_deflection_001mm", *CFG["traffic_caps"], "traffic_outlier_mask", "lane_code", "direction_code"]
K1 = list(dict.fromkeys([*PLAIN, *K1_COLUMNS, "structure_effective_time_unknown",
                         "years_since_last_surface_maint", "segment_length_m", "is_standard_100m"]))
K2A = ["left_same_struct_t", "right_same_struct_t", "is_structure_boundary_t", "gated_neighbor_count_t",
       *[f"{i}_{s}_t" for i in INDICES for s in ("gated_neighbor_mean", "spatial_residual")]]
K2B = ["adjacent_lane_count_t", "lateral_same_struct_t", "lateral_gated_count_t",
       *[f"{i}_{s}_t" for i in INDICES for s in ("adjacent_lane_mean", "lateral_difference")]]
K2C = ["k2c_route_entropy", "k2c_effective_sample_size", "k2c_distinct_blocks", "k2c_pci_delta"]
K2D = ["k2d_support_count", "k2d_shrinkage_weight", "k2d_pci_delta"]
STAGES = {"TwoStage-Base": BASE, "TwoStage+PlainTabular": BASE+PLAIN,
          "TwoStage+K1(OntologyAligned)": BASE+K1, "TwoStage+K1+K2a": BASE+K1+K2A,
          "TwoStage+K1+K2ab": BASE+K1+K2A+K2B, "TwoStage+K1+K2abc": BASE+K1+K2A+K2B+K2C,
          "TwoStage+K1+K2abcd": BASE+K1+K2A+K2B+K2C+K2D}
MAIN = list(STAGES)[-1]
ALIGNED = list(STAGES)[2]
PERSIST = "M0a-Persistence"
LOSSES = {"CatBoost-RMSE (M1-Base)": "RMSE", "CatBoost-MAE": "MAE", "CatBoost-Huber": "Huber:delta=1"}
PARAMS = dict(**CFG["catboost"], random_seed=CFG["seed"], allow_writing_files=False,
              verbose=False, bootstrap_type="No", allow_const_label=True)


class Features:
    """One numeric representation for all learners. Learn the dummy vocabulary on fit blocks."""
    def __init__(self, columns):
        self.columns = columns

    def transform(self, rows, fit=False):
        data = rows[self.columns].copy()
        if "has_thickness_conflict" in data:
            for c in ["surface_thickness_cm", "base_thickness_cm", "total_thickness_cm", "cushion_thickness_cm"]:
                data[c] = data[c].mask(data.has_thickness_conflict.eq(True).fillna(False))
        cats = sorted(set(data) & CATEGORICAL_FEATURES)
        data = pd.get_dummies(data, columns=cats, dummy_na=True)
        if fit:
            self.names = data.columns[data.nunique(dropna=False) > 1].tolist()
        return data.reindex(columns=self.names, fill_value=0).to_numpy(dtype=np.float32, na_value=np.nan)


def values(rows, indicator):
    return rows[f"{indicator}_t"].to_numpy(float), rows[f"target_{indicator}_t1"].to_numpy(float)


def point_frame(rows, estimates, **extra):
    scores = {f"{i}_forecast": y for i, y in estimates.items()}
    if len(estimates) == 5:
        scores["pqi_forecast"] = synthesize_pqi(*(estimates[i] for i in SUBINDICES))
    frame = pd.DataFrame({**scores, **extra, **META, "prediction_mode": rows.input_mode,
                          "regime_tag": rows.regime_tag}, index=rows.index)
    # Partial observations can inform PCI, but cannot authorize a Full-5 score output.
    auxiliary = [c for c in frame if c.startswith(tuple(i+"_" for i in INDICES[1:]))
                 and c.endswith(("_forecast", "_prob_full_score", "_conditional_below_100"))]
    if auxiliary:
        frame.loc[rows.input_mode.eq("pci_fallback"), auxiliary] = np.nan
    return frame


class Binary:
    """Platt scaling on independent blocks, with pooled estimates for single-class strata."""
    def fit(self, x, y, val, truth):
        self.model = self.scaler = None
        self.constant = (y.sum()+0.5)/(len(y)+1)
        if len(np.unique(y)) == 2:
            self.model = CatBoostClassifier(**PARAMS).fit(x, y.astype(int))
            if len(np.unique(truth)) == 2:
                self.scaler = LogisticRegression(C=1).fit(self.logit(val), truth)
        return self

    def logit(self, x):
        return self.model.predict(x, prediction_type="RawFormulaVal").reshape(-1, 1)

    def predict(self, x):
        if self.model is None:
            return np.full(len(x), self.constant)
        if self.scaler is None:
            return self.model.predict_proba(x)[:, 1]
        return self.scaler.predict_proba(self.logit(x))[:, 1]


class ResidualGBDT:
    def __init__(self, loss="RMSE", columns=BASE):
        self.features = Features(columns)
        self.loss = loss
        self.models = {}

    def fit(self, train, indicators=SUBINDICES):
        x = self.features.transform(train, fit=True)
        for i in indicators:
            base, y = values(train, i)
            ok = np.isfinite(y+base)
            self.models[i] = CatBoostRegressor(loss_function=self.loss, **PARAMS).fit(x[ok], (y-base)[ok])
        return self

    def predict(self, rows):
        x = self.features.transform(rows)
        return point_frame(rows, {i: np.clip(rows[i+"_t"].to_numpy(float)+m.predict(x), 0, 100)
                                  for i, m in self.models.items()})


def no_current_maintenance_evidence(rows):
    # Retrospective t+1 flags can include annotations first recorded after the fitting cutoff.
    return ~(rows.has_same_year_t_maint | rows.has_same_year_t_direction_candidate_maint |
             rows.has_maint_conflict_le_t).to_numpy(bool)


class TwoStageFullScoreGBDT:
    def __init__(self, columns=STAGES[MAIN]):
        self.features = Features(columns)
        self.models = {}
        self.diagnostics = {}

    def fit(self, train, calibration, indicators=SUBINDICES, diagnostics=True):
        if set(train.spatial_block_id) & set(calibration.spatial_block_id):
            raise ValueError("Probability calibration shares fit blocks")
        x = self.features.transform(train, fit=True)
        z = self.features.transform(calibration)
        for i in indicators:
            base, y = values(train, i)
            a, b = values(calibration, i)
            ok, valid = np.isfinite(base+y), np.isfinite(a+b)
            binary = Binary().fit(x[ok], y[ok] == 100, z[valid], b[valid] == 100)
            below = ok & (y < 100)
            reg = CatBoostRegressor(**PARAMS).fit(x[below], (y-base)[below]) if below.any() else None
            self.models[i] = binary, reg
        if diagnostics:
            t = no_current_maintenance_evidence(train)
            c = no_current_maintenance_evidence(calibration)
            for name, sign in [("degrade", -1), ("recover", 1)]:
                self.diagnostics[name] = Binary().fit(x[t], sign*train.target_delta_pci_standard.to_numpy()[t] > 2,
                                                       z[c], sign*calibration.target_delta_pci_standard.to_numpy()[c] > 2)
        return self

    def predict(self, rows):
        x = self.features.transform(rows)
        estimates, extra = {}, {}
        for i, (binary, reg) in self.models.items():
            base = rows[i+"_t"].to_numpy(float)
            p = np.where(np.isfinite(base), binary.predict(x), np.nan)
            mu = np.clip(base + (reg.predict(x) if reg else 0), 0, 99.999999)
            estimates[i] = p*100 + (1-p)*mu
            extra[("" if i == PCI else i+"_")+"prob_full_score"] = p
            extra[i+"_conditional_below_100"] = mu
        if self.diagnostics:
            probs = np.array([m.predict(x) for m in self.diagnostics.values()])
            probs /= np.maximum(1, probs.sum(axis=0))
            extra.update(p_degrade=probs[0], p_recover=probs[1], p_stable=np.maximum(0, 1-probs.sum(axis=0)))
        return point_frame(rows, estimates, **extra)


class RiskWarningModel:
    """Direct PCI events in both modes and PQI events only for Full-5 inputs."""
    def __init__(self):
        self.features = Features(STAGES[MAIN] + ["input_mode_fallback"])
        self.models, self.thresholds = {}, {}

    def matrix(self, rows, fit=False):
        return self.features.transform(rows.assign(input_mode_fallback=rows.input_mode.eq("pci_fallback")), fit)

    def fit(self, train, calibration):
        if set(train.spatial_block_id) & set(calibration.spatial_block_id):
            raise ValueError("Risk calibration shares fit blocks")
        x, z = self.matrix(train, True), self.matrix(calibration)
        for i in (PCI, "pqi"):
            y, b = values(train, i)[1], values(calibration, i)[1]
            ok, valid = np.isfinite(y), np.isfinite(b)
            if i == "pqi":
                ok &= train.input_mode.eq("full_5").to_numpy()
                valid &= calibration.input_mode.eq("full_5").to_numpy()
            head = Binary().fit(x[ok], y[ok] < 90, z[valid], b[valid] < 90)
            self.models[i] = head
            prob = head.predict(z)
            for mode in (("full_5", "pci_fallback") if i == PCI else ("full_5",)):
                use = valid & calibration.input_mode.eq(mode).to_numpy()
                if (b[use] < 90).sum() < 5:
                    use = valid
                # F2 weights recall more highly for the inspection screen.
                precision, recall, cut = precision_recall_curve(b[use] < 90, prob[use])
                f2 = 5*precision*recall / np.maximum(4*precision+recall, 1e-12)
                self.thresholds[i, mode] = float(cut[np.argmax(f2[:-1])])
        return self

    def predict(self, rows):
        x = self.matrix(rows)
        full = rows.input_mode.eq("full_5").to_numpy()
        pqi = np.full(len(rows), np.nan)
        if full.any():
            pqi[full] = self.models["pqi"].predict(x[full])
        return point_frame(
            rows, {}, prob_pci_standard_lt90=self.models[PCI].predict(x),
            pci_standard_risk_threshold=[self.thresholds[PCI, mode] for mode in rows.input_mode],
            prob_pqi_lt90=pqi, pqi_risk_threshold=np.where(full, self.thresholds["pqi", "full_5"], np.nan),
            pqi_risk_status=np.where(full, "available", "unavailable_pci_only"),
        )


def forecast_bundle(bundle, rows):
    """Portable 2024-cutoff two-stage inference. Keep the feature snapshot separate from outputs."""
    if rows.as_of_year.min() < bundle["trained_through"]:
        raise ValueError("Runtime bundle used before its training cutoff")
    point = bundle["model"].predict(rows)
    interval = bundle["conformal"].predict(rows, point)
    risk = bundle["risk"].predict(rows)
    for frame in (interval, risk):
        point = point.join(frame.drop(columns=point.columns.intersection(frame.columns)))
    return point.assign(model=MAIN, target_year=rows.as_of_year+1)
