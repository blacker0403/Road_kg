"""Budgeted tests. Value each union of fields once and charge shared route starts once."""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from heapq import heappop, heappush
from itertools import combinations
from math import fsum, isfinite, prod

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .deontic_screening import L2_RESERVE


@dataclass(frozen=True)
class Gain:
    delta_U_hard: float
    expected_dual_unlocks: float
    optimistic_dual_unlocks: int
    objective: float


def _survival(paths, target, priors, default):
    """Exact probability of >= target surviving paths. Shared fields share one event."""
    if len(paths) < target:
        return 0.
    if sum(not path for path in paths) >= target:
        return 1.
    field = min(f for path in paths for f in path)
    p = priors.get(field, default)
    yes = [path - {field} for path in paths]
    no = [path for path in paths if field not in path]
    return p * _survival(yes, target, priors, default) + (1-p) * _survival(no, target, priors, default)


def expected_gain(decisions, fields, policy):
    """A negative hard result resolves all U. Success resolves the completed terms only."""
    fields = frozenset(fields)
    priors, p0 = policy["pass_probabilities"], policy["default_pass_probability"]
    target = policy["alternative_target"]
    paths, gains = [], []
    for d in decisions:
        if d.region == "NEG":
            continue
        resolved = [(keys, w) for keys, w in d.hard_terms if fields.issuperset(keys)]
        tested = frozenset(k for keys, _ in resolved for k in keys if k in d.mandatory_missing)
        pass_p = prod(priors.get(k, p0) for k in sorted(tested))
        weight = policy["treatment_weights"].get(d.treatment_id, 1.)
        remaining = fsum(w for keys, w in d.hard_terms if not fields.issuperset(keys))
        if not fields.issuperset(d.l2_missing):
            remaining = max(remaining, L2_RESERVE)
        if resolved:
            gains.append(weight * max(0., d.U_hard - pass_p * remaining))
        if fields.issuperset(d.l2_missing):
            paths.append(tested)
    crosses = sum(d.l2_verified for d in decisions) < target <= len(paths)
    bonus = _survival(paths, target, priors, p0) if crosses else 0.
    delta = fsum(gains)
    return Gain(delta, bonus, int(crosses), delta + policy["dual_l2_bonus"] * bonus)


def _profile(unit, decisions, comparisons):
    checks = tuple((d.treatment_id, d.U_hard, d.hard_terms, tuple(d.l2_missing), d.mandatory_missing)
                   for d in decisions if d.region != "NEG")
    # A package can supply a reviewed comparison directly or just its missing operands.
    gaps = {f for d in decisions for f in d.min_verification_set}
    operands = tuple((k, frozenset((v["field"], v["other"])).difference(unit.facts))
                     for k, v in comparisons.items() if k in gaps)
    return checks, operands


class PackagePlanner:
    """Pair units and decisions by index. No location, method or package names are assumed."""
    def __init__(self, units, matrix, config):
        self.packages, self.policy = config["test_packages"], config["voi"]
        self.units, self.profiles, representatives = {}, {}, {}
        for unit, decisions in zip(units, matrix, strict=True):
            if not unit.candidate:
                continue
            sid = unit.segment_id
            if sid in self.units or len({d.treatment_id for d in decisions}) != len(decisions):
                raise ValueError("Duplicate unit or treatment")
            self.units[sid] = unit
            self.profiles[sid] = key = _profile(unit, decisions, config["derived_comparisons"])
            representatives[key] = decisions
        self.fields = {name: frozenset(pkg["fields"]) for name, pkg in self.packages.items()}
        self.mobile = {name: p["mobilisation_cost_yuan"] for name, p in self.packages.items()}
        self.price = {name: p["unit_cost_yuan"] for name, p in self.packages.items()}
        if (not all(isfinite(x) and x >= 0 for x in [*self.mobile.values(), *self.price.values(),
                self.policy["dual_l2_bonus"], *self.policy["treatment_weights"].values()])
                or not all(0 <= p <= 1 for p in [self.policy["default_pass_probability"],
                                                *self.policy["pass_probabilities"].values()])
                or type(self.policy["alternative_target"]) is not int or self.policy["alternative_target"] < 1):
            raise ValueError("Invalid costs, weights, priors or target")

        @lru_cache(None)
        def value(profile, fields):
            resolved = {k for k, missing in profile[1] if missing <= fields}
            return expected_gain(representatives[profile], fields | resolved, self.policy)

        self.value = value
        self.options = {}
        for profile, group in representatives.items():
            gaps = {f for d in group for f in d.min_verification_set}
            gaps.update(f for _, missing in profile[1] for f in missing)
            packages = sorted(k for k, fields in self.fields.items() if fields & gaps)
            # A dominated superset never improves the optimum, even when mobilisation is free.
            options = {}
            for n in range(1, len(packages)+1):
                for subset in combinations(packages, n):
                    gain = self.value(profile, self.revealed(subset))
                    if gain.objective > 0 and not any(
                            set(s) < set(subset) and g.objective >= gain.objective for s, g in options.items()):
                        options[subset] = gain
            self.options[profile] = options

    def revealed(self, subset):
        return frozenset().union(*(self.fields[k] for k in subset))

    def solve(self, budget):
        """Binary xi[r,g], zeta[u,g] and the convex hull of feasible per-unit bundles.

        sum_S y[u,S] <= 1 and zeta[u,g] = sum_{S containing g} y[u,S].
        Integral zeta forces a single nonempty bundle or the empty choice.
        """
        if not isfinite(budget) or budget < 0:
            raise ValueError("Invalid budget")
        objective, costs, binaries = [], [], []
        rows, cols, data, lower, upper = [], [], [], [], []

        def variable(prize=0., price=0., binary=True):
            objective.append(-prize)
            costs.append(price)
            binaries.append(int(binary))
            return len(objective)-1

        def add(entries, lo, hi):
            for col, coefficient in entries:
                rows.append(len(lower))
                cols.append(col)
                data.append(coefficient)
            lower.append(lo)
            upper.append(hi)

        xi, zeta, members = {}, {}, defaultdict(list)
        for sid, u in self.units.items():
            options = self.options[self.profiles[sid]]
            y = {s: variable(g.objective, binary=False) for s, g in options.items()}
            if not y:
                continue
            add([(j, 1.) for j in y.values()], 0., 1.)
            for g in sorted({k for s in y for k in s}):
                key = u.route_id, g
                if key not in xi:
                    xi[key] = variable(price=self.mobile[g])
                zeta[sid, g] = z = variable(price=self.price[g])
                members[key].append(z)
                add([(z, 1.), (xi[key], -1.)], -np.inf, 0.)
                add([(z, 1.)] + [(j, -1.) for s, j in y.items() if g in s], 0., 0.)
        if not zeta:
            return self._summarize({}, budget, "milp")
        for key, tests in members.items():
            add([(xi[key], 1.)] + [(j, -1.) for j in tests], -np.inf, 0.)
        add(enumerate(costs), 0., budget)
        a = coo_matrix((data, (rows, cols)), shape=(len(lower), len(costs))).tocsc()
        res = milp(objective, integrality=binaries, bounds=Bounds(0, 1),
                   constraints=LinearConstraint(a, lower, upper), options={"mip_rel_gap": 0.})
        if not res.success:
            raise RuntimeError(res.message)
        chosen = defaultdict(set)
        for (sid, g), j in zeta.items():
            if res.x[j] > .5:
                chosen[sid].add(g)
        row, orders = self._summarize(chosen, budget, "milp")
        if (abs(row["objective"] + res.fun) > 1e-6 or
                {key for key, j in xi.items() if res.x[j] > .5} != {
                    (self.units[u].route_id, g) for u, gs in chosen.items() for g in gs}):
            raise RuntimeError("MILP reconstruction mismatch")
        row["mip_gap"] = float(res.mip_gap or 0.)
        return row, orders

    def cost_aware_greedy(self, budget):
        """Reprice each package after shared route starts and overlapping tests."""
        if not isfinite(budget) or budget < 0:
            raise ValueError("Invalid budget")
        chosen, started, spent = defaultdict(set), set(), 0.
        known = dict.fromkeys(self.units, frozenset())
        while True:
            best = None
            for sid, unit in self.units.items():
                profile, fields = self.profiles[sid], known[sid]
                before = self.value(profile, fields).objective
                for g, extra in self.fields.items():
                    if extra <= fields:
                        continue
                    cost = self.price[g] + (0 if (unit.route_id, g) in started else self.mobile[g])
                    if spent + cost > budget:
                        continue
                    gain = self.value(profile, fields | extra).objective - before
                    if gain > 1e-12:
                        bid = (-(gain / cost if cost else np.inf), -gain, sid, g, cost)
                        if best is None or bid < best:
                            best = bid
            if best is None:
                break
            _, _, sid, g, cost = best
            chosen[sid].add(g)
            started.add((self.units[sid].route_id, g))
            known[sid] |= self.fields[g]
            spent += cost
        return self._summarize(chosen, budget, "cost_aware_greedy")

    def greedy(self, budget):
        """Choose the largest unpriced marginal single-field gain; pay actual package costs."""
        if not isfinite(budget) or budget < 0:
            raise ValueError("Invalid budget")
        queue, started, chosen = [], set(), defaultdict(set)
        spent = 0.

        def enqueue(sid):
            known = self.revealed(chosen[sid])
            profile = self.profiles[sid]
            before = self.value(profile, known)
            for field in sorted(self.revealed(self.packages) - known):
                after = self.value(profile, known | {field})
                if after.objective > before.objective:
                    heappush(queue, (before.delta_U_hard - after.delta_U_hard,
                                     before.expected_dual_unlocks - after.expected_dual_unlocks,
                                     field, sid, len(chosen[sid])))

        for sid in self.units:
            enqueue(sid)
        while queue:
            _, _, field, sid, n = heappop(queue)
            if n != len(chosen[sid]):
                continue
            route = self.units[sid].route_id
            cost, g = min((self.price[g] + (0 if (route, g) in started else self.mobile[g]), g)
                          for g in self.packages if field in self.fields[g])
            if spent + cost > budget:
                continue
            chosen[sid].add(g)
            started.add((route, g))
            spent += cost
            enqueue(sid)
        return self._summarize(chosen, budget, "single_field_greedy")

    def _summarize(self, chosen, budget, method):
        orders, gains, mobilised = [], [], set()
        for sid in sorted(chosen):
            if not chosen[sid]:
                continue
            u = self.units[sid]
            gain = self.value(self.profiles[sid], self.revealed(chosen[sid]))
            gains.append(gain)
            for g in sorted(chosen[sid]):
                key = u.route_id, g
                orders.append(dict(budget_yuan=budget, method=method, route_id=u.route_id, segment_id=sid,
                    start_m=u.start_m, end_m=u.end_m, source_record_id=u.source_record_id, package_id=g,
                    fields=sorted(self.fields[g]), method_ref=self.packages[g]["method_ref"],
                    mobilisation_cost_yuan=self.mobile[g] if key not in mobilised else 0,
                    unit_cost_yuan=self.price[g], first_on_route=key not in mobilised,
                    knowledge_kind="research_scenario"))
                mobilised.add(key)
        fixed = fsum(o["mobilisation_cost_yuan"] for o in orders)
        variable = fsum(o["unit_cost_yuan"] for o in orders)
        if fixed + variable > budget + 1e-7:
            raise ValueError("Overspent work order")
        return dict(budget_yuan=budget, method=method, spent_yuan=fixed + variable,
                    mobilisation_yuan=fixed, unit_cost_yuan=variable, mobilisations=len(mobilised),
                    tested_units=len(gains), unit_tests=len(orders),
                    delta_U_hard=fsum(g.delta_U_hard for g in gains),
                    expected_dual_unlocks=fsum(g.expected_dual_unlocks for g in gains),
                    optimistic_dual_unlocks=sum(g.optimistic_dual_unlocks for g in gains),
                    objective=fsum(g.objective for g in gains), mip_gap=None), orders

    def frontier(self, budgets):
        rows, orders = [], []
        for budget in budgets:
            for algorithm in (self.solve, self.cost_aware_greedy, self.greedy):
                row, preview = algorithm(budget)
                rows.append(row)
                orders.extend(preview)
            if rows[-3]["objective"] + 1e-6 < max(r["objective"] for r in rows[-2:]):
                raise RuntimeError("Feasible greedy plan exceeds MILP objective")
        return rows, orders
