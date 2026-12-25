"""Exploratory annual forecasts. Fitting and scoring are separate operations."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from pavement_knowledge.core.forecast_primitives import BASE, K1, K2A, K2B, PLAIN, winkler_score
from pavement_knowledge.prediction_v3_1 import CFG as V31, INDICES, PCI, require_history
from pavement_knowledge.prediction_v3_1.clustered_nex_cqr import cluster_quantiles, descriptors
from pavement_knowledge.prediction_v3_1.copula_joint_pqi import CopulaPQI
from pavement_knowledge.prediction_v3_1.evaluation_v3_1 import probability_losses, reliability
from pavement_knowledge.prediction_v3_1.panel_adapter import feature_columns, split_history
from pavement_knowledge.prediction_v3_1.three_state_tail_model import (
    ZeroInflatedThreeStateModel, calibrate_log_odds, calibrated,
)

from . import CFG, META, ROOT
from .feature_enrichment import PHYSICS_FEATURES, load_operational, load_panel, refit_eb_pssi

CUTOFF = CFG["locked_origin"]
TARGET = "target_pci_standard_t1"
PRIMARY = "K1_v4_2+K2_Filtered"
PERSISTENCE = "M0a-Persistence"
PHYSICS = BASE + K1 + list(PHYSICS_FEATURES)
STAGES = {
    PERSISTENCE: [],
    "Base": BASE,
    "PlainTabular": BASE + PLAIN,
    "K1_v4_1": BASE + K1,
    "K1_v4_2_Physics": PHYSICS,
    PRIMARY: PHYSICS + [col for group in CFG["k2"] for col in {"K2A": K2A, "K2B": K2B}[group]],
}
KEYS = ["panel_row_id", "route_id", "segment_id", "source_record_id", "spatial_block_id",
        "as_of_year", "input_mode", "tau_crit", "pci_standard_t"]


def _validate_inputs(frame):
    """Missing observations are allowed. Missing feature families change the arm."""
    missing = set(STAGES[PRIMARY] + KEYS + ["traffic_year", "esal_traffic_year", "evaluation_year"]) - set(frame)
    if missing:
        raise ValueError(f"Incomplete enriched schema: {sorted(missing)}")
    if (not frame.index.is_unique or not frame.index.equals(pd.Index(frame.panel_row_id))
            or frame.panel_row_id.isna().any() or not frame.evaluation_year.eq(frame.as_of_year).all()):
        raise ValueError("Inconsistent panel identities or origin years")
    for col in ("traffic_year", "esal_traffic_year", "maint_max_source_year_t", "maint_max_conflict_year_t"):
        if col in frame and frame[col].gt(frame.as_of_year).any():
            raise ValueError(f"Future evidence in {col}")


def _cohort(panel):
    test = panel.loc[panel.as_of_year.eq(CUTOFF)]
    if (len(test) != 11052 or not test.after_eval_year.eq(CUTOFF+1).all()
            or not test.segment_id.is_unique or not test.panel_row_id.is_unique or test[TARGET].isna().any()):
        raise ValueError("Expected 11,052 unique clean annual transitions")
    return test


def point_metrics(truth, q50, mean):
    """Different Bayes actions for absolute and squared error."""
    y, median, expectation = (np.asarray(x, float) for x in (truth, q50, mean))
    if (y.ndim != 1 or not len(y) or not y.shape == median.shape == expectation.shape
            or not np.isfinite(y+median+expectation).all()):
        raise ValueError("Missing or unpaired point predictions")
    return dict(n=len(y), q50_mae=float(np.abs(y-median).mean()),
                mean_rmse=float(np.sqrt(np.mean((y-expectation)**2))))


def ablation_ladder(panel, *, primary=None):
    """One historical fit per arm and fold. LORO also refits all learned PSSI priors."""
    _validate_inputs(panel)
    test = _cohort(panel)
    records = []
    for route in (None, *sorted(test.route_id.unique())):
        excluded = () if route is None else (route,)
        fold = panel
        if route is not None:
            eb = refit_eb_pssi(panel, excluded_routes=excluded)
            fold = panel.assign(eb_pssi_prior_85=eb)
        fit, prob, _ = split_history(fold, CUTOFF, excluded=excluded)
        held = test if route is None else test[test.route_id.eq(route)]
        x = fold.loc[held.index, feature_columns(fold.columns)]
        for name, columns in STAGES.items():
            if name == PERSISTENCE:
                q50 = mean = x.pci_standard_t
            else:
                if name == PRIMARY and route is None and primary is not None:
                    pred = primary.loc[held.index]
                    if not pred.segment_id.equals(held.segment_id):
                        raise ValueError("Misaligned primary forecast")
                else:
                    model = ZeroInflatedThreeStateModel(columns).fit(
                        fit, prob, indicators=(PCI,), cutoff=CUTOFF, excluded=excluded)
                    pred = model.predict(x)
                q50, mean = pred.pci_standard_q50, pred.pci_standard_mean_forecast
            records.append(dict(model=name, held_route=route, trained_through=CUTOFF,
                                evaluation=CFG["regime"], **point_metrics(held[TARGET], q50, mean)))
    scores = pd.DataFrame(records)
    return scores[scores.held_route.isna()].drop(columns="held_route"), scores[scores.held_route.notna()]


PRED_S3_PATH = ROOT / "archive/legacy_results/research/performance_prediction/pred_s3_locked_test/test_predictions.parquet"
_S3_POINT = {
    "M0a-Persistence": "zero_delta", "M0b-StratifiedDrift": "stratum_mean", "M0c-RidgeAR": "ridge_l2",
    "M1-Base": "tree_l2", "M1+K1": "tree_l2", "M1+K1+K2": "tree_l2",
    "M2-MaskedGRU": "huber", "M3-NoK3-NoK4": "huber", "M3-NoK3": "huber",
    "M3-KG-STMTN": "huber", "M3+M1-Hybrid": "huber_tree_blend",
}


def align_pred_s3(clean: pd.DataFrame, archive: Path | pd.DataFrame = PRED_S3_PATH) -> pd.DataFrame:
    """Return archived PCI heads in the exact clean cohort's order within each model.

    V2 renumbered rows after exclusions. Reconcile the two panel IDs using the
    original segment, route, years and *both* observation IDs, then join the
    predictions on all these keys including the original row ID. No positional join.
    """
    keys = ["route_id", "segment_id", "as_of_year", "after_eval_year",
            "source_record_id", "target_source_record_id"]
    target = "target_pci_standard_t1"
    ids = ["panel_row_id", *keys]
    cohort = pd.read_parquet(
        ROOT / "data/prediction_v2/asphalt_panel_v2.parquet",
        columns=[*ids, "spatial_block_id", "input_mode", target], filters=[("as_of_year", "=", 2024)])
    # Validate the caller's clean row IDs too, even if the caller shuffled the panel.
    match = [c for c in ids + [target] if c in clean]
    if not {"segment_id", "panel_row_id"}.issubset(match) or len(clean) != len(cohort):
        raise ValueError("Expected the complete clean 2024→2025 cohort")
    cohort = clean[match].reset_index(drop=True).merge(cohort, on=match, validate="1:1")
    original = pd.read_parquet(
        ROOT / "archive/legacy_data/prediction/asphalt_panel_v1.parquet",
        columns=ids, filters=[("as_of_year", "=", 2024)]).rename(columns={"panel_row_id": "archive_panel_row_id"})
    bridge = cohort.merge(original, on=keys, validate="1:1")
    if len(bridge) != len(clean) or not bridge.archive_panel_row_id.is_unique:
        raise ValueError("Incomplete or inconsistent clean-to-archive panel mapping")

    fields = {"base_year": "as_of_year", "target_year": "after_eval_year",
              "panel_row_id": "archive_panel_row_id", "pci_standard_forecast": "native_point",
              "pci_standard_raw_p10": "q10", "pci_standard_p50": "q50", "pci_standard_raw_p90": "q90"}
    columns = ["model", "segment_id", "route_id", "source_record_id", "target_source_record_id", *fields]
    raw = archive[columns] if isinstance(archive, pd.DataFrame) else pd.read_parquet(archive, columns=columns)
    raw = raw.rename(columns=fields)
    if (set(raw.model) != set(_S3_POINT) or raw.duplicated(["model", "archive_panel_row_id"]).any()
            or raw.duplicated(["model", "segment_id"]).any()):
        raise ValueError("Missing or duplicate Pred-S3 model/row keys")
    aligned = bridge.merge(raw, on=[*keys, "archive_panel_row_id"], validate="1:m")
    if len(aligned) != len(clean) * len(_S3_POINT):
        raise ValueError("Incomplete Pred-S3 alignment")
    heads = aligned[["q10", "q50", "q90", "native_point"]].to_numpy(float)
    if not ((heads >= 0) & (heads <= 100)).all() or (np.diff(heads[:, :3], axis=1) < 0).any():
        raise ValueError("Invalid archived PCI heads")
    kind = aligned.model.map(_S3_POINT)
    # The archive's neural point loss is Huber. Approximate E[X] by integrating
    # its piecewise-linear raw quantile function with constant tails, never CQR endpoints.
    estimate = kind.isin(["huber", "huber_tree_blend"])
    integral = .30 * aligned.q10 + .40 * aligned.q50 + .30 * aligned.q90
    return aligned.assign(
        point_kind=kind, mean_kind=kind.mask(estimate, "quantile_integral_approximation"),
        mean=aligned.native_point.mask(estimate, integral), q50_kind="archived_p50",
        knowledge_kind="model_prediction", advisory_only=True, evaluation="exploratory_post_unsealing")


def archive_metrics(aligned):
    return pd.DataFrame([
        dict(model=name, mean_kind=d.mean_kind.iloc[0],
             native_point_rmse=np.sqrt(np.mean((d.native_point-d[TARGET])**2)),
             **point_metrics(d[TARGET], d.q50, d["mean"]))
        for name, d in aligned.groupby("model", sort=False)])


def _forward_check(history, cutoff, partition):
    require_history(history, cutoff, partition=partition)
    if (history.empty or not history.panel_row_id.is_unique
            or not history.trained_through.le(history.as_of_year).fillna(False).all()):
        raise ValueError("Expected unique, prequential calibration scores")


class HierarchicalRisk:
    """Out-of-year Platt maps regularized to identity, with beta-binomial partial pooling.

    With mode sample size N, shrink the Platt estimate toward the smoothed
    mode prevalence by k/(N+k). For sparse PCI-only inputs use that individual
    prior exactly once: (route_hits + κ prior)/(route_n + κ). Unseen routes
    inherit the prior. Only historical forward prob blocks supply labels.
    """
    def __init__(self, history, cutoff, settings=CFG["calibration"]):
        _forward_check(history, cutoff, "prob")
        self.cutoff, self.settings = cutoff, settings
        if (min(settings[key] for key in ("logit_penalty", "mode_strength", "route_strength")) <= 0
                or not 0 < settings["probability_floor"] < .5 or history[TARGET].isna().any()
                or not history.raw.between(0, 1).all()):
            raise ValueError("Invalid calibration scores, labels or shrinkage settings")
        self.maps, self.priors, self.modes = {}, {}, {}
        event = history[TARGET].lt(history.tau_crit).astype(float)
        pool = (event.sum()+.5)/(len(event)+1)
        k = settings["mode_strength"]
        for mode, group in history.groupby("input_mode"):
            y = event.loc[group.index]
            self.maps[mode] = calibrate_log_odds(group.raw.to_numpy(), y, settings["logit_penalty"])
            self.modes[mode] = ((y.sum()+k*pool)/(len(y)+k), len(y))
            for route, idx in group.groupby("route_id").groups.items():
                self.priors[mode, route] = (y.loc[idx].sum(), len(idx))

    def predict(self, rows, raw):
        if (rows.as_of_year.lt(self.cutoff).any() or not raw.index.equals(rows.index)
                or not raw.between(0, 1).all() or rows[["input_mode", "route_id"]].isna().any().any()):
            raise ValueError("Risk forecast precedes calibration or is misaligned")
        out = np.empty(len(rows))
        for (mode, route), idx in rows.groupby(["input_mode", "route_id"]).indices.items():
            p = calibrated(raw.iloc[idx].to_numpy(), self.maps.get(mode, (1., 0.)))
            if mode in self.modes:
                parent, n = self.modes[mode]
                k = self.settings["mode_strength"]
                p = (n*p+k*parent)/(n+k)
            if mode == "pci_fallback":
                hits, n = self.priors.get((mode, route), (0., 0))
                k = self.settings["route_strength"]
                p = (hits+k*p)/(n+k)
            out[idx] = p
        floor = self.settings["probability_floor"]
        return np.clip(out, floor, 1-floor)


def _sides(point, indicator):
    lo, mid, hi = (point[f"{indicator}_q{q}"].to_numpy(float) for q in ("10", "50", "90"))
    bounds = [V31["cqr"][k][indicator] for k in ("scale_min", "scale_max")]
    return lo, mid, hi, np.clip(mid-lo, *bounds), np.clip(hi-mid, *bounds)


def interval_scores(rows, point, model):
    """Signed, separately studentized residuals on untouched spatial blocks."""
    if (not rows.index.equals(point.index) or model.used_blocks.intersection(rows.spatial_block_id)
            or not rows.partition.eq("interval").all() or rows.as_of_year.lt(model.cutoff).any()):
        raise ValueError("CQR needs aligned forward predictions on held interval blocks")
    history = descriptors(rows, point).assign(panel_row_id=rows.panel_row_id, partition=rows.partition,
                                            after_eval_year=rows.after_eval_year, trained_through=model.cutoff)
    for i in INDICES:
        lo, _, hi, minus, plus = _sides(point, i)
        y = rows[f"target_{i}_t1"].to_numpy(float)
        history[i+"_down"], history[i+"_up"] = (lo-y)/minus, (y-hi)/plus
    return history


class AsymmetricRiskCQR:
    """Local lower and upper score distributions at nominal 1−α coverage.

    Each historical block-year supplies one distribution. The query block is
    excluded, with risk bandwidth set by the historical expected-loss tertiles.
    At the physical ceiling all error mass can be spent on the lower endpoint.
    Local weighting under drift does not imply a finite-sample coverage guarantee.
    """
    def __init__(self, history, cutoff, settings=CFG["cqr"]):
        _forward_check(history, cutoff, "interval")
        if (not 0 < settings["alpha"] < 1 or not 0 < settings["rho_mode"] <= 1
                or not 0 < settings["gamma"] <= 1 or len(settings["bandwidth_multipliers"]) != 3
                or min(settings["bandwidth_risk"], settings["bandwidth_condition"],
                       *settings["bandwidth_multipliers"]) <= 0):
            raise ValueError("Invalid local CQR settings")
        self.history, self.cutoff, self.settings = history, cutoff, settings
        self.cuts = np.quantile(history.predicted_drop, [1/3, 2/3])

    def predict(self, rows, point):
        if not rows.index.equals(point.index) or rows.as_of_year.lt(self.cutoff).any():
            raise ValueError("CQR forecast precedes calibration or is misaligned")
        query = descriptors(rows, point)
        tier = np.searchsorted(self.cuts, query.predicted_drop)
        alpha = self.settings["alpha"]
        out = dict(predicted_drop=query.predicted_drop, risk_tier=tier)
        for i in INDICES:
            lo, mid, hi, minus, plus = _sides(point, i)
            valid = np.isfinite(lo+hi)
            ceiling = (mid == 100) & (hi == 100)
            lower, upper = np.full((2, len(rows)), np.nan)
            upper[ceiling] = 100.
            for k, mult in enumerate(self.settings["bandwidth_multipliers"]):
                params = dict(self.settings, bandwidth_risk=self.settings["bandwidth_risk"]*mult)
                for boundary in (False, True):
                    mask = valid & (tier == k) & (ceiling == boundary)
                    if not mask.any():
                        continue
                    current = query.loc[mask]
                    a = alpha if boundary else alpha/2
                    down = cluster_quantiles(self.history, current, i+"_down", a, params)[:, 0]
                    lower[mask] = lo[mask] - minus[mask]*down
                    if not boundary:
                        up = cluster_quantiles(self.history, current, i+"_up", a, params)[:, 0]
                        upper[mask] = hi[mask] + plus[mask]*up
            out[i+"_conformal_lo"] = np.minimum(mid, lower).clip(0, 100)
            out[i+"_conformal_hi"] = np.maximum(mid, upper).clip(0, 100)
        return pd.DataFrame(out, index=rows.index)


def _fit_heads(history, year):
    fit, prob, _ = split_history(history, year)
    model = ZeroInflatedThreeStateModel(STAGES[PRIMARY]).fit(fit, prob, cutoff=year)
    _, margins = model.predict_marginals(prob, calibration=True)
    copula = CopulaPQI().fit(prob, margins, cutoff=year)
    return model, copula


def _heads(model, copula, query):
    point, margins = model.predict_marginals(query)
    return point.join(copula.synthesize(query, margins))


@dataclass
class AnnualModel:
    model: ZeroInflatedThreeStateModel
    copula: CopulaPQI
    risk: HierarchicalRisk
    cqr: AsymmetricRiskCQR

    def predict(self, rows):
        _validate_inputs(rows)
        x = rows[feature_columns(rows.columns)]
        if (not x.tau_crit.eq(90).all() or not x.pavement_type.eq("asphalt").all()
                or not x.highway_grade.eq("expressway").all()):
            raise ValueError("P1 is calibrated for the asphalt expressway PCI < 90 event")
        point = _heads(self.model, self.copula, x)
        # These diagnostics describe the legacy calibration map, not our forward fit.
        point = point.drop(columns=[c for c in point if c.endswith(("_platt", "_prior"))])
        risk = self.risk.predict(x, point.pci_standard_prob_lt_threshold_raw)
        point["pci_standard_prob_lt_threshold_cdf"] = risk
        point["pci_standard_prob_lt90_cdf"] = risk
        point["prob_lt_threshold"] = risk
        bounds = self.cqr.predict(x, point)
        return x[KEYS].join(point).join(bounds).assign(
            model=PRIMARY, trained_through=self.model.cutoff, target_year=x.as_of_year+1,
            regime_tag=np.where(x.as_of_year.eq(CUTOFF), CFG["regime"], "operational_forecast"),
            calibration="hierarchical_risk_and_asymmetric_local_cqr", **META)


def fit_annual_model(history):
    """The same through-2024 fit serves both 2024 backtesting and 2025 operations."""
    _validate_inputs(history)
    require_history(history, CUTOFF)
    scores, probabilities = [], []
    for year in sorted(history.as_of_year.unique())[1:]:
        model, copula = _fit_heads(history, year)
        held = history[history.as_of_year.eq(year) & history.partition.ne("fit")]
        point = _heads(model, copula, held[feature_columns(held.columns)])
        prob = held[held.partition.eq("prob")]
        interval = held[held.partition.eq("interval")]
        probabilities.append(prob[KEYS+["after_eval_year", "partition", TARGET]].assign(
            raw=point.loc[prob.index, "pci_standard_prob_lt_threshold_raw"], trained_through=year))
        scores.append(interval_scores(interval, point.loc[interval.index], model))
    return AnnualModel(*_fit_heads(history, CUTOFF), HierarchicalRisk(pd.concat(probabilities), CUTOFF),
                       AsymmetricRiskCQR(pd.concat(scores), CUTOFF))


def backtest_frame(panel=None, *, model=None):
    panel = load_panel() if panel is None else panel
    model = model or fit_annual_model(panel[panel.after_eval_year.le(CUTOFF)])
    return model.predict(_cohort(panel))


def operational_snapshot(*, model=None):
    if model is None:
        panel = load_panel()
        model = fit_annual_model(panel[panel.after_eval_year.le(CUTOFF)])
    return model.predict(load_operational())


def compare_v31(rows, prediction):
    """Evaluate identical units at α=.20, including the known low-condition stratum."""
    old = pd.read_parquet(ROOT / "results/research/prediction_v3_1/predictions.parquet").set_index(
        "panel_row_id", drop=False)
    rows = _cohort(rows)
    fallback = rows.input_mode.eq("pci_fallback")
    masks = {"all": np.ones(len(rows), bool), "full_5": ~fallback, "pci_fallback": fallback,
             "low_fallback": fallback & rows.pci_standard_t.lt(rows.tau_crit)}
    records = []
    for version, frame in (("v3_1", old), ("v3_3", prediction)):
        frame = frame.set_index("panel_row_id", drop=False).loc[rows.panel_row_id]
        if not all(np.array_equal(frame[c], rows[c]) for c in
                   ("segment_id", "route_id", "input_mode", "as_of_year", "tau_crit", "pci_standard_t")):
            raise ValueError("Unequal baseline and upgrade cohorts")
        for name, mask in masks.items():
            subset = frame.loc[np.asarray(mask)]
            y = rows.loc[mask, TARGET].to_numpy(float)
            lo, hi, p = (subset[c].to_numpy(float) for c in
                         ("pci_standard_conformal_lo", "pci_standard_conformal_hi", "prob_lt_threshold"))
            if not (np.isfinite(lo+hi+p).all() and ((0 <= lo) & (lo <= hi) & (hi <= 100)).all()):
                raise ValueError("Invalid PCI predictions")
            hits = (lo <= y) & (y <= hi)
            event = (y < rows.loc[mask, "tau_crit"].to_numpy()).astype(float)
            records.append(dict(
                version=version, stratum=name, hits=int(hits.sum()), coverage=hits.mean(), width=(hi-lo).mean(),
                winkler=winkler_score(y, lo, hi, CFG["cqr"]["alpha"]).mean(),
                positives=int(event.sum()), zero_probability_misses=int(((event == 1) & (p == 0)).sum()),
                mean_risk=p.mean(), ece=reliability(event, p),
                **{k: v.mean() for k, v in probability_losses(event, p).items()},
                **point_metrics(y, subset.pci_standard_q50, subset.pci_standard_mean_forecast)))
    return pd.DataFrame(records)


def run_p1():
    """Recompute P1 locally. Return row-level forecasts and separate score tables."""
    from .engineering_metrics import engineering_metrics
    from .feature_enrichment import audit_cement_pavement

    panel = load_panel()
    rows = _cohort(panel)
    model = fit_annual_model(panel[panel.after_eval_year.le(CUTOFF)])
    backtest = backtest_frame(panel, model=model)
    snapshot = operational_snapshot(model=model)
    ladder, loro = ablation_ladder(panel, primary=backtest)
    aligned = align_pred_s3(rows)
    comparison = compare_v31(rows, backtest)
    reference = pd.read_parquet(
        ROOT / "results/research/prediction_v3_1/predictions.parquet",
        columns=["panel_row_id", "pci_standard_q50", "pci_standard_mean_forecast"]
    ).set_index("panel_row_id")
    engineering = engineering_metrics(rows, backtest, reference=reference.pci_standard_q50,
                                      reference_mean=reference.pci_standard_mean_forecast)
    engineering.update(reference="v3_1", comparison="v3_3 minus v3_1", evaluation=CFG["regime"])
    return dict(backtest=backtest, operational_2025=snapshot, ablation=ladder, loro=loro,
                pred_s3_aligned=aligned, pred_s3_metrics=archive_metrics(aligned), comparison=comparison,
                cement=audit_cement_pavement(), engineering=engineering)


if __name__ == "__main__":
    from pavement_knowledge.prediction_v3_1.integrity import write_json

    output = ROOT / "results/research/prediction_v3_3/p1"
    output.mkdir(parents=True, exist_ok=False)
    for name, result in run_p1().items():
        if isinstance(result, dict):
            write_json(output / f"{name}.json", result)
        elif name in {"backtest", "operational_2025", "pred_s3_aligned"}:
            result.to_parquet(output / f"{name}.parquet", compression="zstd", index=False)
        else:
            result.to_csv(output / f"{name}.csv", index=False)
    print(output)
