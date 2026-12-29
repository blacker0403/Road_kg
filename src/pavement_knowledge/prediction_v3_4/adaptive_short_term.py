"""Regional one-year distributions, with separate spatial and prequential calibration."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from hashlib import file_digest
import json
from os import cpu_count

import numpy as np
import pandas as pd

from ..core.forecast_primitives import BASE
from ..prediction_v3_1 import INDICES, PCI, SUBINDICES, qname, require_history
from ..prediction_v3_1.clustered_nex_cqr import descriptors
from ..prediction_v3_1.copula_joint_pqi import CopulaPQI, rank_correlation
from ..prediction_v3_1.ood_route_gate import RouteModeOOD
from ..prediction_v3_1.panel_adapter import PanelForecastAdapter, WEIGHTS, feature_columns, split_history
from ..prediction_v3_1.three_state_tail_model import (
    calibrate_log_odds, calibrated, fit_shape,
)
from ..prediction_v3_3.annual_model_v3_3 import (
    AsymmetricRiskCQR, HierarchicalRisk, TARGET, _sides, interval_scores,
)
from . import CFG, META, ROOT
from .dynamic_features import FeatureProfile
from .natural_loss import RegionalNaturalModel

FULL = "regional_three_state_v3_4"
LITE = "regional_three_state_lite_v3_4"
TRANSFER = "zero_shot_transfer_v3_4"
CLUSTERED = "clustered_asymmetric_cqr"
TEMPORAL = "temporal_only_asymmetric_cqr"
SPATIAL = "single_cycle_spatial_cqr"
KEYS = ["panel_row_id", "route_id", "segment_id", "identity", "as_of_year", "input_mode", "tau_crit"]
PORTABLE_PANEL = ROOT / "data/prediction_v2/asphalt_panel_v2.parquet"


class NoTransferHistory(ValueError):
    """No donor transition was observable at this forecast origin."""


@dataclass
class ShortTermResult:
    selected_model: str
    predictions: pd.DataFrame
    metrics: dict
    feature_profile: FeatureProfile
    bundle_summary: dict


@dataclass
class _Bundle:
    model: RegionalNaturalModel
    copula: CopulaPQI
    risk: HierarchicalRisk | None
    cqr: AsymmetricRiskCQR
    ood: RouteModeOOD
    mode: str
    training_pairs: int


def _untreated(rows, indicator):
    return rows["target_" + indicator + "_t1"].le(rows[indicator + "_t"]).fillna(False)


def _joint_untreated(rows):
    return rows.input_mode.eq("full_5") & np.logical_and.reduce([_untreated(rows, i) for i in SUBINDICES])


def _heads(history, cutoff, columns, cfg, temporal, *, fit_threads=None):
    history = history.loc[history.after_eval_year.le(cutoff)]
    if temporal:
        # Forecast all blocks in the next cycle. Never split a block to manufacture donors.
        fit = history.assign(partition="fit")
        prob = fit.iloc[:0]
    else:
        fit, prob, _ = split_history(history, cutoff)
    # Preserve the frozen fit contract, including its spatial probability calibration.
    # Every component needs a signed state probability even with very few exact ties.
    model = RegionalNaturalModel(list(columns) or [PCI + "_t"], cfg | {"zero_inflation_threshold": 0.})
    if fit_threads is not None:
        model.params["thread_count"] = fit_threads
    model.fit(fit, prob, cutoff=cutoff)
    model.fit_natural(fit, prob, history)
    complete = prob.loc[_joint_untreated(prob)]
    margins = model.natural_marginals(complete)[1] if len(complete) else {}
    return model, CopulaPQI(cfg).fit(complete, margins, cutoff=cutoff)


def _rolling_heads(history, cutoffs, columns, cfg, temporal, portable):
    """Fit independent prefixes concurrently, consuming them in strict calendar order."""
    limits = cfg["rolling_fit"]
    cores = cpu_count() or 1
    workers = min(len(cutoffs), limits["max_workers"], cores)
    threads = cfg["catboost"]["thread_count"]
    # Avoid parallel copies of the large donor panel and overhead on small local samples.
    if portable or len(history) < limits["min_pairs"] or workers <= 1 or threads == 1:
        for year in cutoffs:
            yield _heads(history, year, columns, cfg, temporal)
        return

    def fit(year):
        return _heads(history, year, columns, cfg, temporal, fit_threads=min(threads, cores // workers))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(cutoffs), workers):
            # Bound the number of models in memory even for long inspection histories.
            yield from pool.map(fit, cutoffs[start:start + workers])


def _ensemble(rows, margins, copula, *, joint):
    """Use identical antithetic Gaussian draws for weighted PQI and the event union."""
    uniforms = copula.uniforms("gaussian")
    weights = rows[WEIGHTS].to_numpy(float)
    baseline = rows.get("pqi_ceiling_t", rows.pqi_t).to_numpy(float)
    full = rows.input_mode.eq("full_5").to_numpy()
    active = np.flatnonzero(rows.input_mode.ne("pci_fallback").to_numpy())
    result = np.full((len(rows), 3 + len(copula.grid)), np.nan)

    def simulate(offset):
        idx = active[offset:offset + 128]
        pqi = np.zeros((len(idx), len(uniforms)))
        event = np.zeros_like(pqi, dtype=bool)
        for j, i in enumerate(SUBINDICES):
            w = weights[idx, j, None]
            use_for_risk = joint and i != "pbi" and full[idx].any()
            if not w.any() and not use_for_risk:
                continue
            draws = margins[i].draws(idx, uniforms[:, j])
            pqi += np.where(w > 0, w * draws, 0.)
            if use_for_risk:
                event |= draws < (92. if i == PCI else 90.)
        ceiling = baseline[idx]
        np.minimum(pqi, ceiling[:, None], out=pqi)
        result[idx, 0] = np.minimum(pqi.mean(axis=1), ceiling)
        result[idx, 1] = event.mean(axis=1)
        result[idx, 2] = (pqi <= 90.).mean(axis=1)
        result[idx, 3:] = np.quantile(pqi, copula.grid, axis=1).T

    batches = range(0, len(active), 128)
    # Uniforms are seeded once. Workers only write disjoint rows, with a bounded working set.
    if len(batches) > 8 and copula.cfg["catboost"]["thread_count"] > 1:
        with ThreadPoolExecutor(max_workers=min(4, copula.cfg["catboost"]["thread_count"])) as workers:
            list(workers.map(simulate, batches))
    else:
        for offset in batches:
            simulate(offset)
    names = ["pqi_mean_forecast", "joint_any_exceed_prob_raw", "pqi_prob_le90_raw", *[qname("pqi", q) for q in copula.grid]]
    frame = pd.DataFrame(result, index=rows.index, columns=names)
    frame.loc[rows.input_mode.ne("full_5"), "joint_any_exceed_prob_raw"] = np.nan
    return frame


def _predict(model, copula, rows, *, spatial_holdout=False, joint=False):
    x = rows[feature_columns(rows.columns)]
    if spatial_holdout:
        # These are same-cycle held blocks, not out-of-year predictions. Use the
        # fitted heads directly and preserve the actual fit/outcome dates.
        if (not rows.partition.eq("interval").all() or not rows.after_eval_year.eq(model.cutoff).all()
                or model.used_blocks.intersection(rows.spatial_block_id)):
            raise ValueError("Expected disjoint single-cycle calibration blocks")
    elif x.as_of_year.lt(model.cutoff).any():
        raise ValueError("Forecast precedes fitted outcomes")
    point, margins = model.natural_marginals(x)
    return point.join(_ensemble(x, margins, copula, joint=joint)), margins


def _raw_scores(rows, point, model, mode):
    if mode == CLUSTERED:
        return interval_scores(rows, point, model)
    # The two alternate designs relax different constraints, never both:
    # temporal uses future cycles on the same blocks, spatial uses disjoint
    # blocks from one cycle (checked before prediction in _predict).
    if mode == TEMPORAL and rows.as_of_year.lt(model.cutoff).any():
        raise ValueError("Temporal calibration must be strictly out-of-year")
    scores = descriptors(rows, point).assign(
        panel_row_id=rows.panel_row_id, partition="interval", after_eval_year=rows.after_eval_year,
        trained_through=model.cutoff)
    for i in INDICES:
        lo, _, hi, minus, plus = _sides(point, i)
        y = rows[f"target_{i}_t1"].to_numpy(float)
        scores[i + "_down"], scores[i + "_up"] = (lo - y) / minus, (y - hi) / plus
    return scores


def _scores(rows, point, model, mode):
    scores = _raw_scores(rows, point, model, mode)
    # Each indicator has its own censoring mask. Never delete an otherwise usable
    # calibration pair for one indicator just because a different score rose.
    for i in INDICES:
        scores.loc[~_untreated(rows, i), [i + "_down", i + "_up"]] = np.nan
    return scores


class _SingleCycleCQR(AsymmetricRiskCQR):
    """AsymmetricRiskCQR prediction with a spatial, not prequential, fit contract."""

    def __init__(self, history, model, settings):
        require_history(history, model.cutoff, partition="interval")
        if (history.empty or not history.panel_row_id.is_unique or model.used_blocks.intersection(history.spatial_block_id)
                or not history.trained_through.eq(history.after_eval_year).all()):
            raise ValueError("Expected unique spatially held conformal scores")
        self.history, self.cutoff, self.settings = history, model.cutoff, settings
        self.cuts = np.quantile(history.predicted_drop, [1/3, 2/3])


def _temporal_calibration(model, copula, pits, excesses):
    """Supply the shape and rank estimates normally learned on spatial prob blocks."""
    if not pits:
        return
    pit = np.vstack(pits)
    copula.n = len(pit)
    copula.corr, copula.shrinkage = rank_correlation(pit)
    for i, head in model.heads.items():
        z = np.concatenate(excesses.get(i, [np.array([])]))
        xi, count = fit_shape(z, np.ones_like(z), model.tail)
        model.diagnostics[i].update(down_xi=xi, down_exceedances=count)
        if i in model.losses:
            model.losses[i].xi = xi
        else:
            model.heads[i] = (*head[:-1], (xi, head[-1][1]))


def _fit_bundle(history, origin, columns, mode, cfg, progress=None, *, portable=False):
    require_history(history, origin)
    cutoff = int(history.after_eval_year.max())
    temporal = mode == TEMPORAL
    years = sorted(history.as_of_year.unique())[1:]
    if portable:
        years = years[-1:]
    total = len(years) + 3
    if progress:
        progress(0, total)
    scores, probabilities, pits, excesses = [], [], [], {}
    heads = _rolling_heads(history, [*years, cutoff], columns, cfg, temporal, portable)
    for n, (model, copula) in enumerate(heads, 1):
        year = model.cutoff
        if year == cutoff:
            # The final fit is for the forecast origin, with no later calibration outcomes.
            continue
        held = history[history.as_of_year.eq(year)]
        if not temporal:
            held = held[held.partition.ne("fit")]
        else:
            _temporal_calibration(model, copula, pits, excesses)
        point, margins = _predict(model, copula, held)
        if temporal:
            truth = held[[f"target_{i}_t1" for i in SUBINDICES]].to_numpy(float)
            complete = _joint_untreated(held).to_numpy() & np.isfinite(truth).all(axis=1)
            pit = np.column_stack([margins[i].cdf(y, mid=True) for i, y in zip(SUBINDICES, truth.T)])
            pits.append(pit[complete & np.isfinite(pit).all(axis=1)])
            for i, y in zip(SUBINDICES, truth.T):
                m = margins[i]
                mag = m.magnitudes(slice(None))[0]
                z = (m.base - y - mag.q[:, -1]) / mag.beta
                excesses.setdefault(i, []).append(z[z > 0])
        prob = held if temporal else held[held.partition.eq("prob")]
        prob = prob.loc[_untreated(prob, PCI)]
        interval = held if temporal else held[held.partition.eq("interval")]
        keys = ["panel_row_id", "as_of_year", "after_eval_year", "input_mode", "route_id", "tau_crit", TARGET]
        probabilities.append(prob[keys].assign(
            raw=point.loc[prob.index, "pci_standard_prob_lt_threshold_raw"], trained_through=year, partition="prob"))
        scores.append(_scores(interval, point.loc[interval.index], model, mode))
        if progress:
            progress(n, total)
    if progress:
        progress(total - 2, total)
    if mode == SPATIAL:
        interval = history[history.partition.eq("interval")]
        point, _ = _predict(model, copula, interval, spatial_holdout=True)
        cqr = _SingleCycleCQR(_scores(interval, point, model, mode), model, cfg["cqr"])
        risk = None
        prob = history.loc[history.partition.eq("prob") & _untreated(history, PCI)]
        if len(prob):
            raw = model.natural_marginals(prob)[0].pci_standard_prob_lt_threshold_raw
            model.spatial_platt = calibrate_log_odds(raw.to_numpy(), prob[TARGET] < prob.tau_crit,
                                                    cfg["calibration"]["logit_penalty"])
    else:
        probability_rows = pd.concat(probabilities)
        risk = HierarchicalRisk(probability_rows, cutoff, cfg["calibration"]) if len(probability_rows) else None
        cqr = AsymmetricRiskCQR(pd.concat(scores), cutoff, cfg["cqr"])
        if temporal:
            _temporal_calibration(model, copula, pits, excesses)
    reference = history if temporal else history[history.partition.ne("fit")]
    ood = RouteModeOOD(cfg).fit(reference, cutoff=cutoff)
    if progress:
        progress(total - 1, total)
    return _Bundle(model, copula, risk, cqr, ood, mode, len(history)), total


def _score(bundle, rows, profile, selected, cfg):
    transfer = selected == TRANSFER
    x = rows.assign(route_id="unseen") if transfer else rows
    point, _ = _predict(bundle.model, bundle.copula, x, joint=True)
    if bundle.risk is not None:
        risk = bundle.risk.predict(x, point.pci_standard_prob_lt_threshold_raw)
    elif hasattr(bundle.model, "spatial_platt"):
        risk = calibrated(point.pci_standard_prob_lt_threshold_raw.to_numpy(), bundle.model.spatial_platt)
    else:
        risk = point.pci_standard_prob_lt_threshold_raw.to_numpy()
    # Once below the threshold, no natural path can return above it.
    risk = np.where(x.pci_standard_t < x.tau_crit, 1., risk)
    point["prob_lt_threshold"] = point["pci_standard_prob_lt_threshold_cdf"] = risk
    point.loc[x.tau_crit.eq(90), "pci_standard_prob_lt90_cdf"] = risk[x.tau_crit.eq(90)]
    point["joint_any_exceed_prob"] = np.maximum(point.joint_any_exceed_prob_raw, point.prob_lt_threshold)
    ood = bundle.ood.predict(x)
    metrics = dict(**META, calibration_mode=bundle.mode, training_pairs=bundle.training_pairs,
                   copula="global_gaussian", trained_through=bundle.model.cutoff)
    if bundle.mode == TEMPORAL:
        metrics.update(spatial_holdout=False,
                       calibration_scope="本地全路网逐年向前滚动，仅使用跨年预测残差，未作空间留出。")
    if transfer:
        metrics["donor_training_pairs"] = metrics.pop("training_pairs")
        warning = dict(ood_warning_level="HIGH_UNSEEN_ROUTE_MODE", ood_widen_factor=cfg["zero_shot_widen_factor"],
                       engineering_role="coarse_screening_and_inspection_trigger",
                       transfer_warning="cross_network_prior_only_uncalibrated_locally")
        ood = ood.assign(**warning)
        metrics.update(warning)
    bounds = bundle.cqr.predict(x, point)
    diagnostics, violations = {}, 0
    for i in INDICES:
        median = point[i + "_q50"]
        for side in ("lo", "hi"):
            c = i + "_conformal_" + side
            if not transfer:
                # A sparse or entirely censored calibration cell retains its native quantiles.
                bounds[c] = bounds[c].fillna(point[i + ("_q10" if side == "lo" else "_q90")])
            bounds[c] = (median + (bounds[c] - median) * ood.ood_widen_factor).clip(0, 100)
        base = x.get("pqi_ceiling_t", x.pqi_t) if i == "pqi" else x[i + "_t"]
        if not transfer:
            bounds[i + "_conformal_hi"] = np.minimum(bounds[i + "_conformal_hi"], base)
        mean = point[i + "_mean_forecast"]
        invalid = (mean > base) | (mean < 0) | (median > base) | (median < 0)
        for q in bundle.model.grid:
            values = point[qname(i, q)]
            invalid |= (values > base) | (values < 0)
        rises = int(invalid.sum())
        violations += rises
        if i in bundle.model.jump_stats and mean.notna().any():
            habit = point[i + "_observed_habit_mean"]
            jump = point[i + "_jump_propensity"]
            natural_mean, habit_mean = float(mean.mean()), float(habit.mean())
            diagnostics[i] = bundle.model.jump_stats[i] | dict(
                monotonic_violations=rises, observed_habit_mean=habit_mean, natural_decay_mean=natural_mean,
                habit_natural_gap=natural_mean - habit_mean,
                predicted_jump_propensity_mean=float(jump.mean()) if jump.notna().any() else None)
    metrics.update(monotonic_violations=violations, jump_diagnostics=diagnostics)
    keys = rows[[k for k in KEYS if k in rows]]
    forecasts = pd.concat([keys, point, bounds, ood], axis=1).assign(
        **META, model=selected, horizon=1, trained_through=bundle.model.cutoff, target_year=x.as_of_year + 1)
    forecasts.attrs.clear()
    summary = dict(feature_columns=list(bundle.model.columns),
                   calibration_rows=int(bundle.cqr.history[PCI + "_down"].notna().sum()),
                   ipcw_heads=sorted(bundle.model.losses),
                   copula_pairs=bundle.copula.n, persistence_heads=sorted(set(SUBINDICES) - bundle.model.heads.keys()))
    return ShortTermResult(selected, forecasts, metrics, profile, summary)


def eligible_short_term(transitions: pd.DataFrame, *, cfg=CFG) -> str | None:
    """Count usable transition cycles. Isolated calendar years add no rolling fold."""
    if transitions.empty or transitions.attrs.get("standalone_indicator"):
        return None
    cycles = transitions.as_of_year.nunique()
    years = transitions.attrs.get("years_available", cycles + 1)
    if (cycles >= 2 and years >= cfg["min_years_full_three_state"]
            and len(transitions) >= cfg["min_training_pairs_three_state"]):
        return FULL
    if (cycles == 1 and years == cfg["min_years_lite_three_state"]
            and len(transitions) >= cfg["min_training_pairs_lite"]
            and set(transitions.partition) == {"fit", "prob", "interval"}):
        return LITE
    return None


def fit_and_predict_short_term(transitions: pd.DataFrame, origin_rows: pd.DataFrame,
                               feature_profile: FeatureProfile, *, origin: int, cfg=CFG,
                               progress=None) -> ShortTermResult | None:
    """Fit the applicable annual arm; leave undersupported projects to the natural curve."""
    selected = eligible_short_term(transitions, cfg=cfg)
    if selected is None or origin_rows.empty:
        return None
    if not origin_rows.as_of_year.eq(origin).all():
        raise ValueError("Expected a single forecast origin")
    spatial = transitions.groupby("as_of_year").partition.nunique().eq(3).all()
    clustered = spatial and transitions.spatial_block_id.nunique() >= cfg["min_spatial_blocks_clustered_cqr"]
    mode = SPATIAL if selected == LITE else CLUSTERED if clustered else TEMPORAL
    bundle, total = _fit_bundle(transitions, origin, feature_profile.feature_columns, mode, cfg, progress)
    result = _score(bundle, origin_rows, feature_profile, selected, cfg)
    if progress:
        progress(total, total)
    return result


@lru_cache(maxsize=2)
def _portable_bundle(cutoff, source_sha256, settings):
    """Process-local fitted prior, keyed by donor bytes, causal cutoff and configuration."""
    cfg = json.loads(settings)
    cfg["ood"]["features"] = [c for c in cfg["ood"]["features"] if c in BASE]
    cols = ["as_of_year", "after_eval_year", "partition", "spatial_block_id", "input_mode",
            *BASE, *[f"target_{i}_t1" for i in INDICES]]
    source = pd.read_parquet(PORTABLE_PANEL, columns=cols, filters=[("after_eval_year", "<=", cutoff)])
    if source.empty:
        raise NoTransferHistory("no_pre_origin_transfer_pairs")
    # Source block labels contain route names. Only anonymous group numbers
    # survive this step, and no identifier is included in the learned features.
    source["spatial_block_id"] = pd.factorize(source.spatial_block_id)[0]
    source["route_id"], source["segment_id"] = "pooled", np.arange(len(source))
    history = PanelForecastAdapter(cfg).adapt(source, cutoff=cutoff)
    mode = CLUSTERED if history.as_of_year.nunique() > 1 else SPATIAL
    columns = [*BASE, "highway_grade", "pavement_type"]
    return _fit_bundle(history, cutoff, columns, mode, cfg, portable=True)[0]


def zero_shot_transfer_predict(origin_rows: pd.DataFrame, *, origin: int, cfg=CFG) -> ShortTermResult:
    """Explicit cold-start entry point. There is no implicit transfer in the local fit."""
    if (origin_rows.empty or origin_rows.attrs.get("standalone_indicator")
            or not origin_rows.as_of_year.eq(origin).all()
            or ("history_length_years" in origin_rows and origin_rows.history_length_years.gt(0).any())
            or origin_rows.attrs.get("years_available", 1) != 1):
        raise ValueError("Transfer is restricted to one-year cold starts")
    with PORTABLE_PANEL.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    bundle = _portable_bundle(min(origin, 2024), digest, json.dumps(cfg, sort_keys=True))
    profile = origin_rows.attrs.get("feature_profile")
    if isinstance(profile, dict):
        profile = FeatureProfile(**profile)
    if profile is None:
        profile = FeatureProfile("tier_1_base", tuple(bundle.model.columns), ("base",),
                                 False, False, False, False, False, False, 0, 0)
    return _score(bundle, origin_rows, profile, TRANSFER, cfg)
