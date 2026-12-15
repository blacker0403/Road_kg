"""Boundary-aware asymmetric CQR and held-probability-block empirical copula."""
import numpy as np
import pandas as pd

from pavement_knowledge.prediction_v2.models_v2 import PCI, SUBINDICES, INDICES
from . import CFG
from .three_state_model import qname

MODES = ("spatial_held_block", "forward_latest_only", "forward_pooled", "forward_nexcp_weighted")
GROUPS = ["mode", "risk_tier", "baseline_tier"]


def weighted_quantile(scores, weights, alpha, min_neff=25):
    """NexCP left inverse with unit test mass. None means back off to a parent."""
    w = np.asarray(weights, float)
    mass = w.sum()
    target = (1-alpha)*(mass+1.)
    if not mass or mass < min_neff or mass**2/(w@w) < min_neff or target > mass:
        return None
    order = np.argsort(scores)
    cum = np.cumsum(w[order])
    # The last cumulative sum and np.sum can differ by roundoff at an exact endpoint.
    k = np.searchsorted(cum, min(target, cum[-1]), side="left")
    return float(np.asarray(scores)[order[k]])


class EmpiricalCDF:
    """Linear empirical midranks with invertible rational tails and narrow ramps at ties."""
    def __init__(self, scores):
        x, counts = np.unique(scores, return_counts=True)
        n = len(scores)
        assert n and np.isfinite(x).all()
        mid = (np.cumsum(counts)-counts/2)/n
        # Retain the rank mass of ties (especially PBI=0) near the observation,
        # instead of linearly spreading that whole jump across the next score gap.
        gap = np.diff(np.r_[-np.inf, x, np.inf])
        dx = np.minimum(1/n, np.minimum(gap[:-1], gap[1:])/4)
        du = (counts-1)/(2*n)
        tied = (counts > 1) & (x-dx < x) & (x+dx > x)
        knots = np.r_[x, (x-dx)[tied], (x+dx)[tied]]
        order = np.argsort(knots)
        self.x = knots[order]
        self.u = np.r_[mid, (mid-du)[tied], (mid+du)[tied]][order]
        assert (np.diff(self.x) > 0).all() and (np.diff(self.u) > 0).all()

    def cdf(self, e):
        e = np.asarray(e, float)
        u = np.interp(e, self.x, self.u)
        below, above = np.maximum(self.x[0]-e, 0.), np.maximum(e-self.x[-1], 0.)
        return np.where(below > 0, self.u[0]/(1+below),
                        np.where(above > 0, 1-(1-self.u[-1])/(1+above), u))

    def inverse(self, u):
        u = np.asarray(u, float)
        e = np.interp(u, self.u, self.x)
        return np.where(u < self.u[0], self.x[0]-(self.u[0]-u)/u,
                        np.where(u > self.u[-1], self.x[-1]+(u-self.u[-1])/(1-u), e))


def drop_risk(point):
    return (point.pci_standard_p_degrade * point.pci_standard_mu_minus.clip(lower=0)).to_numpy()


class AsymmetricJointCQR:
    def __init__(self, model, alpha=.20, alpha_lo=.10, alpha_hi=.10, gamma=.7, min_neff=25):
        assert np.isclose(alpha_lo+alpha_hi, alpha)
        self.model, self.alpha, self.gamma = model, alpha, gamma
        self.tails = (alpha_lo, alpha_hi)
        self.min_neff = min_neff
        self.floors = np.array([CFG["scale_floors"][i] for i in INDICES])

    def fit_bins(self, prob, year, point=None):
        assert prob.partition.eq("prob").all() and prob.after_eval_year.le(year).all()
        assert set(prob.spatial_block_id) <= self.model.prob_blocks
        assert self.model.fit_blocks.isdisjoint(prob.spatial_block_id)
        self.year = year
        if point is None:
            point = self.model.predict(prob)
        risk = drop_risk(point)
        self.cuts = {mode: np.quantile(risk[idx], [1/3, 2/3])
                     for mode, idx in prob.groupby("input_mode").indices.items()}
        errors = self.errors(prob, point)[:, :len(SUBINDICES)]
        complete = prob.input_mode.eq("full_5").to_numpy() & np.isfinite(errors).all(axis=1)
        self.cdfs = {i: EmpiricalCDF(col) for i, col in zip(SUBINDICES, errors[complete].T)}
        return self

    def strata(self, data):
        tier = np.empty(len(data), dtype=object)
        for mode, idx in data.groupby("mode").indices.items():
            tier[idx] = np.take(["low", "mid", "high"], np.searchsorted(self.cuts[mode], data.risk.to_numpy()[idx]))
        return data.assign(risk_tier=tier)

    def raw(self, rows, point):
        assert rows.index.equals(point.index)
        low, mid, high, q20 = [point[[qname(i, t) for i in INDICES]].to_numpy(float)
                               for t in (self.tails[0], .5, 1-self.tails[1], self.alpha)]
        boundary = np.zeros_like(low, dtype=bool)
        for j, i in enumerate(INDICES):
            if i+"_p_recover" in point:
                boundary[:, j] = rows[i+"_t"].ge(100).to_numpy() & point[i+"_p_recover"].eq(0).to_numpy()
        low, high = np.where(boundary, q20, low), np.where(boundary, 100., high)
        return low, high, np.maximum(mid-low, self.floors), np.maximum(high-mid, self.floors), boundary

    def errors(self, rows, point):
        low, high, minus, plus, boundary = self.raw(rows, point)
        y = rows[[f"target_{i}_t1" for i in INDICES]].to_numpy(float)
        return np.maximum((low-y)/minus, np.where(boundary, -np.inf, (y-high)/plus))

    @staticmethod
    def descriptors(rows, point):
        return pd.DataFrame(dict(mode=rows.input_mode, risk=drop_risk(point),
                                 baseline_tier=np.searchsorted([90, 96], rows.pci_standard_t, side="right")),
                            index=rows.index)

    def scores(self, rows, point=None):
        assert rows.partition.eq("interval").all()
        assert not self.model.used_blocks.intersection(rows.spatial_block_id)
        if point is None:
            point = self.model.predict(rows)
        result = self.descriptors(rows, point)
        result[list(INDICES)] = self.errors(rows, point)
        return result.join(rows[["panel_row_id", "as_of_year", "after_eval_year", "spatial_block_id", "partition"]])

    def calibrate(self, scores, mode):
        assert mode in MODES and scores.after_eval_year.le(self.year).all()
        assert scores.partition.eq("interval").all() and not self.model.used_blocks.intersection(scores.spatial_block_id)
        assert scores.panel_row_id.is_unique and (scores.as_of_year+1 == scores.after_eval_year).all()
        if mode == "forward_latest_only":
            scores = scores[scores.as_of_year == self.year-1]
        data = self.strata(scores)
        # Apply the same past-only prob transform to all interval origins and its inverse at prediction.
        data["joint_5"] = np.max([self.cdfs[i].cdf(data[i]) for i in SUBINDICES], axis=0)
        decay = self.gamma if mode == "forward_nexcp_weighted" else 1.
        weights = decay ** (self.year-1-data.as_of_year.to_numpy())
        self.radii = {}
        for depth in (1, 2, 3):
            minimum = max(80, self.min_neff) if depth == 3 else self.min_neff
            for key, idx in data.groupby(GROUPS[:depth]).indices.items():
                key = key if isinstance(key, tuple) else (key,)
                for i in (*INDICES, "joint_5") if key[0] == "full_5" else (PCI,):
                    s = data[i].to_numpy()[idx]
                    valid = np.isfinite(s)
                    w = weights[idx][valid]
                    radius = weighted_quantile(s[valid], w, self.alpha, minimum)
                    if radius is not None:
                        self.radii[i, key] = (radius, w.sum()**2/(w@w), w.sum())
        return self

    def predict(self, rows, point=None):
        if point is None:
            point = self.model.predict(rows)
        groups = self.strata(self.descriptors(rows, point))
        out = dict(risk_tier=groups.risk_tier, predicted_drop=groups.risk, baseline_tier=groups.baseline_tier)
        radii = {i: np.full((4, len(rows)), np.nan) for i in (*INDICES, "joint_5")}
        for key, idx in groups.groupby(GROUPS).indices.items():
            for i, dest in radii.items():
                if i != PCI and key[0] != "full_5":
                    continue
                depth = next((j for j in (3, 2, 1) if (i, key[:j]) in self.radii), None)
                if depth is None:
                    raise ValueError(f"No supported calibration stratum for {key[0]} / {i}")
                dest[:, idx] = np.array([*self.radii[i, key[:depth]], depth])[:, None]
        low, high, minus, plus, boundary = self.raw(rows, point)
        for name, (radius, neff, mass, depth) in radii.items():
            out[name+"_neff"], out[name+"_weight_sum"], out[name+"_depth"] = neff, mass, depth
            out[name+"_u_star" if name == "joint_5" else name+"_radius"] = radius
        for j, i in enumerate(INDICES):
            for suffix, target in (("conformal", i), ("joint", "joint_5")):
                if i == "pqi" and suffix == "joint":
                    continue
                r = radii[target][0]
                if suffix == "joint":
                    r = self.cdfs[i].inverse(r)
                    out[i+"_joint_radius"] = r
                lo = np.clip(low[:, j]-r*minus[:, j], 0, 100)
                hi = np.where(boundary[:, j], 100., np.clip(high[:, j]+r*plus[:, j], 0, 100))
                # A signed correction can empty the interior set. Use its endpoint hull.
                lo, hi = np.minimum(lo, hi), np.maximum(lo, hi)
                valid = np.ones(len(rows), bool) if target == PCI else rows.input_mode.eq("full_5").to_numpy()
                assert (lo[valid] <= hi[valid]).all()
                assert (hi[valid & boundary[:, j]] == 100.).all()
                out[f"{i}_{suffix}_lo"], out[f"{i}_{suffix}_hi"] = np.where(valid, lo, np.nan), np.where(valid, hi, np.nan)
        return pd.DataFrame(out, index=rows.index)
