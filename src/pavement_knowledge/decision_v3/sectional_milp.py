"""Sectional x/z model, exact forward windows, and two constructible greedy comparisons."""
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from . import LANE, METHOD, UNIT
from .lcca_catalog import LEGACY, OBJECTIVES, SCORE

TOL = 1e-6


@dataclass(frozen=True)
class Plan:
    chosen: frozenset
    starts: frozenset
    spend: float
    gap: float | None


class SectionalMILP:
    """Index i identifies one (unit, method) pair. Variables are [x_0..x_n, z_0..z_n]."""

    def __init__(self, options, mip_rel_gap=1e-5):
        if not 0 <= mip_rel_gap <= 1e-4:
            raise ValueError("Invalid MIP tolerance")
        self.gap = mip_rel_gap
        self.n = n = len(options)
        self.o = options.sort_values([*LANE, "start_m", METHOD]).reset_index(drop=True) if n else options.copy()
        if not n:
            self.feasible = set()
            return
        o = self.o
        geometry = o[["start_m", "end_m", "corridor_length_m", "min_length_m"]]
        if (o.duplicated([UNIT, METHOD]).any() or o[[UNIT, METHOD, *LANE]].isna().any().any()
                or not np.isfinite(geometry).all().all() or (o.end_m <= o.start_m).any()
                or (o.corridor_length_m < o.end_m-o.start_m-TOL).any() or (o.min_length_m < 0).any()):
            raise ValueError("Duplicate option or invalid interval")
        if not np.isfinite(o[[SCORE, "setup_penalty_m2"]]).all().all():
            raise ValueError("Non-finite objective")
        self.ids = o[UNIT].to_numpy()
        self.route = o.route_id.to_numpy()
        self.length = (o.end_m-o.start_m).to_numpy(float)
        self.transition = o.is_transition.to_numpy(bool)
        self.safe = (o.safety_recheck & o.restores_skid & ~o.is_transition).to_numpy(bool)
        self.exempt = (o.pocket_exempt_allowed & o.physical_pocket
                       & (o.corridor_length_m < o.min_length_m-TOL)).to_numpy(bool)
        self.minimum = np.where(self.exempt, 0., o.min_length_m.to_numpy(float))
        self.prev, self.next = {}, {}
        idx = {(s, m): i for i, (s, m) in enumerate(zip(self.ids, o[METHOD]))}
        for i, (pred, method) in enumerate(zip(o.predecessor_id, o[METHOD])):
            if pd.isna(pred) or (pred, method) not in idx:
                continue
            j = idx[pred, method]
            if (j >= i or j in self.next or abs(o.at[j, "end_m"]-o.at[i, "start_m"]) > TOL
                    or any(o.at[j, c] != o.at[i, c] for c in [*LANE, "corridor_id"])):
                raise ValueError("Invalid physical predecessor")
            self.prev[i], self.next[j] = j, i
        self.cost = np.r_[o.var_cost_yuan.to_numpy(float), o.setup_yuan.to_numpy(float)]
        if not np.isfinite(self.cost).all() or np.any(self.cost < 0):
            raise ValueError("Invalid work-zone cost")
        self.values = {name: np.r_[o[name].where(~o.is_transition, 0.).fillna(0.).to_numpy(float), np.zeros(n)]
                       for name in (*OBJECTIVES, LEGACY)}
        self.values["min_cost"] = -self.cost
        self.values[SCORE] = np.r_[o[SCORE].to_numpy(float), -o.setup_penalty_m2.to_numpy(float)]
        self.windows = {}
        self.feasible = set()
        self.packages = set()
        self._constraints()

    def _window(self, i, links):
        if self.transition[i]:
            return ()
        j, length, window = i, 0., []
        while j is not None:
            window.append(j)
            length += self.length[j]
            if length+TOL >= self.minimum[i] and not self.transition[j]:
                return tuple(window)
            j = links.get(j)
        return ()

    def _constraints(self):
        n = self.n
        row, col, data, upper = [], [], [], []

        def limit(terms, rhs):
            for j, v in terms:
                row.append(len(upper))
                col.append(j)
                data.append(v)
            upper.append(rhs)

        for indices in self.o.groupby(UNIT, sort=False).indices.values():
            limit([(i, 1) for i in indices], 1)
        self.ub = np.ones(2*n)
        for i in range(n):
            z = i+n
            p, q = self.prev.get(i), self.next.get(i)
            # z == x_i AND NOT x_p. Exact even with zero setup and a pure benefit objective.
            limit([(i, 1), (z, -1)] + ([(p, -1)] if p is not None else []), 0)
            limit([(z, 1), (i, -1)], 0)
            if p is not None:
                limit([(z, 1), (p, 1)], 1)
            if self.transition[i]:
                # A connector must have the same method on both sides, recursively to real endpoints.
                for j in (p, q):
                    if j is None:
                        self.ub[i] = 0
                    else:
                        limit([(i, 1), (j, -1)], 0)
            window = self._window(i, self.next)
            if not window:
                self.ub[z] = 0  # forbid a short *start*, not a terminal x in a valid earlier window
            else:
                self.windows[i] = window
                for j in window[1:]:
                    limit([(z, 1), (j, -1)], 0)
                self.packages.add(frozenset(window))
            back = self._window(i, self.prev)
            if back:
                self.packages.add(frozenset(back))
        # Keep all positions reachable from a legal start through a candidate endpoint.
        # A missing method on an intermediate unit is a break, never a length exemption.
        for first in range(n):
            if first in self.prev:
                continue
            chain, j = [], first
            while j is not None:
                chain.append(j)
                j = self.next.get(j)
            starts = [k for k, i in enumerate(chain) if i in self.windows]
            if starts:
                last = max(k for k, i in enumerate(chain) if not self.transition[i])
                self.feasible.update(chain[starts[0]:last+1])
        for i in set(range(n))-self.feasible:
            self.ub[i] = 0
        self.base = LinearConstraint(coo_matrix((data, (row, col)), shape=(len(upper), 2*n)).tocsc(),
                                     -np.inf, upper)
        self.route_cost = {r: self.cost * np.tile(self.route == r, 2) for r in sorted(set(self.route))}

    def _plan(self, chosen, budget, route_limit, gap):
        chosen = frozenset(chosen)
        if not chosen:
            return Plan(chosen, frozenset(), 0., gap)
        starts = frozenset(i for i in chosen if self.prev.get(i) not in chosen)
        if len({self.ids[i] for i in chosen}) != len(chosen):
            raise ValueError("Multiple treatments on a unit")
        if any(self.transition[i] and (self.prev.get(i) not in chosen or self.next.get(i) not in chosen)
               for i in chosen):
            raise ValueError("Unanchored transitional work")
        # Audit actual lengths independently from the forward constraints.
        for i in starts:
            j, length = i, 0.
            while j in chosen:
                length += self.length[j]
                j = self.next.get(j)
            if length+TOL < self.minimum[i]:
                raise ValueError("Short non-exempt work zone")
        positions = [*sorted(chosen), *(i+self.n for i in sorted(starts))]
        spend = self.cost[positions].sum()
        if spend > budget+TOL or any(c[positions].sum() > route_limit+TOL for c in self.route_cost.values()):
            raise ValueError("Programme or route budget exceeded")
        return Plan(chosen, starts, float(spend), gap)

    def value(self, plan, objective=SCORE):
        if not plan.chosen:
            return 0.
        weights = self.values[objective]
        return float(weights[sorted(plan.chosen)].sum() + weights[[i+self.n for i in sorted(plan.starts)]].sum())

    def solve(self, budget, *, objective=SCORE, route_limit=None, fixed=(), floors=None, safety=False):
        """Return None only for a certified infeasible epsilon cell."""
        if not 0 <= budget < np.inf or (route_limit is not None and not 0 <= route_limit < np.inf):
            raise ValueError("Invalid budget")
        route_limit = budget if route_limit is None else route_limit
        if not self.n or not self.feasible:
            return None if fixed or any(v > 0 for v in (floors or {}).values()) else self._plan([], budget, route_limit, 0.)
        lo = np.zeros(2*self.n)
        lo[list(fixed)] = 1
        hi = self.ub.copy()
        target = self.values[objective]
        if safety:
            # Cardinality dominates any combination of severity and cost tie-breaks.
            # Charge supporting neighbours and starts in full against the reserve.
            if not self.safe.any() or not budget:
                return self._plan([], budget, route_limit, 0.)
            hi[:self.n][self.o.safety_recheck.to_numpy(bool) & ~self.safe] = 0
            severity = np.clip(1-self.o.sri_t.fillna(100).to_numpy(float)/100, 0, 1)
            target = np.r_[self.safe*(1+severity/(2*self.safe.sum())), np.zeros(self.n)]
            target -= self.cost / (4*budget*self.safe.sum())
        constraints = [self.base, LinearConstraint(self.cost, 0, budget)]
        if route_limit < budget:
            constraints.extend(LinearConstraint(v, 0, route_limit) for v in self.route_cost.values())
        constraints.extend(LinearConstraint(self.values[k], v, np.inf) for k, v in (floors or {}).items() if v > 0)
        result = milp(-target, integrality=1, bounds=Bounds(lo, hi), constraints=constraints,
                      options={"mip_rel_gap": self.gap})
        if result.status == 2 and floors:
            return None
        if not result.success or result.mip_gap > self.gap+1e-9:
            raise RuntimeError(f"Uncertified MILP: {result.message} / gap {result.get('mip_gap')}")
        x, z = np.split(result.x > .5, 2)
        plan = self._plan(np.flatnonzero(x), budget, route_limit, float(result.mip_gap))
        if plan.starts != frozenset(np.flatnonzero(z)) or not set(fixed) <= plan.chosen:
            raise ValueError("Start or pre-emption mismatch")
        for key, value in (floors or {}).items():
            if self.value(plan, key) < value-TOL:
                raise ValueError("Epsilon floor violated")
        return plan

    def selected(self, plan):
        """Return ordered, individually traceable x and z, including exempt zones."""
        out = self.o.loc[sorted(plan.chosen)].copy() if self.n else self.o.copy()
        out["is_start"] = out.index.isin(plan.starts)
        out["section_id"] = [f"W{i:04d}" for i in out.is_start.cumsum()]
        out["length_exempt"] = self.exempt[out.index] if len(out) else False
        out["charged_setup_yuan"] = out.setup_yuan*out.is_start if len(out) else 0.
        return out

    def greedy(self, budget, *, strategy, fixed=(), route_limit=None):
        """Feasible marginal additions. Same x/z charges, mandatory core and lengths as the MILP."""
        route_limit = budget if route_limit is None else route_limit
        plan = self._plan(fixed, budget, route_limit, None)
        if not self.feasible:
            return plan
        if strategy not in ("Corridor-Greedy", "Unit-Greedy"):
            raise ValueError("Unknown greedy policy")
        # Atomic sections in both directions and legal extensions (including an intervening gap).
        packages = set(self.packages)
        for i in self.feasible:
            if self.transition[i]:
                continue
            for links in (self.prev, self.next):
                extension, j = [i], links.get(i)
                while j is not None and self.transition[j]:
                    extension.append(j)
                    j = links.get(j)
                if j is not None:
                    packages.add(frozenset(extension + [j]))
            packages.add(frozenset([i]))
        packages = [tuple(sorted(pkg)) for pkg in packages if pkg <= self.feasible]
        packages.sort()
        values, n = self.values[SCORE], self.n
        while True:
            used = {self.ids[i] for i in plan.chosen}
            best, winner = None, None
            spent = {r: 0. for r in self.route_cost}
            for i in plan.chosen:
                spent[self.route[i]] += self.cost[i] + (self.cost[n+i] if i in plan.starts else 0.)
            for pkg in packages:
                add = [i for i in pkg if i not in plan.chosen]
                if not add or any(self.ids[i] in used for i in add):
                    continue
                merged = plan.chosen.union(add)
                starts = [i for i in add if self.prev.get(i) not in merged]
                if any(i not in self.windows or not merged.issuperset(self.windows[i]) for i in starts):
                    continue
                if any(self.transition[i] and (self.prev.get(i) not in merged or self.next.get(i) not in merged)
                       for i in add):
                    continue
                lost = [self.next[i] for i in add if self.next.get(i) in plan.starts]
                inc = add + [n+i for i in starts]
                dec = [n+i for i in lost]
                cost = sum(self.cost[i] for i in inc) - sum(self.cost[i] for i in dec)
                if plan.spend+cost > budget+TOL or spent[self.route[add[0]]]+cost > route_limit+TOL:
                    continue
                gain = sum(values[i] for i in inc) - sum(values[i] for i in dec)
                if gain <= 0:
                    continue
                density = gain/max(cost, .01)
                if strategy == "Unit-Greedy":
                    # Allocate the actual change in starts across the added units, not one start per unit.
                    setup_delta = (cost-sum(self.cost[i] for i in add))/len(add)
                    penalty_delta = (gain-sum(values[i] for i in add))/len(add)
                    unit = max(((values[i]+penalty_delta) / max(self.cost[i]+setup_delta, .01)
                                for i in add if not self.transition[i]), default=0.)
                    key = (unit, density, gain)
                else:
                    key = (density, gain)
                if best is None or key > best:
                    best, winner = key, merged
            if winner is None:
                return plan
            plan = self._plan(winner, budget, route_limit, None)
