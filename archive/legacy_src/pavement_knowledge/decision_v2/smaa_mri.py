"""SMAA-2 with common criterion draws and independent preference scenarios."""
from itertools import combinations

import numpy as np
import pandas as pd
from scipy.stats import kendalltau, spearmanr
import yaml

from pavement_knowledge.agent.ranking import appendix_d
from . import CFG, META
from .dataset import QUANTILES, REFERENCE, STANDARD

FACTORS = ("cond", "pred_risk", "traffic", "age", "evid")
UNIFIED = "full_5factor_unified"
TIER = "full_5factor_safety_tier"
PURE = "pure_appendix_d_3factor"
SAME = "same_year_traffic_164"


def replay_appendix_d():
    source = STANDARD.read_text()
    anchors = ["应测算分析期内不同的养护资金投入对应的养护预期效益",
               "严重影响结构服役安全或车辆行驶安全的项目", "逐年通过排序法选择",
               "公式 D. 3.2-1:", "公式 D. 3.2-2:", "公式 D. 4.3-1:", "公式 D. 4.3-4:"]
    assert all(s in source for s in anchors)
    replay = appendix_d(yaml.safe_load(REFERENCE.read_text())["example_d4"])
    assert len(replay["results"]) == 10
    for rank, r in enumerate(replay["results"], 1):
        values = [r["id"], *map(float, r["parts"].values())]
        assert "| " + " | ".join(f"{x:g}" for x in values) + f" | {r['table']:.1f} | {rank} |" in source
        assert float(r["from_displayed_parts"]) == r["table"] and r["table_rank"] == rank
    return replay


def sample_weights(regime, rng, m):
    spec = CFG["weight_regimes"][regime]
    if regime == "W_interval":
        lo, hi = np.array([spec["w_" + k] for k in FACTORS]).T
        # Translating the simplex by lo gives constant density on the lower-bounded
        # face. Reject only upper-bound violations, retaining IID accepted draws.
        batches, count = [], 0
        while count < m:
            w = lo + (1 - lo.sum()) * rng.dirichlet(np.ones(5), size=m)
            accepted = w[(w <= hi).all(axis=1)]
            batches.append(accepted)
            count += len(accepted)
        return np.concatenate(batches)[:m]
    w = rng.dirichlet(np.ones(5), size=m)
    if regime == "W_ordinal":
        floor = spec["minimum"]
        return floor + (1 - 5 * floor) * np.sort(w, axis=1)[:, ::-1]
    assert regime == "W_uniform"
    return w


def project_three(w):
    # Preserve ordered preferences on the retained factors in every ablation.
    v = np.zeros_like(w)
    kept = np.sort(w[:, [0, 2, 3]], axis=1)[:, ::-1]
    v[:, [0, 2, 3]] = kept / kept.sum(axis=1, keepdims=True)
    return v


def _scale(x):
    lo = x.min(axis=-1, keepdims=True)
    span = x.max(axis=-1, keepdims=True) - lo
    return np.divide(100 * (x - lo), span, out=np.zeros_like(x, dtype=float), where=span > 0)


def _fixed(pool):
    pqi = pool.observed_pqi.to_numpy()
    cond = np.minimum(100., 100 * (pqi.max() - pqi) / (pqi.max() - CFG["pqi_boundary"]))
    age = np.minimum(1., pool.service_age_years.to_numpy() / CFG["design_life_years"]) * 100
    return cond, _scale(age)


def deterministic_mri(units):
    w = yaml.safe_load(REFERENCE.read_text())["example_d4"]["weights"]
    cond, age = _fixed(units)
    lo, hi = units.traffic_lo.to_numpy(), units.traffic_hi.to_numpy()
    # With fixed pool extrema this is the exact expected traffic score under U[lo,hi].
    assert lo.min() == hi.min() and lo.max() == hi.max()
    traffic = (_scale(lo) + _scale(hi)) / 2
    return (cond*w["pqi"] + traffic*w["aadt"] + age*w["age_ratio"]) / (1 - w["grade"])


def _draws(units, rng, m):
    levels = np.array(QUANTILES) / 100
    # A shared within-unit percentile is an explicit positive-dependence scenario.
    percentiles = rng.random((len(units), m))
    draws = []
    for prefix in ("pqi", "pci_standard"):
        grid = units[[f"{prefix}_q{q:02}" for q in QUANTILES]].to_numpy()
        assert (np.diff(grid, axis=1) >= 0).all()
        draws.append(np.stack([np.interp(p, levels, row) for p, row in zip(percentiles, grid)]).T)
    traffic = rng.uniform(units.traffic_lo, units.traffic_hi, size=(m, len(units)))
    return *draws, traffic


def _criteria(pool, draws):
    pqi, pci, traffic = (x[:, pool.index] for x in draws)
    cond, age = _fixed(pool)
    prob = pool.pci_standard_prob_lt90_cdf.to_numpy()
    risk = (_scale(-pqi) + _scale(np.maximum(0, 90 - pci)) + 100 * prob) / 3
    return cond, risk, _scale(traffic), age, pool.max_pos_l1_bel.to_numpy() * 100


def rank_draws(scores, rng):
    # Uniformly allocate tied places. Each draw remains a permutation.
    order = np.lexsort((rng.random(scores.shape), -scores), axis=1)
    ranks = np.empty(scores.shape, dtype=np.int16)
    np.put_along_axis(ranks, order, np.arange(1, scores.shape[1]+1), axis=1)
    return ranks


def rank_matrix(ranks):
    m, n = ranks.shape
    counts = np.stack([np.bincount(col, minlength=n+1)[1:] for col in ranks.T])
    assert (counts.sum(axis=0) == m).all() and (counts.sum(axis=1) == m).all()
    return counts / m


def _summarize(scores, ranks, w):
    b = rank_matrix(ranks)
    m, n = ranks.shape
    result = dict(expected_mri=scores.mean(axis=0), expected_rank=ranks.mean(axis=0),
                  holistic_acceptability=b @ np.linspace(1, 0, n))
    result["mri_p05"], result["mri_p95"] = np.quantile(scores, [.05, .95], axis=0)
    result["rank_p05"], result["rank_p95"] = np.quantile(ranks, [.05, .95], axis=0, method="inverted_cdf")
    for k in CFG["top_k_list"]:
        p = (ranks <= k).sum(axis=0) / m
        result[f"p_top{k}"] = p
        if k in (50, 100):
            result[f"stability_top{k}"] = np.select(
                [p >= .90, p <= .10], [f"CERTAIN_TOP{k}", f"CERTAIN_DEFER_TOP{k}"], f"CONTESTED_TOP{k}")
    support = (ranks <= 50).astype(float)
    count = support.sum(axis=0)[:, None]
    central = np.divide(support.T @ w, count, out=np.full((n, 5), np.nan), where=count > 0)
    result.update({"central_weight_" + k: central[:, i] for i, k in enumerate(FACTORS)})
    return pd.DataFrame(result)


def run_smaa(units):
    replay = replay_appendix_d()
    m = CFG["smaa_samples"]
    rng = np.random.default_rng(CFG["seed"])
    weights = {r: sample_weights(r, rng, m) for r in CFG["weight_regimes"]}
    draws = _draws(units, rng, m)
    safety = units.safety_recheck
    same = units[units.traffic_year.eq(2025)]
    scopes = {UNIFIED: [units], TIER: [units[safety], units[~safety]], PURE: [units], SAME: [same]}
    summary = dict(metadata=META, samples=m, seed=CFG["seed"], appendix_d_replay_passed=True,
                   appendix_d_rows=len(replay["results"]), stability={}, correlations=[])
    tables = []
    for scope, pools in scopes.items():
        frame = pd.concat(pools).reset_index(drop=True)
        criteria = [_criteria(pool, draws) for pool in pools]
        summary["stability"][scope] = {}
        expected = {}
        for regime, w in weights.items():
            if scope == PURE:
                w = project_three(w)
            scores = np.empty((m, len(frame)))
            ranks = np.empty_like(scores, dtype=np.int16)
            start = 0
            for pool, factors in zip(pools, criteria):
                sl = slice(start, start+len(pool))
                scores[:, sl] = sum(w[:, [i]] * c for i, c in enumerate(factors) if w[:, i].any())
                ranks[:, sl] = start + rank_draws(scores[:, sl], rng)
                start += len(pool)
            s = _summarize(scores, ranks, w)
            expected[regime] = s.expected_rank
            summary["stability"][scope][regime] = {
                f"top{k}": s[f"stability_top{k}"].value_counts().to_dict() for k in (50, 100)}
            tables.append(pd.concat([frame, s], axis=1).assign(scope=scope, weight_regime=regime, **META))
        for a, b in combinations(expected, 2):
            x, y = expected[a], expected[b]
            summary["correlations"].append(dict(scope=scope, a=a, b=b, kendall_tau=kendalltau(x, y).statistic,
                                                spearman_rho=spearmanr(x, y).statistic))
    return pd.concat(tables, ignore_index=True), summary
