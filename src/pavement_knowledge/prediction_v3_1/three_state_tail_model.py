"""Signed changes, an exact zero atom and Pareto tails on conditional magnitudes."""
from dataclasses import dataclass

import numpy as np
import pandas as pd
from catboost import CatBoostClassifier, CatBoostRegressor
from scipy.interpolate import PchipInterpolator
from scipy.optimize import minimize, minimize_scalar
from scipy.special import expit, logit

from pavement_knowledge.core.forecast_primitives import Features, STAGES, ALIGNED, values, probabilities, state_logits
from . import CFG, META, PCI, SUBINDICES, qname, require_history
from .panel_adapter import feature_columns

DECILES = np.arange(1, 10)/10
EPS = np.finfo(float).eps


def gpd_survival(excess, beta, xi):
    z = np.maximum(excess, 0.) / beta
    return .1*np.exp(-np.log1p(xi*z)/xi if xi > 1e-8 else -z)


def gpd_quantile(u, beta, xi):
    log_ratio = np.log(.1 / np.maximum(1.-u, np.finfo(float).tiny))
    return beta*(np.expm1(xi*log_ratio)/xi if xi > 1e-8 else log_ratio)


def fit_shape(excess, beta, settings):
    z = excess[excess > 0] / beta[excess > 0]
    if len(z) < settings["min_exceedances"] or not settings["xi_max"]:
        return 0., len(z)

    def nll(xi):
        return (1+1/xi)*np.log1p(xi*z).sum()

    result = minimize_scalar(nll, bounds=(1e-8, settings["xi_max"]), method="bounded")
    return (float(result.x) if result.fun < z.sum() else 0.), len(z)


class Magnitude:
    """PCHIP on conditional deciles, joined to POT at the 90th percentile."""
    def __init__(self, deciles, floor, xi=0.):
        self.q = np.asarray(deciles, float)
        self.xi = xi
        spline = PchipInterpolator(DECILES, self.q, axis=1)
        self.c = spline.c
        self.beta = np.maximum((self.q[:, -1]-spline(.75))/np.log(2.5), floor)

    def quantile(self, u):
        u = np.broadcast_to(u, (len(self.q), np.shape(u)[-1]))
        k = np.clip((u*10).astype(int)-1, 0, len(DECILES)-2)
        a, b, c, d = self.c[:, k, np.arange(len(k))[:, None]]
        dx = u-DECILES[k]
        result = ((a*dx+b)*dx+c)*dx+d
        result = np.where(u < .1, self.q[:, :1]*(u*10), result)
        r, j = np.nonzero(u > .9)
        result[r, j] = self.q[r, -1]+gpd_quantile(u[r, j], self.beta[r], self.xi)
        return result

    def cdf(self, z, *, strict):
        """Invert the cubic in its knot interval, respecting possible tied quantiles."""
        j = ((self.q < z[:, None]) if strict else (self.q <= z[:, None])).sum(axis=1)
        idx = np.clip(j-1, 0, len(DECILES)-2)
        a, b, c, d = self.c[:, idx, np.arange(len(j))]
        lo, hi = np.zeros(len(j)), np.full(len(j), .1)
        for _ in range(32):
            mid = (lo+hi)/2
            value = ((a*mid+b)*mid+c)*mid+d
            left = value < z if strict else value <= z
            lo, hi = np.where(left, mid, lo), np.where(left, hi, mid)
        u = DECILES[idx]+lo
        u = np.where(j == 0, .1*z/np.maximum(self.q[:, 0], EPS), u)
        u = np.where(j == len(DECILES), 1-gpd_survival(z-self.q[:, -1], self.beta, self.xi), u)
        return np.clip(u, 0., 1.)

    def survival(self, z):
        # Evaluate the survival directly. Subtracting the CDF loses rare drops.
        return np.where(z >= self.q[:, -1], gpd_survival(z-self.q[:, -1], self.beta, self.xi),
                        1-self.cdf(z, strict=False))


def mixture_cdf_left(base, p, down, up, threshold=90., *, xi=0., beta_min=1.):
    minus = down if isinstance(down, Magnitude) else Magnitude(down, beta_min, xi)
    plus = up if isinstance(up, Magnitude) else Magnitude(up, beta_min, xi)
    t = np.broadcast_to(threshold, base.shape)
    below = np.where(base < t, 1., minus.survival(base-t))
    gain = plus.cdf(t-base, strict=True)
    value = p[:, 0]*below + p[:, 1]*(base < t) + p[:, 2]*gain
    return np.where(t <= 0, 0., np.where(t > 100, 1., value.clip(0., 1.)))


def mixture_quantiles(base, p, down, up, taus, *, xi=0., beta_min=1.):
    minus = down if isinstance(down, Magnitude) else Magnitude(down, beta_min, xi)
    plus = up if isinstance(up, Magnitude) else Magnitude(up, beta_min, xi)
    u = np.asarray(taus)
    d, _, r = p.T[:, :, None]
    loss = minus.quantile(np.maximum(1-u/np.maximum(d, EPS), 0.))
    gain = plus.quantile(np.maximum(1-(1-u)/np.maximum(r, EPS), 0.))
    return np.clip(base[:, None]+np.where(u < d, -loss, np.where(u > 1-r, gain, 0.)), 0, 100)


def calibrate_log_odds(raw, event, penalty):
    """Positive-slope Platt map shrunk toward the identity, including rare classes."""
    x = logit(np.clip(raw, 1e-12, 1-1e-12))
    y = np.asarray(event, float)
    prior = np.array([1., 0.])

    def loss(coef):
        z = x*coef[0]+coef[1]
        residual = expit(z)-y
        reg = coef-prior
        return ((np.logaddexp(0, z)-y*z).sum()+penalty*(reg@reg)/2,
                np.array([x@residual, residual.sum()])+penalty*reg)

    return minimize(loss, prior, jac=True, method="L-BFGS-B", bounds=[(0.01, None), (None, None)]).x


def calibrated(raw, coef):
    return expit(coef[0]*logit(np.clip(raw, 1e-12, 1-1e-12))+coef[1])


@dataclass
class Marginal:
    base: np.ndarray
    grid: np.ndarray
    mean: np.ndarray
    q: np.ndarray
    p: np.ndarray | None = None
    down: np.ndarray | None = None
    up: np.ndarray | None = None
    xi: tuple = (0., 0.)
    floor: float = 1.

    def magnitudes(self, idx):
        return (Magnitude(self.down[idx], self.floor, self.xi[0]),
                Magnitude(self.up[idx], self.floor, self.xi[1]))

    def draws(self, idx, u):
        if self.p is not None:
            return mixture_quantiles(self.base[idx], self.p[idx], *self.magnitudes(idx), u)
        # Continuous residual regressions use all fitted quantiles, with linear end slopes.
        q = self.q[idx]
        j = np.searchsorted(self.grid, u).clip(1, len(self.grid)-1)
        w = (u-self.grid[j-1])/(self.grid[j]-self.grid[j-1])
        return (q[:, j-1]*(1-w)+q[:, j]*w).clip(0, 100)

    def cdf(self, threshold, *, mid=False):
        if self.p is not None:
            a, b = self.magnitudes(slice(None))
            left = mixture_cdf_left(self.base, self.p, a, b, threshold)
            if not mid:
                return left
            # Mid-PIT retains the baseline atom and both clipped physical atoms.
            z = np.asarray(threshold)
            right = (self.p[:, 0]*(1-a.cdf(self.base-z, strict=True))
                     + self.p[:, 1]*(self.base <= z) + self.p[:, 2]*b.cdf(z-self.base, strict=False))
            return .5*(left+np.where(z >= 100, 1., right))
        t = np.broadcast_to(threshold, self.base.shape)
        j = (self.q < t[:, None]).sum(axis=1)
        k, r = j.clip(1, len(self.grid)-1), np.arange(len(t))
        a, b = self.q[r, k-1], self.q[r, k]
        f = np.divide(t-a, b-a, out=np.zeros(len(t)), where=b > a)
        left = np.where((j == 0) & (a == b), 0., np.where((j == len(self.grid)) & (a == b), 1.,
                        self.grid[k-1]+f*(self.grid[k]-self.grid[k-1]))).clip(0, 1)
        strict = np.where(t <= 0, 0., np.where(t > 100, 1., left))
        if not mid:
            return strict
        end = (self.q <= t[:, None]).sum(axis=1)
        right = np.where(end > j, self.grid[np.maximum(end-1, 0)], left)
        # A nonflat last quantile continues linearly. Only a flat end or
        # physical clipping puts the remaining mass exactly at that value.
        flat = (end == len(self.grid)) & (self.q[:, -1] == self.q[:, -2])
        right = np.where((t >= 100) | flat, 1., right)
        return np.where(t < 0, 0., .5*(strict+right))


class ZeroInflatedThreeStateModel:
    """Fit only on spatial fit/prob blocks. The caller supplies the causal cutoff."""
    def __init__(self, columns=None, cfg=CFG):
        self.cfg, self.columns = cfg, columns if columns is not None else STAGES[ALIGNED]
        if list(self.columns) != feature_columns(self.columns):
            raise ValueError("Outcomes cannot be features")
        self.grid = np.asarray(cfg["quantile_grid"])
        self.params = dict(**cfg["catboost"], random_seed=cfg["seed"], allow_writing_files=False,
                           allow_const_label=True, verbose=False)
        self.tail = cfg["tail"]

    def regress(self, x, y, grid, *, magnitude=False):
        n = len(y)
        prior = np.r_[y.mean(), np.quantile(y, grid)] if n else np.zeros(1+len(grid))
        shrink = n/(n+self.tail["kappa_0"]) if magnitude and n < self.tail["shrinkage_threshold_nz"] else 1.
        if n < self.cfg["min_magnitude_samples"] or np.ptp(y) == 0 or not _varies(x):
            return prior, 0., None, None
        loss = "MultiQuantile:alpha=" + ",".join(map(str, grid))
        mean, qs = (CatBoostRegressor(loss_function=s, **self.params).fit(x, y) for s in ("RMSE", loss))
        return prior, shrink, mean, qs

    @staticmethod
    def estimates(head, x):
        prior, weight, mean, qs = head
        if mean is None or not len(x):
            return np.full(len(x), prior[0]), np.tile(prior[1:], (len(x), 1))
        return (weight*mean.predict(x)+(1-weight)*prior[0],
                weight*np.sort(qs.predict(x), axis=1)+(1-weight)*prior[1:])

    def fit(self, fit, prob, indicators=SUBINDICES, *, cutoff, excluded=()):
        require_history(fit, cutoff, partition="fit", excluded=excluded)
        require_history(prob, cutoff, partition="prob", excluded=excluded)
        self.fit_blocks, self.prob_blocks = set(fit.spatial_block_id), set(prob.spatial_block_id)
        if not len(fit) or not self.fit_blocks.isdisjoint(self.prob_blocks):
            raise ValueError("Empty training fold or overlapping calibration blocks")
        self.used_blocks = self.fit_blocks | self.prob_blocks
        self.cutoff = cutoff
        self.features = Features(self.columns)
        x = self.features.transform(fit.reindex(columns=self.columns), fit=True)
        z = self.features.transform(prob.reindex(columns=self.columns)) if len(prob) else x[:0]
        self.heads, self.diagnostics, self.maps, self.mixing = {}, {}, {}, {}
        self.fallback_priors = {}
        for i in indicators:
            a, y = values(fit, i)
            b, truth = values(prob, i)
            ok, valid = np.isfinite(a+y), np.isfinite(b+truth)
            delta = (y-a)[ok]
            if not len(delta):
                continue
            rate = (delta == 0).mean()
            info = self.diagnostics[i] = dict(n=len(delta), zero_rate=rate, n_down=int((delta < 0).sum()),
                                              n_up=int((delta > 0).sum()))
            if i != PCI and rate < self.cfg["zero_inflation_threshold"]:
                info["branch"] = "continuous"
                self.heads[i] = self.regress(x[ok], delta, self.grid)
                continue
            states = np.sign(delta).astype(int)+1
            if len(np.unique(states)) < 2 or not _varies(x[ok]):
                clf = np.log(np.bincount(states, minlength=3)+.5)
            else:
                clf = CatBoostClassifier(loss_function="MultiClass", **self.params).fit(x[ok], states)
            temperature = 1.
            if valid.any():
                logits = state_logits(clf, z[valid])
                labels = np.sign((truth-b)[valid]).astype(int)+1

                def nll(log_t):
                    p = probabilities(logits, b[valid], np.exp(log_t))
                    return -np.log(p[np.arange(len(labels)), labels].clip(1e-300)).mean()

                temperature = np.exp(minimize_scalar(nll, bounds=(-2, 2), method="bounded").x)
            info.update(branch="three_state", temperature=temperature)
            heads, shapes = [], []
            for sign, side in [(-1, "down"), (1, "up")]:
                mask = sign*delta > 0
                head = self.regress(x[ok][mask], (sign*delta)[mask], DECILES, magnitude=True)
                heads.append(head)
                # Held probability blocks estimate standardized POT shape. Exponential if sparse.
                which = valid & (sign*(truth-b) > 0)
                xi, count = 0., 0
                if which.any():
                    _, q = self.estimates(head, z[which])
                    mag = Magnitude(np.maximum(q, EPS), self.tail["beta_min"][i])
                    xi, count = fit_shape(sign*(truth-b)[which]-mag.q[:, -1], mag.beta, self.tail)
                shapes.append(xi)
                nz = int(mask.sum())
                lam = nz/(nz+self.tail["kappa_0"]) if nz < self.tail["shrinkage_threshold_nz"] else 1.
                info.update({f"{side}_xi": xi, f"{side}_exceedances": count, f"{side}_tree_weight": head[1],
                             f"{side}_eb_lambda": lam})
            self.heads[i] = (clf, temperature, *heads, tuple(shapes))
        if PCI not in self.heads:
            raise ValueError("Need at least one observed PCI transition")
        if len(prob):
            m = self._marginal(PCI, prob, z)[0]
            y = prob.target_pci_standard_t1.to_numpy(float)
            ok = np.isfinite(y)
            for label, threshold in [("lt90", 90.), ("lt_threshold", prob.tau_crit.to_numpy())]:
                raw = m.cdf(threshold)
                for mode in [None, *prob.input_mode.unique()]:
                    use = ok if mode is None else ok & prob.input_mode.eq(mode).to_numpy()
                    event = (y < threshold)[use]
                    if len(event):
                        fallback = mode == "pci_fallback"
                        penalty = self.tail["fallback_logit_penalty" if fallback else "logit_penalty"]
                        coef = calibrate_log_odds(raw[use], event, penalty)
                        prior = (event.sum()+.5)/(len(event)+1)
                        self.maps[label, mode] = (coef, prior)
                        if fallback:
                            # Partial pooling uses historical probability blocks only.
                            groups = prob.loc[use, "route_id"]
                            tally = pd.Series(event, index=groups.index).groupby(groups).agg(["sum", "size"])
                            self.fallback_priors[label] = tally.to_dict("index")
        return self

    def fit_reliability(self, forward, *, excluded=()):
        """Shrink toward historical prevalence using only past out-of-time prob forecasts."""
        require_history(forward, self.cutoff, partition="prob", excluded=excluded)
        if (not forward.trained_through.le(forward.as_of_year).all()
                or not set(forward.spatial_block_id) <= self.prob_blocks or not forward.panel_row_id.is_unique):
            raise ValueError("Invalid forward probability calibration")
        for mode, d in forward.groupby("input_mode"):
            for label, tau in [("lt90", 90.), ("lt_threshold", d.tau_crit.to_numpy())]:
                y = d.target_pci_standard_t1.to_numpy() < tau
                if mode == "pci_fallback" and y.any() and not y.all():
                    # Estimate calibration on truly forward scores; same-year fits
                    # otherwise make this sparse mode look much more reliable.
                    raw = d[PCI+"_prob_"+label+"_raw"].to_numpy()
                    coef = calibrate_log_odds(raw, y, self.tail["fallback_logit_penalty"])
                    self.maps[label, mode] = (coef, self.maps[label, mode][1])
                    continue
                base = d[PCI+"_prob_"+label+"_platt"].to_numpy()
                prior = d[PCI+"_prob_"+label+"_prior"].to_numpy()

                def loss(weight):
                    p = np.clip((1-weight)*base+weight*prior, 1e-12, 1-1e-12)
                    return -np.where(y, np.log(p), np.log1p(-p)).mean()

                self.mixing[label, mode] = float(minimize_scalar(loss, bounds=(0., 1.), method="bounded").x)
        return self

    def _marginal(self, i, rows, x):
        head = self.heads[i]
        base = rows[i+"_t"].to_numpy(float)
        if self.diagnostics[i]["branch"] == "continuous":
            mean, quantiles = self.estimates(head, x)
            return Marginal(base, self.grid, (base+mean).clip(0, 100),
                            (base[:, None]+quantiles).clip(0, 100)), {}
        clf, temperature, minus, plus, xi = head
        p = probabilities(state_logits(clf, x), base, temperature)
        d, down = self.estimates(minus, x)
        u, up = self.estimates(plus, x)
        d, u = np.clip(d, 0, base), np.clip(u, 0, 100-base)
        down, up = np.maximum(down, EPS), np.maximum(up, EPS)
        floor = self.tail["beta_min"][i]
        q = mixture_quantiles(base, p, Magnitude(down, floor, xi[0]), Magnitude(up, floor, xi[1]), self.grid)
        mean = base-p[:, 0]*d+p[:, 2]*u
        extra = dict(p_degrade=p[:, 0], p_zero=p[:, 1], p_recover=p[:, 2], mu_minus=d, mu_plus=u)
        return Marginal(base, self.grid, mean, q, p, down, up, xi, floor), extra

    def predict_marginals(self, rows, *, calibration=False):
        if not calibration and rows.as_of_year.lt(self.cutoff).any():
            raise ValueError("Forecast precedes fitted outcomes")
        if calibration and not set(rows.spatial_block_id) <= self.prob_blocks:
            raise ValueError("Expected probability blocks")
        x = self.features.transform(rows.reindex(columns=self.features.columns))
        out, margins = {}, {}
        for i in self.heads:
            m, extra = self._marginal(i, rows, x)
            margins[i] = m
            valid = np.isfinite(m.base) & ((i == PCI) | rows.input_mode.ne("pci_fallback").to_numpy())
            fields = {**extra, "mean_forecast": m.mean, "forecast": m.q[:, self.grid == .5].ravel(),
                      "prob_lt90_cdf": m.cdf(90.)}
            fields["median_forecast"] = fields["forecast"]
            if i == PCI:
                out["tail_extrapolation_active"] = m.base-rows.tau_crit.to_numpy() > m.down[:, -1]
                for label, t in [("lt90", 90.), ("lt_threshold", rows.tau_crit.to_numpy())]:
                    raw = m.cdf(t)
                    fields["prob_"+label+"_raw"] = raw
                    platt, prior, mix = (np.empty(len(rows)) for _ in range(3))
                    for mode, idx in rows.groupby("input_mode").indices.items():
                        default = self.maps.get((label, None), ((1., 0.), .5))
                        coef, prior[idx] = self.maps.get((label, mode), default)
                        platt[idx] = calibrated(raw[idx], coef)
                        mix[idx] = self.mixing.get((label, mode), 0.)
                        if mode == "pci_fallback":
                            # Beta-binomial predictive mean. Unseen routes keep the
                            # pooled map; observed route events supply local prevalence.
                            for route, positions in rows.iloc[idx].groupby("route_id").indices.items():
                                sample = self.fallback_priors.get(label, {}).get(route)
                                if sample:
                                    n = sample["size"]
                                    prior[idx[positions]] = sample["sum"]/n
                                    mix[idx[positions]] = n/(n+self.tail["kappa_0"])
                    fields["prob_"+label+"_platt"] = platt
                    fields["prob_"+label+"_prior"] = prior
                    fields["prob_"+label+"_cdf"] = (1-mix)*platt+mix*prior
                # In a mixed-grade panel independent calibrations may cross.
                # Preserve the legacy 90-point event as the common anchor.
                tau, p90 = rows.tau_crit.to_numpy(), fields["prob_lt90_cdf"]
                pt = fields["prob_lt_threshold_cdf"]
                fields["prob_lt_threshold_cdf"] = np.where(
                    tau < 90, np.minimum(pt, p90), np.where(tau > 90, np.maximum(pt, p90), p90))
            out.update({i+"_"+k: np.where(valid, v, np.nan) for k, v in fields.items()})
            out.update({qname(i, t): np.where(valid, q, np.nan) for t, q in zip(self.grid, m.q.T)})
        point = pd.DataFrame(out, index=rows.index).assign(**META, prediction_mode=rows.input_mode)
        point["prob_lt_threshold"] = point.pci_standard_prob_lt_threshold_cdf
        return point, margins

    def predict(self, rows):
        return self.predict_marginals(rows)[0]


def _varies(x):
    return bool(x.shape[1] and np.any(np.nan_to_num(x, nan=-1e30) != np.nan_to_num(x[0], nan=-1e30)))
