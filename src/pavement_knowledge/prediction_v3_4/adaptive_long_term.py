"""Locally calibrated natural paths and a matched, separate annual comparison."""
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import least_squares

from ..core.forecast_primitives import SUBINDICES, StateSpaceSpec, encode_states
from ..prediction_v3_1 import PCI, require_history
from ..prediction_v3_1.panel_adapter import WEIGHTS
from ..prediction_v3_3.appendix_c_benchmark import anchored_curve, fit_age_curves, legacy, modified_s_age
from ..prediction_v3_3.engineering_metrics import GRADES
from ..prediction_v3_3.model_selector import AGE, METRICS, _local_markov
from . import CFG, META
from .jump_diagnostics import jump_summary, stabilized_weights, weight_summary

MARKOV = "regional_markov"
EXPONENTIAL = "appendix_c_exponential"
PERSISTENCE = "regional_persistence"
STRATIFIED = "regional_stratified"


@dataclass
class LongTermResult:
    selected_model: str
    forecasts: pd.DataFrame
    fitted_parameters: dict
    metrics: dict
    model_coverage_counts: dict


def _values(frame, name):
    if name not in frame:
        return np.full(len(frame), np.nan)
    return frame[name].to_numpy(dtype=float, na_value=np.nan)


def _fit_modified_s(t, x, y, w):
    try:
        return fit_age_curves(t, x, y, w)["modified_s_age"]
    except (ValueError, RuntimeError):
        # The benchmark fits four families together. A piecewise fit can hit
        # its floor before the last knot, even when modified S is estimable.
        scale = np.sqrt(w / w.sum())

        def residual(p):
            level = modified_s_age(t, *p)
            return np.r_[scale * (level - x),
                         scale * (level - modified_s_age(t + 1, *p) - np.maximum(x - y, 0))]

        fits = (least_squares(residual, start, bounds=(0., np.inf))
                for start in ([.01, .1], [.001, .5], [.1, .05]))
        a0, a1 = min(fits, key=lambda fit: fit.cost).x
        return dict(a0=float(a0), a1=float(a1))


def _markov(x, y, current, horizon, w):
    if np.ptp(w) == 0:
        return _local_markov(x, y, current, horizon)
    # Same reward recursion as v3.3, with inverse-retention mass in both
    # the transition counts and conditional expected positive losses.
    spec = StateSpaceSpec("regional", GRADES, (90, 80, 70, 60))
    a, b, start = (encode_states(v, spec) for v in (x, np.minimum(x, y), current))
    n = spec.n_states
    counts = np.bincount(a * n + b, weights=w, minlength=n*n).reshape(n, n)
    mass = counts.sum(1)
    transition = np.divide(counts, mass[:, None], out=np.eye(n), where=mass[:, None] > 0)
    loss = np.maximum(x - y, 0)
    reward = np.divide(np.bincount(a, weights=w * loss, minlength=n), mass,
                       out=np.full(n, np.average(loss, weights=w)), where=mass > 0)
    total, scores = np.zeros(n), []
    for _ in range(horizon):
        total = reward + transition @ total
        scores.append(np.maximum(0., current - total[start]))
    return np.column_stack(scores)


def _censor_jumps(x, y, settings):
    """Within each starting-score band, estimate retention before deleting large rises."""
    delta = y - x
    keep = delta < settings["jump_threshold"]
    weights = np.ones(int(keep.sum()))
    if keep.any() and not keep.all():
        band = np.searchsorted([60., 70., 80., 90.], x, side="right")
        survivor_band = band[keep]
        probability = (np.bincount(survivor_band)[survivor_band] /
                       np.bincount(band)[survivor_band])
        weights = stabilized_weights(keep.mean(), probability, settings)
    diag = jump_summary(delta, settings["jump_threshold"])
    if diag:
        diag.update(censored_pairs=int((~keep).sum()), non_jump_retention_rate=float(keep.mean()),
                    **weight_summary(np.maximum(-delta[keep], 0), weights))
    return keep, weights, diag


def _project_metric(indicator, pairs, query, steps, pci_weights, prefer_exponential, settings):
    current = _values(query, indicator + "_t").copy()
    if indicator != PCI:
        current[query.input_mode.eq("pci_fallback").to_numpy(bool)] = np.nan
    path = np.repeat(current[:, None], len(steps), axis=1)
    names = np.full(len(current), PERSISTENCE, dtype=object)
    x, y = (_values(pairs, field) for field in (indicator + "_t", f"target_{indicator}_t1"))
    valid = np.isfinite(x) & np.isfinite(y)
    x, y, t = x[valid], y[valid], _values(pairs, "service_age_years")[valid]
    keep, jump_weights, diag = _censor_jumps(x, y, settings)
    # With no large rises, preserve the original fit (including PCI-only roster IPW) exactly.
    w = pci_weights[valid] if indicator == PCI else np.ones(len(x))
    if not keep.all():
        x, y, t = x[keep], y[keep], t[keep]
        w = w[keep] * jump_weights
    known = np.isfinite(t) & (t >= 0)
    params = dict(n=len(x), n_age=int(known.sum()))
    if not len(x) or not np.isfinite(current).any():
        return path, names, params, diag
    age = _values(query, "service_age_years")
    aged = np.isfinite(current) & np.isfinite(age) & (age >= 0) & known.any()
    if aged.any():
        fit = _fit_modified_s(t[known], x[known], y[known], w[known])
        params["modified_s_age"] = fit
        path[aged] = anchored_curve("modified_s_age", current[aged, None], age[aged, None], steps, fit)
        names[aged] = AGE
    rest = np.isfinite(current) & ~aged
    if rest.any():
        if prefer_exponential and not aged.any():
            fit = legacy.calibrate("exponential", x, y, w)
            params["exponential"] = fit
            path[rest] = legacy.curve("exponential", current[rest, None], steps, fit)
            names[rest] = EXPONENTIAL
        else:
            path[rest] = _markov(x, y, current[rest], len(steps), w)
            names[rest] = MARKOV
    return path, names, params, diag


def fit_and_predict_long_term(transitions: pd.DataFrame, origin_rows: pd.DataFrame, *, origin: int,
                              horizon_years: int, prefer_exponential: bool = False, cfg=CFG) -> LongTermResult:
    """Project each measured component, then synthesize PQI with the origin's profile."""
    if type(horizon_years) is not int or not 1 <= horizon_years <= 5 or type(prefer_exponential) is not bool:
        raise ValueError("Invalid regional forecast options")
    if not origin_rows.as_of_year.eq(origin).fillna(False).all():
        raise ValueError("Expected a single forecast origin")
    if not transitions.empty:
        require_history(transitions, origin)
    pairs = transitions
    if "retained" in pairs:
        pairs = pairs.loc[pairs.retained.eq(True).fillna(False)]
    roster = transitions.attrs.get("roster_by_year", {})
    weights = np.ones(len(pairs))
    retention = {}
    if roster and len(pairs):
        floor = cfg.get("markov", {}).get("propensity_floor", .02)
        for year, idx in pairs.groupby("as_of_year").indices.items():
            if year in roster:
                if roster[year] < len(idx):
                    raise ValueError("More retained pairs than eligible origins")
                rate = len(idx) / roster[year]
                retention[str(year)] = rate
                weights[idx] = 1 / max(floor, rate)
    steps = np.arange(1, horizon_years + 1)
    paths, params, diagnostics = {}, {}, {}
    standalone = origin_rows.attrs.get("standalone_indicator")
    for i in ([standalone] if standalone else SUBINDICES):
        paths[i], names, params[i], diagnostics[i] = _project_metric(
            i, pairs, origin_rows, steps, weights, prefer_exponential, cfg["ipcw"])
        if i == PCI or standalone:
            models = names
    if not standalone:
        # A missing score with zero profile weight is irrelevant to the sum.
        pqi = np.zeros_like(paths[PCI])
        for i, column in zip(SUBINDICES, WEIGHTS, strict=True):
            weight = _values(origin_rows, column)[:, None]
            pqi += np.where(weight == 0, 0., weight * paths[i])
        pqi[origin_rows.input_mode.eq("pci_fallback").to_numpy(bool)] = np.nan
        # A reported PQI can be lower than the profile reconstruction. Use
        # the same physical ceiling as the annual copula for those rows only.
        ceiling = _values(origin_rows, "pqi_ceiling_t")
        lower = ceiling < _values(origin_rows, "pqi_t")
        pqi[lower] = np.minimum(pqi[lower], ceiling[lower, None])
        paths["pqi"] = pqi
        # PQI is a profile-weighted synthesis. Its historical censoring audit does not fit a sixth path.
        x, y = _values(pairs, "pqi_t"), _values(pairs, "target_pqi_t1")
        valid = np.isfinite(x+y)
        diagnostics["pqi"] = _censor_jumps(x[valid], y[valid], cfg["ipcw"])[2]

    keys = ["panel_row_id", "route_id", "segment_id", "identity", "as_of_year", "input_mode"]
    rows = origin_rows[[k for k in keys if k in origin_rows]].copy()
    rows["model"] = models
    counts = {k: int(v) for k, v in rows.model.value_counts().items()}
    selected = STRATIFIED if len(counts) > 1 else next(iter(counts), PERSISTENCE)
    out = rows.iloc[np.repeat(np.arange(len(rows)), horizon_years)].reset_index(drop=True)
    out["horizon"] = np.tile(steps, len(rows))
    out["target_year"] = origin + out.horizon
    out["trained_through"] = int(pairs.after_eval_year.max()) if len(pairs) else origin
    violations = 0
    for i, path in paths.items():
        out[i] = path.ravel()
        key = "pqi_ceiling_t" if i == "pqi" and "pqi_ceiling_t" in origin_rows else i + "_t"
        base = _values(origin_rows, key)[:, None]
        rises = int((np.diff(path, axis=1, prepend=base) > 1e-9).sum())
        violations += rises
        if diagnostics[i]:
            first = path[:, 0]
            diagnostics[i].update(monotonic_violations=rises,
                                  natural_decay_mean=float(np.nanmean(first)) if np.isfinite(first).any() else None)
    metrics = dict(**META, model_coverage_counts=counts, monotonic_violations=violations,
                   jump_diagnostics={i: d for i, d in diagnostics.items() if d},
                   retention_by_year=retention, data_status="stratified" if selected == STRATIFIED else "local_pairs")
    if selected == PERSISTENCE:
        metrics.update(data_status="insufficient_local_pairs", uncertainty="HIGH_UNSEEN_ROUTE_MODE")
    return LongTermResult(selected, out.assign(**META), params, metrics, counts)


def compute_year1_coupling_gap(short_term_df, long_term_df, *, metric: str) -> dict | None:
    """Compare the two Year-1 estimands on the same units. Never re-anchor either path."""
    indicators = {**METRICS, "PBI": "pbi"}
    if metric not in indicators:
        raise ValueError("Unsupported forecast metric")
    i = indicators[metric]
    heads = [i + suffix for suffix in ("_mean_forecast", "_conformal_lo", "_conformal_hi")]
    if (short_term_df is None or long_term_df is None or short_term_df.empty or long_term_df.empty
            or not set(heads).issubset(short_term_df) or i not in long_term_df):
        return None
    annual, natural = (f.loc[f.horizon.eq(1)] if "horizon" in f else f
                       for f in (short_term_df, long_term_df))
    keys = [k for k in ("route_id", "segment_id", "panel_row_id", "as_of_year", "target_year", "input_mode")
            if k in annual and k in natural]
    if "segment_id" not in keys:
        raise ValueError("Missing cohort identity")
    both = annual[keys + heads].reset_index(drop=True).merge(
        natural[keys + [i]].reset_index(drop=True), on=keys, validate="1:1", how="outer", indicator=True)
    if not both._merge.eq("both").all():
        raise ValueError("Mismatched Year-1 cohorts")
    values = both[[*heads, i]].to_numpy(float, na_value=np.nan)
    valid = np.isfinite(values).all(axis=1)
    if not valid.any():
        return None
    mean, lo, hi, level = values[valid].T
    return dict(metric=metric, n=len(mean), annual_mean=float(mean.mean()), natural_mean=float(level.mean()),
                mean_gap=float(level.mean() - mean.mean()), mean_abs_gap=float(np.abs(level - mean).mean()),
                within_annual_cqr=float(((lo <= level) & (level <= hi)).mean()))
