"""Paired observation scores and a route-scoped 1 km block bootstrap."""
import numpy as np
import pandas as pd

from . import CFG

KEYS = ["as_of_year", "horizon", "regime_tag", "model"]
SCORES = ["mae", "bias", "median_mae", "coverage80", "width80", "coverage90", "width90",
          "brier", "mean_risk", "observed_rate", "delta_mae", "ece"]


def _estimates(sums):
    # The ten final columns hold signed calibration errors, one per bin.
    means = sums[:, 1:]/sums[:, :1]
    return np.column_stack((means[:, :-10], np.abs(means[:, -10:]).sum(axis=1)))


def _bootstrap(blocks, values):
    """Resample whole blocks, then recompute unit-weighted ratios with random denominators."""
    n = CFG["bootstrap_resamples"]
    k = int(blocks.max())+1
    totals = np.zeros((k, values.shape[1]))
    np.add.at(totals, blocks, values)
    point = _estimates(totals.sum(axis=0, keepdims=True))[0]
    result = dict(n=len(values), blocks=k, **dict(zip(SCORES, point)))
    if k >= 2:
        rng = np.random.default_rng(CFG["seed"])
        draws = rng.integers(k, size=(n, k)) + k*np.arange(n)[:, None]
        frequencies = np.bincount(draws.ravel(), minlength=n*k).reshape(n, k)
        samples = _estimates(frequencies @ totals)
        for suffix, bound in zip(("_lo", "_hi"), np.quantile(samples, [.025, .975], axis=0)):
            result.update({name+suffix: x for name, x in zip(SCORES, bound)})
    return result


def score_tables(rows):
    """Score only observed PCI, including ties at either interval endpoint."""
    scores, calibration = [], []
    for key, frame in rows.groupby(KEYS, sort=True):
        tags = dict(zip(KEYS, key))
        y = frame.observed.to_numpy(float)
        baseline = frame.pci_standard_t.to_numpy(float)
        error = frame.y_mean.to_numpy(float)-y
        p = frame.y_risk.to_numpy(float)
        if not np.isfinite(y).all() or not ((0 <= p) & (p <= 1)).all():
            raise ValueError("Expected observed PCI and finite probabilities in [0, 1]")
        truth = y < frame.tau_crit.to_numpy(float)
        bins = np.minimum((10*p).astype(int), 9)
        values = np.column_stack((
            np.ones(len(frame)), np.abs(error), error, np.abs(frame.y_q50-y),
            (frame.y_q10 <= y) & (y <= frame.y_q90), frame.y_q90-frame.y_q10,
            (frame.y_q05 <= y) & (y <= frame.y_q95), frame.y_q95-frame.y_q05,
            (p-truth)**2, p, truth, np.abs(error)-np.abs(baseline-y),
            np.eye(10)[bins]*(p-truth)[:, None],
        ))
        masks = {"all": np.ones(len(y), bool), "lt90": baseline < 90,
                 "85_90": (baseline >= 85) & (baseline < 90), "perfect": baseline == 100,
                 "pci_fallback": frame.input_mode.eq("pci_fallback").to_numpy(bool),
                 "guangyun": frame.route_id.eq("G80_GUANGYUN").to_numpy(bool),
                 "sparse_route": frame.sparse_route.to_numpy(bool)}
        block_keys = pd.MultiIndex.from_frame(frame[["route_id", "spatial_block_id"]])
        for name, mask in masks.items():
            details = dict(**tags, group=name)
            if not mask.any():
                scores.append(dict(**details, n=0, blocks=0))
                continue
            blocks, _ = pd.factorize(block_keys[mask], sort=True)
            scores.append(dict(**details, **_bootstrap(blocks, values[mask])))
            for b in np.unique(bins[mask]):
                selected = mask & (bins == b)
                predicted, actual = p[selected].mean(), truth[selected].mean()
                calibration.append(dict(**details, bin_lo=b/10, bin_hi=(b+1)/10, n=selected.sum(),
                                        mean_risk=predicted, observed_rate=actual, gap=predicted-actual))
    groups = pd.DataFrame(scores)
    overall = groups.loc[groups.group.eq("all")].drop(columns="group").reset_index(drop=True)
    return {"ablation": overall, "groups": groups, "calibration": pd.DataFrame(calibration)}
