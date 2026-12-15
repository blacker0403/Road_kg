"""Annual pavement state transitions, history censoring, and lane-km projections."""

from __future__ import annotations

from dataclasses import dataclass

import duckdb
import numpy as np
import pandas as pd
from catboost import CatBoostClassifier
from scipy.special import expit, rel_entr, ndtr
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.model_selection import GroupShuffleSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from ..normative import PREVENTIVE_THRESHOLDS, grade_codes

KNOWLEDGE_KIND = "model_prediction"
MAINTENANCE_FLAG = "eval_only_has_t_or_t1_maint"
FIT_MAINTENANCE_FLAG = "fit_has_t_or_t1_maint_by_cutoff"
DEFAULT_COVARIATES = {
    "numeric_dynamic": ("service_age_years", "log1p_service_age", "log1p_heavy_vehicle"),
    "numeric_static": ("surface_thickness_cm", "total_thickness_cm", "design_deflection_001mm"),
    "boolean": ("is_main_driving_lane", "traffic_is_suspected_outlier"),
    "categorical": ("structure_category", "base_category", "wearing_material_family"),
}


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


def baseline_column(rows, indicator):
    column = f"{indicator}_t"
    return "eval_only_pqi_t" if indicator == "pqi" and column not in rows else column


def supports_baseline_mode(rows, indicator):
    if indicator == "pci_standard":
        return np.ones(len(rows), dtype=bool)
    return rows["input_mode"].eq("full_5").fillna(False).to_numpy(dtype=bool)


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


def _fit_state_scores(scores, states, spec):
    scores, states = _float_array(scores), np.asarray(states)
    medians = (spec.edges[:-1] + spec.edges[1:]) / 2
    means = medians.copy()
    for state in range(spec.n_states):
        within = scores[(states == state) & np.isfinite(scores)]
        if len(within):
            medians[state] = np.clip(np.median(within), 0, 100)
            means[state] = np.clip(within.mean(), 0, 100)
    return medians, means


def fit_state_medians(scores, states, spec):
    """Training-only state medians, with interval midpoints for empty states."""
    return _fit_state_scores(scores, states, spec)[0]


def grade_groups(spec):
    """Group states with identifiable grades; PQI's open tail pools sub-excellent grades."""
    low = spec.edges[1:]
    high = np.maximum(low, np.nextafter(spec.edges[:-1], -np.inf))
    grade_low = grade_codes(low, expressway_pci=spec.indicator == "pci_standard")
    grade_high = grade_codes(high, expressway_pci=spec.indicator == "pci_standard")
    return {
        "excellent": tuple(np.flatnonzero(grade_low == 4)),
        "good": tuple(np.flatnonzero((grade_low == 3) & (grade_high == 3))),
        "below_good": tuple(np.flatnonzero(grade_high < 3)),
        "mixed_below_excellent": tuple(np.flatnonzero((grade_low < 3) & (grade_high == 3))),
    }


def build_uncensored_horizon_cohorts(
    panel_df, base_year, horizons, indicators=("pci_standard", "pqi", "sri"), baseline_roster_df=None,
):
    """Keep complete, explicitly unflagged paths, with observed endpoint columns per indicator.

    The annual inspection roster includes observed baselines lacking their first transition.
    Horizon h requires the h adjacent transitions through t+h and finite baseline and endpoint
    scores in the applicable baseline mode. Returned rows retain their original panel IDs.
    """
    horizons = sorted(set(horizons))
    indicators = tuple(indicators)
    if not horizons or horizons[0] < 1:
        raise ValueError("Cohort horizons must be positive")
    if (panel_df.duplicated(["segment_id", "as_of_year"]).any()
            or not panel_df["after_eval_year"].eq(panel_df["as_of_year"] + 1).all()):
        raise ValueError("Expected unique adjacent transitions by segment and origin year")
    by_year = {year: rows.set_index("segment_id") for year, rows in panel_df.groupby("as_of_year")}
    base = panel_df.loc[panel_df["as_of_year"].eq(base_year)]
    roster = base if baseline_roster_df is None else baseline_roster_df.loc[baseline_roster_df["evaluation_year"].eq(base_year)]
    roster_ids = pd.Index(roster["segment_id"])
    if not roster_ids.is_unique:
        raise ValueError("Expected unique segment IDs in the baseline inspection roster")
    base = base.loc[base["segment_id"].isin(roster_ids)]
    base_pos = roster_ids.get_indexer(base["segment_id"])
    modes = {indicator: supports_baseline_mode(roster, indicator) for indicator in indicators}
    living = np.ones(len(roster), dtype=bool)
    counts = {indicator: dict.fromkeys(("missing_transition", "flagged_maintenance", "unknown_maintenance"), 0)
              for indicator in indicators}
    endpoint_cols = [f"target_{indicator}_t1" for indicator in indicators]
    cohorts, audit = {}, []
    for horizon in range(1, max(horizons) + 1):
        year_rows = by_year.get(base_year + horizon - 1, panel_df.iloc[:0].set_index("segment_id"))
        step = year_rows[[MAINTENANCE_FLAG, *endpoint_cols]].reindex(roster_ids)
        present = roster_ids.isin(year_rows.index)
        flags = step[MAINTENANCE_FLAG]
        allowed = flags.eq(False).fillna(False).to_numpy(dtype=bool)
        flagged = flags.eq(True).fillna(False).to_numpy(dtype=bool)
        excluded = {
            "missing_transition": living & ~present,
            "flagged_maintenance": living & present & flagged,
            "unknown_maintenance": living & present & ~(allowed | flagged),
        }
        for indicator, mode in modes.items():
            for reason, mask in excluded.items():
                counts[indicator][reason] += int((mask & mode).sum())
        living &= present & allowed
        if horizon in horizons:
            survived = living[base_pos]
            cohort = base.loc[survived].copy()
            cohort_pos = base_pos[survived]
            for indicator in indicators:
                mode = modes[indicator]
                observed = _float_array(step[f"target_{indicator}_t1"])[cohort_pos]
                # Ineligible rows remain available to other indicators in this cohort.
                observed = np.where(mode[cohort_pos], observed, np.nan)
                cohort[f"observed_{indicator}"] = observed
                available = np.isfinite(observed) & np.isfinite(_float_array(cohort[baseline_column(cohort, indicator)]))
                uncensored = int((living & mode).sum())
                audit.append({
                    "base_year": base_year, "target_year": base_year + horizon, "horizon": horizon,
                    "indicator": indicator, "base_rows": int(mode.sum()), **counts[indicator],
                    "uncensored_rows": uncensored, "missing_baseline_or_endpoint": uncensored - int(available.sum()),
                    "scorable_rows": int(available.sum()),
                })
            cohorts[horizon] = cohort
    return cohorts, pd.DataFrame(audit)


def _numeric(rows, name):
    values = _float_array(rows[name]) if name in rows else np.full(len(rows), np.nan)
    return np.where(np.isfinite(values), values, np.nan)


def _age_at(rows, step_offset):
    age = _numeric(rows, "service_age_years")
    return np.where(age >= 0, age + step_offset, np.nan)


def _features_at(rows, covariates, step_offset=0, traffic_growth=0.0):
    age = _age_at(rows, step_offset)
    heavy = _numeric(rows, "heavy_vehicle_veh_per_day")
    flagged = _numeric(rows, "traffic_is_suspected_outlier") == 1
    heavy = np.where((heavy >= 0) & ~flagged, heavy, np.nan)
    dynamic = {
        "service_age_years": age, "log1p_service_age": np.log1p(age),
        "log1p_heavy_vehicle": np.log1p(heavy * (1 + traffic_growth) ** step_offset),
    }
    return pd.DataFrame({
        **{name: dynamic[name] for name in covariates["numeric_dynamic"]},
        **{name: _numeric(rows, name) for group in ("numeric_static", "boolean") for name in covariates[group]},
        **{name: rows.get(name, pd.Series(index=rows.index, dtype="string")).astype("string")
           .fillna("<missing>").astype(object) for name in covariates["categorical"]},
    }, index=rows.index)


def _linear_features(features, covariates):
    categorical = list(covariates["categorical"])
    numeric = features.columns.difference(categorical).tolist()
    return ColumnTransformer([
        ("numeric", make_pipeline(SimpleImputer(add_indicator=True, keep_empty_features=True), StandardScaler()),
         numeric),
        ("categorical", OneHotEncoder(handle_unknown="ignore", sparse_output=False), categorical),
    ]).fit(features)


def _empirical_matrix(origin, destination, size):
    counts = np.zeros((size, size), dtype=float)
    np.add.at(counts, (origin, np.maximum(origin, destination)), 1)
    totals = counts.sum(axis=1, keepdims=True)
    return np.divide(counts, totals, out=np.eye(size), where=totals > 0), totals


def _destination_probabilities(survival, minimum_state=0):
    """Convert nested cumulative probabilities to a PMF, folding any forbidden mass into stay."""
    ordered = np.minimum.accumulate(np.clip(survival, 0, 1), axis=1)
    ordered[:, :minimum_state] = 1.0
    return -np.diff(ordered, axis=1, prepend=1.0, append=0.0)


def _validate_probs(probs, n_rows, n_states):
    if (probs.shape != (n_rows, n_states) or not np.all(np.isfinite(probs))
            or np.any(probs < 0) or np.any(probs > 1 + 1e-12)
            or not np.allclose(probs.sum(axis=1), 1, rtol=0, atol=1e-10)):
        raise ValueError("Expected a row-aligned probability simplex")


class MarkovEstimator:
    def __init__(self, *, covariates=None, random_seed=42):
        self.covariates = DEFAULT_COVARIATES if covariates is None else covariates
        self.random_seed = random_seed

    def fit(self, transitions_df, indicator, spec):
        """Fit on finite transitions screened by an explicitly cutoff-specific evidence flag."""
        if indicator != spec.indicator:
            raise ValueError("Indicator and state space differ")
        self.spec = spec
        baseline = transitions_df[baseline_column(transitions_df, indicator)]
        target = transitions_df[f"target_{indicator}_t1"]
        origin, destination = encode_states(baseline, spec), encode_states(target, spec)
        unflagged = transitions_df[FIT_MAINTENANCE_FLAG].eq(False).fillna(False).to_numpy(dtype=bool)
        usable = (origin >= 0) & (destination >= 0) & unflagged
        self.observed_improvements_ = int((destination[usable] < origin[usable]).sum())
        self.origin_counts_ = np.bincount(origin[usable], minlength=spec.n_states)
        # The destination scores are also available by the fitting cutoff.
        self.state_medians_, self.state_means_ = _fit_state_scores(
            np.r_[_float_array(baseline)[usable], _float_array(target)[usable]],
            np.r_[origin[usable], destination[usable]], spec,
        )
        self._fit(transitions_df.loc[usable], origin[usable], destination[usable])
        return self

    def _identity(self, n_rows):
        return np.broadcast_to(np.eye(self.spec.n_states), (n_rows, self.spec.n_states, self.spec.n_states)).copy()

    def _advance(self, rows, probs, step_offset, traffic_growth):
        matrix = self.predict_step_matrix(rows, step_offset, traffic_growth)
        return np.einsum("ni,nij->nj", probs, matrix)

    def propagate(self, base_rows_df, horizons, initial_probs=None, traffic_growth=0.0):
        horizons = sorted(set(horizons))
        if not horizons or horizons[0] < 0 or not np.isfinite(traffic_growth) or traffic_growth <= -1:
            raise ValueError("Invalid horizons or traffic growth")
        size = self.spec.n_states
        if initial_probs is None:
            states = encode_states(base_rows_df[baseline_column(base_rows_df, self.spec.indicator)], self.spec)
            if (states < 0).any():
                raise ValueError("An observed baseline state or initial probabilities are required")
            probs = np.eye(size)[states]
        else:
            probs = _float_array(initial_probs)
        _validate_probs(probs, len(base_rows_df), size)
        result = {0: probs} if 0 in horizons else {}
        for step in range(max(horizons)):
            probs = self._advance(base_rows_df, probs, step, traffic_growth)
            _validate_probs(probs, len(base_rows_df), size)
            probs = np.clip(probs, 0, 1)
            if step + 1 in horizons:
                result[step + 1] = probs
        return result


class HomogeneousMarkovChain(MarkovEstimator):
    name = "MC-0-Homogeneous"

    def _fit(self, rows, origin, destination):
        self.matrix_, _ = _empirical_matrix(origin, destination, self.spec.n_states)

    def predict_step_matrix(self, rows_df, step_offset=0, traffic_growth=0.0):
        return np.broadcast_to(self.matrix_, (len(rows_df), *self.matrix_.shape))


class AgeStratifiedMarkovChain(MarkovEstimator):
    name = "MC-1-AgeStratified"

    def __init__(self, *, min_count=30, **kwargs):
        super().__init__(**kwargs)
        if min_count <= 0:
            raise ValueError("min_count must be positive")
        self.min_count = min_count

    @staticmethod
    def _buckets(rows, step_offset=0):
        return np.searchsorted([5, 10, 25], _age_at(rows, step_offset), side="left")

    def _fit(self, rows, origin, destination):
        size = self.spec.n_states
        global_matrix, _ = _empirical_matrix(origin, destination, size)
        bucket = self._buckets(rows)
        matrices = []
        for i in range(3):
            mask = bucket == i
            matrix, counts = _empirical_matrix(origin[mask], destination[mask], size)
            weight = np.minimum(counts / self.min_count, 1)
            matrices.append(weight * matrix + (1 - weight) * global_matrix)
        self.matrices_ = np.stack([*matrices, global_matrix])

    def predict_step_matrix(self, rows_df, step_offset=0, traffic_growth=0.0):
        return self.matrices_[self._buckets(rows_df, step_offset)]


class CovariateOrderedLogitMarkov(MarkovEstimator):
    name = "MC-2-OrderedLogit"
    monotone = True

    def _fit(self, rows, origin, destination):
        self.models_ = {}
        if not len(rows):
            return
        features = _features_at(rows, self.covariates)
        self.preprocessor_ = _linear_features(features, self.covariates)
        x = self.preprocessor_.transform(features)
        thresholds = np.arange(1, self.spec.n_states)
        for state in range(self.spec.n_states):
            belongs = origin == state
            if not belongs.any():
                continue
            events = destination[belongs, None] >= thresholds
            rates = events.mean(axis=0)
            active = (rates > 0) & (rates < 1)
            count = int(active.sum())
            model = None
            if count:
                # Stack cumulative events with threshold-specific intercepts and shared slopes.
                x_state = x[belongs]
                design = np.column_stack((np.tile(x_state, (count, 1)), np.repeat(np.eye(count), len(x_state), axis=0)))
                model = LogisticRegression(C=1.0, max_iter=1000).fit(design, events[:, active].T.ravel())
            self.models_[state] = (rates, active, model)

    def predict_step_matrix(self, rows_df, step_offset=0, traffic_growth=0.0):
        matrix = self._identity(len(rows_df))
        if not self.models_ or rows_df.empty:
            return matrix
        x = self.preprocessor_.transform(_features_at(rows_df, self.covariates, step_offset, traffic_growth))
        for state, (rates, active, model) in self.models_.items():
            survival = np.broadcast_to(rates, (len(x), len(rates))).copy()
            if model is not None:
                coefficients = model.coef_[0]
                linear = x @ coefficients[:x.shape[1]] + model.intercept_[0]
                survival[:, active] = expit(linear[:, None] + coefficients[x.shape[1]:])
            # Both variants share the latent ordinal model and differ only in destination support.
            matrix[:, state, :] = _destination_probabilities(survival, minimum_state=state if self.monotone else 0)
        return matrix


class CovariateGBDTMarkov(MarkovEstimator):
    name = "MC-3-CalibratedGBDT"

    def _fit(self, rows, origin, destination):
        self.models_ = {}
        self.calibrated_events_ = self.fitted_events_ = 0
        features = _features_at(rows, self.covariates)
        train = np.ones(len(rows), dtype=bool)
        if "spatial_block_id" in rows and rows["spatial_block_id"].nunique() >= 2:
            _, reserved = next(GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=self.random_seed)
                               .split(features, groups=rows["spatial_block_id"]))
            train[reserved] = False
        for state in range(self.spec.n_states - 1):
            in_state = origin == state
            if not in_state.any():
                continue
            models = []
            for threshold in range(state + 1, self.spec.n_states):
                event = destination >= threshold
                rate = event[in_state].mean()
                if rate in (0, 1):
                    models.append((float(rate), None))
                    continue
                fit_mask, cal_mask = in_state & train, in_state & ~train
                calibratable = len(np.unique(event[fit_mask])) == len(np.unique(event[cal_mask])) == 2
                fit_mask = fit_mask if calibratable else in_state
                if features.loc[fit_mask].nunique(dropna=False).le(1).all():
                    models.append((float(event[fit_mask].mean()), None))
                    continue
                model = CatBoostClassifier(
                    iterations=160, depth=4, learning_rate=0.05, l2_leaf_reg=5.0,
                    random_seed=self.random_seed, verbose=False, allow_writing_files=False, thread_count=4,
                    cat_features=list(self.covariates["categorical"]),
                )
                model.fit(features.loc[fit_mask], event[fit_mask].astype(int))
                self.fitted_events_ += 1
                calibrator = None
                if calibratable:
                    raw = model.predict(features.loc[cal_mask], prediction_type="RawFormulaVal", thread_count=4)
                    candidate = LogisticRegression(C=1.0, max_iter=1000).fit(raw[:, None], event[cal_mask])
                    if candidate.coef_[0, 0] > 0:
                        calibrator = candidate
                        self.calibrated_events_ += 1
                models.append((model, calibrator))
            self.models_[state] = models

    def predict_step_matrix(self, rows_df, step_offset=0, traffic_growth=0.0):
        matrix = self._identity(len(rows_df))
        if rows_df.empty:
            return matrix
        features = _features_at(rows_df, self.covariates, step_offset, traffic_growth)
        for state, models in self.models_.items():
            survival = np.empty((len(features), len(models)))
            for i, (model, calibrator) in enumerate(models):
                if isinstance(model, float):
                    survival[:, i] = model
                else:
                    raw = model.predict(features, prediction_type="RawFormulaVal", thread_count=4)
                    survival[:, i] = expit(raw) if calibrator is None else calibrator.predict_proba(raw[:, None])[:, 1]
            matrix[:, state, state:] = _destination_probabilities(survival)
        return matrix


class UnconstrainedOrderedLogitMarkov(CovariateOrderedLogitMarkov):
    name = "MC-Unconstrained"
    monotone = False


class HybridAnchoredMarkov(MarkovEstimator):
    """Use an unconstrained Year-1 ML anchor, then propagate with monotone MC-2 or MC-3."""

    year_one_monotone = False

    def __init__(self, markov, year_one_forecasts):
        if not year_one_forecasts.index.is_unique:
            raise ValueError("Hybrid anchors require unique row keys")
        self.markov = markov
        self.year_one_forecasts = year_one_forecasts
        self.name = f"Hybrid-Anchored+{markov.name}"

    @property
    def spec(self):
        return self.markov.spec

    @property
    def state_medians_(self):
        return self.markov.state_medians_

    @property
    def state_means_(self):
        return self.markov.state_means_

    def fit(self, transitions_df, indicator, spec):
        self.markov.fit(transitions_df, indicator, spec)
        return self

    @staticmethod
    def project_anchor(forecasts, spec):
        """Discretize clip(Normal(point, sigma), 0, 100), preserving any ceiling atom."""
        point, p10, p90 = _float_array(forecasts[["point", "p10", "p90"]]).T
        if (not np.isfinite([point, p10, p90]).all() or (p10 > p90).any()
                or (p10 < 0).any() or (p90 > 100).any() or ((point < 0) | (point > 100)).any()):
            raise ValueError("Hybrid requires finite bounded point forecasts and ordered interval limits")
        z80 = 1.2815515655446004
        tolerance = 1e-6
        sigma = (p90 - p10) / (2 * z80)
        lower_unclipped = p10 > tolerance
        upper_unclipped = p90 < 100 - tolerance
        lower_only = lower_unclipped & ~upper_unclipped & (point > p10)
        upper_only = upper_unclipped & ~lower_unclipped & (p90 > point)
        sigma[lower_only] = (point[lower_only] - p10[lower_only]) / z80
        sigma[upper_only] = (p90[upper_only] - point[upper_only]) / z80
        probs = np.eye(spec.n_states)[encode_states(point, spec)]
        spread = sigma > tolerance
        # Only internal state boundaries are finite. The prepended 1 and appended 0
        # retain both tails, including the probability clipped to 100 or 0.
        cdf = ndtr((spec.edges[1:-1] - point[spread, None]) / sigma[spread, None])
        probs[spread] = _destination_probabilities(cdf)
        return probs

    def _anchor(self, rows):
        return self.project_anchor(self.year_one_forecasts.reindex(rows.index), self.spec)

    def _advance(self, rows, probs, step_offset, traffic_growth):
        if step_offset == 0:
            return self._anchor(rows)
        return super()._advance(rows, probs, step_offset, traffic_growth)

    def predict_step_matrix(self, rows_df, step_offset=0, traffic_growth=0.0):
        if step_offset == 0:
            return np.broadcast_to(self._anchor(rows_df)[:, None, :], (len(rows_df), self.spec.n_states, self.spec.n_states))
        return self.markov.predict_step_matrix(rows_df, step_offset, traffic_growth)


def evaluate_markov_horizon(cohort_df, pred_probs, indicator, spec, state_means):
    """Score one paired, finite cohort, with optional per-row state means for pooled folds."""
    scores = _float_array(cohort_df[f"observed_{indicator}"])
    observed = encode_states(scores, spec)
    probs = _float_array(pred_probs)
    _validate_probs(probs, len(scores), spec.n_states)
    if not len(scores) or (observed < 0).any():
        raise ValueError("A nonempty cohort of finite observations is required")
    actual = np.bincount(observed, minlength=spec.n_states) / len(scores)
    mean_prediction = probs.mean(axis=0)
    midpoint = (actual + mean_prediction) / 2
    js = (rel_entr(actual, midpoint).sum() + rel_entr(mean_prediction, midpoint).sum()) / (2 * np.log(2))

    groups = grade_groups(spec)
    means = np.asarray(state_means)
    excellent_obs = grade_codes(scores, expressway_pci=indicator == "pci_standard") == 4
    excellent_pred = probs[:, groups["excellent"]].sum(axis=1)
    warning = PREVENTIVE_THRESHOLDS[indicator]
    warning_obs = scores < warning
    warning_pred = probs[:, spec.edges[:-1] <= warning].sum(axis=1)
    good_obs = (scores >= 80).mean()
    good_pred = (probs * (means >= 80)).sum(axis=1).mean()
    good_low = mean_prediction[list(groups["excellent"] + groups["good"])].sum()
    mixed = mean_prediction[list(groups["mixed_below_excellent"])].sum()
    cdf_error = probs.cumsum(axis=1)[:, :-1] - (observed[:, None] <= np.arange(spec.n_states - 1))
    row_rps = np.mean(cdf_error ** 2, axis=1)
    expected = (probs * means).sum(axis=1)
    residual = expected - scores
    return {
        "tvd": np.abs(actual - mean_prediction).sum() / 2,
        "js_divergence": js, "excellent_obs_pct": 100 * excellent_obs.mean(),
        "excellent_pred_pct": 100 * excellent_pred.mean(),
        "excellent_err_pp": 100 * (excellent_pred.mean() - excellent_obs.mean()),
        "above_warning_obs_pct": 100 * (1 - warning_obs.mean()),
        "above_warning_pred_pct": 100 * (1 - warning_pred.mean()),
        "above_warning_err_pp": 100 * (warning_obs.mean() - warning_pred.mean()),
        "good_or_better_obs_pct": 100 * good_obs, "good_or_better_pred_pct": 100 * good_pred,
        "good_or_better_err_pp": 100 * (good_pred - good_obs),
        "good_or_better_pred_min_pct": 100 * good_low, "good_or_better_pred_max_pct": 100 * (good_low + mixed),
        "rps": row_rps.mean(), "nll": -np.log(np.maximum(probs[np.arange(len(scores)), observed], 1e-12)).mean(),
        "warning_brier": np.mean((warning_pred - warning_obs) ** 2),
        "warning_pr_auc": average_precision_score(warning_obs, warning_pred) if np.unique(warning_obs).size == 2 else np.nan,
        "expected_mae": np.abs(residual).mean(), "expected_rmse": np.sqrt(np.mean(residual ** 2)),
        "expected_bias": residual.mean(), "row_rps": row_rps, "row_abs_err": np.abs(residual),
        "row_sq_err": residual ** 2, "row_expected_score": expected,
    }


def summarize_network_plan(base_rows, probs_by_horizon, indicator, spec, state_means, base_year, model_name, scenario_name):
    """Aggregate expected state shares using the actual length of each lane segment."""
    lengths = _float_array(base_rows["segment_length_m"]) / 1000
    if (not len(lengths) or not np.all(np.isfinite(lengths) & (lengths > 0))
            or base_rows["route_id"].isna().any()):
        raise ValueError("Planning requires positive observed lane lengths and route IDs")
    routes = base_rows.groupby("route_id").indices
    groups = grade_groups(spec)
    warn_states = spec.edges[:-1] <= PREVENTIVE_THRESHOLDS[indicator]
    means = np.asarray(state_means)
    output = []
    for horizon, probs in sorted(probs_by_horizon.items()):
        _validate_probs(probs, len(base_rows), spec.n_states)
        for route, pos in [*routes.items(), ("NETWORK", slice(None))]:
            lane_km = lengths[pos].sum()
            shares = np.average(probs[pos], axis=0, weights=lengths[pos])
            warning = shares[warn_states].sum()
            output.append({
                "knowledge_kind": KNOWLEDGE_KIND, "scope": "network" if route == "NETWORK" else "route",
                "route_id": route, "indicator": indicator, "model": model_name, "scenario": scenario_name,
                "base_year": base_year, "target_year": base_year + horizon, "horizon": horizon,
                "n": len(lengths[pos]), "lane_km": lane_km, "expected_score": shares @ means,
                "warning_lane_km": warning * lane_km, "above_warning_pct": 100 * (1 - warning),
                "good_or_better_pct": 100 * shares[means >= 80].sum(),
                **{f"state_{label}_pct": 100 * share for label, share in zip(spec.labels, shares)},
                **{f"grade_{grade}_pct": 100 * shares[list(indices)].sum() for grade, indices in groups.items()},
            })
    return pd.DataFrame(output)
