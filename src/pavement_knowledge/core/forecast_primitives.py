"""Shared feature encoding, Markov reference chain and forecast scoring."""

from dataclasses import dataclass
from pathlib import Path
import pickle

import duckdb
import numpy as np
import pandas as pd
import yaml
from catboost import CatBoostClassifier
from scipy.optimize import brentq
from scipy.special import expit, logit, softmax
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import precision_recall_curve

from .panel_builder import SUBINDICES

CONFIG = Path(__file__).resolve().parents[3] / "configs/prediction_v3_1/forecast_primitives.yaml"
SETTINGS = yaml.safe_load(CONFIG.read_text())
V1 = SETTINGS["baseline"]
FIT_MAINTENANCE_FLAG = "fit_has_t_or_t1_maint_by_cutoff"


@dataclass(frozen=True)
class StateSpaceSpec:
    indicator: str
    labels: tuple[str, ...]
    lower_bounds: tuple[float, ...]

    def __post_init__(self):
        if (len(self.labels) != len(self.lower_bounds) + 1 or len(self.labels) < 2
                or len(set(self.labels)) != len(self.labels)
                or not 0 < self.lower_bounds[-1] <= self.lower_bounds[0] <= 100
                or any(a <= b for a, b in zip(self.lower_bounds, self.lower_bounds[1:]))):
            raise ValueError(f"Invalid descending state bounds for {self.indicator}")

    @property
    def n_states(self):
        return len(self.labels)

    @property
    def edges(self):
        return np.array([100, *self.lower_bounds, 0], dtype=float)


def load_state_spaces(config):
    specs = {}
    for indicator, states in config["state_spaces"].items():
        bounds = tuple(states.values())
        if not bounds or bounds[-1] is not None or None in bounds[:-1]:
            raise ValueError(f"Expected an open tail for {indicator}")
        specs[indicator] = StateSpaceSpec(indicator, tuple(states), tuple(map(float, bounds[:-1])))
    return specs


def _float_array(values):
    if isinstance(values, (pd.Series, pd.DataFrame)):
        return values.to_numpy(dtype=float, na_value=np.nan)
    return np.asarray(values, dtype=float)


def cutoff_maintenance_flag(panel_df, duckdb_path, cutoff_year) -> pd.Series:
    """Flag training transitions with mapped t/t+1 maintenance evidence by the fit cutoff."""
    keys = panel_df[["segment_id", "as_of_year"]]
    # Match panel_builder's maintenance_source on the observation's route, lane and interval.
    with duckdb.connect(str(duckdb_path), read_only=True) as connection:
        connection.register("markov_cutoff_keys", keys)
        flagged = connection.execute("""
            WITH maintenance_source AS (
                SELECT m.segment_id, m.event_id, min(src.source_eval_year) AS first_evidence_year
                FROM segment_maintenance_mapping m JOIN segment_master s USING (segment_id)
                JOIN maintenance_event_observations eo USING (event_id)
                JOIN maintenance_observations o USING (observation_id)
                JOIN maintenance_observation_sources src USING (observation_id)
                WHERE o.route_id = s.route_id AND o.direction_code = s.direction_code
                  AND (o.lane_code = s.lane_code OR o.lane_code IS NULL)
                  AND o.start_stake_m < s.end_stake_m AND o.end_stake_m > s.start_stake_m
                  AND NOT src.is_backfilled_into_earlier_table AND src.source_eval_year >= o.reported_year
                GROUP BY m.segment_id, m.event_id
            )
            SELECT DISTINCT p.segment_id, p.as_of_year
            FROM markov_cutoff_keys p JOIN segment_maintenance_mapping m ON m.segment_id = p.segment_id
            JOIN maintenance_source src ON src.segment_id = m.segment_id AND src.event_id = m.event_id
            WHERE m.reported_year IN (p.as_of_year, p.as_of_year + 1) AND src.first_evidence_year <= ?
        """, [cutoff_year]).df()
    return pd.Series(pd.MultiIndex.from_frame(keys).isin(pd.MultiIndex.from_frame(flagged)),
                     index=panel_df.index, name=FIT_MAINTENANCE_FLAG)


def encode_states(scores, spec):
    """Encode finite scores, with -1 reserved for missing/nonfinite values."""
    scores = _float_array(scores)
    return np.where(np.isfinite(scores), spec.n_states - 1 - np.searchsorted(
        spec.lower_bounds[::-1], scores, side="right",
    ), -1)


PCI = load_state_spaces(V1)["pci_standard"]


def states(scores):
    return encode_states(scores, PCI)


def traffic(rows):
    return rows.heavy_vehicle_veh_per_day.to_numpy(float)


class SoftConstrainedMarkov:
    """Smooth rows toward local moves, retain recoveries and recalibrate tail odds on held blocks."""

    def fit(self, training):
        fit = training[training.partition != "prob"]
        cal = training[training.partition == "prob"]
        a, b = states(fit.pci_standard_t), states(fit.target_pci_standard_t1)
        n = PCI.n_states
        self.counts = np.bincount(a*n+b, minlength=n*n).reshape(n, n)
        distance = np.subtract.outer(np.arange(n), np.arange(n))
        prior = softmax(-abs(distance) - .5*(distance > 0), axis=1)
        counts = self.counts + SETTINGS["smoothing_count"]*prior
        self.matrix = counts/counts.sum(axis=1, keepdims=True)
        self.means = np.array([fit.target_pci_standard_t1[b == j].mean() if (b == j).any()
                               else PCI.edges[j:j+2].mean() for j in range(n)])
        self.truck_median = np.nanmedian(traffic(fit))
        # Condition the common exposure slopes on origin state. Centre within state.
        x = self.exposures(fit)
        self.center = np.array([x[a == j].mean(axis=0) if (a == j).any() else x.mean(axis=0)
                                for j in range(n)])
        features = np.column_stack((np.eye(n)[a], x-self.center[a]))
        self.slopes = LogisticRegression(max_iter=500).fit(features, b >= 4).coef_[0, -2:]
        self.tail = logit(self.matrix[:, 4:].sum(axis=1))
        origins = states(cal.pci_standard_t)
        logits = self.tail[origins] + (self.exposures(cal)-self.center[origins]) @ self.slopes
        target = ((cal.target_pci_standard_t1 < 90).sum()+.5)/(len(cal)+1)
        self.intercept = brentq(lambda shift: expit(logits+shift).mean()-target, -50, 50)
        self.calibration_rate = target
        return self

    def exposures(self, rows, offset=0, growth=0.):
        trucks = np.nan_to_num(traffic(rows), nan=self.truck_median)
        return np.column_stack(((rows.service_age_years.to_numpy(float)+offset)/10,
                                np.log1p(trucks*(1+growth)**offset)))

    def step(self, rows, offset, growth=0.):
        shift = self.exposures(rows, offset, growth) @ self.slopes
        tail = expit(self.tail + self.intercept - self.center @ self.slopes + shift[:, None])
        result = np.empty((len(rows), *self.matrix.shape))
        for cols, mass in [(slice(4), 1-tail), (slice(4, None), tail)]:
            part = self.matrix[:, cols]
            result[:, :, cols] = mass[:, :, None]*(part/part.sum(axis=1, keepdims=True))
        return result


INDICES = (*SUBINDICES, "pqi")
HISTORY_SUFFIXES = ("t_minus_1", "t_minus_2", "delta_prev_1y", "slope_prev_2y", "rolling_min_le_t", "rolling_std_le_t")
K1_COLUMNS = (
    "distress_item_count_t", "weighted_damage_norm_m2_t", "damage_density_pct_t",
    "distress_alligator_structural_count_t", "distress_alligator_flag_t",
    "distress_long_trans_count_t", "distress_deformation_count_t", "distress_surface_defect_count_t",
    "patch_gap_t", "patch_trace_item_count_t", "dr_standard_pct_t", "pssi_t", "mask_pssi_t",
    "surface_thickness_cm", "base_thickness_cm", "cushion_thickness_cm", "total_thickness_cm",
    "structure_category", "base_category", "has_modified_binder", "wearing_material_family",
    "has_thickness_conflict", "natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day",
    "heavy_vehicle_ratio_pct", "traffic_lag_years", "traffic_source_granularity",
    "traffic_has_quality_flag", "traffic_is_suspected_outlier", "traffic_confidence_status",
    "service_age_years", "design_deflection_001mm", "prior_maint_count_lt_t",
    "years_since_prior_maint_lt_t", "has_same_year_t_maint",
    "prior_direction_candidate_maint_count_lt_t", "has_same_year_t_direction_candidate_maint",
    "has_maint_conflict_le_t",
)
CATEGORICAL_FEATURES = frozenset((
    "lane_code", "direction_code", "structure_category", "base_category",
    "wearing_material_family", "traffic_source_granularity", "traffic_confidence_status",
))
BASE = [f"{i}_{s}" for i in SUBINDICES for s in ("t", *HISTORY_SUFFIXES)] + ["history_length_years"]
PLAIN = ["pci_repaired_t", "pssi_t", "distress_item_count_t", "dr_standard_pct_t",
         "surface_thickness_cm", "base_thickness_cm", "total_thickness_cm", "service_age_years",
         "design_deflection_001mm", *SETTINGS["traffic_caps"], "traffic_outlier_mask", "lane_code", "direction_code"]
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
PARAMS = dict(**SETTINGS["catboost"], random_seed=SETTINGS["seed"], allow_writing_files=False,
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


class ForecastUnpickler(pickle.Unpickler):
    """Load trusted Phase F bundles without installing the old prediction package."""

    def find_class(self, module, name):
        if (module, name) == ("pavement_knowledge.prediction_v2.models_v2", "Features"):
            return Features
        return super().find_class(module, name)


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
        for i in ("pci_standard", "pqi"):
            y, b = values(train, i)[1], values(calibration, i)[1]
            ok, valid = np.isfinite(y), np.isfinite(b)
            if i == "pqi":
                ok &= train.input_mode.eq("full_5").to_numpy()
                valid &= calibration.input_mode.eq("full_5").to_numpy()
            head = Binary().fit(x[ok], y[ok] < 90, z[valid], b[valid] < 90)
            self.models[i] = head
            prob = head.predict(z)
            for mode in (("full_5", "pci_fallback") if i == "pci_standard" else ("full_5",)):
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
        return pd.DataFrame({
            "prob_pci_standard_lt90": self.models["pci_standard"].predict(x),
            "pci_standard_risk_threshold": [self.thresholds["pci_standard", mode] for mode in rows.input_mode],
            "prob_pqi_lt90": pqi,
            "pqi_risk_threshold": np.where(full, self.thresholds["pqi", "full_5"], np.nan),
            "pqi_risk_status": np.where(full, "available", "unavailable_pci_only"),
            "knowledge_kind": "model_prediction", "advisory_only": True,
            "prediction_mode": rows.input_mode, "regime_tag": rows.regime_tag,
        }, index=rows.index)


def add_priors(rows, panel, cases, held_route=None):
    """Rank independently within each donor route. Calibration blocks never donate outcomes."""
    cfg = SETTINGS["priors"]
    donor = panel.partition.eq("fit") & panel.route_id.ne(held_route)
    pool = panel.loc[donor].sort_values(["after_eval_year", "panel_row_id"], ascending=[False, True])
    p6 = cases[cases.fit_blocks & cases.route_id.ne(held_route)]
    # Route-prefixed km keys imply disjoint blocks whenever routes differ.
    if not all(b.startswith(r+"_KM") for b, r in zip(rows.spatial_block_id, rows.route_id)):
        raise ValueError("Unscoped block")
    profiles = pd.DataFrame(dict(year=rows.as_of_year, route=rows.route_id,
                                 tier=(rows.pci_standard_t // 2).astype(int),
                                 structure=rows.structure_category.fillna("unknown"), mode=rows.input_mode))
    groups = profiles.groupby(list(profiles), sort=True).indices
    deltas = panel.target_delta_pci_standard.to_numpy()
    blocks = panel.spatial_block_id.to_numpy()
    routes = panel.route_id.to_numpy()
    after = panel.after_eval_year.to_numpy()
    donors = {}
    for r, part in pool.groupby("route_id"):
        donors[r] = (part.panel_row_id.to_numpy(), part.pci_standard_t.to_numpy(),
                     part.structure_category.fillna("unknown").to_numpy(), part.input_mode.to_numpy())
    cache, records = {}, []
    group_no = np.empty(len(rows), dtype=int)
    for (year, route, tier, struct, mode), positions in groups.items():
        group_no[positions] = len(records)
        refs = []
        center = min(100, 2*tier + 1)
        for r, (ids, pci, structure, modes) in donors.items():
            if r == route:
                continue
            key = (year, tier, struct, mode, r)
            if key not in cache:
                eligible = np.flatnonzero(after[ids] <= year)
                distance = (abs(pci[eligible]-center) + 3*(structure[eligible] != struct)
                            + 2*(modes[eligible] != mode))
                counts, selected = {}, []
                for i in ids[eligible[np.argsort(distance, kind="stable")]]:
                    b = blocks[i]
                    if counts.get(b, 0) >= cfg["per_block"]:
                        continue
                    counts[b] = counts.get(b, 0)+1
                    selected.append(int(i))
                    if len(selected) == cfg["per_route"]:
                        break
                cache[key] = selected
            refs.extend(cache[key])
        weights = 0.8 ** (year - after[refs])
        if refs:
            weights /= weights.sum()
        shares = np.array([weights[routes[refs] == r].sum() for r in set(routes[refs])])
        eligible = p6[(p6.route_id != route) & (p6.after_eval_year <= year) & (p6.evidence_year <= year)
                      & (p6.max_child_after_eval_year <= year)]
        matched = eligible[(eligible.structure == struct) & (abs(eligible.pci-center) <= 3)]
        n, k = len(matched), cfg["shrinkage"]
        records.append(dict(k2c_ref_row_ids=refs, k2c_route_entropy=float(-np.sum(shares*np.log(shares))),
                            k2c_effective_sample_size=1/(weights@weights) if refs else 0.,
                            k2c_distinct_blocks=len(set(blocks[refs])),
                            k2c_pci_delta=weights@deltas[refs] if refs else np.nan,
                            k2d_ref_case_ids=matched.case_id.tolist(), k2d_global_case_ids=eligible.case_id.tolist(),
                            k2d_support_count=n, k2d_shrinkage_weight=n/(n+k),
                            k2d_pci_delta=(matched.delta.sum()+k*eligible.delta.mean())/(n+k)))
    return pd.DataFrame(records).iloc[group_no].set_axis(rows.index)


def winkler_score(y, lo, hi, alpha=.20):
    return np.subtract(hi, lo) + (2/alpha)*np.maximum(0, np.maximum(np.subtract(lo, y), np.subtract(y, hi)))


def pinball_loss(y, q, tau):
    e = np.subtract(y, q)
    return np.maximum(tau*e, (tau-1)*e)


def quantile_crps(y, quantile_matrix, taus):
    """Trapezoid approximation of twice the integrated pinball, flat exterior quantiles."""
    grid = np.r_[0., taus, 1.]
    q = np.pad(quantile_matrix, ((0, 0), (1, 1)), mode="edge")
    return 2*np.trapezoid(pinball_loss(np.asarray(y)[:, None], q, grid), grid, axis=1)


def probabilities(logits, base, temperature):
    scores = logits / temperature
    scores[base >= 100, 2] = -np.inf
    scores[base <= 0, 0] = -np.inf
    return softmax(scores, axis=1)


def state_logits(head, x):
    if isinstance(head, np.ndarray):
        return np.tile(head, (len(x), 1))
    logits = np.full((len(x), 3), -30.)
    logits[:, head.classes_.astype(int)] = head.predict(x, prediction_type="RawFormulaVal")
    return logits
