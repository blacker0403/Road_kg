"""Rank-PIT dependence, draw-wise PQI synthesis and studentized conformal scores."""
import numpy as np
import pandas as pd
from scipy.special import ndtr, ndtri, stdtr
from scipy.stats import rankdata
from sklearn.covariance import LedoitWolf

from . import CFG, INDICES, SUBINDICES, qname, require_history
from .panel_adapter import WEIGHTS

COPULAS = ("independent", "gaussian", "student_t", "comonotonic")


def rank_correlation(pit):
    """Normal scores of mid-PIT ranks. Constant dimensions retain independent variance."""
    if len(pit) < 3:
        return np.eye(pit.shape[1]), 1.
    z = ndtri((rankdata(pit, axis=0, method="average")-.5)/len(pit))
    lw = LedoitWolf().fit(z)
    cov = lw.covariance_ + 1e-10*np.eye(z.shape[1])
    sd = np.sqrt(np.diag(cov))
    return cov/np.outer(sd, sd), float(lw.shrinkage_)


def empirical_crps(draws, truth):
    """Exact CRPS of each finite equally weighted ensemble, in O(M log M)."""
    m = draws.shape[1]
    coefficient = (2*np.arange(1, m+1)-m-1)/(m*m)
    return np.abs(draws-truth[:, None]).mean(axis=1)-np.sort(draws, axis=1) @ coefficient


class CopulaPQI:
    def __init__(self, cfg=CFG):
        self.cfg = cfg
        self.grid = np.array(cfg["quantile_grid"])

    def fit(self, prob, margins, *, cutoff, excluded=()):
        require_history(prob, cutoff, partition="prob", excluded=excluded)
        self.cutoff = cutoff
        ok = prob.input_mode.eq("full_5").to_numpy(copy=True)
        pit = np.full((len(prob), len(SUBINDICES)), np.nan)
        for j, i in enumerate(SUBINDICES):
            if i in margins and len(prob):
                y = prob[f"target_{i}_t1"].to_numpy(float)
                pit[:, j] = margins[i].cdf(y, mid=True)
                ok &= np.isfinite(y+margins[i].base)
        ok &= np.isfinite(pit).all(axis=1)
        self.n = int(ok.sum())
        self.corr, self.shrinkage = rank_correlation(pit[ok])
        return self

    def uniforms(self, family):
        cfg = self.cfg["copula"]
        n, df = cfg["samples"], cfg["student_t_df"]
        if n <= 0 or n % 2 or family not in COPULAS or df <= 0:
            raise ValueError("Need an even antithetic sample size and a valid copula")
        if family == "comonotonic":
            u = ((np.arange(n//2)+.5)/n)[:, None]
            u = np.repeat(u, len(SUBINDICES), axis=1)
        else:
            rng = np.random.default_rng(self.cfg["seed"])
            z = rng.standard_normal((n//2, len(SUBINDICES)))
            if family != "independent":
                z = z @ np.linalg.cholesky(self.corr).T
            u = stdtr(df, z/np.sqrt(rng.chisquare(df, (n//2, 1))/df)) if family == "student_t" else ndtr(z)
        return np.vstack([u, 1-u])

    def synthesize(self, rows, margins, family=None, *, return_draws=False):
        if rows.as_of_year.lt(self.cutoff).any():
            raise ValueError("Copula fitted on later outcomes")
        family = family or self.cfg["copula"]["primary"]
        u = self.uniforms(family)
        w = rows[WEIGHTS].to_numpy(float)
        use = rows.input_mode.ne("pci_fallback").to_numpy() & (w.sum(axis=1) > 0)
        for j, i in enumerate(SUBINDICES):
            use &= (w[:, j] == 0) | (np.isfinite(margins[i].base) if i in margins else False)
        indices = np.flatnonzero(use)
        result = np.full((len(rows), len(self.grid)+3), np.nan)
        draws = np.full((len(rows), len(u)), np.nan) if return_draws else None
        for start in range(0, len(indices), 128):
            idx = indices[start:start+128]
            simulated = np.zeros((len(idx), len(u)))
            for j, i in enumerate(SUBINDICES):
                needed = w[idx, j] > 0
                if needed.any():
                    which = idx[needed]
                    simulated[needed] += margins[i].draws(which, u[:, j])*w[which, j, None]
            if return_draws:
                draws[idx] = simulated
            result[idx, :3] = np.column_stack((simulated.mean(axis=1), (simulated < 90).mean(axis=1),
                                               (simulated < rows.tau_crit.to_numpy()[idx, None]).mean(axis=1)))
            result[idx, 3:] = np.quantile(simulated, self.grid, axis=1).T
        cols = ["pqi_mean_forecast", "pqi_prob_lt90_cdf", "pqi_prob_lt_threshold_cdf",
                *[qname("pqi", t) for t in self.grid]]
        pred = pd.DataFrame(result, index=rows.index, columns=cols)
        pred["pqi_forecast"] = pred["pqi_median_forecast"] = pred.pqi_q50
        pred["pqi_risk_status"] = np.where(use, "available", "unavailable_pci_only")
        pred["pqi_copula"] = np.where(use, family, "unavailable")
        return (pred, draws) if return_draws else pred


def box_components(rows, point, cfg=CFG):
    """Bound local one-sided scales, never cap a realized conformal radius."""
    if not rows.index.equals(point.index):
        raise ValueError("Misaligned predictions")
    lo, mid, hi, q20 = (point.reindex(columns=[qname(i, t) for i in INDICES]).to_numpy(float)
                       for t in (.1, .5, .9, .2))
    boundary = np.zeros_like(lo, dtype=bool)
    for j, i in enumerate(SUBINDICES):
        if i+"_p_recover" in point:
            boundary[:, j] = (rows[i+"_t"].eq(100) & point[i+"_p_recover"].eq(0)).to_numpy()
    lo, hi = np.where(boundary, q20, lo), np.where(boundary, 100., hi)
    minimum, maximum = (np.array([cfg["cqr"][key][i] for i in INDICES]) for key in ("scale_min", "scale_max"))
    if np.any(minimum <= 0) or np.any(maximum < minimum):
        raise ValueError("Invalid studentizing scales")
    return lo, hi, np.clip(mid-lo, minimum, maximum), np.clip(hi-mid, minimum, maximum), boundary


def studentized_scores(rows, point, cfg=CFG):
    lo, hi, minus, plus, boundary = box_components(rows, point, cfg)
    y = rows.reindex(columns=[f"target_{i}_t1" for i in INDICES]).to_numpy(float)
    score = np.maximum((lo-y)/minus, np.where(boundary, -np.inf, (y-hi)/plus))
    # A partial target contributes its available marginal scores, never a partial joint score.
    joint = np.max(np.maximum((lo-y)/minus, (y-hi)/plus)[:, :len(SUBINDICES)], axis=1)
    joint[rows.input_mode.ne("full_5").to_numpy()] = np.nan
    return pd.DataFrame(np.column_stack((score, joint)), index=rows.index, columns=[*INDICES, "joint_5"])
