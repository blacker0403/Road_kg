"""Interactive SMAA-2: preserve Phase C draws without materializing every pair and rank probability."""
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.special import entr

from pavement_knowledge.decision_v3.smaa_full_archive import FACTORS, criteria, sample_weights


@dataclass
class RankDraws:
    index: pd.Index
    ranks: np.ndarray

    def distribution(self, segment_id):
        row = self.ranks[self.index.get_loc(segment_id)]
        return np.bincount(row, minlength=len(self.index)+1)[1:] / len(row)

    def probability(self, k):
        return pd.Series([np.count_nonzero(row <= k)/len(row) for row in self.ranks], index=self.index)


def batched_ranks(units, cfg, *, batch_cells=1_500_000):
    """Same seed, marginal quantiles, traffic, tie breaks, and weights as single-regime run_smaa."""
    pool = units.sort_values("segment_id").reset_index(drop=True)
    ids = pd.Index(pool.segment_id)
    if pool.empty or not ids.is_unique:
        raise ValueError("Expected unique ranking candidates")
    m, n, k = cfg["smaa_samples"], len(pool), cfg["top_k"]
    regime = cfg["primary_regime"]

    # Each uniform float64 consumes one PCG64 output. Phase C draws m*n values
    # for condition percentiles, then traffic, then ties, before drawing weights.
    def stream(offset):
        return np.random.Generator(np.random.PCG64(cfg["seed"]).advance(offset*m*n))

    percentiles, traffic, ties, weights = map(stream, range(4))
    w = sample_weights(regime, cfg["weight_regimes"][regime], weights, m)
    draws = RankDraws(ids, np.empty((n, m), dtype=np.min_scalar_type(n)))
    score_sum = np.zeros(n)
    batch = max(1, batch_cells//n)
    for start in range(0, m, batch):
        stop = min(start+batch, m)
        factors = criteria(pool, _CriteriaStreams(percentiles, traffic), dict(cfg, smaa_samples=stop-start))
        scores = sum(w[start:stop, [i]] * factor for i, factor in enumerate(factors))
        if not np.isfinite(scores).all():
            raise ValueError("Missing or non-finite decision criteria")
        score_sum += scores.sum(axis=0)
        order = np.lexsort((ties.random(scores.shape), -scores), axis=1)
        np.put_along_axis(draws.ranks[:, start:stop].T, order, np.arange(1, n+1), axis=1)
    top = draws.probability(k).to_numpy()
    low, high = cfg["contested_limits"]
    data = dict(weight_regime=regime, expected_mri=score_sum/m, expected_rank=draws.ranks.mean(axis=1),
                rank_entropy_nats=[entr(draws.distribution(sid)).sum() for sid in ids],
                max_bel_eff=pool.max_bel_eff.to_numpy(), traffic_interval_uncertain=pool.natural_traffic_veh_per_day.isna().to_numpy(),
                top_k=k, p_top_k=top, stability=np.select([top <= low, top >= high], ["DEFER","STABLE"], "CONTESTED"))
    for name, limit in (("central", 1), ("top_k", k)):
        counts = np.zeros(n, dtype=int)
        sums = np.zeros((n, len(FACTORS)))
        for start in range(0, m, batch):
            supported = draws.ranks[:, start:start+batch] <= limit
            counts += supported.sum(axis=1)
            sums += supported.astype(float) @ w[start:start+batch]
        data[name+"_draws"] = counts
        for j, f in enumerate(FACTORS):
            data[name+"_weight_"+f] = np.divide(sums[:, j], counts, out=np.full(n, np.nan), where=counts > 0)
    return pd.DataFrame(data, index=ids), draws


class _CriteriaStreams:
    """Supply the corresponding slice of each full-size random matrix to Phase C."""
    def __init__(self, percentiles, traffic):
        self.streams = iter((percentiles, traffic))

    def random(self, shape):
        return next(self.streams).random(shape)
