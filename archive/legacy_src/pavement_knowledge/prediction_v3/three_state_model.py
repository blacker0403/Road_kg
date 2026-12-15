"""Signed transition probabilities and conditional magnitude quantiles."""
import numpy as np
import pandas as pd
from catboost import CatBoostClassifier, CatBoostRegressor
from scipy.optimize import minimize_scalar
from scipy.special import softmax

from pavement_knowledge.prediction.normative import SUBINDICES, synthesize_pqi
from pavement_knowledge.prediction_v2.models_v2 import Features, PCI, values
from . import META, regime

DECILES = np.arange(1, 10) / 10


def qname(i, tau):
    return f"{i}_q{round(100*tau):02d}"


def interpolate(knots, levels, u):
    """Rowwise linear interpolation with constant tails."""
    u = np.clip(u, levels[0], levels[-1])
    j = np.searchsorted(levels, u, side="right").clip(1, len(levels)-1)
    frac = (u-levels[j-1]) / (levels[j]-levels[j-1])
    rows = np.arange(len(knots))[:, None]
    return knots[rows, j-1]*(1-frac) + knots[rows, j]*frac


def cdf_left(knots, levels, threshold):
    """Measure of {u: Q(u) < threshold}, including flat segments and endpoint atoms."""
    j = (knots < np.broadcast_to(threshold, len(knots))[:, None]).sum(axis=1)
    k = j.clip(1, len(levels)-1)
    rows = np.arange(len(knots))
    a, b = knots[rows, k-1], knots[rows, k]
    frac = np.divide(threshold-a, b-a, out=np.zeros_like(a, dtype=float), where=b > a)
    return np.where(j == 0, 0., np.where(j == len(levels), 1.,
                    levels[k-1] + frac*(levels[k]-levels[k-1])))


def mixture_quantiles(base, p, down, up, taus):
    d, _, r = p.T[:, :, None]
    u = np.asarray(taus)[None, :]
    # Magnitude starts at zero, so each continuous piece joins the atom at baseline.
    levels = np.r_[0., DECILES]
    zero = np.zeros(len(base))
    loss = interpolate(np.column_stack((zero, down)), levels, 1-u/np.maximum(d, 1e-300))
    gain = interpolate(np.column_stack((zero, up)), levels, (u-(1-r))/np.maximum(r, 1e-300))
    return np.clip(base[:, None] + np.where(u < d, -loss, np.where(u > 1-r, gain, 0.)), 0, 100)


def mixture_cdf_left(base, p, down, up, threshold=90.):
    levels = np.r_[0., DECILES]
    # Strictly below on the negative branch means magnitude strictly greater.
    # Include the linear segment from q10 down to zero magnitude.
    loss = cdf_left(np.column_stack((-down[:, ::-1], np.zeros(len(base)))),
                    np.r_[1-DECILES[::-1], 1.], threshold-base)
    gain = cdf_left(np.column_stack((np.zeros(len(base)), up)), levels, threshold-base)
    return np.clip(p[:, 0]*loss + p[:, 1]*(base < threshold) + p[:, 2]*gain, 0, 1)


def probabilities(logits, base, temperature):
    scores = logits / temperature
    scores[base >= 100, 2] = -np.inf
    scores[base <= 0, 0] = -np.inf
    return softmax(scores, axis=1)


def state_logits(head, x):
    if isinstance(head, np.ndarray):
        return np.tile(head, (len(x), 1))
    logits = np.full((len(x), 3), -30.)
    logits[:, head.classes_.astype(int)] = head.predict(x, prediction_type="RawFormulaVal")
    return logits


class ZeroInflatedThreeStateModel:
    def __init__(self, columns, cfg):
        self.features = Features(columns)
        self.cfg = cfg
        self.grid = np.array(cfg["quantile_grid"])
        self.params = dict(**cfg["catboost"], random_seed=cfg["seed"], allow_writing_files=False,
                           allow_const_label=True, verbose=False)
        self.heads, self.diagnostics = {}, {}

    def regress(self, x, y, levels):
        if len(y) < self.cfg["min_magnitude_samples"] or np.ptp(y) == 0:
            return (y.mean(), np.quantile(y, levels)) if len(y) else (0., np.zeros(len(levels)))
        loss = "MultiQuantile:alpha=" + ",".join(map(str, levels))
        return tuple(CatBoostRegressor(loss_function=s, **self.params).fit(x, y) for s in ("RMSE", loss))

    @staticmethod
    def estimates(pair, x, lower, upper):
        mean, qs = pair
        if isinstance(qs, np.ndarray):
            m, q = np.full(len(x), mean), np.tile(qs, (len(x), 1))
        else:
            m, q = mean.predict(x), qs.predict(x)
        return np.clip(m, lower, upper), np.clip(np.sort(q, axis=1), lower[:, None], upper[:, None])

    def fit(self, fit, prob, indicators=SUBINDICES):
        self.fit_blocks, self.prob_blocks = set(fit.spatial_block_id), set(prob.spatial_block_id)
        assert self.fit_blocks.isdisjoint(self.prob_blocks)
        self.used_blocks = self.fit_blocks | self.prob_blocks
        x, z = self.features.transform(fit, fit=True), self.features.transform(prob)
        for i in indicators:
            a, y = values(fit, i)
            b, truth = values(prob, i)
            ok, valid = np.isfinite(a+y), np.isfinite(b+truth)
            delta = (y-a)[ok]
            rate = (delta == 0).mean()
            info = self.diagnostics[i] = dict(n=len(delta), zero_rate=rate, n_down=int((delta < 0).sum()),
                                              n_up=int((delta > 0).sum()))
            if rate < self.cfg["zero_inflation_threshold"]:
                info["branch"] = "continuous"
                self.heads[i] = self.regress(x[ok], delta, self.grid)
                continue
            states = np.sign(delta).astype(int)+1
            if np.unique(states).size < 2:
                head = np.log(np.bincount(states, minlength=3)+.5)
            else:
                head = CatBoostClassifier(loss_function="MultiClass", **self.params).fit(x[ok], states)
            temperature = 1.
            if valid.any():
                logits = state_logits(head, z[valid])
                labels = np.sign((truth-b)[valid]).astype(int)+1

                def nll(log_t):
                    p = probabilities(logits, b[valid], np.exp(log_t))
                    return -np.log(p[np.arange(len(labels)), labels].clip(1e-300)).mean()

                temperature = np.exp(minimize_scalar(nll, bounds=(-5, 5), method="bounded").x)
            info.update(branch="three_state", temperature=temperature)
            magnitudes = [self.regress(x[ok][sign*delta > 0], (sign*delta)[sign*delta > 0], DECILES)
                          for sign in (-1, 1)]
            self.heads[i] = head, temperature, *magnitudes
        return self

    def predict(self, rows):
        x = self.features.transform(rows)
        out = {}
        fallback = rows.input_mode.eq("pci_fallback").to_numpy()
        for i, head in self.heads.items():
            base = rows[i+"_t"].to_numpy(float)
            if len(head) == 4:
                clf, temp, neg, pos = head
                p = probabilities(state_logits(clf, x), base, temp)
                minus, down = self.estimates(neg, x, np.zeros(len(x)), base)
                plus, up = self.estimates(pos, x, np.zeros(len(x)), 100-base)
                mean = base-p[:, 0]*minus+p[:, 2]*plus
                q = mixture_quantiles(base, p, down, up, self.grid)
                risk = mixture_cdf_left(base, p, down, up)
                out[i+"_p_degrade"], out[i+"_p_zero"], out[i+"_p_recover"] = p.T
                out[i+"_mu_minus"], out[i+"_mu_plus"] = minus, plus
            else:
                residual, q = self.estimates(head, x, -base, 100-base)
                mean, q = base+residual, base[:, None]+q
                risk = cdf_left(q, self.grid, 90.)
            out[i+"_prob_lt90_cdf"] = risk
            out[i+"_mean_forecast"] = np.clip(mean, 0, 100)
            for tau, col in zip(self.grid, q.T):
                out[qname(i, tau)] = col
            out[i+"_median_forecast"] = out[i+"_forecast"] = out[qname(i, .5)]
        if len(self.heads) == 5:
            for suffix in ["mean_forecast", "median_forecast", "forecast", *[qname("", t)[1:] for t in self.grid]]:
                out["pqi_"+suffix] = synthesize_pqi(*(out[i+"_"+suffix] for i in SUBINDICES))
            out["pqi_prob_lt90_cdf"] = cdf_left(np.column_stack([out[qname("pqi", t)] for t in self.grid]),
                                                self.grid, 90.)
        result = pd.DataFrame(out, index=rows.index)
        result.loc[fallback, [c for c in result if not c.startswith(PCI+"_")]] = np.nan
        return result.assign(**META, prediction_mode=rows.input_mode, regime_tag=rows.as_of_year.map(regime),
                             pqi_risk_status=np.where(fallback, "unavailable_pci_only", "available"))


def forecast_bundle(bundle, rows):
    assert rows.as_of_year.ge(bundle["trained_through"]).all()
    point = bundle["model"].predict(rows)
    interval = bundle["conformal"].predict(rows, point)
    risk = bundle["risk"].predict(rows)
    spec = bundle["selection"]
    return point.join(interval).join(risk.drop(columns=risk.columns.intersection(point.columns))).assign(
        target_year=rows.as_of_year+1, model=bundle["name"], trained_through=bundle["trained_through"],
        calibration=spec["calibration"], alpha_split=spec["alpha_split"], gamma=spec["gamma"])
