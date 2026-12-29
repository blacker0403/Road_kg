"""Event-clustered observational intervention scenarios. No causal treatment claims."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from math import fsum, isfinite
from statistics import median

_COMPONENTS = {"pci": "pci_standard", "rqi": "rqi", "rdi": "rdi", "sri": "sri", "pbi": "pbi"}
VERSION = "intervention_paths_v1"


def _real(value):
    return type(value) in (int, float) and isfinite(value)


def _score(value):
    return _real(value) and 0. <= value <= 100.


def catalog(cfg, basis):
    """Costs and performance evidence are separate. Zero setup may be explicit."""
    output = {}
    for method, spec in cfg["treatments"].items():
        proxy = spec.get("source_kind") == "empirical_v3_2_proxy"
        price, setup = spec.get("price_"+basis), spec.get("setup_yuan")
        priced = _real(price) and price > 0. and _real(setup) and setup >= 0.
        source = spec.get("price_basis", "proxy" if proxy else "reference")
        output[method] = dict(name=spec["name"], priced=priced, price_verified=False, price_basis=source,
                              source_ref=spec.get("source_ref"), source_kind=spec.get("source_kind"),
                              price_yuan_m2=price if priced else None, setup_yuan=setup if _real(setup) else None,
                              life_years=list(spec["life_years"]), life_basis=spec.get("life_basis","proxy" if proxy else "reference"),
                              recovery=dict(spec["recovery"]), post_loss=spec.get("post_loss"),
                              recovery_basis=spec.get("recovery_basis","reference"),
                              minimum_length_m=spec["min_length_m"])
    return output


def _valid(row, origin, retrospective):
    before, event, after = (row.get(k) for k in ("before_eval_year","reported_year","after_eval_year"))
    if (not row.get("can_compute_observational_delta") or row.get("event_status") != "reported"
            or not all(_real(y) for y in (before,event,after)) or not before < event < after <= origin):
        return False
    repeat = row.get("re_maintenance_year")
    if _real(repeat) and repeat <= after:
        return False
    when = row.get("available_year")
    if _real(when):
        return after <= when <= origin
    return retrospective and row.get("available_time_status") == "unknown_retrospective"


def _follow(row, name, origin, retrospective):
    """Use the last strictly post-inspection point before any further repair."""
    post = row["post_"+name]
    end = row.get("re_maintenance_year")
    first = row["after_eval_year"]
    trail = row.get("subsequent_trajectory_json") or []
    if isinstance(trail, str):
        trail = json.loads(trail)
    by_year = defaultdict(set)
    for record in trail:
        year = record.get("year")
        if not _real(year) or not first < year <= origin:
            continue
        if record.get("is_at_or_after_re_maintenance") or (_real(end) and year >= end):
            continue
        known = record.get("available_year")
        if not (year <= known <= origin if _real(known) else retrospective):
            continue
        if _score(value := record.get(name)):
            by_year[year].add(value)
    ok = [y for y,v in by_year.items() if len(v)==1]
    if not ok:
        return None
    year = max(ok)
    return (post - next(iter(by_year[year]))) / (year-first)


def _avg(pairs):
    return fsum(w*x for w,x in pairs)/fsum(w for w,_ in pairs)


def _shrink(values, prior):
    """Leave-one-parent-out squared error chooses shrinkage to the catalogue assumption."""
    n = len(values)
    if n < 2:
        return prior, None
    total = fsum(values)
    def loss(k):
        return fsum(((total-x+k*prior)/(n-1+k)-x)**2 for x in values)
    strength = min((0.,1.,2.,4.,8.,16.,32.,64.), key=loss)
    return (total+strength*prior)/(n+strength), strength


def _component(events, name, prior, origin, retrospective):
    signed, fractions, rates = [], [], []
    count = 0
    for rows in events.values():
        changes, room, losses = [], [], []
        for row in rows:
            pre, post = row.get("pre_"+name), row.get("post_"+name)
            if not _score(pre) or not _score(post):
                continue
            count += 1
            length = row.get("length_m")
            w = length if _real(length) and length>0. else 1.
            changes.append((w,post-pre))
            room.append((w,100.-pre))
            loss = _follow(row,name,origin,retrospective)
            if loss is not None:
                losses.append((w,loss))
        if changes:
            signed.append(_avg(changes))
            if _avg(room)>0:
                fractions.append(min(1.,max(0.,signed[-1]/_avg(room))))
        if losses:
            rates.append(_avg(losses))
    rho, k = _shrink(fractions,prior)
    return dict(pairs=count, events=len(signed), usable_room_events=len(fractions),
                decreased_events=sum(x<0 for x in signed), median_signed_change=median(signed) if signed else None,
                recovery_scenario=rho, prior_weight_events=k, loss_events=len(rates),
                median_annual_loss=median(rates) if rates else None,
                post_loss_scenario=max(0., median(rates)) if len(rates)>=2 else None)


def estimate(records, cfg, origin, *, exclude_route=None, exclude_block=None, retrospective=False):
    """Exclude entire shared events if any constituent belongs to a held unit.

    Source records without availability can only support an explicit diagnostic.
    Subcases weight the within-event change by length. Each event then has one vote.
    """
    records = list(records)
    blocked = {r["event_id"] for r in records
               if (exclude_route is not None and exclude_route in (r.get("route_id"),r.get("route_code")))
               or (exclude_block is not None and r.get("spatial_eval_block_id")==exclude_block)}
    by_method = defaultdict(lambda:defaultdict(list))
    seen = {}
    for row in records:
        key = row.get("case_id")
        if not key or not row.get("event_id"):
            continue
        if key in seen and row != seen[key]:
            raise ValueError("同一养护子案例存在不一致记录。")
        if key in seen or row["event_id"] in blocked or not _valid(row,origin,retrospective):
            continue
        seen[key] = row
        by_method[row["treatment_id"]][row["event_id"]].append(row)
    summary = {}
    for method, spec in cfg["treatments"].items():
        events = by_method[method]
        scores = _component(events,"pqi",0.,origin,retrospective)
        summary[method] = dict(pqi_events=scores["events"], pqi_pairs=scores["pairs"],
                               observed_pqi_change=scores["median_signed_change"],
                               components={key:_component(events,name,float(spec["recovery"].get(key,0.)),origin,retrospective)
                                           for key,name in _COMPONENTS.items()})
    result = dict(version=VERSION,origin=origin,retrospective=retrospective,causal=False,
                  excluded_route=exclude_route,excluded_block=exclude_block,methods=summary,
                  estimand="observed_pre_post_change_with_rework_censoring")
    result["digest"] = sha256(json.dumps(result,allow_nan=False,sort_keys=True).encode()).hexdigest()
    return result


def scenario(cfg, estimates, *, allow_retrospective=False):
    """Return an independent sensitivity catalogue, preserving project overrides."""
    if estimates["retrospective"] and not allow_retrospective:
        raise ValueError("回顾性样本仅供独立敏感性试算。")
    out = deepcopy(cfg)
    for method, values in estimates["methods"].items():
        spec = out["treatments"][method]
        if spec.get("recovery_basis") == "project":
            continue
        for name, stats in values["components"].items():
            if name not in spec["recovery"]:
                continue
            if stats["usable_room_events"] >= 2:
                spec["recovery"][name] = stats["recovery_scenario"]
                spec["recovery_basis"] = "retrospective" if estimates["retrospective"] else "observational"
            if stats["post_loss_scenario"] is not None:
                spec.setdefault("post_loss",{})[name] = stats["post_loss_scenario"]
    out["effect_evidence_digest"] = estimates["digest"]
    return out

