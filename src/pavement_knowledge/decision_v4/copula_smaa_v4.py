"""Five correlated subindices per unit and draw. Competition is global across routes."""
import json

import numpy as np
import pandas as pd
from scipy.special import entr, ndtr, ndtri
from scipy.stats import spearmanr

from pavement_knowledge.decision_v3 import OUT as V3
from pavement_knowledge.decision_v3.smaa_full_archive import (
    FACTORS, _draw_quantiles, _scale, rank_matrix, replay_appendix_d, sample_weights,
)

from . import UNIT
from .upstream_v4_adapter import validate_annual


def replay(cfg):
    result = replay_appendix_d(cfg)
    if json.loads(json.dumps(result)) != json.loads((V3 / "appendix_d_replay.json").read_text()):
        raise ValueError("D.4.4 differs from the frozen replay")
    return result


def gaussian_percentiles(pci_uniform, fit, rng):
    order = fit["matrix_order"]
    cov = np.asarray(fit["correlations"]["global"]["correlation"])
    if (order != ["pci_standard", "rqi", "rdi", "pbi", "sri"] or cov.shape != (len(order), len(order))
            or not np.allclose(cov, cov.T) or not np.allclose(cov.diagonal(), 1)):
        raise ValueError("Invalid global correlation matrix or index order")
    z = rng.standard_normal((*pci_uniform.shape, len(order)))
    z[..., 0] = ndtri(np.clip(pci_uniform, np.finfo(float).tiny, np.nextafter(1., 0.)))
    return ndtr(z @ np.linalg.cholesky(cov).T)


def sample_condition(u, cfg, fit, rng):
    """Keep v3 PCI uniforms and its subsequent traffic, tie and weight streams paired."""
    validate_annual(u)
    p = rng.random((cfg["smaa_samples"], len(u)))
    pci = _draw_quantiles(u, "pci_standard", p)
    pqi = np.full_like(p, np.nan)
    innovations = np.random.default_rng(np.random.SeedSequence(cfg["seed"]).spawn(1)[0])
    full = np.flatnonzero(u.input_mode.eq("full_5"))
    for start in range(0, len(full), 32):
        idx = full[start:start+32]
        part = u.iloc[idx]
        profiles = [cfg["pqi_weights"][r.pavement_type][r.highway_grade] for r in part.itertuples()]
        uniforms = gaussian_percentiles(p[:, idx], fit, innovations)
        aggregate = np.zeros_like(p[:, idx])
        for j, name in enumerate(fit["matrix_order"]):
            values = pci[:, idx] if j == 0 else _draw_quantiles(part, name, uniforms[:, :, j])
            aggregate += values * [profile.get("pci" if j == 0 else name, 0.) for profile in profiles]
        pqi[:, idx] = aggregate
    if not np.isfinite(pci).all() or not np.isfinite(pqi[:, full]).all():
        raise ValueError("Incomplete quantile grid")
    return pci, pqi


def criteria(u, cfg, fit, rng):
    pci, pqi = sample_condition(u, cfg, fit, rng)
    full = u.input_mode.eq("full_5").to_numpy()
    observed = u.pqi_t.where(full).fillna(u.pci_standard_t).to_numpy(float)
    b = cfg["pqi_boundary"]
    cond = 100 - 100*np.maximum(0, observed-b)/max(observed.max()-b, 1e-9)
    age = _scale(np.minimum(1., u.service_age_years / u.highway_grade.map(cfg["design_life_years"])))
    lo = u.traffic_lo.to_numpy(float)
    traffic = lo + rng.random(pci.shape) * (u.traffic_hi.to_numpy(float)-lo)
    # Use the published coherent event probability, never infer it from sparse quantile knots.
    prob = u.joint_any_exceed_prob.where(full, u.pci_standard_prob_lt90_cdf).to_numpy(float)
    risk = 100*prob + _scale(np.maximum(0, cfg["risk"]["pci_threshold"]-pci))
    if full.any():
        risk[:, full] += _scale(-pqi[:, full])
    return cond, risk/(2+full.astype(int)), _scale(traffic), age, 100*u.max_bel_eff.to_numpy(float)


def run_smaa(units, cfg, fit):
    if units.empty or not units[UNIT].is_unique or not units.pavement_type.eq("asphalt").all():
        raise ValueError("Expected distinct asphalt units")
    u = units.sort_values(UNIT).reset_index(drop=True)
    m, n, k = cfg["smaa_samples"], len(u), cfg["top_k"]
    rng = np.random.default_rng(cfg["seed"])
    factors = criteria(u, cfg, fit, rng)
    tie = rng.random((m, n))
    tables, matrices = [], {}
    for regime, spec in cfg["weight_regimes"].items():
        w = sample_weights(regime, spec, rng, m)
        scores = sum(w[:, [j]]*f for j, f in enumerate(factors))
        if not np.isfinite(scores).all():
            raise ValueError("Non-finite SMAA criteria")
        order = np.lexsort((tie, -scores), axis=1)
        ranks = np.empty((m, n), dtype=np.int32)
        np.put_along_axis(ranks, order, np.arange(1, n+1), axis=1)
        b = rank_matrix(ranks)
        matrices[regime] = pd.DataFrame(b, index=pd.Index(u[UNIT]), columns=[f"rank_{j+1}" for j in range(n)])
        top = (ranks <= k).mean(axis=0)
        low, high = cfg["contested_limits"]
        data = dict(segment_id=u[UNIT], weight_regime=regime, expected_mri=scores.mean(axis=0),
                    expected_rank=ranks.mean(axis=0), rank_entropy_nats=entr(b).sum(axis=1),
                    max_bel_eff=u.max_bel_eff, input_mode=u.input_mode, joint_any_exceed_prob=u.joint_any_exceed_prob,
                    pci_standard_prob_lt90_cdf=u.pci_standard_prob_lt90_cdf, top_k=k, p_top_k=top,
                    stability=np.select([top <= low, top >= high], ["DEFER", "STABLE"], "CONTESTED"))
        for name, selected in (("central", ranks == 1), ("top_k", ranks <= k)):
            count = selected.sum(axis=0)
            data[name+"_draws"] = count
            means = np.divide(selected.T.astype(float) @ w, count[:, None],
                              out=np.full((n, len(FACTORS)), np.nan), where=count[:, None] > 0)
            data.update({f"{name}_weight_{f}": means[:, j] for j, f in enumerate(FACTORS)})
        tables.append(pd.DataFrame(data))
    return pd.concat(tables, ignore_index=True), matrices


def compare(rankings, cfg):
    old = pd.read_csv(V3 / "smaa_unit_rankings.csv")
    keys = ["weight_regime", UNIT]
    fields = ["expected_mri", "expected_rank", "rank_entropy_nats", "p_top_k", "stability"]
    paired = rankings.merge(old[keys+fields], on=keys, validate="1:1", suffixes=("", "_v3"))
    if len(paired) != len(old) or len(paired) != len(rankings):
        raise ValueError("Different SMAA comparison populations")
    paired = paired.sort_values(keys)
    for name in fields[:-1]:
        paired["delta_"+name] = paired[name] - paired[name+"_v3"]
    for suffix in ("", "_v3"):
        paired["rank"+suffix] = paired.groupby("weight_regime")["expected_rank"+suffix].rank(method="first").astype(int)
    paired["rank_shift"] = paired["rank"] - paired.rank_v3
    results = {}
    for key, d in paired.groupby("weight_regime"):
        k = cfg["top_k"]
        now, was = d["rank"].le(k), d.rank_v3.le(k)
        overlap = int((now & was).sum())
        results[key] = dict(
            n=len(d), spearman_expected_rank=float(spearmanr(d.expected_rank, d.expected_rank_v3).statistic),
            spearman_expected_mri=float(spearmanr(d.expected_mri, d.expected_mri_v3).statistic),
            top_50_overlap=overlap, top_50_fraction=overlap/k, top_50_jaccard=overlap/(2*k-overlap),
            entered=d.loc[now & ~was, UNIT].tolist(), exited=d.loc[was & ~now, UNIT].tolist(),
            mean_absolute_rank_shift=float(d.rank_shift.abs().mean()), max_absolute_rank_shift=int(d.rank_shift.abs().max()),
            mean_entropy_v3=float(d.rank_entropy_nats_v3.mean()), mean_entropy_v4=float(d.rank_entropy_nats.mean()),
            mean_entropy_delta=float(d.delta_rank_entropy_nats.mean()),
            stability_v3=d.stability_v3.value_counts().to_dict(), stability_v4=d.stability.value_counts().to_dict(),
            stability_changed=int(d.stability.ne(d.stability_v3).sum()),
            stability_transitions=(d.stability_v3+" -> "+d.stability).value_counts().to_dict())
    return paired, dict(samples=cfg["smaa_samples"], seed=cfg["seed"], regimes=results,
                        rank_basis="expected rank ascending, segment_id tie break",
                        comparison="frozen v3 comonotonic vs K4.2 + P3.3 global Gaussian, joint risk and updated evidence",
                        risk="mean of event probability x100, scaled PCI shortfall, scaled negative PQI if available",
                        quantiles="linear interpolation, endpoints held beyond released q05 and q95")
