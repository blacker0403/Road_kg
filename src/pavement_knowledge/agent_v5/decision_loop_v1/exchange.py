"""Feedback search on a fixed set of screened offers. No new treatment or relaxed constraint."""
from collections import defaultdict
from dataclasses import dataclass

import numpy as np


def objective(strategy, metrics):
    """Smaller tuples are preferable. The order matches the project's lexicographic objectives."""
    if strategy == "quality":
        return (round(metrics["shortfall_km_year"], 7), round(metrics["mean_gap_score_km_year"], 7),
                round(metrics["pv_yuan"], 4))
    field, sign = {"performance": ("score_km_year", -1), "economy": ("pv_yuan", 1),
                   "low_carbon": ("carbon_t", 1), "net_benefit": ("net_benefit_yuan", -1),
                   "service": ("service", -1)}[strategy]
    value = metrics[field]
    return (round(value*sign, 7) if value is not None else float("inf"), round(metrics["pv_yuan"], 4))


def blocks(options, selected):
    """Split each contiguous run into independently buildable blocks; keep its short tail attached."""
    i = 0
    while i < len(selected):
        end = i + 1
        while end < len(selected) and options[selected[end]].previous == selected[end-1]:
            end += 1
        while i < end:
            j = i + options[selected[i]].required
            if j < end:
                length = options[selected[j]].required
                if length is None or j + length > end:
                    j = end
            yield selected[i:j]
            i = j


@dataclass
class Contribution:
    period: int
    cents: int
    pv: float
    rate: np.ndarray
    mean: np.ndarray
    score: float
    carbon: float
    net: float
    service: float


class Exchange:
    """Change the year or treatment on the same units, with exact marginal mobilization fees."""
    def __init__(self, program, floor, required, priority_groups):
        self.p = program
        self.priority_groups = priority_groups
        self.floor, self.required = floor/1000, required
        self.strategy = program.policy.strategy
        self.by_unit = defaultdict(list)
        self.gain, self.mean = {}, {}
        for j, o in enumerate(program.options):
            if o.required:
                self.by_unit[o.offer.index].append(j)
            if o.group not in self.gain:
                periods = range(len(program.caps))
                self.gain[o.group] = np.array([program.credit.get((o.group,t),0.) for t in periods])/1000
                self.mean[o.group] = np.array([program.mean_floor.get((o.group,t),0.) for t in periods])/1000
        self.rates = np.asarray([o.gain for o in program.options])/1000
        self.means = np.asarray([o.offer.effect*program.mean_m[o.offer.index] for o in program.options])/1000
        self.caps = np.rint(np.array(program.caps)*100).astype(np.int64)
        self.total = round(100*program.total) if program.total is not None else sum(self.caps)
        self.zero = Contribution(0, 0, 0., np.zeros(len(self.caps)), np.zeros(len(self.caps)), 0., 0., 0., 0.)

    def alternatives(self, block):
        opts = self.p.options
        indices = [opts[i].offer.index for i in block]
        for start in self.by_unit[indices[0]]:
            if start == block[0] or opts[start].required > len(block) or start+len(block) > len(opts):
                continue
            if all(opts[start+k].previous == start+k-1 and opts[start+k].offer.index == u
                   for k,u in enumerate(indices[1:], 1)):
                yield list(range(start, start+len(block)))
        if self.strategy in ("economy", "low_carbon", "net_benefit"):
            yield []

    def contribution(self, ids, chosen):
        if not ids:
            return self.zero
        p = self.p
        first, end = p.options[ids[0]], ids[-1]+1
        left = first.previous in chosen
        right = end in chosen and p.options[end].previous == end-1
        starts = 1-int(left)-int(right)
        setup = starts*p.setup_pv[ids[0]]
        impacts = [p.impacts[i] for i in ids]
        objective_field = {"low_carbon":"carbon_t", "net_benefit":"net_benefit_yuan", "service":"service"}.get(self.strategy)
        if (objective_field and any(r[objective_field] is None for r in impacts)
                or p.policy.carbon_cap_t is not None and any(r["carbon_t"] is None for r in impacts)):
            return None
        def amount(k):
            return sum(r[k] for r in impacts if r[k] is not None)
        return Contribution(first.period, sum(p.options[i].cents for i in ids)+starts*first.setup,
                            amount("pv_yuan")+setup, self.rates[ids].sum(axis=0), self.means[ids].sum(axis=0),
                            amount("score_km_year"), amount("carbon_t"), amount("net_benefit_yuan")-setup,
                            amount("service"))

    def sweep(self, ids, base, *, spending_cap=None):
        p, opts = self.p, self.p.options
        chosen = set(ids)
        remaining = self.caps-np.rint(np.array(base["annual_spend_yuan"])*100).astype(np.int64)
        ceiling = self.total if spending_cap is None else min(self.total, round(100*spending_cap))
        total = ceiling-round(100*base["spend_yuan"])
        carbon = p.policy.carbon_cap_t
        if carbon is not None:
            carbon -= base["carbon_t"]
        rates = {k:v.copy() for k,v in self.gain.items()}
        means = {k:v.copy() for k,v in self.mean.items()}
        for j in ids:
            g = opts[j].group
            rates[g] -= self.rates[j]
            means[g] -= self.means[j]
        def unmet(a):
            return float(np.maximum(a,0.).sum())
        order = sorted(blocks(opts, ids), key=lambda b: (
            opts[b[0]].group not in self.priority_groups, -unmet(rates[opts[b[0]].group]),
            -unmet(means[opts[b[0]].group]), b[0]))
        current, moves, tested = base, 0, 0

        def improve(block, g, alternatives):
            nonlocal current, moves, tested, total, carbon
            old = self.contribution(block, chosen)
            rate, mean = rates[g], means[g]
            best, move = objective(self.strategy, current), None
            for new in alternatives:
                tested += 1
                candidate = self.contribution(new, chosen)
                if candidate is None:
                    continue
                t = candidate.period
                if (candidate.cents-old.cents > total
                        or old.period != t and remaining[old.period]+old.cents < 0
                        or candidate.cents > remaining[t] + (old.cents if old.period == t else 0)
                        or carbon is not None and candidate.carbon-old.carbon > carbon+1e-8):
                    continue
                nr, nm = rate+old.rate-candidate.rate, mean+old.mean-candidate.mean
                delta = unmet(rate)-unmet(nr)
                trial = dict(shortfall_km_year=current["shortfall_km_year"]-delta,
                             closed_km_year=current["closed_km_year"]+delta,
                             mean_gap_score_km_year=current["mean_gap_score_km_year"]+unmet(nm)-unmet(mean),
                             score_km_year=current["score_km_year"]+candidate.score-old.score,
                             pv_yuan=current["pv_yuan"]+candidate.pv-old.pv)
                if (trial["closed_km_year"]+1e-8 < self.floor or trial["score_km_year"]+1e-8 < self.required
                        or p.policy.enforce_targets and (trial["shortfall_km_year"] > 1e-8
                                                       or trial["mean_gap_score_km_year"] > 1e-8)):
                    continue
                for field, attr in (("carbon_t","carbon"),("net_benefit_yuan","net"),("service","service")):
                    if current[field] is not None:
                        trial[field] = current[field]+getattr(candidate,attr)-getattr(old,attr)
                    else:
                        trial[field] = None
                rank = objective(self.strategy, trial)
                if rank < best:
                    best, move = rank, (new, candidate, nr, nm, trial)
            if move is not None:
                new, candidate, rates[g], means[g], current = move
                remaining[old.period] += old.cents
                remaining[candidate.period] -= candidate.cents
                total += old.cents-candidate.cents
                if carbon is not None:
                    carbon += old.carbon-candidate.carbon
                chosen.difference_update(block)
                chosen.update(new)
                moves += 1
                return True
            return False

        for block in order:
            improve(block, opts[block[0]].group, self.alternatives(block))

        # A cheaper treatment or a year change can make a previously unfunded window feasible.
        # Revisit disjoint reserve windows using today's marginal cost, including both neighbours.
        used = {opts[j].offer.index for j in chosen}
        reserves = (w for w in p.network.windows if used.isdisjoint(w.units))
        def priority(w):
            g = opts[w.start].group
            credit = sum(min(max(0., rates[g][t]), v/1000) for (_, t), v in w.credit)
            benefit = w.service if self.strategy == "service" else w.net if self.strategy == "net_benefit" else w.benefit
            return (g not in self.priority_groups, -credit if self.strategy == "quality" else 0.,
                    -(benefit or 0.)/max(w.pv, .01), w.start)
        inserted = 0
        for w in sorted(reserves, key=priority):
            if not used.isdisjoint(w.units):
                continue
            if improve([], opts[w.start].group, [list(range(w.start, w.end))]):
                inserted += len(w.units)
                used.update(w.units)
        return sorted(chosen), moves, tested, inserted
