"""Sparse section-start formulation shared by the three planning policies."""
from collections import defaultdict
from dataclasses import dataclass
from math import fsum
from typing import Iterable

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

Terms = dict[int, float]
Constraint = tuple[Terms, float, float]


@dataclass(frozen=True, slots=True)
class Offer:
    year: int  # zero-based
    unit: int
    method: str
    variable: float
    setup: float
    start: int  # index of the section-start variable


class SectionModel:
    """One binary x per unit/year/method, with start z = x AND NOT previous x.

    A start implies every unit needed to reach the minimum length. The formulation
    represents arbitrarily long runs without enumerating all pairs of endpoints.
    """

    def __init__(self, units, chains: Iterable, cfg, request, variable_cost):
        self.upper = []
        self.integer = []
        self.rows: list[Constraint] = []
        self.offers: dict[int, Offer] = {}
        self.cost: Terms = {}
        self.safety_cost: Terms = {}
        self.safety: Terms = {}
        self.by_year = defaultdict(list)
        by_unit = defaultdict(dict)
        for year, method, chain in chains:
            spec = cfg["treatments"][method]
            setup = float(spec["setup_yuan"]) if request.include_setup_cost else 0.0
            minimum = float(spec["min_length_m"]) if request.enforce_min_length else 0.0
            protected = any(units[i].safety_recheck for i in chain)
            xs = [self.variable(binary=True) for _ in chain]
            previous_zone = None
            for pos, (i, x) in enumerate(zip(chain, xs)):
                u = units[i]
                by_unit[i][x] = 1
                if pos == 0:
                    z = x
                else:
                    prev = xs[pos-1]
                    z = self.variable()
                    self.rows.extend([
                        ({z: 1, x: -1}, -np.inf, 0),
                        ({z: 1, x: -1, prev: 1}, 0, np.inf),
                        # Explicit same-method seam exclusion, even with zero setup cost.
                        ({z: 1, prev: 1}, -np.inf, 1),
                    ])
                pocket = (u.physical_pocket and u.corridor_length_m is not None
                          and 0 < u.corridor_length_m < minimum)
                length = u.length_m
                j = pos
                while not pocket and length + 1e-7 < minimum:
                    j += 1
                    if j == len(chain):
                        self.upper[z] = 0
                        break
                    self.rows.append(({z: 1, xs[j]: -1}, -np.inf, 0))
                    length += units[chain[j]].length_m
                variable = variable_cost(u, spec, cfg, request)
                self.offers[x] = Offer(year, i, method, variable, setup, z)
                self.cost[x] = variable
                self.cost[z] = self.cost.get(z, 0) + setup
                self.by_year[year].extend([x] if z == x else [x, z])
                if u.safety_recheck:
                    self.safety[x] = 1
                if protected:
                    # Carry the flag in both directions through the entire selected
                    # run. A skipped unit breaks propagation. Charge its setup once.
                    zone = x if u.safety_recheck else self.variable()
                    if zone != x:
                        self.rows.append(({zone: 1, x: -1}, -np.inf, 0))
                    if previous_zone is not None:
                        # Use separate inequalities to handle zone == x at a flag.
                        if previous_zone != prev:
                            self.rows.append(({zone: 1, previous_zone: -1, prev: 1}, -np.inf, 1))
                        if zone != x:
                            self.rows.append(({previous_zone: 1, zone: -1, x: 1}, -np.inf, 1))
                    previous_zone = zone
                    self.safety_cost[zone] = variable
                    if setup:
                        first = self.variable()
                        # first >= zone + z - 1. Only its minimum is needed for a cap.
                        terms = {first: 1, zone: -1}
                        terms[z] = terms.get(z, 0) - 1
                        self.rows.append((terms, -1, np.inf))
                        self.safety_cost[first] = setup
                        self.by_year[year].append(first)
                    if zone != x:
                        self.by_year[year].append(zone)
        if cfg.get("assessment"):
            from .action_paths_v1 import register
            register(self, by_unit, units, cfg, request)
        else:
            self.rows.extend((terms, -np.inf, 1) for terms in by_unit.values() if len(terms) > 1)

    def variable(self, *, binary=False, upper=1.0) -> int:
        self.upper.append(upper)
        self.integer.append(int(binary))
        return len(self.upper) - 1

    def limits(self, total, annual, ratio, *, safety_remaining=None) -> list[Constraint]:
        rows = []
        if total is not None:
            rows.append((self.cost, -np.inf, total))
        if safety_remaining is None and total is not None:
            safety_remaining = total * ratio
        if self.safety_cost and (safety_remaining is not None or not ratio):
            rows.append((self.safety_cost, -np.inf, safety_remaining or 0.0))
        for t, cap in enumerate(annual):
            if cap is None:
                continue
            for terms, limit, global_limit in ((self.cost, cap, total),
                                               (self.safety_cost, cap * ratio, safety_remaining)):
                if global_limit is not None and limit >= global_limit:
                    continue
                subset = {j: terms[j] for j in self.by_year[t] if j in terms}
                if subset:
                    rows.append((subset, -np.inf, limit))
        return rows

    def solve(self, objective: Terms, extra=(), *, infeasible_ok=False, time_limit=None):
        """Minimize a linear objective. Exact tiers never consume a timed-out bound."""
        rows = self.rows + list(extra)
        n = len(self.upper)
        c = np.zeros(n)
        for j, value in objective.items():
            c[j] = value
        ii, jj, values, lower, upper = [], [], [], [], []
        for i, (terms, lo, hi) in enumerate(rows):
            lower.append(lo)
            upper.append(hi)
            for j, value in terms.items():
                ii.append(i)
                jj.append(j)
                values.append(value)
        a = coo_matrix((values, (ii, jj)), shape=(len(rows), n)).tocsc()
        options = {"mip_rel_gap": 0.0}
        if hasattr(self, "deadline"):
            from time import monotonic
            from .action_paths_v1 import SolveLimit
            time_limit = min(self.deadline-monotonic(), time_limit or float("inf"))
            if time_limit <= 0.:
                raise SolveLimit("time_limit")
        if time_limit is not None:
            options.update(time_limit=time_limit, mip_rel_gap=1e-5)
        result = milp(c, integrality=self.integer, bounds=Bounds(0, self.upper),
                      constraints=LinearConstraint(a, lower, upper), options=options)
        if result.status == 1 and result.x is None and time_limit is not None:
            if hasattr(self, "deadline"):
                raise SolveLimit("time_limit_no_incumbent")
            retry_options = {"mip_rel_gap": 1e-2, "time_limit": max(60.0, 2.0 * float(time_limit))}
            result = milp(c, integrality=self.integer, bounds=Bounds(0, self.upper),
                          constraints=LinearConstraint(a, lower, upper), options=retry_options)
        if result.status == 2 and infeasible_ok:
            return None
        if result.x is None or (result.status != 0 and not (result.status == 1 and time_limit)):
            raise RuntimeError(f"Section optimization failed: {result.message}")
        return result

    def preempt(self, limits) -> list[Constraint]:
        """Maximize safety count first, then minimize delay. Lock before discretionary work."""
        if not self.safety:
            return []
        count = len({self.offers[j].unit for j in self.safety})
        max_delay = max(self.offers[j].year for j in self.safety)
        # One more covered unit dominates the sum of all possible timing differences.
        priority = {j: 1 + count * max_delay - self.offers[j].year for j in self.safety}
        result = self.solve({j: -v for j, v in priority.items()}, limits)
        return [(priority, round(-result.fun), np.inf)]

    def prefer(self, result, objective, constraints, preferred, *, time_limit=None):
        """Break ties only on the optimal face of the primary problem."""
        if result.status or result.mip_gap:
            return result
        penalty = {x: 1 for x, o in self.offers.items()
                   if o.method != preferred.get((o.unit, o.year))}
        if not any(result.x[x] > .5 for x in penalty):
            return result
        # Both primary objectives use only binary assignments and their implied
        # binary starts. Compare actual portfolios, independent of solver tolerances.
        def value(solution):
            return fsum(c for j, c in objective.items() if solution.x[j] > .5)

        optimum = value(result)
        locked = [*constraints, (objective, -np.inf, optimum)]
        tie = self.solve(penalty, locked, time_limit=time_limit, infeasible_ok=True)
        if tie is not None and value(tie) <= optimum:
            result.x = tie.x
        return result

    def assignments(self, result):
        chosen = {}
        for x, offer in self.offers.items():
            if result.x[x] > .5:
                cost = offer.variable + offer.setup * round(result.x[offer.start])
                chosen[offer.unit] = (offer.year, offer.method, round(cost, 2))
        return chosen
