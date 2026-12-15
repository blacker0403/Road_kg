"""Short-to-long PCI coupling and paired Full-5 residual simulation."""
import numpy as np
import pandas as pd
import yaml
from scipy.optimize import brentq
from scipy.special import expit, logit, softmax
from sklearn.linear_model import LogisticRegression

from pavement_knowledge.prediction.models.markov_chain import (
    HybridAnchoredMarkov, encode_states, load_state_spaces,
)
from pavement_knowledge.prediction.normative import PQI_WEIGHTS, SUBINDICES, synthesize_pqi
from . import ROOT

CONFIG = ROOT / "configs/prediction_v2/markov_5yr_v2.yaml"
SETTINGS = yaml.safe_load(CONFIG.read_text())
V1 = yaml.safe_load((ROOT / SETTINGS["reference"]).read_text())
SPECS = load_state_spaces(V1)
PCI = SPECS["pci_standard"]
AUX = SUBINDICES[1:]
OUTPUT = ROOT / SETTINGS["output_dir"]
if SETTINGS["pqi_weights"] != PQI_WEIGHTS:
    raise ValueError("JTG 5210-2018 weights disagree with prediction.normative")


def forecast_history(panel, origin_year, held_route=None):
    """The panel's after_eval_year is the outcome year, not the feature year."""
    eligible = panel.after_eval_year.le(origin_year)
    if held_route is not None:
        eligible &= panel.route_id.ne(held_route)
    return panel.loc[eligible]


def discarded_endpoint(segment_ids, target_year, dropped_gy_segments):
    """Apply the 2025 exclusion per horizon, including mixed-origin spatial folds."""
    return target_year.eq(2025) & segment_ids.isin(dropped_gy_segments)


def states(scores):
    return encode_states(scores, PCI)


def gaussian_anchor(forecasts):
    return HybridAnchoredMarkov.project_anchor(pd.DataFrame({
        "point": forecasts.pci_standard_forecast, "p10": forecasts.pci_standard_raw_p10,
        "p90": forecasts.pci_standard_raw_p90,
    }), PCI)


class InflatedOrdinalAnchor:
    """KL projection of the fitted non-ceiling transition law onto the conditional mean."""

    def __init__(self, chain):
        # Two extra atoms extend the support beyond the interior state representatives.
        self.scores = np.r_[99.999999, chain.means[1:], 0.]
        self.bins = states(self.scores)
        prior = chain.matrix[:, 1:].copy()
        self.log_prior = np.log(np.column_stack((prior[:, 0]*.01, prior, prior[:, -1]*.01)))

    def project(self, rows, forecasts):
        p = forecasts.prob_full_score.to_numpy(float)
        mu = forecasts.pci_standard_conditional_below_100.to_numpy(float)
        if not (np.isfinite([p, mu]).all() and ((0 <= p) & (p <= 1)).all()
                and ((0 <= mu) & (mu <= self.scores[0])).all()
                and np.allclose(100*p + (1-p)*mu, forecasts.pci_standard_forecast, atol=1e-8, rtol=0)):
            raise ValueError("Invalid two-stage mixture")
        prior = self.log_prior[states(rows.pci_standard_t)]
        lo, hi = np.full(len(p), -1024.), np.full(len(p), 1024.)
        for _ in range(48):
            tilt = (lo+hi)/2
            weights = softmax(prior + tilt[:, None]*self.scores, axis=1)
            below = (weights*self.scores).sum(axis=1) < mu
            lo, hi = np.where(below, tilt, lo), np.where(below, hi, tilt)
        for end in (0, -1):
            weights[mu == self.scores[end]] = np.eye(len(self.scores))[end]
        probs = np.zeros((len(p), PCI.n_states))
        probs[:, 0] = p
        representatives = np.full_like(probs, 100.)
        for j in range(1, PCI.n_states):
            sub = self.bins == j
            mass = weights[:, sub].sum(axis=1)
            probs[:, j] = (1-p)*mass
            representatives[:, j] = np.divide((weights[:, sub]*self.scores[sub]).sum(axis=1), mass,
                                              out=np.full(len(p), self.scores[j]), where=mass > 0)
        if not np.allclose((probs*representatives).sum(axis=1), forecasts.pci_standard_forecast,
                           rtol=0, atol=1e-7):
            raise ValueError("Year-one expectation mismatch")
        return probs, representatives


def traffic(rows):
    return rows.heavy_vehicle_veh_per_day.to_numpy(float)


def support(rows, training, offset=0, growth=0.):
    age = rows.service_age_years.to_numpy(float) + offset
    trucks = traffic(rows)*(1+growth)**offset
    def outside(x, reference):
        return ~np.isfinite(x) | (x < reference.min()) | (x > reference.max())
    return dict(cold_start_unit=rows.cold_start_no_prev_pci.to_numpy(bool),
                age_extrapolation=outside(age, training.service_age_years),
                traffic_extrapolation=outside(trucks, training.heavy_vehicle_veh_per_day),
                traffic_missing=~np.isfinite(trucks))


class SoftConstrainedMarkov:
    """Smooth rows toward local moves, retain recoveries and recalibrate tail odds on held blocks."""

    def fit(self, training):
        fit = training[training.partition != "prob"]
        cal = training[training.partition == "prob"]
        a, b = states(fit.pci_standard_t), states(fit.target_pci_standard_t1)
        n = PCI.n_states
        self.counts = np.bincount(a*n+b, minlength=n*n).reshape(n, n)
        distance = np.subtract.outer(np.arange(n), np.arange(n))
        prior = softmax(-abs(distance) - .5*(distance > 0), axis=1)
        counts = self.counts + SETTINGS["smoothing_count"]*prior
        self.matrix = counts/counts.sum(axis=1, keepdims=True)
        self.means = np.array([fit.target_pci_standard_t1[b == j].mean() if (b == j).any()
                               else PCI.edges[j:j+2].mean() for j in range(n)])
        self.truck_median = np.nanmedian(traffic(fit))
        # Condition the common exposure slopes on origin state. Centre within state.
        x = self.exposures(fit)
        self.center = np.array([x[a == j].mean(axis=0) if (a == j).any() else x.mean(axis=0)
                                for j in range(n)])
        features = np.column_stack((np.eye(n)[a], x-self.center[a]))
        self.slopes = LogisticRegression(max_iter=500).fit(features, b >= 4).coef_[0, -2:]
        self.tail = logit(self.matrix[:, 4:].sum(axis=1))
        origins = states(cal.pci_standard_t)
        logits = self.tail[origins] + (self.exposures(cal)-self.center[origins]) @ self.slopes
        target = ((cal.target_pci_standard_t1 < 90).sum()+.5)/(len(cal)+1)
        self.intercept = brentq(lambda shift: expit(logits+shift).mean()-target, -50, 50)
        self.calibration_rate = target
        return self

    def exposures(self, rows, offset=0, growth=0.):
        trucks = np.nan_to_num(traffic(rows), nan=self.truck_median)
        return np.column_stack(((rows.service_age_years.to_numpy(float)+offset)/10,
                                np.log1p(trucks*(1+growth)**offset)))

    def step(self, rows, offset, growth=0.):
        shift = self.exposures(rows, offset, growth) @ self.slopes
        tail = expit(self.tail + self.intercept - self.center @ self.slopes + shift[:, None])
        result = np.empty((len(rows), *self.matrix.shape))
        for cols, mass in [(slice(4), 1-tail), (slice(4, None), tail)]:
            part = self.matrix[:, cols]
            result[:, :, cols] = mass[:, :, None]*(part/part.sum(axis=1, keepdims=True))
        return result


def structural_bounds(pci_scores, probabilities):
    """Sharp PCI-only tail bounds conditional on discrete PCI support, other scores in [0,100]."""
    minimum = PQI_WEIGHTS["pci_standard"]*pci_scores
    maximum = minimum + 100*(1-PQI_WEIGHTS["pci_standard"])
    return ((probabilities*(maximum < 90)).sum(axis=1).clip(0, 1),
            (probabilities*(minimum < 90)).sum(axis=1).clip(0, 1))


class JointEvolution:
    """Empirical residual copula. Keep all four auxiliary shocks paired with the PCI rank."""

    def __init__(self, training):
        cols = [i+"_t" for i in SUBINDICES]
        targets = ["target_"+i+"_t1" for i in SUBINDICES]
        full = training[training.input_mode == "full_5"].dropna(subset=cols+targets)
        x = np.column_stack((full[cols], np.ones(len(full))))
        y = full[targets].to_numpy(float)
        self.beta = np.linalg.lstsq(x, y, rcond=None)[0]
        errors = y - x @ self.beta
        self.shocks = errors[np.argsort(-errors[:, 0]), 1:]

    def advance(self, rng, previous, probs, scores, anchor=None):
        """One innovation per trajectory. At h=1 match each bounded auxiliary mean exactly."""
        n, draws = len(probs), SETTINGS["joint_draws"]
        u = rng.random((n, draws))
        innovations = self.shocks[(u*len(self.shocks)).astype(int)]
        cdf = probs.cumsum(axis=-1)
        if cdf.ndim == 2:
            cdf = cdf[:, None, :]
        dest = (u[:, :, None] > cdf[..., :-1]).sum(axis=-1)
        pci = np.take_along_axis(np.broadcast_to(scores, (n, PCI.n_states)), dest, axis=1)
        if anchor is not None:
            centered = innovations-innovations.mean(axis=1, keepdims=True)
            scale = np.minimum(1, np.minimum(anchor/np.maximum(1e-12, -centered.min(axis=1)),
                                            (100-anchor)/np.maximum(1e-12, centered.max(axis=1))))
            aux = anchor[:, None, :] + centered*scale[:, None, :]
        else:
            aux = previous @ self.beta[:-1, 1:] + self.beta[-1, 1:] + innovations
        samples = np.concatenate((pci[:, :, None], aux.clip(0, 100)), axis=2)
        return samples, dest


def rollout(rows, chain, joint, model, horizons, forecasts=None, growth=0.):
    """Exact PCI marginal and Full-5-only joint trajectories, with shared simulation seeds."""
    full = rows.input_mode.eq("full_5").to_numpy()
    base = states(rows.pci_standard_t)
    probs = np.eye(PCI.n_states)[base]
    rng = np.random.default_rng(SETTINGS["seed"])
    samples = np.repeat(rows.loc[full, [i+"_t" for i in SUBINDICES]].to_numpy(float)[:, None, :],
                        SETTINGS["joint_draws"], axis=1)
    dest = np.repeat(base[full, None], SETTINGS["joint_draws"], axis=1)
    for h in horizons:
        anchor = None
        if model == "Persistence":
            scores = np.broadcast_to(rows.pci_standard_t.to_numpy()[:, None], probs.shape)
        else:
            scores = np.broadcast_to(chain.means, probs.shape)
        if h == 1 and model in ("InflatedOrdinalAnchor", "GaussianAnchor"):
            if model == "InflatedOrdinalAnchor":
                probs, scores = InflatedOrdinalAnchor(chain).project(rows, forecasts)
            else:
                probs = gaussian_anchor(forecasts)
            anchor = forecasts.loc[full, [i+"_forecast" for i in AUX]].to_numpy(float)
            conditional = probs[full]
        elif model != "Persistence":
            matrix = chain.step(rows, h-1, growth)
            probs = np.einsum("ni,nij->nj", probs, matrix)
            conditional = matrix[np.flatnonzero(full)[:, None], dest]
        if model != "Persistence":
            samples, dest = joint.advance(rng, samples, conditional, scores[full], anchor)
        point = (probs*scores).sum(axis=1)
        aux = samples[:, :, 1:].mean(axis=1)
        pqi = synthesize_pqi(point[full], *aux.T)
        joint_pqi = synthesize_pqi(*np.moveaxis(samples, -1, 0))
        yield h, probs, scores, point, aux, pqi, {"pqi": joint_pqi, "sri": samples[:, :, -1]}
