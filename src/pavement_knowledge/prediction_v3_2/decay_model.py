"""Two-part nonnegative annual loss. Weighted composite-likelihood EM on a fixed grid."""
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix
from scipy.special import expit
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold, LeaveOneGroupOut

from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import bounded_logit
from . import CFG, KEYS, TRAJECTORIES
from .observation_model import GRID, Observation, initial_mass

LOSSES = np.asarray(CFG["loss_grid"], dtype=float)
BANDS = np.asarray(CFG["bands"])
N = len(BANDS)+1


def eligible(rows, arm="clean"):
    # Adjacent assessment years cannot have an intervening integer year.
    # Conservative main rule censors a dated lane entry at either endpoint.
    marked = rows.strict_order | rows.same_lane
    if arm == "relax_order":
        marked = rows.strict_order
    if arm != "marked":
        marked = marked | rows.suspected_routine_patch
    return ~marked


def retention(rows, cutoff, *, roster=None, in_network=True):
    """One-step stabilized IPCW, fitted off-route including missing follow-ups."""
    if rows.after_eval_year.gt(cutoff).any():
        raise ValueError("Future retention label")
    if roster is None:
        roster = pd.read_parquet(TRAJECTORIES, filters=[("evaluation_year", "<", cutoff)])
    roster = roster[roster.evaluation_year.lt(cutoff) & roster.route_id.isin(rows.route_id.unique())].copy()
    roster = roster.sort_values(KEYS+["evaluation_year"])
    lag = roster.groupby(KEYS).pci_standard.shift()
    elapsed = roster.groupby(KEYS).evaluation_year.diff()
    roster["loss"] = (lag-roster.pci_standard).where(elapsed.eq(1))
    keys = KEYS+["as_of_year"]
    risk = roster.rename(columns={"evaluation_year": "as_of_year"}).merge(
        rows[keys+["panel_row_id"]].assign(keep=eligible(rows)), on=keys, how="left", validate="1:1")
    keep = risk.keep.eq(True).to_numpy(bool)
    if risk.panel_row_id.notna().sum() != len(rows):
        raise ValueError("Unmatched risk set")
    score = risk.pci_standard.to_numpy()
    cat_cols = (["route_id"] if in_network else [])+["lane_code", "direction_code", "input_mode", "as_of_year"]
    cats = pd.get_dummies(risk[cat_cols].astype(str))
    x = np.column_stack([cats, (100-score)/10, score == 100, score < 90,
                         risk.loss.fillna(0)/5, risk.loss.isna()])
    prob = np.empty(len(x))
    if in_network:
        blocks = (risk["spatial_block_id"] if "spatial_block_id" in risk
                  else risk.route_id.astype(str)+"_"+(risk.start_stake_m//1000).astype(int).astype(str))
        n_groups = blocks.nunique()
        splits = (GroupKFold(n_splits=min(5, n_groups)).split(x, groups=blocks)
                  if n_groups >= 2 else [(np.arange(len(x)), np.arange(len(x)))])
    else:
        splits = LeaveOneGroupOut().split(x, groups=risk.route_id)
    for tr, va in splits:
        if np.unique(keep[tr]).size == 1:
            prob[va] = (keep[tr].sum()+.5)/(len(tr)+1)
        else:
            fit = LogisticRegression(max_iter=500).fit(x[tr], keep[tr])
            prob[va] = fit.predict_proba(x[va])[:, 1]
    risk["retention_prob"] = prob.clip(CFG["propensity_floor"], 1)
    aligned = risk.dropna(subset=["panel_row_id"]).set_index("panel_row_id").loc[rows.panel_row_id]
    raw = eligible(rows).to_numpy(float)*keep.mean()/aligned.retention_prob.to_numpy()
    weights, stats = {}, []
    for arm, quantile in [("clean", None), ("ipcw", 1), ("ipcw_p95", .95), ("ipcw_p99", .99)]:
        cap = np.quantile(raw[raw > 0], quantile) if quantile else 1.
        w = np.minimum(raw, cap) if quantile else (raw > 0).astype(float)
        weights[arm] = w
        stats.append(dict(cutoff=cutoff, arm=arm, risk_n=len(keep), missing_followup=len(keep)-len(rows),
                          retained_n=keep.sum(), min_propensity=risk.retention_prob.min(),
                          cap=cap, ess=w.sum()**2/(w@w), below90_share=w @ (rows.pci_standard_t < 90)/w.sum(),
                          band_share=w @ rows.pci_standard_t.between(85, 90, inclusive="left")/w.sum()))
    weights["discount"] = weights["ipcw_p99"]*np.select(
        [rows.conflict, rows.direction_only, rows.block_patch_increase, rows.history_unprovided],
        [.25, .5, .5, .75], default=1.)
    weights["relax_order"] = eligible(rows, "relax_order").to_numpy(float)
    weights["marked"] = eligible(rows, "marked").to_numpy(float)
    ledger = rows[keys+["panel_row_id", "evidence_class"]].assign(
        cutoff=cutoff, retention_prob=aligned.retention_prob.to_numpy(), **weights)
    return weights, pd.DataFrame(stats), ledger


def _covariates(rows):
    a = rows.reindex(columns=["service_age_years", "heavy_vehicle_veh_per_day"]).to_numpy(float)
    if "traffic_year" in rows and (rows.traffic_year > rows.as_of_year).any():
        raise ValueError("Future traffic")
    if "traffic_is_suspected_outlier" in rows:
        a = a.copy()
        a[rows.traffic_is_suspected_outlier.eq(True).to_numpy(bool, na_value=False), 1] = np.nan
    return np.where(a >= 0, a, np.nan)


def _design(covs, medians, offset=0, growth=0.):
    age, heavy = np.where(np.isfinite(covs), covs, medians).T
    return np.column_stack(((age+offset-medians[0])/10, np.log1p(heavy*(1+growth)**offset)-np.log1p(medians[1])))


@dataclass
class Decay:
    cutoff: int
    coefficients: np.ndarray
    medians: np.ndarray
    positive: np.ndarray
    route_effects: dict

    def exposure(self, rows, offset=0, growth=0.):
        # A held-out route has no fitted intercept. Average only the training routes.
        effects = rows.route_id.map(self.route_effects).fillna(np.mean(list(self.route_effects.values())))
        return effects.to_numpy() + _design(_covariates(rows), self.medians, offset, growth) @ self.coefficients[N:]

    def hazard(self, x, exposure):
        return expit(self.coefficients[np.searchsorted(BANDS, x, side="right")]+exposure)*(x > 0)

    def loss_kernel(self, grid):
        dest = np.maximum(grid[:, None]-LOSSES, 0.)
        idx = np.searchsorted(grid, dest)
        weights = self.positive[np.searchsorted(BANDS, grid, side="right")]
        return csr_matrix((weights.ravel(), (np.arange(len(grid)).repeat(len(LOSSES)), idx.ravel())),
                          shape=(len(grid), len(grid)))

    def step(self, x, exposure, u, v):
        band = np.searchsorted(BANDS, x, side="right")
        moving = (u < expit(self.coefficients[band]+exposure)) & (x > 0)
        out = x.copy()
        for j, cdf in enumerate(self.positive.cumsum(axis=1)):
            mask = moving & (band == j)
            cdf[-1] = 1.
            out[mask] -= LOSSES[np.searchsorted(cdf, v[mask])]
        return np.maximum(out, 0.)


def fit_decay(rows, weights, cutoff, obs: Observation | None):
    """EM: Bernoulli occurrence with logit link, then shrink discrete positive losses by band."""
    if rows.after_eval_year.gt(cutoff).any() or cutoff > CFG["cutoff"]:
        raise ValueError("Training beyond lock")
    live = np.asarray(weights) > 0
    g = rows.loc[live]
    w = np.asarray(weights)[live]
    if not len(g) or not np.isfinite(w).all():
        raise ValueError("Expected finite, positive training mass")
    x, y = g.pci_standard_t.to_numpy(), g.target_pci_standard_t1.to_numpy()
    bands = np.searchsorted(BANDS, x, side="right")
    indicators = np.eye(N)[bands]
    covs = _covariates(g)
    medians = pd.DataFrame(covs).median().fillna(0.).to_numpy()
    routes = pd.get_dummies(g.route_id, dtype=float)
    design = np.column_stack([indicators, routes, _design(covs, medians)])
    # Preliminary arms use the observed downward steps directly, with rises in the zero group.
    raw = np.maximum(x-y, 0.)
    resp = np.eye(len(LOSSES)+1)[np.abs(raw[:, None]-np.r_[0., LOSSES]).argmin(axis=1)]
    beta = np.zeros(design.shape[1])
    if obs is not None:
        states = np.maximum(x[:, None]-np.r_[0., LOSSES], 0.)
        scale = np.hypot(obs.scale(g, "t"), obs.scale(g, "t1"))
        likelihood = obs.probability(y[:, None], states, scale[:, None])
        ceil = x == 100
        if ceil.any():
            # Do not equate observed 100 with latent 100; integrate over the ceiling posterior on GRID.
            states_grid = np.maximum(GRID[:, None]-np.r_[0., LOSSES], 0.)
            s_t, s_t1 = obs.scale(g, "t"), obs.scale(g, "t1")
            prior = initial_mass()
            keys_c = np.column_stack([y[ceil], s_t[ceil], s_t1[ceil]])
            uniq, inv = np.unique(keys_c, axis=0, return_inverse=True)
            lik_ceil = np.empty((len(uniq), states_grid.shape[1]))
            for st_val in np.unique(uniq[:, 1]):
                idx = np.flatnonzero(uniq[:, 1] == st_val)
                w_x = prior * obs.probability(100., GRID, st_val)
                w_x /= w_x.sum()
                for start in range(0, len(idx), 256):
                    sl = idx[start:start+256]
                    p_grid = obs.probability(uniq[sl, 0][:, None, None], states_grid[None, :, :],
                                             uniq[sl, 2][:, None, None])
                    lik_ceil[sl] = np.einsum("k,nkl->nl", w_x, p_grid)
            likelihood[ceil] = lik_ceil[inv]
    for itr in range(CFG["em_iterations"] if obs else 1):
        claimed = 1.-resp[:, 0]
        beta = bounded_logit(design, claimed, w, beta)
        counts = indicators.T @ (w[:, None]*resp[:, 1:])
        pooled = counts.sum(axis=0)+.5
        counts += CFG["pool_size"]*pooled/pooled.sum()
        positive = counts/counts.sum(axis=1, keepdims=True)
        if obs and itr < CFG["em_iterations"]-1:
            p = expit(design @ beta)
            next_resp = likelihood*np.column_stack([1-p, p[:, None]*positive[bands]])
            denom = next_resp.sum(axis=1, keepdims=True)
            resp = np.where(denom > 0, next_resp/np.where(denom > 0, denom, 1.), resp)
    effects = dict(zip(routes.columns, beta[N:-2], strict=True))
    return Decay(cutoff, np.r_[beta[:N], beta[-2:]], medians, positive, effects)
