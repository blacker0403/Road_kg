"""两段高斯边缘、联合模拟、独立的自然和观测区间。"""

import numpy as np
import pandas as pd
from scipy.special import ndtr, ndtri

from pavement_knowledge.prediction_v3_1.copula_joint_pqi import rank_correlation

from . import CFG
from ._shared import BLOCK, CORE, END, FIVE, IDS, KEY, NAMES, Q, W, ds

_CAL = CFG["calibration"]
_TAU = np.asarray(_CAL["quantiles"], dtype=float)
Z90 = ndtri(_TAU[-1])
if _CAL["draws"] % 2 or not np.array_equal(_TAU, [0.1, 0.5, 0.9]):
    raise ValueError("expected paired draws and 80% central quantiles")


def gaussian_quantile(v, q):
    """Two-piece Gaussian with a shared median and bounded physical support."""
    a, b, c = np.moveaxis(np.asarray(q, float), -1, 0)
    z = ndtri(np.clip(v, _CAL["pit_clip"], 1 - _CAL["pit_clip"]))
    scale = np.maximum(np.where(z <= 0, b - a, c - b), 0) / Z90
    return np.clip(b + z * scale, 0, 100)


def pit(y, q):
    """Mid-distribution transform, including zero-scale and clipping atoms."""
    a, b, c = np.moveaxis(np.asarray(q, float), -1, 0)
    y = np.asarray(y, float)
    left = np.maximum(b - a, 0) / Z90
    right = np.maximum(c - b, 0) / Z90
    scale = np.where(y <= b, left, right)
    z = np.divide(y - b, scale, out=np.zeros_like(y - b), where=scale > 0)
    u = np.where(scale > 0, ndtr(z), np.where(y < b, 0.0, 1.0))
    lower = np.where(y == b, np.where(left == 0, 0.0, 0.5), u)
    upper = np.where(y == b, np.where(right == 0, 1.0, 0.5), u)
    return 0.5 * (np.where(y <= 0, 0.0, lower) + np.where(y >= 100, 1.0, upper))


def finite_offset(e):
    e = np.asarray(e)
    e = e[np.isfinite(e)]
    if not len(e):
        return 0.0
    k = min(len(e), int(np.ceil(_TAU[-1] * (len(e) + 1)))) - 1
    return float(np.partition(e, k)[k])


class CopulaSynthesizer:
    def fit(self, cal, q, seed=CFG["seed"], *, joint_offsets=True):
        y = cal[[k + "_end" for k in FIVE]].to_numpy(float)
        p = cal.pbi.to_numpy(float)
        valid = np.isfinite(y).all(1) & np.isfinite(q).all((1, 2)) & np.isfinite(p)
        u = np.column_stack([pit(y[:, :4], q), np.sign(y[:, 4] - p) * 0.5 + 0.5])
        self.n = int(valid.sum())
        self.corr, self.shrinkage = rank_correlation(u[valid])
        z = (
            np.random.default_rng(seed).standard_normal((_CAL["draws"] // 2, 5))
            @ np.linalg.cholesky(self.corr).T
        )
        self.u = ndtr(np.vstack([z, -z])).clip(_CAL["pit_clip"], 1 - _CAL["pit_clip"])
        self.z = ndtri(self.u[:, :4]).T.copy() / Z90
        target = cal.pqi_end.to_numpy(float)
        sel = valid & np.isfinite(target)
        self.n_joint = int(sel.sum())
        if not joint_offsets:
            self.s_lo = self.s_hi = 0.0
            return self
        raw = self.sample(q[sel], p[sel])
        self.s_lo = finite_offset(raw[:, 0] - target[sel])
        self.s_hi = finite_offset(target[sel] - raw[:, 2])
        return self

    def sample(self, q, pbi):
        # Work in batches. Clipping must precede the weighted sum.
        ans = np.empty((len(q), 5))
        for start in range(0, len(q), _CAL["batch_size"]):
            sl = slice(start, start + _CAL["batch_size"])
            part = q[sl]
            draws = np.broadcast_to(
                W[-1] * pbi[sl, None], (len(part), _CAL["draws"])
            ).copy()
            for j, z in enumerate(self.z):
                a, b, c = part[:, j].T
                vals = b[:, None] + np.maximum(b - a, 0)[:, None] * np.minimum(z, 0)
                vals += np.maximum(c - b, 0)[:, None] * np.maximum(z, 0)
                draws += W[j] * np.clip(vals, 0, 100, out=vals)
            ans[sl, 3] = draws.mean(1)
            ans[sl, 4] = (draws <= _CAL["risk_threshold"]).mean(1)
            # Linear sample quantiles. With 2000 draws the lower indices are 199, 999, 1799.
            pos = (_CAL["draws"] - 1) * _TAU
            idx = np.floor(pos).astype(int)
            frac = np.round(pos - idx, 10)
            draws.partition(np.sort(np.r_[idx, idx + 1]), axis=1)
            ans[sl, :3] = (
                draws[:, idx] * np.round(1 - frac, 10) + draws[:, idx + 1] * frac
            )
        return ans

    def predict(self, cur, q, risk, hard=False):
        out = frame(cur, q, risk)
        ix = np.flatnonzero(out.pqi_q50.notna())
        ans = np.full((len(cur), 5), np.nan)
        ans[ix] = self.sample(q[ix], cur.pbi.to_numpy(float)[ix])
        if hard:
            med = out.pqi_q50_naive.to_numpy(float)
            current = cur.pqi.to_numpy(float)
            ans[:, 1] = np.where(np.isfinite(current), np.minimum(current, med), med)
        ans[:, 0] = np.clip(ans[:, 0] - self.s_lo, 0, ans[:, 1])
        ans[:, 2] = np.clip(ans[:, 2] + self.s_hi, ans[:, 1], 100)
        out[["pqi_" + k for k in Q] + ["pqi_mean", "p_pqi_le90"]] = ans
        out.attrs.update(
            complete_pits=self.n,
            shrinkage=float(self.shrinkage),
            joint_cal_n=self.n_joint,
            s_lo=self.s_lo,
            s_hi=self.s_hi,
            hard=hard,
        )
        return out


def frame(cur, q, risk=np.nan):
    q = np.clip(q, 0, 100)
    q[cur[CORE].isna().to_numpy()] = np.nan
    out = cur[IDS].reset_index(drop=True).copy()
    out.attrs.clear()
    out[[s + "_" + k for s in NAMES[:4] for k in Q]] = q.reshape(len(cur), 12)
    naive, lo, hi = ds.synthesize_pqi(q, cur.pbi)
    out[["pqi_" + k for k in Q]] = naive
    out[["pqi_" + k + "_naive" for k in Q]] = naive
    return out.assign(
        pqi_bound_lo=lo,
        pqi_bound_hi=hi,
        p_deg=risk,
        pqi_mean=naive[:, 1],
        p_pqi_le90=np.nan,
    )


def point(cur, x, pqi=None):
    """Point-only methods have no asserted interval or event probability."""
    out = frame(cur, np.repeat(x[:, :, None], 3, axis=2))
    if pqi is not None:
        out["pqi_mean"] = out["pqi_q50"] = np.where(out.pqi_q50.notna(), pqi, np.nan)
    out[out.filter(regex="_(q10|q90)").columns] = np.nan
    return out


def calibrate(cal, cur, q, risk, hard=False):
    both = pd.concat([cal[CORE], cur[CORE]], ignore_index=True).to_numpy(float)
    q = q.copy()
    q[~np.isfinite(both)] = np.nan
    if hard:
        # Match the precision of the original observations after float32 training.
        q[:, :, 1] = np.minimum(both, q[:, :, 1])
    y = cal[END].to_numpy(float)
    for j in range(4):
        a, _, c = q[: len(cal), j].T
        for k, err, sign in [(0, a - y[:, j], -1), (2, y[:, j] - c, 1)]:
            e = err[np.isfinite(err)]
            if len(e):
                rank = min(len(e), int(np.ceil(_TAU[-1] * (len(e) + 1)))) - 1
                q[:, j, k] += sign * np.partition(e, rank)[rank]
    q[:, :, 0] = np.minimum(q[:, :, 1], q[:, :, 0])
    q[:, :, 2] = np.maximum(q[:, :, 1], q[:, :, 2])
    q = np.clip(q, 0, 100)
    return (
        CopulaSynthesizer()
        .fit(cal, q[: len(cal)])
        .predict(cur, q[len(cal) :], risk, hard=hard)
    )


FORECAST = [
    "pqi_q50",
    "pqi_q10_raw",
    "pqi_q90_raw",
    "pqi_q10_naive",
    "pqi_q90_naive",
    "pqi_mean",
    "pqi_q50_naive",
    "p_pqi_le90",
    "p_deg",
]


def marginal_and_raw(cal, obs, cur, q, risk, *, seed=CFG["seed"], current_only=False):
    """Apply marginal CQR before sampling. Only prior or held-out labels set joint offsets."""
    parts = [cal, obs, cur]
    x = pd.concat([g[CORE] for g in parts], ignore_index=True).to_numpy(float)
    q = q.copy()
    q[~np.isfinite(x)] = np.nan
    q[:, :, 1] = np.minimum(x, q[:, :, 1])
    y = cal[END].to_numpy(float)
    for j in range(4):
        q[:, j, 0] -= finite_offset(q[: len(cal), j, 0] - y[:, j])
        q[:, j, 2] += finite_offset(y[:, j] - q[: len(cal), j, 2])
    q[:, :, 0] = np.minimum(q[:, :, 0], q[:, :, 1])
    q[:, :, 2] = np.maximum(q[:, :, 2], q[:, :, 1])
    q = np.clip(q, 0.0, 100.0)
    cop = fit_joint_distribution(cal, q[: len(cal)], seed=seed, joint_offsets=False)
    frames = []
    offset = 0
    for idx, g in enumerate(parts):
        sl = slice(offset, offset + len(g))
        offset += len(g)
        z = q[sl]
        # frame() includes ordered comonotonic sums, but no secondary joint shift.
        if g.empty or (current_only and idx < 2):
            columns = IDS + FORECAST + ["evaluation_year", "end_year", "pqi_end"]
            frames.append(pd.DataFrame(columns=columns, dtype=float))
            continue
        out = frame(g, z, risk[sl])
        base = g.pqi.to_numpy(float)
        med = out.pqi_q50_naive.to_numpy(float)
        out["pqi_q50"] = np.where(np.isfinite(base), np.minimum(med, base), med)
        ok = np.isfinite(out.pqi_q50.to_numpy())
        raw = np.full((len(g), 5), np.nan)
        raw[ok] = cop.sample(z[ok], g.pbi.to_numpy(float)[ok])
        out[["pqi_q10_raw", "pqi_q90_raw", "pqi_mean", "p_pqi_le90"]] = raw[
            :, [0, 2, 3, 4]
        ]

        out["evaluation_year"] = g.evaluation_year.to_numpy()
        if idx < 2:
            out[["end_year", "pqi_end"]] = g[["end_year", "pqi_end"]].to_numpy()
        frames.append(out)
    return frames[2], frames[0], frames[1]


def bounds(raw):
    mid = raw.pqi_q50.to_numpy(float)
    return (
        np.minimum(raw.pqi_q10_raw.to_numpy(float), mid),
        np.maximum(raw.pqi_q90_raw.to_numpy(float), mid),
    )


def anchored_residuals(raw_df, y_pqi):
    lo, hi = bounds(raw_df)
    y = np.asarray(y_pqi, float)
    assert y.shape == lo.shape
    valid = np.isfinite(lo) & np.isfinite(hi) & np.isfinite(y)
    return (lo - y)[valid], (y - hi)[valid]


def compute_conformal_shifts(e_lo, e_hi):
    a, b = np.asarray(e_lo, float), np.asarray(e_hi, float)
    assert a.shape == b.shape
    ok = np.isfinite(a) & np.isfinite(b)
    return finite_offset(a[ok]), finite_offset(b[ok]), int(ok.sum())


def dual_shifts(a, b, c, d):
    nat = compute_conformal_shifts(a, b)
    obs = compute_conformal_shifts(c, d)
    fallback = obs[2] < _CAL["min_obs"]
    if fallback:
        obs = (*nat[:2], obs[2])
    return nat, obs, fallback


def apply_dual_cqr(raw_df, nat_shifts, obs_shifts):
    out = raw_df.copy()
    lo, hi = bounds(out)
    mid = out.pqi_q50.to_numpy(float)
    valid = np.isfinite(mid)
    fallback = len(obs_shifts) >= 3 and obs_shifts[2] < _CAL["min_obs"]
    out.attrs["obs_fallback_to_nat"] = bool(fallback)
    if fallback:
        obs_shifts = nat_shifts
    for key, pair in [("nat", nat_shifts), ("obs", obs_shifts)]:
        a = np.clip(lo - pair[0], 0.0, mid)
        b = np.clip(hi + pair[1], mid, 100.0)
        assert ((a >= 0) & (a <= mid) & (mid <= b) & (b <= 100))[valid].all()
        assert np.isnan(a[~valid]).all() and np.isnan(b[~valid]).all()
        out["pqi_q10_" + key] = a
        out["pqi_q90_" + key] = b
    out["pqi_q10"] = out.pqi_q10_obs
    out["pqi_q90"] = out.pqi_q90_obs
    out["probability_calibrated"] = False
    return out


def residual_pool(folds):
    chunks = [[], [], [], []]
    years = set()
    for year, raw, y, mask in folds:
        nat = anchored_residuals(raw[mask], y[mask])
        obs = anchored_residuals(raw, y)
        if len(obs[0]):
            years.add(int(year))
        for buff, arr in zip(chunks, (*nat, *obs)):
            buff.append(arr)
    return (
        *[np.concatenate(buf) if buf else np.array([], float) for buf in chunks],
        sorted(years),
    )


def fit_joint_distribution(cal, q, *, seed=CFG["seed"], joint_offsets=True):
    """Fit a copula on the natural calibration blocks only."""
    return CopulaSynthesizer().fit(cal, q, seed=seed, joint_offsets=joint_offsets)


def _realized(raw, panel, year):
    """Rebuild labels with only the records disclosed by the end of this fold."""
    from .profile import build_vintage

    if not raw.evaluation_year.eq(year).all():
        raise ValueError("out-of-fold forecast year mismatch")
    pairs = build_vintage(panel, year + 1).pairs
    labels = pairs.loc[pairs.end_year.eq(year + 1), KEY + ["pqi_end", "natural_weight"]]
    matched = raw[KEY].merge(labels, on=KEY, how="left", validate="1:1")
    return matched.pqi_end.to_numpy(float), matched.natural_weight.gt(0).to_numpy(bool)


def collect_prequential_residuals(prior_raw_list, panel_at_origin, origin):
    """Each (t, raw) is an out-of-time forecast made without t+1 outcomes."""
    if panel_at_origin.evaluation_year.gt(origin).any():
        raise ValueError("future calibration panel")

    def folds():
        used = set()
        for year, raw in prior_raw_list:
            if year >= origin or year in used:
                raise ValueError("future or duplicated calibration fold")
            used.add(year)
            y, natural = _realized(raw, panel_at_origin, year)
            yield year + 1, raw, y, natural

    return residual_pool(folds())


def collect_donor_loro_cross_year_residuals(
    donor_panel, origin, engine="B4", feature="F0", *, held_routes=(), seed=CFG["seed"]
):
    """Outer targets never enter this panel. Refit on physically disjoint inner donors."""
    from .constrained_models import fit_hard_tabular
    from .profile import build_vintage

    if (
        donor_panel.evaluation_year.gt(origin).any()
        or donor_panel.route_id.isin(held_routes).any()
    ):
        raise ValueError("future panel or held route in donor calibration")
    routes = sorted(donor_panel.route_id.unique())
    years = sorted(donor_panel.evaluation_year.unique())

    def folds():
        for year in years[1:]:
            t = int(year)
            if t + 1 > origin or t + 1 not in years:
                continue
            for route in routes:
                match = donor_panel.route_id.eq(route)
                held = donor_panel.loc[match]
                if not held.evaluation_year.eq(t).any():
                    continue
                v = build_vintage(
                    held.loc[held.evaluation_year.eq(t)], t, donor_panel.loc[~match]
                )
                tr = v.donor_pairs
                eligible = tr.loc[tr.natural_weight.gt(0)]
                if (
                    len(eligible) < CFG["routing"]["min_donor_fold"]
                    or eligible[BLOCK].nunique() < 2
                ):
                    continue
                if tr.route_id.eq(route).any() or tr.end_year.gt(t).any():
                    raise ValueError("invalid inner LORO fold")
                raw, _, _ = fit_hard_tabular(
                    tr,
                    v.origin_roster,
                    engine,
                    feature,
                    observed_pairs=tr,
                    seed=seed,
                    current_only=True,
                )
                y, natural = _realized(raw, held, t)
                yield t + 1, raw, y, natural

    return residual_pool(folds())
