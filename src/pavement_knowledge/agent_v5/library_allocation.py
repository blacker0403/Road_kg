"""Multi-period selection of mutually exclusive, continuous treatment sections."""
from collections import defaultdict
from dataclasses import dataclass
from itertools import groupby

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix


@dataclass
class Offer:
    index: int
    period: int
    method: str
    variable: float
    effect: np.ndarray
    review: str
    pretreatment: list
    gaps: list


@dataclass
class Section:
    members: list
    cents: int
    gain: np.ndarray
    group: str

    @property
    def period(self):
        return self.members[0].period


@dataclass
class Candidate:
    """One unit in one eligible year/method run. Only a run start pays mobilization."""
    offer: Offer
    cents: int
    setup: int
    gain: np.ndarray
    group: str
    previous: int | None
    required: int | None

    @property
    def period(self):
        return self.offer.period


def sections(offers, rows, catalog, paths):
    """All possible start points, with linear space even for long uninterrupted roads."""
    def key(offer):
        r = rows[offer.index]
        return (offer.period, offer.method, r["route_id"], r.get("direction_key", r["direction_code"]) or "", r["lane_code"] or "",
                r["pavement_type"], r["highway_grade"], r["structure_category"] or "", r.get("management_unit") or "",
                r.get("estimate_level",""))

    ordered = sorted(offers, key=lambda o: (*key(o), rows[o.index]["start_m"], o.index))
    size = 0
    for _, part in groupby(ordered, key=key):
        runs = []
        for item in part:
            if not runs or abs(rows[runs[-1][-1].index]["end_m"] - rows[item.index]["start_m"]) > 1e-6:
                runs.append([])
            runs[-1].append(item)
        for run in runs:
            spec = catalog["treatments"][run[0].method]
            minimum = spec["min_length_m"]
            ends = np.array([rows[o.index]["end_m"] for o in run])
            if ends[-1] - rows[run[0].index]["start_m"] < minimum - 1e-6:
                continue
            for i, o in enumerate(run):
                finish = rows[o.index]["start_m"] + minimum
                last = int(np.searchsorted(ends, finish - 1e-6))
                count = max(1, last-i+1) if last < len(run) else None
                group = paths.groups[o.index]
                cutoff = paths.targets[group]["cutoff"]
                baseline = paths.scores[o.index, 1:]
                gain = ((baseline < cutoff) & (baseline + o.effect >= cutoff)) * paths.length[o.index]
                yield Candidate(o, round(100*o.variable), round(100*spec["setup_yuan"]), gain, group,
                                size-1 if i else None, count)
                size += 1


def _combine(options, chosen):
    """Rebuild physical sections from selected units independently of the MILP setup variables."""
    merged = []
    previous = None
    for j in chosen:
        option = options[j]
        if option.previous is None or option.previous != previous:
            if option.required is None:
                raise ValueError("连续施工段长度不足。")
            merged.append(Section([], option.setup, np.zeros_like(option.gain), option.group))
        section = merged[-1]
        section.members.append(option.offer)
        section.cents += option.cents
        section.gain += option.gain
        previous = j
    return merged


def allowances(params, horizon):
    if horizon == 1:
        return params.budget_yuan, [params.budget_yuan]
    total, years = params.planning.total_yuan, params.planning.annual_yuan
    # With only year caps specified, an unspecified year has no assigned funds.
    if total is None and all(cap is None for cap in years):
        return None, years
    return total, [cap if cap is not None else total or 0. for cap in years]


STRATEGIES = {"quality": "优先达标", "performance": "路况改善优先", "economy": "节约资金",
              "low_carbon": "低碳方案", "net_benefit": "净收益优先", "service": "交通服务优先"}


def _impact(section, rows, catalog, policy, paths):
    """Discount end-of-year cash flows to the base year. Emissions remain physical tonnes."""
    from .quality_targets import CARBON_SOURCE, PUBLISHED_CARBON
    tid, t = section.members[0].method, section.period
    area = sum(rows[o.index]["area_m2"] for o in section.members)
    pv = np.power(1.+policy.discount_rate, -np.arange(1, len(paths.years)+1, dtype=float))
    cost = section.cents/100 * pv[t]
    intensity = PUBLISHED_CARBON.get(tid) if policy.use_published_carbon else None
    source = CARBON_SOURCE if intensity is not None else None
    benefits = user_source = None
    inputs = policy.impacts.get(tid)
    if inputs:
        if inputs.construction_kg_m2 is not None:
            intensity, source = inputs.construction_kg_m2, inputs.source or "项目设置"
        if inputs.annual_user_saving_yuan_m2 is not None and inputs.disruption_yuan_m2 is not None:
            life = catalog["treatments"][tid]["life_years"][0]
            user_source = inputs.source or "项目设置"
            benefits = area*(inputs.annual_user_saving_yuan_m2*pv[t:t+life].sum() - inputs.disruption_yuan_m2*pv[t])
    score = sum(o.effect.sum()*paths.length[o.index]/1000 for o in section.members)
    def exposure(key):
        flows = [rows[o.index].get(key) for o in section.members]
        if None in flows:
            return None
        return 365*sum(f*o.effect.sum()*paths.length[o.index]/1000 for o,f in zip(section.members,flows))
    return dict(pv_yuan=cost, score_km_year=score, area_m2=area, carbon_source=source,
                service=exposure("flow"), heavy_service=exposure("heavy"),
                kg_m2=intensity, carbon_t=area*intensity/1000 if intensity is not None else None,
                user_source=user_source, user_saving_pv_yuan=benefits, net_benefit_yuan=benefits-cost if benefits is not None else None)


class PlanningTimeout(ValueError):
    """The optimizer reached its time limit without proving the requested optimum."""


class Program:
    """One MILP matrix, several objectives. No arbitrary sum of yuan, tonnes and scores."""
    def __init__(self, options, paths, total, caps, policy, impacts):
        self.options, self.paths, self.total, self.caps = options, paths, total, caps
        self.policy, self.impacts = policy, impacts
        self.credit, self.mean_floor = {}, {}
        self.mean_m = paths.mean_lengths()
        self.limited = False
        for row in paths.assessments(paths.scores[:, 1:]):
            goal = row["target_percent"]
            if row["evaluated_units"] < row["units"] or goal is None:
                self.limited = True
            # Missing group requirements must not silently turn into a 100% target.
            deficit = goal/100 * row["evaluated_m"] - row["passed_m"] if goal is not None else 0.
            if row.get("mean_gap"):
                self.mean_floor[row["group"], paths.years.index(row["year"])] = row["mean_gap"]*row["evaluated_m"]
            if deficit > 1e-7:
                self.credit[row["group"], paths.years.index(row["year"])] = deficit
        n, q, a_mean = len(options), len(self.credit), len(self.mean_floor)
        m = q + a_mean
        self.n = n
        self.setup_pv = np.array([o.setup/100/(1+policy.discount_rate)**(o.period+1) for o in options])
        self.network = None
        if n > 1200:
            from .portfolio_v2.network import NetworkSearch
            self.network = NetworkSearch(self)
            return
        upper, a, b, data = [], [], [], []
        indices = defaultdict(list)

        def constraint(pairs, limit):
            for j, amount in pairs:
                a.append(len(upper))
                b.append(j)
                data.append(amount)
            upper.append(limit)

        # x_j selects a unit. z_j = x_j (1 - x_previous) is the start of a
        # contiguous construction section. The inequalities force z to 0/1.
        total_cost = []
        for j, option in enumerate(options):
            prev, start = option.previous, n+j
            indices["unit", option.offer.index].append((j, 1.))
            amount = [(j, option.cents), (start, option.setup)]
            indices["cap", option.period].extend(amount)
            total_cost.extend(amount)
            constraint([(start, 1.), (j, -1.)], 0.)
            if prev is None:
                constraint([(j, 1.), (start, -1.)], 0.)
            else:
                constraint([(j, 1.), (prev, -1.), (start, -1.)], 0.)
                constraint([(start, 1.), (prev, 1.)], 1.)
            # A start must include all following units until the minimum length is reached.
            if option.required is None:
                constraint([(start, 1.)], 0.)
            elif option.required > 1:
                constraint([(start, option.required-1), *((k, -1.) for k in range(j+1, j+option.required))], 0.)
            for t, delta in enumerate(option.offer.effect):
                if delta and (option.group,t) in self.mean_floor:
                    indices["mean",option.group,t].append((j,-delta*self.mean_m[option.offer.index,t]))
            for t, gain in enumerate(option.gain):
                if gain:
                    indices["gain", option.group, t].append((j, -gain))
        for key, values in indices.items():
            if key[0] == "unit" and len(values) > 1:
                constraint(values, 1.)
            elif key[0] == "cap":
                constraint(values, round(100*(caps[key[1]] or 0)))
        # Count only the improvement that fills each group/year's missing mean.
        for j, (g,t) in enumerate(self.mean_floor, 2*n+q):
            constraint([*indices["mean",g,t], (j,1.)], 0.)
        if total is not None:
            constraint(total_cost, round(100*total))
        for j, (g, t) in enumerate(self.credit, 2*n):
            constraint([*indices["gain", g, t], (j, 1.)], 0.)
        if policy.carbon_cap_t is not None:
            constraint(((j, x["carbon_t"]) for j, x in enumerate(impacts) if x["carbon_t"] is not None),
                       policy.carbon_cap_t)
        matrix = coo_matrix((data, (a, b)), shape=(len(upper), 2*n+m)).tocsc()
        self.limits = [LinearConstraint(matrix, ub=upper)]
        self.integer = np.r_[np.ones(n), np.zeros(n+m)]
        self.bounds = np.r_[np.ones(2*n), list(self.credit.values()), list(self.mean_floor.values())]
        self.vectors = dict(credit=np.r_[np.zeros(2*n), np.ones(q), np.zeros(a_mean)],
                            mean_credit=np.r_[np.zeros(2*n+q), np.ones(a_mean)])
        for k in ("pv_yuan", "score_km_year", "carbon_t", "net_benefit_yuan", "service"):
            value = [x[k] if x[k] is not None else 0. for x in impacts]
            sign = {"pv_yuan": 1., "net_benefit_yuan": -1.}.get(k, 0.)
            self.vectors[k] = np.r_[value, sign*self.setup_pv, np.zeros(m)]

    def priority_credit(self, chosen, groups):
        gains = defaultdict(float)
        for j in chosen:
            option = self.options[j]
            if option.group in groups:
                for t, gain in enumerate(option.gain):
                    gains[option.group, t] += gain
        return sum(min(gains[k], v) for k, v in self.credit.items() if k[0] in groups)

    def solve(self, goal, floor=0., improvement=0., *, minimize=False, priority_groups=()):
        """Unknown coefficients make a column unavailable for that objective, never zero-cost."""
        if self.policy.enforce_targets:
            if self.limited:
                return None
            floor = sum(self.credit.values())
        if self.network:
            return self.network.solve(goal, floor, improvement, minimize, priority_groups)
        upper = self.bounds.copy()
        for i, x in enumerate(self.impacts):
            if goal != "credit" and x[goal] is None:
                upper[i] = 0.
            if self.policy.carbon_cap_t is not None and x["carbon_t"] is None:
                upper[i] = 0.
        limits = self.limits.copy()
        if self.policy.enforce_targets and self.mean_floor:
            limits.append(LinearConstraint(self.vectors["mean_credit"], lb=sum(self.mean_floor.values())-1.e-7))
        for name, threshold in (("credit", floor), ("score_km_year", improvement)):
            if threshold > 0:
                limits.append(LinearConstraint(self.vectors[name], lb=threshold-1e-7))
        objective = self.vectors[goal]
        if goal in ("carbon_t", "net_benefit_yuan", "service") and not upper[:self.n].any():
            return None
        def solve_one(c):
            res = milp(c, integrality=self.integer, bounds=Bounds(0., upper), constraints=limits,
                       options=dict(time_limit=30., mip_rel_gap=0.))
            if res.status == 2:
                return None
            if not res.success:
                error = PlanningTimeout if res.status == 1 else ValueError
                raise error("规划求解未完成，未写入项目库。请缩小路线范围后重试。")
            return res.x

        if priority_groups:
            priority = self.vectors["credit"].copy()
            for j, (group, _) in enumerate(self.credit, 2*self.n):
                if group not in priority_groups:
                    priority[j] = 0.
            first = solve_one(-priority)
            if first is None:
                return None
            limits.append(LinearConstraint(priority, lb=float(priority @ first)-1.e-7))
        c = objective if minimize else -objective
        x = solve_one(c)
        if x is None:
            return None
        if goal != "pv_yuan":
            limits.append(LinearConstraint(c, ub=float(c @ x) + 1e-7))
            if goal == "credit" and self.mean_floor and not self.policy.enforce_targets:
                mean = self.vectors["mean_credit"]
                x = solve_one(-mean)
                if x is None:
                    raise ValueError("在已满足的路率改善量下未能复核均值目标。")
                limits.append(LinearConstraint(mean, lb=float(mean @ x)-1.e-7))
            x = solve_one(self.vectors["pv_yuan"])
            if x is None:
                raise ValueError("规划排序复核未通过，未生成未经核验的方案。")
        return np.flatnonzero(x[:self.n] > .5).tolist()

    def summarize(self, chosen):
        seen, spending = set(), [0]*len(self.caps)
        gains, means = defaultdict(float), defaultdict(float)
        previous, starts, remaining = None, [], 0
        for j in chosen:
            s = self.options[j]
            if s.previous is None or s.previous != previous:
                if remaining or s.required is None:
                    raise ValueError("连续施工长度复核未通过。")
                remaining = s.required
                starts.append(j)
                spending[s.period] += s.setup
            remaining = max(0, remaining-1)
            previous = j
            spending[s.period] += s.cents
            for t, gain in enumerate(s.gain):
                gains[s.group, t] += gain
                means[s.group, t] += s.offer.effect[t]*self.mean_m[s.offer.index,t]
            if s.offer.index in seen:
                raise ValueError("规划出现重复计量，未写入项目库。")
            seen.add(s.offer.index)
        if remaining:
            raise ValueError("连续施工长度复核未通过。")
        if (any(c > round((cap or 0)*100) for c, cap in zip(spending, self.caps))
                or self.total is not None and sum(spending) > round(self.total*100)):
            raise ValueError("规划资金复核未通过，未写入项目库。")
        def total(key):
            values = [self.impacts[j][key] for j in chosen]
            if None in values or not values and key in ("net_benefit_yuan", "user_saving_pv_yuan", "service", "heavy_service"):
                return None
            sign = {"pv_yuan": 1., "net_benefit_yuan": -1.}.get(key, 0.)
            return float(sum(values) + sign*self.setup_pv[starts].sum())
        cost, effect, carbon = total("pv_yuan"), total("score_km_year"), total("carbon_t")
        if self.policy.carbon_cap_t is not None and (carbon is None or carbon > self.policy.carbon_cap_t+1e-7):
            raise ValueError("碳排放上限复核未通过，未写入项目库。")
        closed = sum(min(gains[key], amount) for key, amount in self.credit.items())
        mean_shortfall = sum(max(0.,v-means[k]) for k,v in self.mean_floor.items())
        if self.policy.enforce_targets and (closed + 1e-5 < sum(self.credit.values()) or mean_shortfall > 1.e-5):
            raise ValueError("逐年目标复核未通过，未写入项目库。")
        return dict(mean_gap_score_km_year=mean_shortfall/1000, spend_yuan=sum(spending)/100, pv_yuan=cost, score_km_year=effect,
                    closed_km_year=closed/1000, shortfall_km_year=(sum(self.credit.values())-closed)/1000,
                    improvement_per_wan=effect*10000/cost if cost else None, carbon_t=carbon,
                    service=total("service"), heavy_service=total("heavy_service"),
                    net_benefit_yuan=total("net_benefit_yuan"), user_saving_pv_yuan=total("user_saving_pv_yuan"),
                    sections=len(starts), funded_units=len(seen), annual_spend_yuan=[c/100 for c in spending])


def optimize(pool, paths, total, caps, params, rows, catalog, *, review=None):
    """Explore simultaneous quality, benefit, carbon and cost constraints on the same project."""
    policy = params.planning
    def empty(reason, **data):
        return [], {}, dict(solver_status=reason, alternatives=[], strategy=policy.strategy,
                            selected_available=False, **data)

    if total is None and not any(c is not None for c in caps):
        return empty("未设预算，仅列需求与估价", issue="budget_not_set")
    if not pool:
        missing = any(r["evaluated_units"] < r["units"] or r["target_percent"] is None
                      for r in paths.assessments(paths.scores[:, 1:]))
        short = any(r["gap_pp"] or r.get("mean_gap") for r in paths.assessments(paths.scores[:, 1:]))
        if policy.enforce_targets and (missing or short):
            return empty("没有可计价施工段，逐年硬目标无法核实或满足", issue="target_infeasible", infeasible=True)
        return empty("没有满足连续施工与计价条件的施工段", issue="no_eligible_sections")
    options = pool
    impacts = [_impact(Section([o.offer], o.cents, o.gain, o.group), rows, catalog, policy, paths)
               for o in options]
    problem = Program(options, paths, total, caps, policy, impacts)
    missing = {field: sorted({catalog["treatments"][s.offer.method]["name"]
                              for s, x in zip(options, impacts) if x[field] is None})
               for field in ("carbon_t", "net_benefit_yuan")}
    if policy.carbon_cap_t is not None and all(x["carbon_t"] is None for x in impacts):
        return empty("所有候选工法均缺少碳因子，无法核实排放上限", issue="missing_emissions",
                     missing_factors=missing, infeasible=policy.enforce_targets)
    algorithm = "network_search" if problem.network else "multiobjective_milp"
    quality = problem.solve("credit")
    if quality is None:
        reason = "存在覆盖不全或未设目标的分组，无法核实逐年硬目标" if problem.limited else "当前资金与可用工法无法同时满足逐年硬目标"
        if problem.network and not problem.limited:
            return empty("网级搜索未找到同时满足逐年硬目标的组合，尚不能判定无解", algorithm=algorithm,
                         issue="target_unresolved", missing_factors=missing)
        return empty(reason, missing_factors=missing, infeasible=True, issue="target_infeasible", algorithm=algorithm)
    retention = policy.retention_percent/100
    floor = problem.summarize(quality)["closed_km_year"]*1000*retention
    performance = problem.solve("score_km_year", floor)
    if performance is None:
        raise ValueError("无法复核技术目标下的改善量。")
    required = retention * problem.summarize(performance)["score_km_year"]
    solutions = dict(quality=quality, performance=performance,
                     economy=problem.solve("pv_yuan", floor, required, minimize=True),
                     low_carbon=problem.solve("carbon_t", floor, required, minimize=True),
                     net_benefit=problem.solve("net_benefit_yuan", floor, required))
    if any(x["service"] is not None for x in impacts) or policy.strategy == "service":
        solutions["service"] = problem.solve("service", floor, required)
    alternatives = []
    for key, ids in solutions.items():
        entry = dict(strategy=key, name=STRATEGIES[key], available=ids is not None)
        if ids is not None:
            entry.update(problem.summarize(ids))
            if key in ("economy", "low_carbon", "net_benefit", "service") and (
                    entry["score_km_year"] + 1e-5 < required or entry["closed_km_year"]*1000 + 1e-5 < floor):
                raise ValueError("多目标约束复核未通过，未生成方案。")
        else:
            entry["reason"] = ("缺有年份的交通量，或可核算交通量的路段未达到共同改善下限" if key == "service" else
                               "缺少可比工法参数，或未找到满足同一改善下限的组合")
        alternatives.append(entry)
    selected = solutions[policy.strategy]
    if review is not None and selected is not None:
        selected = review.refine(problem, selected, floor, required)
        entry = next(a for a in alternatives if a["strategy"] == policy.strategy)
        entry.update(problem.summarize(selected))
    description = ("缺少相应工法参数或未达到改善下限，未替换为其他方案" if selected is None else
                   "已按资金、技术目标和可用影响因子联合试排" if selected else
                   "当前目标和约束下无新增安排，请比较备选方案或检查输入")
    ids = selected or []
    return (*materialize(options, ids, rows, catalog, policy, paths),
            dict(strategy=policy.strategy, solver_status=description, alternatives=alternatives, algorithm=algorithm,
                 issue="strategy_unavailable" if selected is None else None,
                 missing_factors=missing, minimum_closed_km_year=floor/1000,
                 minimum_improvement=required, selected_available=selected is not None))


def materialize(options, ids, rows, catalog, policy, paths):
    """Apply the same physical section reconstruction and accounting to any verified selection."""
    merged = _combine(options, ids)
    return merged, {id(s): _impact(s, rows, catalog, policy, paths) for s in merged}
