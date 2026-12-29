"""Exact interval path formulation for an uncapped plan with one binding floor.

When there are no caps, a contiguous section has the same price in every year.
For one deficient floor, the best retained gain dominates all other dates of
that same section. A safety section is always served at the earliest date.
For nonnegative retention all other (already satisfied) floors remain satisfied.
Each path partitions each lane into untreated units and nonoverlapping runs.
"""
from dataclasses import dataclass
from math import fsum

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from . import rolling_unified_planner as p


@dataclass
class _Arcs:
    start: np.ndarray
    end: np.ndarray
    price: np.ndarray
    gain: np.ndarray
    method: np.ndarray
    year: np.ndarray

    def take(self, mask):
        return _Arcs(*(x[mask] for x in vars(self).values()))


class _Graph:
    def __init__(self, arcs, n):
        self.a, self.n = arcs, n
        self.incoming = self._order(arcs.end)
        self.outgoing = self._order(n-arcs.start)

    @staticmethod
    def _order(keys):
        order = keys.argsort(kind="stable")
        sorted_keys = keys[order]
        offsets = np.flatnonzero(np.r_[True, sorted_keys[1:] != sorted_keys[:-1], True])
        return order, list(zip(sorted_keys[offsets[:-1]], offsets[:-1], offsets[1:]))

    def distances(self, objective, *, reverse=False, path=False):
        """Shortest paths in station order. Negative arc prices are permitted."""
        order, groups = self.outgoing if reverse else self.incoming
        source = self.n-self.a.end[order] if reverse else self.a.start[order]
        costs = objective[order]
        dist = np.full(self.n+1, np.inf)
        dist[0] = 0.
        pred = np.empty(self.n+1, dtype=np.int64) if path else None
        for j, lo, hi in groups:
            values = dist[source[lo:hi]] + costs[lo:hi]
            pos = values.argmin()
            dist[j] = values[pos]
            if path:
                pred[j] = order[lo+pos]
        if not path:
            return dist[::-1] if reverse else dist
        chosen = []
        j = self.n
        while j:
            arc = pred[j]
            chosen.append(arc)
            j = self.a.start[arc]
        return dist, np.asarray(chosen, dtype=int)

    def best_detour(self, objective, need, incumbent):
        """Price one alternative interval between optimal prefixes and suffixes."""
        a, n = self.a, self.n
        total_cost, total_gain = a.price.copy(), a.gain.copy()
        parents = []
        for reverse, (order, grouped) in enumerate((self.incoming, self.outgoing)):
            source = n-a.end if reverse else a.start
            dist = np.full(n+1, np.inf)
            cash, effect = np.zeros(n+1), np.zeros(n+1)
            pred = np.full(n+1, -1, dtype=int)
            dist[0] = 0.
            for j, lo, hi in grouped:
                choices = order[lo:hi]
                values = dist[source[choices]] + objective[choices]
                pos = values.argmin()
                arc = choices[pos]
                dist[j], pred[j] = values[pos], arc
                cash[j] = cash[source[arc]]+a.price[arc]
                effect[j] = effect[source[arc]]+a.gain[arc]
            parents.append(pred)
            total_cost += cash[source]
            total_gain += effect[source]
            total_cost[~np.isfinite(dist[source])] = np.inf
        total_cost[total_gain < need-1e-7] = np.inf
        j = int(total_cost.argmin())
        if total_cost[j] >= a.price[incumbent].sum()-.001:
            return incumbent
        chosen = [j]
        i = a.start[j]
        while i:
            edge = parents[0][i]
            chosen.append(edge)
            i = a.start[edge]
        i = a.end[j]
        while i != n:
            edge = parents[1][n-i]
            chosen.append(edge)
            i = a.end[edge]
        return np.array(chosen)

    def reduce(self, objective, tolerance=0.):
        """Every path containing arc j costs at least prefix + arc + suffix."""
        forward = self.distances(objective)
        backward = self.distances(objective, reverse=True)
        bound = forward[self.a.start] + objective + backward[self.a.end]
        return _Graph(self.a.take(bound <= forward[-1]+tolerance), self.n)


def _component_gains(units, series, cfg, groups, scores, key, row, method, req):
    """Vectorized form of treated_component_series for the one active constraint."""
    if key is None:
        return np.zeros((1, len(units)))
    group, target, kind = key
    spec = cfg["treatments"][method]
    life = int(spec["life_years"][0 if req.life_case == "lo" else 1])
    alpha = float(spec.get("alpha_m", 1.5))
    profiles = {}
    for j, u in enumerate(units):
        if groups[j] == group and scores[j][target] is not None:
            profiles.setdefault(u.highway_grade, []).append(j)
    gain = np.zeros((target+1, len(units)))
    for grade, indices in profiles.items():
        weights = cfg["pqi_weights"]["asphalt"][grade]
        measured = np.array([scores[j][target] for j in indices])
        lengths = np.array([units[j].length_m for j in indices])
        components = {k: np.array([series[j][k][:target+1] for j in indices], dtype=float)
                      for k in (*weights, "pwi")}
        for year in range(max(0, target-life+1), target+1):
            retention = 1.-((target-year)/life)**alpha
            post_score = np.zeros(len(indices))
            for name, weight in weights.items():
                def projected(k):
                    values = components[k]
                    pre, base = values[:, year], values[:, target]
                    rho = spec["recovery"].get(k, 0.)
                    if not rho:
                        return base
                    post = pre + rho*(100.-pre)
                    if k == "pci":
                        post = np.minimum(np.maximum(pre, spec.get("post_cap_pci", 97.)), post)
                    jump = np.where(np.isfinite(pre), np.clip(post, 0, 100)-pre, 0.)
                    slope = spec.get("post_loss", {}).get(k)
                    if slope is not None:
                        return np.maximum(base, np.minimum(base+jump, post-float(slope)*(target-year)))
                    return np.clip(base + retention*jump, 0, 100)
                value = projected(name)
                if name == "sri" and not np.isfinite(value).all():
                    value = np.where(np.isfinite(value), value, projected("pwi"))
                post_score += weight*value
            if kind == "rate":
                op = np.greater if row.get("score_operator") == ">" else np.greater_equal
                if cfg.get("assessment"):
                    # At the threshold use exactly the scalar projection and decimal comparison used in verification.
                    for pos in np.flatnonzero(np.abs(post_score-row["cutoff"]) < 1e-10):
                        j = indices[pos]
                        after = p.treated_component_series(series[j], year, spec, target+1, req.decay_model,
                                                           req.post_decay_mode, cfg, req.life_case, req.freeze_non_pci)
                        post_score[pos] = p._pqi_at(units[j], after, target, cfg)
                delta = 100.*(op(post_score, row["cutoff"]).astype(int)-op(measured, row["cutoff"]).astype(int))
            else:
                delta = post_score-measured
            gain[year, indices] = lengths*delta
    return gain


def _prefix(values):
    return np.cumsum(np.r_[0., values])


def _arcs(units, order, lengths, natural, cfg, req, groups, scores, key, row):
    """Generate legal same-method intervals. The one-unit skip arc always exists."""
    n = len(order)
    ends, starts = [], []
    offset = 0
    for length in lengths:
        i, j = np.triu_indices(length)
        starts.append(i+offset)
        ends.append(j+offset+1)
        offset += length
    lo, hi = np.concatenate(starts), np.concatenate(ends)
    items = [units[i] for i in order]
    allowed = [set(p._allowed_methods(u, cfg, req)) for u in items]
    metres = _prefix([u.length_m for u in items])
    safety = _prefix([int(u.safety_recheck) for u in items])
    arcs = [_Arcs(np.arange(n), np.arange(1, n+1), np.zeros(n), np.zeros(n),
                  np.full(n, -1), np.zeros(n, dtype=int))]
    schedule_natural, schedule_groups, schedule_scores = [[source[i] for i in order]
                                                           for source in (natural, groups, scores)]
    for m, (method, spec) in enumerate(cfg["treatments"].items()):
        blocked = _prefix([int(method not in options) for options in allowed])
        minimum = spec["min_length_m"] if req.enforce_min_length else 0
        short = _prefix([int(not u.physical_pocket) for u in items])
        pocket = np.array([bool(u.corridor_length_m and 0 < u.corridor_length_m < minimum) for u in items])
        admissible = (blocked[hi] == blocked[lo]) & (
            (metres[hi]-metres[lo]+1e-7 >= minimum) | ((short[hi] == short[lo]) & pocket[lo]))
        start, end = lo[admissible], hi[admissible]
        if not len(start):
            continue
        variable = _prefix([p.unit_variable_cost(u, spec, cfg, req) for u in items])
        price = np.round(variable[end]-variable[start]+(spec["setup_yuan"] if req.include_setup_cost else 0.), 2)
        gains = _component_gains(items, schedule_natural, cfg, schedule_groups, schedule_scores, key, row, method, req)
        sums = np.pad(gains.cumsum(axis=1), ((0, 0), (1, 0)))
        per_year = sums[:, end]-sums[:, start]
        year = per_year.argmax(axis=0)
        protected = safety[end] != safety[start]
        year[protected] = 0
        value = per_year[year, np.arange(len(year))]
        keep = protected | (value > 1e-9)
        if keep.any():
            arcs.append(_Arcs(start[keep], end[keep], price[keep], value[keep],
                              np.full(keep.sum(), m), year[keep]))
    a = _Arcs(*(np.concatenate([getattr(block, k) for block in arcs]) for k in vars(arcs[0])))
    graph = _Graph(a, n)
    if safety[-1]:
        count = (safety[a.end]-safety[a.start])*(a.method >= 0)
        graph = graph.reduce(-count)
    return graph


def _integer_finish(graph, need, incumbent_price):
    """Flow conservation selects a binary path across the retained admissible arcs."""
    a = graph.a
    size, n = len(a.price), graph.n
    j = np.arange(size)
    matrix = coo_matrix((np.r_[np.ones(size), -np.ones(size), a.gain],
                        (np.r_[a.start, a.end, np.full(size, n+1)], np.tile(j, 3))),
                         shape=(n+2, size)).tocsc()
    b = np.zeros(n+2)
    b[0], b[n], b[n+1] = 1., -1., need
    upper = b.copy()
    upper[-1] = np.inf
    result = milp(a.price, integrality=np.ones(size), bounds=Bounds(0., 1.),
                  constraints=LinearConstraint(matrix, b, upper), options={"mip_rel_gap": 0., "time_limit": 35.})
    if result.x is None:
        return None
    chosen = np.flatnonzero(result.x > .5)
    if a.gain[chosen].sum() < need-1e-7 or a.price[chosen].sum() > incumbent_price+.001:
        return None
    # The simple flow path must span every station exactly once after rounding.
    if not np.array_equal(np.bincount(a.start[chosen], minlength=n+1)-np.bincount(a.end[chosen], minlength=n+1), b[:-1]):
        return None
    return chosen, float(result.mip_dual_bound)


def _min_cost(graph, need):
    a = graph.a
    _, cheap = graph.distances(a.price, path=True)
    _, strong = graph.distances(-a.gain, path=True)
    ceiling = float(a.gain[strong].sum())
    if a.gain[cheap].sum() >= need-1e-7:
        return a, cheap, ceiling, float(a.price[cheap].sum())
    if ceiling < need-1e-7:
        cap = graph.reduce(-a.gain, tolerance=1e-7)
        _, solution = cap.distances(cap.a.price, path=True)
        return cap.a, solution, ceiling, None
    # Supporting slopes give a rigorous lower bound without making the
    # independent sections fractional in the delivered solution.
    lower = 0.
    for _ in range(55):
        low, high = a.gain[cheap].sum(), a.gain[strong].sum()
        price, best = a.price[cheap].sum(), a.price[strong].sum()
        slope = max(0., (best-price)/(high-low))
        objective = a.price - slope*a.gain
        distance, trial = graph.distances(objective, path=True)
        lower = max(lower, distance[-1]+slope*need)
        amount = a.gain[trial].sum()
        if abs(amount-low) < 1e-7 or abs(amount-high) < 1e-7:
            break
        if amount >= need-1e-7:
            strong = trial
        else:
            cheap = trial
    strong = graph.best_detour(objective, need, strong)
    cost = float(a.price[strong].sum())
    if cost-lower < .005:
        return a, strong, ceiling, min(cost, lower)
    # Bound relative to this slope (the best earlier dual can only be larger).
    reduced = graph.reduce(objective, tolerance=cost-(distance[-1]+slope*need)+1e-5)
    result = _integer_finish(reduced, need, cost)
    if result is not None:
        chosen, dual = result
        return reduced.a, chosen, ceiling, max(lower, dual)
    return a, strong, ceiling, lower


def optimize(units, eligible, natural, cfg, req, groups, scores, key, row, ceiling):
    if not eligible:
        if row:
            ceiling(row, 0., True)
        return {}, "infeasible" if row else "minimum_verified", 0., 0.
    blocks = p._group_contiguous_runs(units, eligible, dict.fromkeys(eligible, ""), cfg, enforce_min_length=False)
    order = [i for _, indices, _ in blocks for i in indices]
    lengths = [len(indices) for _, indices, _ in blocks]
    graph = _arcs(units, order, lengths, natural, cfg, req, groups, scores, key, row)
    arcs, selected, bound, lower = _min_cost(graph, row["need"] if row else 0.)
    if row:
        ceiling(row, bound, True)
    methods = list(cfg["treatments"])
    assignment = {}
    for j in selected:
        if arcs.method[j] < 0:
            continue
        method = methods[arcs.method[j]]
        for i in order[arcs.start[j]:arcs.end[j]]:
            assignment[i] = int(arcs.year[j]), method, p.unit_variable_cost(units[i], cfg["treatments"][method], cfg, req)
    for t in range(req.horizon_years):
        selected_methods = {i: m for i, (year, m, _) in assignment.items() if t == year}
        runs = p._group_contiguous_runs(units, list(selected_methods), selected_methods, cfg,
                                        enforce_min_length=req.enforce_min_length)
        for method, indices, legal in runs:
            if not legal:
                raise ValueError("反求方案存在未满足最短连续施工长度的单元。")
            if req.include_setup_cost:
                i = indices[0]
                assignment[i] = t, method, round(assignment[i][2]+cfg["treatments"][method]["setup_yuan"], 2)
    if lower is None:
        return assignment, "infeasible", None, None
    bill = fsum(c for _, _, c in assignment.values())
    gap = max(0., bill-lower)
    return assignment, "minimum_verified" if gap < .005 else "feasible_bound", min(bill, lower), gap
