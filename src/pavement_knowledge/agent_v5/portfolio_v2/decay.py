"""Calibrate Appendix C curve families on same-surface, observed training transitions."""
import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar

from pavement_knowledge.prediction_v3_1 import CFG

NAMES = {"markov": "马尔可夫链", "modified_s": "修正 S 曲线", "exponential": "负指数曲线",
         "piecewise": "分阶段折线"}
# Project choices for C.2.5, not prescribed breakpoints. The high and low limits
# are within the ranges in the appendix. Preserve measurements below the floor.
LEVELS = (100., 90., 80., 70., 30.)


def curve(kind, x, h, params):
    """Elapsed years since the observed origin. Piecewise time continues across knots."""
    x, h = np.broadcast_arrays(np.asarray(x, float), np.asarray(h, float))
    if kind == "exponential":
        return x * np.exp(-params["a1"] * h)
    top, floor = LEVELS[0], LEVELS[-1]
    if kind == "modified_s":
        # Algebraic form avoids infinity at the lower asymptote.
        start = np.maximum(x, floor)
        y = floor + (top-floor)*(start-floor) / ((start-floor)+(top-start)*np.exp(params["a1"]*h))
        return np.minimum(x, y)
    if kind != "piecewise":
        raise ValueError("未识别的衰变模型。")
    score, remaining = x.copy(), h.copy()
    for lower, rate in zip(LEVELS[1:], params["rates"]):
        distance = np.maximum(0., score-lower)
        if rate > 0:
            taken = np.minimum(remaining, distance/rate)
            score -= taken*rate
            remaining -= taken
        else:
            remaining = np.where(distance > 0, 0., remaining)
    return np.minimum(x, np.maximum(floor, score))


def calibrate(kind, x, y, w):
    """Positive annual losses only. A measured increase contributes zero loss."""
    y = np.minimum(x, y)
    if kind == "piecewise":
        loss = x - np.maximum(LEVELS[-1], y)
        all_valid = x > LEVELS[-1]
        pooled = float(np.average(loss[all_valid], weights=w[all_valid])) if all_valid.any() else 0.
        rates, counts = [], []
        for high, low in zip(LEVELS, LEVELS[1:]):
            mask = (x > low) & (x <= high)
            counts.append(int(mask.sum()))
            rates.append(float(np.average(loss[mask], weights=w[mask])) if mask.any() else pooled)
        return dict(rates=rates, stage_pairs=counts, levels=list(LEVELS))
    valid = x > 0 if kind == "exponential" else (x > LEVELS[-1]) & (x < LEVELS[0])
    x, y, w = x[valid], y[valid], w[valid]
    if not len(x) or np.all(x == y):
        return dict(a1=0., informative_pairs=len(x))
    if kind == "exponential":
        k = -np.log(max(float((w*x) @ y / ((w*x) @ x)), np.finfo(float).eps))
    else:
        def error(rate):
            return float(w @ np.square(curve(kind, x, 1, dict(a1=rate))-y))
        k = minimize_scalar(error, bounds=(0., -np.log(np.finfo(float).eps)), method="bounded").x
    return dict(a1=float(k), informative_pairs=len(x))


def forecast(kind, roster, current):
    """Estimate rates by pavement and grade, pooling only within the same surface."""
    training = roster.loc[roster.partition.ne("prob")]
    retention = training.groupby(["as_of_year","pavement_type","highway_grade"], observed=True,
                                 dropna=False).retained.transform("mean")
    weights = 1. / retention.clip(lower=CFG["markov"]["propensity_floor"])
    training = training[training.retained]
    periods = np.arange(1, CFG["markov"]["horizons"]+1)
    parts, fits = [], []
    for (surface, grade), group in current.groupby(["pavement_type","highway_grade"], observed=True, dropna=False):
        same = training[training.pavement_type.eq(surface)]
        pairs = same[same.highway_grade.eq(grade)]
        pooled = pairs.empty
        if pooled:
            pairs = same
        if pairs.empty:
            continue
        x, y = pairs.pci_standard_t.to_numpy(float), pairs.target_pci_standard_t1.to_numpy(float)
        w = weights.loc[pairs.index].to_numpy(float)
        models = [calibrate(kind, x, y, z) for z in (w, np.ones_like(w), np.minimum(w, np.quantile(w, .95)))]
        base = group.pci_standard_t.to_numpy(float)
        values = np.array([curve(kind, base[:, None], periods, fit) for fit in models])
        fits.append(dict(pavement_type=surface, highway_grade=grade, pooled_grades=pooled,
                         pairs=len(pairs), increase_pairs=int((y>x).sum()), **models[0]))
        df = group[["route_id","segment_id","as_of_year","pci_standard_t","tau_crit"]].iloc[
            np.repeat(np.arange(len(group)),len(periods))].reset_index(drop=True)
        df["horizon"] = np.tile(periods,len(group))
        df["target_year"] = df.as_of_year+df.horizon
        df["scenario"], df["traffic_growth"] = "baseline", 0.
        df["pci_stabilized_ipcw"] = values[0].ravel()
        df["pci_min"], df["pci_max"] = values.min(axis=0).ravel(), values.max(axis=0).ravel()
        df["drop_points"] = df.pci_standard_t - df.pci_stabilized_ipcw
        # Deterministic scores have no estimated probability of failure.
        for key in ("risk_stabilized_ipcw","risk_min","risk_max"):
            df[key] = np.nan
        parts.append(df)
    return (pd.concat(parts, ignore_index=True) if parts else None), fits


def component_fits(kind, roster, current):
    """Calibrate the other three Appendix A curves on original, measured pairs only."""
    paired = roster.loc[roster.partition.ne("prob") & roster.retained]
    fits = []
    for surface, grade in current[["pavement_type","highway_grade"]].drop_duplicates().itertuples(index=False,name=None):
        same = paired.loc[paired.pavement_type.eq(surface)]
        for key in ("rqi","rdi","sri"):
            if key == "rdi" and surface == "cement":
                continue
            start, end = key+"_t", "target_"+key+"_t1"
            available = same.dropna(subset=[start,end])
            local = available[available.highway_grade.eq(grade)]
            sample = available if local.empty else local
            if sample.empty:
                continue
            x, y = sample[start].to_numpy(float), sample[end].to_numpy(float)
            # The Markov chain is trained for PCI only. Never reuse its transition
            # probabilities as coefficients of flatness, rutting or skid resistance.
            model = "linear" if kind == "markov" else kind
            params = (dict(annual_loss=float(np.maximum(0., x-y).mean())) if model == "linear"
                      else calibrate(model, x, y, np.ones_like(x)))
            fits.append(dict(metric=key, pavement_type=surface, highway_grade=grade, model=model,
                             pooled_grades=local.empty, pairs=len(x), increase_pairs=int((y>x).sum()), **params))
    return fits


def component_paths(frame, years, fits, defaults):
    """Apply the project model to each observed origin. Missing measurements stay missing."""
    from ..quality_targets import numeric
    grade = frame.reindex(columns=["pavement_type","highway_grade"]).fillna("unknown")
    paths = {}
    for key in ("rqi","rdi","sri"):
        base = numeric(frame,key+"_t")[:,None]
        paths[key] = np.clip(base-years*defaults[key],0.,100.)
        if key == "rdi":
            paths[key][grade.pavement_type.eq("cement").to_numpy(bool)] = np.nan
    for fit in fits:
        mask = (grade.pavement_type.eq(fit["pavement_type"]) &
                grade.highway_grade.eq(fit["highway_grade"])).to_numpy(bool)
        if not mask.any():
            continue
        path = paths[fit["metric"]]
        x = path[mask, :1]
        path[mask] = (np.maximum(0., x-years*fit["annual_loss"]) if fit["model"] == "linear" else
                      curve(fit["model"], x, years, fit))
    return paths
