"""Aggregate diagnostics for the two censoring rules. A rise is only a proxy."""
import numpy as np


def stabilized_weights(retention, probability, settings):
    """Stabilize by the marginal retention of the eligible training cohort."""
    e = np.clip(probability, settings["propensity_floor"], 1.)
    return np.minimum(retention / e, settings["weight_cap"])


def weight_summary(loss, weights):
    n = len(loss)
    return dict(ipcw_fit_n=n,
                ipcw_ess=float(weights.sum() ** 2 / (weights @ weights)) if n else 0.,
                ipcw_max_weight=float(weights.max()) if n else 0.,
                ipcw_loss_shift=float(np.average(loss, weights=weights) - loss.mean()) if n else None)


def jump_summary(delta, threshold):
    """All rates use the same finite, pre-origin denominator, including the zero atom."""
    delta = delta[np.isfinite(delta)]
    if not len(delta):
        return {}
    recovery = delta[delta >= threshold]
    noise = delta[(delta > 0) & (delta < threshold)]
    return dict(natural_decay_primary=True, n_pairs=len(delta), jump_threshold=threshold,
                untreated_retention_rate=float((delta <= 0).mean()),
                historical_jump_rate=float((delta > 0).mean()),
                implicit_recovery_rate=len(recovery)/len(delta),
                implicit_recovery_mean_gain=float(recovery.mean()) if len(recovery) else None,
                small_positive_noise_rate=len(noise)/len(delta),
                measurement_noise_std=float(np.sqrt(np.pi/2) * noise.mean()) if len(noise) else 0.)
