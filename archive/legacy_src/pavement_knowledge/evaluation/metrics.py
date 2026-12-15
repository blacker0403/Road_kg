"""Pure scoring formulas shared by the experiment and metric recomputation."""

from collections import defaultdict
from math import log2
from statistics import mean, stdev

import numpy as np


def ranking_values(ranked, qrels, cutoffs):
    ideal = sorted((grade for grade in qrels.values() if grade > 0), reverse=True)
    seen = set()
    gains = []
    for identity in ranked:
        gains.append(qrels.get(identity, 0) if identity not in seen else 0)
        seen.add(identity)
    result = {}
    for k in cutoffs:
        if not ideal:
            result[k] = dict(precision=None, recall=None, mrr=None, ndcg=None)
            continue
        top = gains[:k]
        hits = sum(g > 0 for g in top)
        discounted = sum((2**g - 1) / log2(rank + 1) for rank, g in enumerate(top, 1))
        max_discounted = sum(
            (2**g - 1) / log2(rank + 1) for rank, g in enumerate(ideal[:k], 1)
        )
        result[k] = dict(
            precision=hits / k,
            recall=hits / len(ideal),
            mrr=next((1 / rank for rank, g in enumerate(top, 1) if g > 0), 0.0),
            ndcg=discounted / max_discounted,
        )
    return result


def summarize(values, repeats, seed, bootstrap=True):
    """Micro mean by query, percentile CI from resampled whole clusters."""
    good = [(key, float(v)) for key, v in values if v is not None]
    if not good:
        return dict(n=0, groups=0, mean=None, sd=None, ci_low=None, ci_high=None)
    groups = defaultdict(list)
    for key, value in good:
        groups[key].append(value)
    xs = [v for _, v in good]
    lower = upper = None
    if bootstrap and len(groups) >= 2:
        cols = [groups[key] for key in sorted(groups)]
        sums = np.array([sum(col) for col in cols])
        sizes = np.array([len(col) for col in cols])
        idx = np.random.default_rng(seed).integers(len(cols), size=(repeats, len(cols)))
        estimates = sums[idx].sum(axis=1) / sizes[idx].sum(axis=1)
        lower, upper = (float(x) for x in np.quantile(estimates, [0.025, 0.975]))
    return dict(
        n=len(xs),
        groups=len(groups),
        mean=mean(xs),
        sd=stdev(xs) if len(xs) > 1 else None,
        ci_low=lower,
        ci_high=upper,
    )
