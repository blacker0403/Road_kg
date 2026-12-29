"""Regional loss distribution. Retain the signed-change model as a separate reference."""
from dataclasses import dataclass

import numpy as np
import pandas as pd
from catboost import CatBoostClassifier, CatBoostRegressor

from ..core.forecast_primitives import probabilities, state_logits, values
from ..prediction_v3_1 import INDICES, PCI, SUBINDICES, qname, require_history
from ..prediction_v3_1.panel_adapter import WEIGHTS
from ..prediction_v3_1.three_state_tail_model import (
    DECILES, EPS, Magnitude, Marginal, ZeroInflatedThreeStateModel, _varies, fit_shape, gpd_quantile,
)
from .jump_diagnostics import jump_summary, stabilized_weights, weight_summary


def _state_classifier(x, delta, params):
    states = np.sign(delta).astype(int) + 1
    if len(np.unique(states)) < 2 or not _varies(x):
        return np.log(np.bincount(states, minlength=3) + .5)
    return CatBoostClassifier(loss_function="MultiClass", **params).fit(x, states)


def _cross_fitted_jump(x, base, delta, groups, params):
    """Use the same three-state likelihood, with each entire group held out of its own propensity."""
    result = np.zeros(len(delta))
    if not (delta > 0).any() or not (delta <= 0).any():
        return result  # no censoring or no survivors
    codes, unique = pd.factorize(groups, sort=True)
    if len(unique) < 2:
        # No independent donors. The marginal retention cancels the stabilizer,
        # leaving equal weights without assigning a fitted probability to a unit.
        return np.full(len(delta), (delta > 0).mean())
    folds = np.random.default_rng(params["random_seed"]).permutation(len(unique))[codes] % 2
    for k in (0, 1):
        held = folds == k
        clf = _state_classifier(x[~held], delta[~held], params)
        result[held] = probabilities(state_logits(clf, x[held]), base[held], 1.)[:, 2]
    return result


class NaturalMarginal(Marginal):
    """A zero atom and a positive loss, with no upper tail even outside the reported grid."""

    def draws(self, idx, u):
        u = np.asarray(u)
        base, down = self.base[idx, None], self.p[idx, 0, None]
        if not down.any():
            return np.broadcast_to(base, (len(base), len(u)))
        loss_u = np.maximum(1 - u / np.maximum(down, EPS), 0.)
        loss_u[down[:, 0] == 0] = 0.
        mag = Magnitude(self.down[idx], self.floor, self.xi[0])
        if len(u) <= len(self.grid):
            return np.clip(base - mag.quantile(loss_u), 0., base)
        # The same PCHIP/POT as Magnitude.quantile. Flat gathers avoid creating a
        # (segments, draws, 4) coefficient tensor for every large copula batch.
        k = (loss_u*10).astype(np.intp) - 1
        k.clip(0, len(DECILES)-2, out=k)
        dx = loss_u - DECILES[k]
        k += np.arange(len(k))[:, None] * (len(DECILES)-1)
        coeff = mag.c.transpose(0, 2, 1).copy()
        loss = coeff[0].take(k)
        for c in coeff[1:]:
            loss *= dx
            loss += c.take(k)
        loss = np.where(loss_u < .1, mag.q[:, :1]*(loss_u*10), loss)
        r, j = np.nonzero(loss_u > .9)
        loss[r, j] = mag.q[r, -1] + gpd_quantile(loss_u[r, j], mag.beta[r], mag.xi)
        return np.clip(base - loss, 0., base)


@dataclass
class _LossHead:
    binary: CatBoostClassifier | float
    mean: CatBoostRegressor
    quantiles: CatBoostRegressor
    xi: float = 0.


def _fit_loss(x, loss, w, params, settings):
    down = loss > 0
    if (len(loss) < settings["min_untreated_samples"] or down.sum() < settings["min_down_samples"]
            or np.ptp(loss[down]) == 0 or not _varies(x[down])):
        return None
    binary = 1. if down.all() else CatBoostClassifier(loss_function="Logloss", **params).fit(
        x, down.astype(int), sample_weight=w)
    quantiles = "MultiQuantile:alpha=" + ",".join(map(str, DECILES))
    mean, qs = (CatBoostRegressor(loss_function=objective, **params).fit(
        x[down], loss[down], sample_weight=w[down]) for objective in ("RMSE", quantiles))
    return _LossHead(binary, mean, qs)


class RegionalNaturalModel(ZeroInflatedThreeStateModel):
    """Fit signed changes first, then estimate losses with the very same fit-fold encoder."""

    def fit_natural(self, fit, prob, history):
        require_history(history, self.cutoff)
        settings = self.cfg["ipcw"]
        x = self.features.transform(fit.reindex(columns=self.columns))
        z = self.features.transform(prob.reindex(columns=self.columns)) if len(prob) else x[:0]
        self.losses, self.jump_stats, self.pqi_classifier = {}, {}, None
        for i in INDICES:
            base, target = values(fit, i)
            valid = np.isfinite(base + target)
            a, b = values(history, i)
            diag = jump_summary(b-a, settings["jump_threshold"])
            if not diag:
                continue
            self.jump_stats[i] = diag
            delta = (target-base)[valid]
            keep = delta <= 0
            groups = fit.loc[valid, "spatial_block_id"]
            if groups.nunique() < 2:
                groups = fit.loc[valid, "segment_id"]
            jump = _cross_fitted_jump(x[valid], base[valid], delta, groups, self.params)
            weights = stabilized_weights(keep.mean() if len(keep) else 0., 1-jump[keep], settings)
            loss = -delta[keep]
            diag.update(weight_summary(loss, weights))
            if i == "pqi":
                # A weighted average of component jump probabilities is not P(ΔPQI>0).
                # This auxiliary state classifier is diagnostic only. PQI draws use the copula.
                if len(delta):
                    self.pqi_classifier = _state_classifier(x[valid], delta, self.params)
                continue
            head = _fit_loss(x[valid][keep], loss, weights, self.params, settings)
            if head is not None:
                self.losses[i] = head
                origin, truth = values(prob, i)
                down = np.isfinite(origin+truth) & (truth < origin)
                if down.any():
                    q = np.maximum(np.sort(head.quantiles.predict(z[down]), axis=1), EPS)
                    m = Magnitude(q, self.tail["beta_min"][i])
                    head.xi, _ = fit_shape((origin-truth)[down] - q[:, -1], m.beta, self.tail)
        return self

    def _natural(self, i, rows, x):
        base = rows[i+"_t"].to_numpy(float)
        floor = self.tail["beta_min"][i]
        xi = 0.
        if i not in self.heads:
            # Newly surveyed component with no eligible training pairs.
            habit = base
            jump = np.full(len(rows), np.nan)
            p = loss = np.zeros(len(rows))
            q = np.full((len(rows), len(DECILES)), EPS)
        else:
            clf, temperature, minus, plus, shapes = self.heads[i]
            states = probabilities(state_logits(clf, x), base, temperature)
            jump = states[:, 2]
            loss, q = self.estimates(minus, x)
            gain, _ = self.estimates(plus, x)
            habit = base - states[:, 0]*np.clip(loss, 0., base) + jump*np.clip(gain, 0., 100-base)
            if i in self.losses:
                head = self.losses[i]
                p = (np.ones(len(rows)) if isinstance(head.binary, float)
                     else head.binary.predict_proba(x)[:, 1])
                loss = head.mean.predict(x)
                q = np.sort(head.quantiles.predict(x), axis=1)
                xi = head.xi
            elif self.diagnostics[i]["n_down"]:
                retained = states[:, 0] + states[:, 1]
                p = np.divide(states[:, 0], retained, out=np.zeros(len(rows)), where=retained > EPS)
                xi = shapes[0]
            else:
                p = np.zeros(len(rows))
        p = np.where(base <= 0, 0., p)
        loss = np.clip(loss, 0., base)
        q = np.maximum(q, EPS)
        state = np.column_stack((p, 1-p, np.zeros(len(rows))))
        mean = np.clip(base - p*loss, 0., base)
        m = NaturalMarginal(base, self.grid, mean, None, state, q, np.full_like(q, EPS), (xi, 0.), floor)
        m.q = m.draws(slice(None), self.grid)
        return m, dict(observed_habit_mean=habit, jump_propensity=jump, p_degrade=p, p_zero=1-p,
                       p_recover=state[:, 2], mu_minus=loss, mu_plus=state[:, 2])

    def natural_marginals(self, rows):
        x = self.features.transform(rows.reindex(columns=self.columns))
        fields, margins = {}, {}
        for i in SUBINDICES:
            m, extra = self._natural(i, rows, x)
            margins[i] = m
            median = m.q[:, self.grid == .5].ravel()
            extra.update(mean_forecast=m.mean, forecast=median, median_forecast=median, prob_lt90_cdf=m.cdf(90.))
            valid = np.isfinite(m.base) & ((i == PCI) | rows.input_mode.ne("pci_fallback").to_numpy())
            fields.update({i+"_"+k: np.where(valid, v, np.nan) for k, v in extra.items()})
            fields.update({qname(i, t): np.where(valid, q, np.nan) for t, q in zip(self.grid, m.q.T)})
        pci = margins[PCI]
        tau = rows.tau_crit.to_numpy(float)
        fields["tail_extrapolation_active"] = (pci.p[:, 0] > 0) & (pci.base-tau > pci.down[:, -1])
        raw = pci.cdf(tau)
        fields["prob_lt_threshold"] = fields[PCI+"_prob_lt_threshold_cdf"] = raw
        fields[PCI+"_prob_lt_threshold_raw"] = raw
        weights = rows[WEIGHTS].to_numpy(float)
        habits = np.column_stack([fields[i+"_observed_habit_mean"] for i in SUBINDICES])
        pqi = rows.pqi_t.to_numpy(float)
        fields["pqi_observed_habit_mean"] = np.where(
            np.isfinite(pqi), np.where(weights > 0, weights*habits, 0.).sum(axis=1).clip(0, 100), np.nan)
        if self.pqi_classifier is not None:
            jump = probabilities(state_logits(self.pqi_classifier, x), pqi, 1.)[:, 2]
            fields["pqi_jump_propensity"] = np.where(np.isfinite(pqi), jump, np.nan)
        else:
            fields["pqi_jump_propensity"] = np.nan
        return pd.DataFrame(fields, index=rows.index), margins
