"""Rounded, bounded inspection law and a forward-only switching grid filter."""
from dataclasses import dataclass

import duckdb
import numpy as np
import pandas as pd
from scipy.special import ndtr, ndtri, stdtr, stdtrit

from . import CFG, DB, KEYS, ROOT

GRID = np.arange(0., 100.5, .5)


def quality_review():
    with duckdb.connect(str(DB), read_only=True) as conn:
        rows = conn.sql("""
            SELECT source_table_type, count(*) n, count(inspection_date) dated,
                   count(*) - count(DISTINCT (route_id, direction_code, lane_code,
                        start_stake_m, end_stake_m, evaluation_year)) repeated_keys,
                   count(paired_pqi_inspection_id) paired, countif(has_quality_flag) flagged
            FROM inspections WHERE pavement_type='asphalt' AND pci_standard IS NOT NULL
              AND source_table_type IN ('asphalt_PCI','PQI') GROUP BY ALL ORDER BY 1
        """).df()
    hits = []
    for path in sorted((ROOT/"data/standard").rglob("*.md")):
        for i, line in enumerate(path.read_text().splitlines(), 1):
            if any(t in line for t in ("复测", "重复性", "精度", "准确率", "误差", "质量控制", "校准")):
                if any(t in line for t in ("PCI", "路面损坏", "病害", "裂缝")):
                    hits.append(dict(file=path.name, line=i, wording=line.strip()))
    return {"quality_review": rows, "standard_review": pd.DataFrame(hits)}


def anchor(rows):
    """Approximation Cov(D_t,D_{t+1})=0. No positive residual is labeled error."""
    clean = rows[~(rows.same_lane | rows.direction_only | rows.conflict |
                   rows.suspected_routine_patch) & (rows.pci_standard_t < 100) &
                 (rows.target_pci_standard_t1 < 100)].copy()
    clean["delta"] = clean.target_pci_standard_t1 - clean.pci_standard_t
    seq = clean[KEYS+["as_of_year", "after_eval_year", "delta"]]
    chains = seq.merge(seq, left_on=KEYS+["after_eval_year"], right_on=KEYS+["as_of_year"],
                       suffixes=("_a", "_b"), validate="1:1")
    cov = chains.delta_a.cov(chains.delta_b) if len(chains) > 1 else None
    robust = np.median(abs(clean.delta-clean.delta.median()))/.67449/np.sqrt(2) if len(clean) else 0.
    empirical = np.sqrt(max(-cov, 0.)) if cov is not None else None
    if empirical is not None and empirical > 0:
        sigma, source = empirical, "negative_lag1_covariance"
    else:
        sigma, source = (robust, "nonperfect_mad_proxy") if robust > 0 else (1., "unit_scale_assumption")
    return dict(chains=len(chains), lag1_cov=cov, sigma_anchor=empirical,
                sigma=float(sigma), source=source, nonperfect_pairs=len(clean))


@dataclass(frozen=True)
class Observation:
    sigma: float
    family: str = "normal"
    flagged_batches: tuple = ()

    def __post_init__(self):
        if not np.isfinite(self.sigma) or self.sigma <= 0 or self.family not in ("normal", "student"):
            raise ValueError("Invalid observation scale or family")

    def scale(self, rows, suffix):
        if not self.flagged_batches:
            return np.ones(len(rows))
        return np.where(rows["batch_"+suffix].isin(self.flagged_batches), 1.5, 1.)

    def probability(self, y, x, scale=1.):
        # At a true defect-free state the score is structural. Interior readings
        # carry the entire tail into the boundary bins, including rounding.
        sd = self.sigma*scale
        cdf = ndtr if self.family == "normal" else lambda z: stdtr(4, z*np.sqrt(2))
        z = (np.asarray(y)-x)/sd
        h = .005/sd
        prob = cdf(-abs(z)+h)-cdf(-abs(z)-h)
        prob = np.where(y == 100, cdf(-z+h), np.where(y == 0, cdf(z+h), prob))
        return np.where(x == 100, y == 100, prob)

    def read(self, x, rng):
        return self.from_uniform(x, rng.random(x.shape))

    def from_uniform(self, x, u):
        noise = ndtri(u) if self.family == "normal" else stdtrit(4, u)/np.sqrt(2)
        return np.where(x == 100, 100., np.round(np.clip(x+self.sigma*noise, 0, 100), 2))


def initial_mass():
    atom = CFG["perfect_prior"]
    return np.r_[np.full(len(GRID)-1, (1-atom)/(len(GRID)-1)), atom]


def forward_filter(query, history, decay, obs):
    """Grid posterior at a single origin, with no backward pass or future annotation."""
    if query.as_of_year.nunique() != 1 or query.duplicated(KEYS).any():
        raise ValueError("Expected unique units at one origin")
    origin = int(query.as_of_year.iloc[0])
    if origin < decay.cutoff:
        raise ValueError("Model trained after origin")
    past = history.loc[history.after_eval_year <= origin]
    if not (past.as_of_year+1).eq(past.after_eval_year).all():
        raise ValueError("Expected annual transitions")
    pos = pd.MultiIndex.from_frame(query[KEYS])
    prior = initial_mass()
    mass = np.tile(prior, (len(query), 1))
    last = np.full(len(query), -1)
    steps = np.zeros(len(query), int)
    reset_count = np.zeros(len(query), int)
    transition = decay.loss_kernel(GRID)
    spent = set()
    # The cleaned local histories are contiguous. Restart the prior after an unobserved gap.
    def update(idx, values, scale=None):
        if not np.isfinite(values).all() or np.any((values < 0) | (values > 100)):
            raise ValueError("Invalid observed standard PCI")
        if scale is None or not obs.flagged_batches:
            levels, inverse = np.unique(values, return_inverse=True)
            likelihood = obs.probability(levels[:, None], GRID)[inverse]
        else:
            likelihood = obs.probability(values[:, None], GRID, scale[:, None])
        post = mass[idx]*likelihood
        denom = post.sum(axis=1, keepdims=True)
        if (denom <= 0).any():
            raise ArithmeticError("Zero inspection likelihood")
        mass[idx] = post/denom
        steps[idx] += 1

    for year, g in past.groupby("as_of_year", sort=True):
        ids = pos.get_indexer(pd.MultiIndex.from_frame(g[KEYS]))
        g, ids = g.iloc[ids >= 0], ids[ids >= 0]
        if not len(ids):
            continue
        if len(np.unique(ids)) != len(ids):
            raise ValueError("Duplicate history")
        start = last[ids] < year
        mass[ids[start]] = prior
        update(ids[start], g.pci_standard_t.to_numpy()[start], obs.scale(g, "t")[start])
        lane = g.same_lane & ~g.conflict
        if "online_lane_ids" in g:
            # A same-year event overlaps two windows. Open the gate only at the first
            # eligible transition, not twice for a single ambiguous construction date.
            lane = np.zeros(len(g), bool)
            conflict = g.conflict_year.le(year+1).fillna(False).to_numpy(bool)
            for j, events in enumerate(g.online_lane_ids.fillna("")):
                if events and not conflict[j]:
                    candidates = {(ids[j], event) for event in events.split("|")}
                    lane[j] = bool(candidates-spent)
                    spent.update(candidates)
        reset = np.where(g.strict_order, 1., np.where(g.suspected_routine_patch, .8,
                         np.where(lane, .5, 0.)))
        reset_count[ids] += reset > 0
        p = decay.hazard(GRID[None, :], decay.exposure(g)[:, None])
        moving = mass[ids]*p
        propagated = mass[ids]-moving + (transition.T @ moving.T).T
        mass[ids] = propagated*(1-reset[:, None])+reset[:, None]*prior
        update(ids, g.target_pci_standard_t1.to_numpy(), obs.scale(g, "t1"))
        last[ids] = year+1
    cold = np.flatnonzero(last < origin)
    mass[cold] = prior
    update(cold, query.pci_standard_t.to_numpy()[cold])
    return mass, steps, reset_count
