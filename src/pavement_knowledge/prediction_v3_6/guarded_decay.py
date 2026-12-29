"""Identifiability and slope guards for natural paths and EB tail increments.

The guard accepts v3.4 transitions for sealed replay and weighted v3.5
transitions for production. Both forms keep missing-age units in the roster.
"""

import numpy as np
import pandas as pd
from scipy.optimize import least_squares

from ..prediction_v3_4 import adaptive_long_term as alt
from ..prediction_v3_5.panel_builder import CORE
from ..prediction_v3_5.panel_builder import SHORT as NAMES
from . import CFG

_G = CFG["guard"]
_IPCW = {
    "propensity_floor": _G["censor_floor"],
    "weight_cap": _G["weight_cap"],
    "jump_threshold": _G["jump"],
}


def _natural(pairs):
    """Exclude zero mass *before* estimating IPCW bands or EB group moments."""
    if "natural_weight" in pairs:
        valid = pairs.natural_weight.gt(0) & np.isfinite(pairs.natural_weight)
        if not valid.all():
            pairs = pairs.loc[valid]
    return pairs


def _values(frame, key):
    if key not in frame:
        return np.full(len(frame), np.nan)
    return frame[key].to_numpy(float, na_value=np.nan)


def _fields(pairs, k):
    # Workbench frames retain *_t aliases even after v3.5 has built *_end.
    # Only a *paired* v3.4 target identifies the legacy layout.
    if k + "_end" not in pairs and "target_" + k + "_t1" in pairs:
        keys = [k + "_t", "target_" + k + "_t1", "service_age_years"]
    else:
        keys = [k, k + "_end", "pavement_age"]
    return [_values(pairs, key) for key in keys]


def _censor(pairs, k, *, require_age=False):
    x, y, t = _fields(pairs, k)
    ok = np.isfinite(x + y)
    if require_age:
        ok &= np.isfinite(t) & (t >= 0)
    x, y, t = x[ok], y[ok], t[ok]
    keep, w, _ = alt._censor_jumps(x, y, _IPCW)
    if "natural_weight" in pairs:
        w *= pairs.natural_weight.to_numpy(float)[ok][keep]
    return t[keep], x[keep], y[keep], w, np.flatnonzero(ok)[keep]


def Hierarchical_Modified_S(pairs, cur, k, fit, horizon):
    """EB annual loss ratios. Group counts are IPCW effective mass."""
    pairs = _natural(pairs)
    t, x, y, w, ix = _censor(pairs, k, require_age=True)

    def group(route, score):
        band = np.searchsorted(_G["eb_bands"], score, side="right").astype(str)
        return (
            route.astype(str).to_numpy() + "|" + band
            if pairs.route_id.nunique() > 1
            else band
        )

    def level(age):
        return alt.modified_s_age(age, **fit)

    g = group(pairs.route_id.iloc[ix], x)
    stats = (
        pd.DataFrame(
            {
                "mass": w,
                "obs": w * np.maximum(0, x - y),
                "ref": w * (level(t) - level(t + 1)),
            }
        )
        .groupby(g)
        .sum()
    )
    ratio = stats.obs / stats.ref.where(stats.ref > 1e-8)
    prior = _G["eb_mass"]
    mult = ((stats.mass * ratio + prior) / (stats.mass + prior)).clip(*_G["eb_bounds"])
    a = _values(cur, "pavement_age")[:, None]
    a = np.where(np.isfinite(a) & (a >= 0), a, np.nan)
    alpha = mult.reindex(group(cur.route_id, cur[k])).fillna(1).to_numpy()[:, None]
    return (level(a) - level(a + np.arange(1, horizon + 1))) * alpha


def retained_pairs(pairs, k):
    return _censor(_natural(pairs), k)[:4]


def markov_path(x, y, w, score, horizon):
    m = np.repeat(score[:, None], horizon, axis=1)
    ok = np.isfinite(score)
    if not len(x) or not ok.any() or not np.any(x > y):
        return m, "persistence"
    try:
        path = alt._markov(x, y, score[ok], horizon, w)
        if not np.isfinite(path).all():
            return m, "persistence"
        m[ok] = path
        return m, "Local_Markov"
    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
        return m, "persistence"


def fit_guarded_modified_s(pairs, cur, k, horizon):
    """Return the anchored path and an audit of identifiability and extrapolation."""
    if "evaluation_year" in cur and len(cur):
        o = int(cur.evaluation_year.max())
        if not cur.evaluation_year.eq(o).all():
            raise ValueError("Expected one forecast origin")
        for key in ("after_eval_year", "end_year"):
            if key in pairs and not pairs[key].le(o).fillna(False).all():
                raise ValueError("Transition endpoint exceeds forecast origin")
    if type(horizon) is not int or horizon < 1:
        raise ValueError("Expected a positive integer horizon")
    t, x, y, w = retained_pairs(pairs, k)
    base = _values(cur, k)
    age = _values(cur, "pavement_age")
    use = np.isfinite(base + age) & (age >= 0)
    fallback, method = markov_path(x, y, w, base, horizon)
    known = np.isfinite(t) & (t >= 0)
    t, x, y, w = (a[known] for a in (t, x, y, w))
    ages, idx = np.unique(t, return_inverse=True)
    obs = np.maximum(x - y, 0.0)
    meta = {
        "n_age": len(t),
        "unique_ages": len(ages),
        "span": float(np.ptp(t)) if len(t) else 0.0,
        "declines": int((obs > 0).sum()),
        "missing_age": int((~use & np.isfinite(base)).sum()),
        "guarded_fallback_reason": None,
    }

    def reject(reason):
        carry = k == "pbi"
        meta.update(
            guarded_fallback_reason=reason, method="persistence" if carry else method
        )
        return (np.repeat(base[:, None], horizon, axis=1) if carry else fallback), meta

    if len(ages) < _G["min_ages"] or np.ptp(t) < _G["min_span"]:
        return reject("narrow_age_support")
    if np.ptp(x) <= _G["constant_tol"]:
        return reject("constant_start")
    if k == "pbi" and (
        np.median(obs) == 0 or meta["declines"] < _G["min_pbi_declines"]
    ):
        return reject("sparse_pbi_declines")
    if not use.any():
        return reject("missing_query_age")
    if not np.any(obs > 0):
        return reject("no_observed_loss")
    order = np.argsort(obs)
    q95 = obs[order[np.searchsorted(w[order].cumsum(), 0.95 * w.sum())]]
    cap = min(_G["max_step"], _G["q95_multiple"] * q95)
    meta.update(weighted_q95_obs_loss=float(q95), step_limit=float(cap))
    mass = np.bincount(idx, weights=w)
    level = np.bincount(idx, weights=w * x) / mass
    loss = np.bincount(idx, weights=w * obs) / mass
    scale = np.sqrt(mass / mass.sum())

    def residual(b):
        f = alt.modified_s_age(ages, *b)
        return np.r_[
            scale * (f - level), scale * (f - alt.modified_s_age(ages + 1, *b) - loss)
        ]

    fits = [
        least_squares(residual, start, bounds=([0.0, 0.0], [np.inf, _G["a1_max"]]))
        for start in ([0.01, 0.1], [0.001, _G["a1_max"]], [0.1, 0.05])
    ]
    good = [r for r in fits if r.success and np.isfinite(r.cost)]
    if not good:
        return reject("fit_failed")
    a0, a1 = min(good, key=lambda r: r.cost).x
    params = {"a0": float(a0), "a1": float(a1)}
    curve = alt.modified_s_age(age[use, None] + np.arange(horizon + 1), **params)
    peak = float(np.max(-np.diff(curve, axis=1)))
    meta.update(max_step_loss=peak, params=params)
    if peak > cap:
        return reject("excessive_step_loss")
    path = fallback.copy()
    path[use] = alt.anchored_curve(
        "modified_s_age",
        base[use, None],
        age[use, None],
        np.arange(1, horizon + 1),
        params,
    )
    meta.update(method="guarded_modified_s", missing_method=method)
    if meta["missing_age"]:
        meta["guarded_fallback_reason"] = "partial_missing_age"
    return path, meta


def strict_tail(pairs, cur, horizon):
    """Compute only natural tail drops, guard audits and two comparators.

    The tail is cumulative loss since origin. PBI is excluded from the four
    tail increments and carried forward separately in PQI synthesis.
    """
    if "natural_weight" not in pairs:
        raise ValueError("production_strict requires explicit natural_weight")
    pairs = _natural(pairs)
    diag, guarded, markov, tail = {}, [], [], []
    for k in CORE + ["pbi"]:
        path, meta = fit_guarded_modified_s(pairs, cur, k, horizon)
        diag[k] = meta
        guarded.append(path)
        if k == "pbi":
            continue
        _, x, y, w = retained_pairs(pairs, k)
        score = _values(cur, k)
        m, _ = markov_path(x, y, w, score, horizon)
        markov.append(m)
        drop = score[:, None] - m
        if meta["method"] == "guarded_modified_s":
            hier = Hierarchical_Modified_S(pairs, cur, k, meta["params"], horizon)
            # Shrinkage can amplify an otherwise acceptable global slope.
            peak = np.max(np.diff(hier, axis=1, prepend=0.0), axis=1)
            safe = np.isfinite(peak) & (peak <= meta["step_limit"])
            meta["hierarchy_rejected_rows"] = int((np.isfinite(peak) & ~safe).sum())
            drop = np.where(safe[:, None], hier, drop)
        tail.append(drop)
    return (
        np.stack(tail, axis=1),
        diag,
        np.stack(guarded, axis=1),
        np.stack(markov, axis=1),
    )


def build_two_stage_path(first_year_model, tail, cur):
    """Use the exact Year-1 anchor; apply only subsequent loss increments."""
    from .dual_calibration import point

    if tail.ndim != 3 or tail.shape[:2] != (len(cur), 4) or tail.shape[-1] < 1:
        raise ValueError("Expected cumulative losses with shape (rows, 4, H)")
    if len(first_year_model) != len(cur):
        raise ValueError("Year-1 anchor and origin roster lengths differ")
    for key in ("segment_id", "route_id"):
        if (
            key in cur
            and key in first_year_model
            and not np.array_equal(
                first_year_model[key].to_numpy(), cur[key].to_numpy()
            )
        ):
            raise ValueError("Year-1 anchor does not match origin roster order")
    if (np.diff(tail, axis=2, prepend=0.0) < -1e-9).any():
        raise ValueError("Natural cumulative losses must be nondecreasing")
    center = first_year_model[[s + "_q50" for s in NAMES[:4]]].to_numpy()
    paths = [first_year_model]
    for i in range(1, tail.shape[2]):
        x = (center - (tail[:, :, i] - tail[:, :, 0])).clip(0, 100)
        f = point(cur, x)
        mid = np.minimum(f.pqi_q50, paths[-1].pqi_q50)
        f["pqi_q50"] = f["pqi_mean"] = mid
        paths.append(f)
    return paths


TwoStage = build_two_stage_path
