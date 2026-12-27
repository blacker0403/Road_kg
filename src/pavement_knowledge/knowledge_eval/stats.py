"""Two-sided paired randomization and percentile intervals, whole questions as clusters."""

from math import log2, sqrt
from statistics import NormalDist

import numpy as np

SEED, BOOTSTRAPS, PERMUTATIONS = 42, 2000, 10000


def wilson(hits, n):
    if not 0 <= hits <= n or n <= 0:
        raise ValueError("Invalid binomial counts")
    z = NormalDist().inv_cdf(0.975)
    center = hits + z * z / 2
    margin = z * sqrt(hits * (1 - hits / n) + z * z / 4)
    return [max(0.0, (center - margin) / (n + z * z)), min(1.0, (center + margin) / (n + z * z))]


def _sample(values):
    a = np.asarray(values, dtype=float)
    if a.ndim != 1 or not a.size or not np.isfinite(a).all():
        raise ValueError("Expected nonempty finite paired observations")
    return a


def sign_swap(deltas):
    a = _sample(deltas)
    d = a[a != 0]
    threshold = abs(d.sum()) - 1e-12 * np.abs(d).sum()
    if len(d) <= 20:
        sums = np.zeros(1)
        for x in d:
            sums = np.concatenate([sums + x, sums - x])
        return float(np.mean(np.abs(sums) >= threshold))
    signs = 2 * np.random.default_rng(SEED).integers(0, 2, (PERMUTATIONS, len(a))) - 1
    return (int(np.count_nonzero(np.abs(signs @ a) >= threshold)) + 1) / (PERMUTATIONS + 1)


def bootstrap(values, weights=None):
    a = _sample(values)
    w = _sample(weights) if weights is not None else np.ones_like(a)
    if len(w) != len(a) or (w <= 0).any():
        raise ValueError("Unpaired denominators")
    ix = np.random.default_rng(SEED).integers(len(a), size=(BOOTSTRAPS, len(a)))
    return np.percentile(a[ix].sum(1) / w[ix].sum(1), [2.5, 97.5]).tolist()


def compare(left, right, metrics, **labels):
    def indexed(rows):
        result = {r["query_id"]: r for r in rows}
        if len(result) != len(rows):
            raise ValueError("Duplicate query")
        return result

    a, b = indexed(left), indexed(right)
    if not a or a.keys() != b.keys():
        raise ValueError("Unpaired questions")
    keys = sorted(a)
    result = []
    for metric in metrics:
        micro = metric == "micro_recall"
        key = "hits" if micro else metric
        d = np.array([a[q][key] - b[q][key] for q in keys])
        w = [a[q]["required"] for q in keys] if micro else [1] * len(d)
        if micro and w != [b[q]["required"] for q in keys]:
            raise ValueError("Unpaired gold")
        result.append(
            dict(
                **labels,
                metric=metric,
                n=len(d),
                delta=float(d.sum() / sum(w)),
                ci95=bootstrap(d, w),
                p=sign_swap(d),
                method="exact" if np.count_nonzero(d) <= 20 else "MC+1",
            )
        )
    return result


def scores(ids, gold, ks=(1, 3, 5, 10), discounts=(3, 10)):
    gold = set(gold)
    if not gold or len(ids) != len(set(ids)):
        raise ValueError("Empty gold or repeated result")
    ranks = [i for i, x in enumerate(ids[:10], 1) if x in gold]
    result = {f"recall@{k}": sum(r <= k for r in ranks) / len(gold) for k in ks}
    result["mrr@10"] = 1 / ranks[0] if ranks else 0.0
    for k in discounts:
        ideal = sum(1 / log2(i + 2) for i in range(min(k, len(gold))))
        result[f"ndcg@{k}"] = sum(1 / log2(r + 1) for r in ranks if r <= k) / ideal
    return result


def aggregate(rows, fields, **labels):
    result = dict(**labels, n=len(rows))
    for key in fields:
        result[key] = float(np.mean([r[key] for r in rows]))
    if "latency_ms" in rows[0]:
        result["p50_ms"], result["p95_ms"] = np.percentile([r["latency_ms"] for r in rows], [50, 95]).tolist()
    return result
