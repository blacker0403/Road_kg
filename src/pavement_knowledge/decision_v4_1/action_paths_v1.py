"""Non-overlapping intervention paths, bounded offer generation and committed prefix handling."""
from __future__ import annotations

from collections import defaultdict
from math import fsum, inf
from time import monotonic

import numpy as np


class SolveLimit(RuntimeError):
    """No certificate was obtained. This is never a proof of infeasibility."""


class Timetable(dict):
    """First action for legacy readers, plus a lossless list of unit-year choices."""
    def __init__(self, rows):
        super().__init__()
        self.all = tuple(sorted(rows))
        for i,t,method,cost in self.all:
            self.setdefault(i,(t,method,cost))


def actions(assignment):
    if isinstance(assignment,Timetable):
        return assignment.all
    return tuple(sorted((i,*triple) for i,triple in assignment.items()))


def amount(assignment):
    return round(fsum(row[3] for row in actions(assignment)),2)


def _life(spec,req):
    return int(spec["life_years"][0 if req.life_case=="lo" else 1])


def register(model, by_unit, units, cfg, req):
    """Pack active lifetimes, not entire units. Charge priority once at first service."""
    model.deadline = cfg.get("_deadline",monotonic()+60.)
    model.first_priority = {}
    h = req.horizon_years
    n = sum(bool(units[i].safety_recheck) for i in by_unit)
    repeat = req.post_decay_mode=="nonlinear_retention"
    frozen = cfg.get("_locked")
    matched = set()
    for i, terms in by_unit.items():
        active = defaultdict(dict)
        starts = defaultdict(dict)
        for x in terms:
            offer = model.offers[x]
            t = offer.year
            starts[t][x] = 1.
            life = _life(cfg["treatments"][offer.method],req) if repeat else h
            if life < 1:
                raise ValueError("工法寿命须为正整数。")
            for k in range(t,min(h,t+life)):
                active[k][x] = 1.
            if frozen and t < frozen.count:
                identifying = (units[i].segment_id,t,offer.method)
                if identifying in frozen.choices:
                    matched.add(identifying)
                    model.rows.append(({x:1.},1.,1.))
                else:
                    model.upper[x] = 0.
        seen = set()
        for row in active.values():
            key = tuple(row)
            if len(row)>1 and key not in seen:
                model.rows.append((row,-inf,1.))
                seen.add(key)
        if units[i].safety_recheck and not cfg.get("_indicator_only"):
            previous = None
            for t in range(h):
                # served(t) is the union of served(t-1) and this year's starts.
                z = model.variable()
                aff = {z:1.,**{x:-1. for x in starts[t]}}
                model.rows.append((aff,0.,inf))
                if previous is not None:
                    model.rows.append(({z:1.,previous:-1.},0.,inf))
                    aff = {**aff,previous:-1.}
                model.rows.append((aff,-inf,0.))
                model.first_priority[z] = 1. if t<h-1 else 1.+(n-1)*(h-1)
                previous = z
    if frozen and matched != frozen.choices:
        raise ValueError("锁定的工法或连续施工段在本次范围内不可用。")


def priority_constraints(model, limits, cfg):
    priority = model.first_priority
    if not priority and not cfg.get("_locked"):
        return []
    result = model.solve({j:-v for j,v in priority.items()},limits,infeasible_ok=True)
    if result is None:
        raise ValueError("锁定的年度安排与连片、工法或资金上限冲突。")
    if result.status or (priority and result.fun-result.mip_dual_bound >= .5):
        raise SolveLimit("priority_not_certified")
    return [(priority,round(-result.fun),inf)] if priority else []


def extract(model,result):
    return Timetable((o.unit,o.year,o.method,round(o.variable + o.setup*round(result.x[o.start]),2))
                     for x,o in model.offers.items() if result.x[x]>.5)


def _neighbours(chain, needed, units, minimum, *, whole_span):
    """Add legal end fillers, retaining inter-anchor bridges in the exact pass."""
    if not needed:
        return []
    positions = [i for i,k in enumerate(chain) if k in needed]
    if not positions:
        return []
    def window(a,b):
        left,right = a,b
        total = units[chain[a]].length_m
        while left and total < minimum:
            left -= 1
            total += units[chain[left]].length_m
        total = units[chain[b]].length_m
        while right+1<len(chain) and total<minimum:
            right += 1
            total += units[chain[right]].length_m
        return left,right
    if whole_span:
        a,b = window(positions[0],positions[-1])
        return chain[a:b+1]
    covered = set()
    for pos in positions:
        a,b = window(pos,pos)
        covered.update(chain[a:b+1])
    return [i for i in chain if i in covered]


def generate(units,eligible,natural,cfg,req,groups,scores,floors):
    """Start at contributing cells. Add fillers and bridge columns before claiming optimality.

    Since all unlocked work has positive area cost, the ends of any optimum
    extend past the first or last useful atom only to satisfy minimum length.
    An entire intervening bridge may save a mobilization, so retain it.
    """
    from . import rolling_unified_planner as p
    from .section_frontier import _component_gains
    active = [(k,v) for k,v in floors.items() if v["need"]>1e-7 or req.post_decay_mode!="nonlinear_retention"]
    lookup = {u.segment_id:i for i,u in enumerate(units)}
    frozen = cfg.get("_locked")
    chosen = set(frozen.choices) if frozen else set()
    if frozen and (any(s not in lookup or t<0 or t>=frozen.count for s,t,_ in chosen)
                   or len({(s,t) for s,t,_ in chosen})!=len(chosen)):
        raise ValueError("锁定的工程单元或时间不一致。")
    offers = defaultdict(list)
    for sid,t,m in sorted(chosen):
        i = lookup[sid]
        if i not in eligible or m not in p._allowed_methods(units[i],cfg,req) or natural[i]["pci"][t] is None:
            raise ValueError("锁定单元不再满足工法条件。")
        offers[t,m].append(i)
    future = range(frozen.count if frozen else 0,req.horizon_years)
    protected = {i for i in eligible if units[i].safety_recheck and not cfg.get("_indicator_only")}
    if frozen:
        protected.difference_update(lookup[sid] for sid,_,_ in chosen)
    by_method = defaultdict(list)
    for i in eligible:
        for method in p._allowed_methods(units[i],cfg,req):
            by_method[method].append(i)
    budget = cfg.get("solver_limits",{}).get("offers",48000)
    count = anchors = len(chosen)
    work = []
    for method, indices in by_method.items():
        spec = cfg["treatments"][method]
        minimum = float(spec["min_length_m"]) if req.enforce_min_length else 0.
        useful = {t:set(protected) for t in future}
        if req.post_decay_mode != "nonlinear_retention":
            for t in future:
                useful[t].update(indices)
        else:
            for key,row in active:
                benefit = _component_gains(units,natural,cfg,groups,scores,key,row,method,req)
                for t in future:
                    if t<len(benefit):
                        useful[t].update(np.flatnonzero(benefit[t]>1e-10).tolist())
        for t in future:
            if not useful[t]:
                continue
            possible = [i for i in indices if natural[i]["pci"][t] is not None]
            for _,chain,legal in p._group_contiguous_runs(units,possible,dict.fromkeys(possible,method),cfg,
                                                         enforce_min_length=req.enforce_min_length):
                if not legal or useful[t].isdisjoint(chain):
                    continue
                important = useful[t].intersection(chain)
                full = _neighbours(chain,important,units,minimum,whole_span=True)
                count += len(full)
                anchors += len(important)
                work.append((t,method,full,important,minimum))
                if anchors > budget:
                    raise SolveLimit("offer_limit")
    restricted = count>budget
    materialized = len(chosen)
    for t,m,chain,important,minimum in work:
        columns = _neighbours(chain,important,units,minimum,whole_span=False) if restricted else chain
        materialized += len(columns)
        if materialized > budget:
            raise SolveLimit("offer_limit")
        offers[t,m].extend(columns)
    cfg["_search"].update(anchors=anchors,offers=materialized,with_bridges=count,restricted=restricted,
                          offer_limit=budget,algorithm="lifetime_packing_v1")
    if restricted and protected:
        # With positive budget caps a missing bridge can change the priority optimum.
        if req.total_budget_yuan is not None or any(x is not None for x in req.annual_caps_yuan or ()):
            raise SolveLimit("priority_bridges_exceed_limit")
    return offers


def frontier_safe(units,eligible,cfg,req,active):
    """Check the quadratic interval expansion before allocating the triangle."""
    from . import rolling_unified_planner as p
    if cfg.get("_locked") or cfg.get("_indicator_only") or not req.safety_budget_cap_ratio:
        return False
    if active and any(units[i].safety_recheck for i in eligible):
        if any(active[0][1] >= _life(s,req) for s in cfg["treatments"].values()):
            return False
    blocks = p._group_contiguous_runs(units,eligible,dict.fromkeys(eligible,""),cfg,enforce_min_length=False)
    pairs = sum(len(group)*(len(group)+1)//2 for _,group,_ in blocks)
    limit = cfg.get("solver_limits",{}).get("intervals",1_500_000)
    cfg["_search"].update(interval_pairs=pairs,interval_limit=limit)
    if pairs > limit:
        return False
    cfg["_search"]["algorithm"] = "ordered_interval_path"
    return True


def fits_caps(units, assignment, cfg, req, caps):
    """Independently reprice the assigned sections against annual and whole-period limits."""
    from . import rolling_unified_planner as p
    calendar = defaultdict(dict)
    for i, t, method, price in actions(assignment):
        calendar[t][i] = (method, price)
    ratio = req.safety_budget_cap_ratio
    safety = []
    for t, chosen in calendar.items():
        methods = {i:m for i,(m,_) in chosen.items()}
        costs = {i:bill for i,(_,bill) in chosen.items()}
        protected = p._safety_spend(units,methods,costs,cfg)
        safety.append(protected)
        cap = caps[t]
        if ((cap is not None and (fsum(costs.values()) > cap+1e-7 or protected > cap*ratio+1e-7))
                or not ratio and protected > 0):
            return False
    total = req.total_budget_yuan
    return total is None or (amount(assignment) <= total+1e-7 and fsum(safety) <= total*ratio+1e-7)


def frozen_only(units,cfg,req):
    """A timeout cannot silently discard a commitment; reprice and validate each prefix."""
    from . import rolling_unified_planner as p
    locked = cfg.get("_locked")
    if not locked or not locked.choices:
        return {}
    by_year = defaultdict(dict)
    ids = {u.segment_id:i for i,u in enumerate(units)}
    for sid,t,m in locked.choices:
        if sid not in ids or m not in p._allowed_methods(units[ids[sid]],cfg,req):
            raise ValueError("锁定工程已无法核价。")
        by_year[t][ids[sid]] = m
    rows = []
    for t,methods in sorted(by_year.items()):
        runs = p._group_contiguous_runs(units,list(methods),methods,cfg,enforce_min_length=req.enforce_min_length)
        for m,chain,legal in runs:
            if not legal:
                raise ValueError("锁定工程不符合最小连续长度。")
            spec = cfg["treatments"][m]
            for j,i in enumerate(chain):
                setup = spec["setup_yuan"] if j==0 and req.include_setup_cost else 0.
                rows.append((i,t,m,round(p.unit_variable_cost(units[i],spec,cfg,req)+setup,2)))
    return Timetable(rows)

