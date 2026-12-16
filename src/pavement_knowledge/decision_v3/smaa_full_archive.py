"""SMAA-2 with common random numbers and complete, doubly stochastic rank archives."""
from dataclasses import dataclass
from math import factorial

import numpy as np
import pandas as pd
from scipy.special import entr

from pavement_knowledge.core.economics import appendix_d

from . import ROOT, UNIT, load_config

FACTORS = ("cond", "pred_risk", "traffic", "age", "evid")


def replay_appendix_d(cfg):
    path = ROOT/cfg["local"]["standards"]["decisions"]
    lines = path.read_text().splitlines()
    start = lines.index("表 D.4.4 养护排序指数计算结果")
    replay = appendix_d(load_config(ROOT/"archive/legacy_configs/agent/h3_reference.yaml")["example_d4"])
    for rank, row in enumerate(replay["results"], 1):
        cells = [row["id"], *map(float, row["parts"].values())]
        anchor = "| " + " | ".join(f"{x:g}" for x in cells) + f" | {row['table']:.1f} | {rank} |"
        if anchor not in lines[start:start+30]:
            raise ValueError(f"Table D.4.4 row mismatch: {anchor}")
        row.update(source_line=lines.index(anchor, start)+1, verbatim=anchor)
    return replay


def sample_weights(regime, spec, rng, n):
    k = len(FACTORS)
    if regime == "W_interval":
        lo, hi = np.array([spec[f] for f in FACTORS], float).T
        tol = k * np.finfo(float).eps
        if not (np.all((0 <= lo) & (lo <= hi) & (hi <= 1)) and lo.sum() <= 1+tol and hi.sum() >= 1-tol):
            raise ValueError("Empty weight simplex")
        # A face of the simplex has zero probability under a full-dimensional draw.
        # Sample in its free coordinates, then restore the fixed weights exactly.
        free = hi > lo
        base = np.tile(lo, (n, 1))
        if 1-lo.sum() <= tol:
            return base
        if hi.sum()-1 <= tol:
            return np.tile(hi, (n, 1))
        total = 1-lo[~free].sum()
        lo, hi = lo[free], hi[free]
        k = len(lo)
        if k == 1:
            base[:, free] = total
            return base
        batches, count = [], 0
        # Sample the smaller bounding simplex. For very narrow boxes, project along
        # the widest coordinate instead. Both proposals are uniform on their support.
        width = hi-lo
        widest = width.argmax()
        mass = min(total-lo.sum(), hi.sum()-total)
        use_box = np.prod(np.delete(width, widest)) < mass**(k-1)/factorial(k-1)
        for _ in range(512):
            if use_box:
                draws = rng.uniform(lo, hi, size=(max(n, 256), k))
                draws[:, widest] = total-np.delete(draws, widest, axis=1).sum(axis=1)
            else:
                delta = mass*rng.dirichlet(np.ones(k), size=max(n, 256))
                draws = lo+delta if total-lo.sum() <= hi.sum()-total else hi-delta
            valid = draws[((lo <= draws) & (draws <= hi)).all(axis=1)]
            batches.append(valid)
            count += len(valid)
            if count >= n:
                base[:, free] = np.concatenate(batches)[:n]
                return base
        raise ValueError("Insufficient support for interval sampling")
    w = rng.dirichlet(np.ones(k), size=n)
    if regime == "W_uniform":
        return w
    if regime != "W_ordinal" or not 0 <= spec["minimum"] <= 1/k:
        raise ValueError("Invalid weight regime")
    floor = spec["minimum"]
    return floor + (1-k*floor) * np.sort(w, axis=1)[:, ::-1]


def _scale(values):
    x = np.asarray(values, float)
    lo = np.min(np.where(np.isfinite(x), x, np.inf), axis=-1, keepdims=True)
    hi = np.max(np.where(np.isfinite(x), x, -np.inf), axis=-1, keepdims=True)
    return np.divide(100*(x-lo), hi-lo, out=np.full_like(x, 50.), where=np.isfinite(x) & (hi > lo))


def _draw_quantiles(units, prefix, percentiles):
    keys = sorted((int(c.split("_q")[-1]), c) for c in units
                  if c.startswith(prefix+"_q") and c.split("_q")[-1].isdigit())
    if not keys:
        return np.full_like(percentiles, np.nan)
    levels = np.array([k for k, _ in keys])/100
    grid = units[[c for _, c in keys]].to_numpy(float)
    out = np.full_like(percentiles, np.nan)
    for i, row in enumerate(grid):
        valid = np.isfinite(row)
        if valid.any():
            if (np.diff(row[valid]) < -1e-8).any() or (row[valid] < 0).any() or (row[valid] > 100).any():
                raise ValueError(f"Invalid {prefix} quantile grid")
            out[:, i] = np.interp(percentiles[:, i], levels[valid], row[valid])
    return out


def criteria(u, rng, cfg):
    """Phase B already propagated its Copula. Couple the two released marginals by common percentile."""
    p = rng.random((cfg["smaa_samples"], len(u)))
    pci = _draw_quantiles(u, "pci_standard", p)
    pqi = _draw_quantiles(u, "pqi", p)
    fallback = u.input_mode.eq("pci_fallback").to_numpy()
    pqi[:, fallback] = np.nan
    observed = u.pqi_t.mask(fallback).fillna(u.pci_standard_t).to_numpy(float)
    boundary = cfg["pqi_boundary"]
    cond = 100 - 100*np.maximum(0, observed-boundary)/max(observed.max()-boundary, 1e-9)
    age = _scale(np.minimum(1., u.service_age_years / u.highway_grade.map(cfg["design_life_years"])))
    t = u.traffic_lo.to_numpy(float)
    traffic = t + rng.random(p.shape) * (u.traffic_hi.to_numpy(float)-t)
    risk = 100*u.pci_standard_prob_lt90_cdf.to_numpy(float) + np.zeros_like(p)
    divisor = np.ones(len(u))
    for values in (-pqi, np.maximum(0, cfg["risk"]["pci_threshold"]-pci)):
        present = np.isfinite(values[0])
        risk[:, present] += _scale(values)[:, present]
        divisor += present
    return cond, risk/divisor, _scale(traffic), age, u.max_bel_eff.to_numpy(float)*100


def rank_matrix(ranks):
    m, n = ranks.shape
    counts = np.stack([np.bincount(col, minlength=n+1)[1:] for col in ranks.T])
    if not ((counts.sum(axis=0) == m).all() and (counts.sum(axis=1) == m).all()):
        raise ValueError("Rank draws are not complete permutations")
    return counts/m


@dataclass
class RankArchive:
    rankings: pd.DataFrame
    matrices: dict
    pairs: pd.DataFrame

    def primary(self, cfg):
        return self.rankings[self.rankings.weight_regime.eq(cfg["primary_regime"])].set_index(UNIT)


def run_smaa(units, cfg):
    if units.empty or not units[UNIT].is_unique:
        raise ValueError("SMAA requires a nonempty comparison pool and unique IDs")
    rng = np.random.default_rng(cfg["seed"])
    pool = units.sort_values(UNIT).reset_index(drop=True)
    ids = pool[UNIT].to_numpy()
    m, n, k = cfg["smaa_samples"], len(pool), cfg["top_k"]
    factors = criteria(pool, rng, cfg)
    tie = rng.random((m, n))
    tables, matrices, pairs = [], {}, []
    for regime, spec in cfg["weight_regimes"].items():
        w = sample_weights(regime, spec, rng, m)
        scores = sum(w[:, [i]] * factor for i, factor in enumerate(factors))
        if not np.isfinite(scores).all():
            raise ValueError("Missing or non-finite decision criteria")
        # Uniform random ordering within exact ties, shared across weight regimes.
        order = np.lexsort((tie, -scores), axis=1)
        ranks = np.empty((m, n), dtype=np.int32)
        np.put_along_axis(ranks, order, np.arange(1, n+1), axis=1)
        b = rank_matrix(ranks)
        matrices[regime] = pd.DataFrame(b, index=pd.Index(ids, name=UNIT),
                                        columns=[f"rank_{r}" for r in range(1, n+1)])
        top = (ranks <= k).mean(axis=0)
        low, high = cfg["contested_limits"]
        contested = np.flatnonzero((top > low) & (top < high))
        data = dict(segment_id=ids, weight_regime=regime, expected_mri=scores.mean(axis=0),
                    expected_rank=ranks.mean(axis=0), rank_entropy_nats=entr(b).sum(axis=1),
                    max_bel_eff=pool.max_bel_eff, traffic_interval_uncertain=pool.natural_traffic_veh_per_day.isna(),
                    top_k=k, p_top_k=top, stability=np.select([top <= low, top >= high],
                                                            ["DEFER", "STABLE"], "CONTESTED"))
        for name, supported in [("central", ranks == 1), ("top_k", ranks <= k)]:
            count = supported.sum(axis=0)
            data[name+"_draws"] = count
            weights = np.divide(supported.T.astype(float) @ w, count[:, None],
                                out=np.full((n, len(FACTORS)), np.nan), where=count[:, None] > 0)
            data.update({f"{name}_weight_{f}": weights[:, j] for j, f in enumerate(FACTORS)})
        tables.append(pd.DataFrame(data))
        ordered = np.ascontiguousarray(ranks.T)
        for ix, i in enumerate(contested):
            others = contested[ix+1:]
            wins = (ordered[i] < ordered[others]).sum(axis=1)
            pairs.extend((regime, ids[i], ids[j], int(v), m, v/m, (m-v)/m)
                         for j, v in zip(others, wins))
    columns = ["weight_regime", "left_segment_id", "right_segment_id", "left_wins", "samples",
               "p_left_preferred", "p_right_preferred"]
    return RankArchive(pd.concat(tables, ignore_index=True), matrices, pd.DataFrame(pairs, columns=columns))
