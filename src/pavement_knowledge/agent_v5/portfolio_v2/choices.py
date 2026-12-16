"""A common set of screened alternatives for forecasts, plan candidates and evidence drawers."""
from collections import defaultdict
from dataclasses import replace

import numpy as np

from ..import_fields import label
from ..library_allocation import Offer
from .knowledge import context


def annual_facts(paths, i, h):
    facts = {k: float(a[i,h]) for k,a in paths.components.items() if np.isfinite(a[i,h])}
    if np.isfinite(paths.pqi[i,h]):
        facts["pqi"] = float(paths.pqi[i,h])
    return facts


def traffic(row, origin):
    year = row.get("traffic_year")
    if year is None or year > origin or year < 1900 or int(year) != year:
        return None, None
    flow, heavy = row.get("natural_traffic_veh_per_day"), row.get("heavy_vehicle_veh_per_day")
    if flow is None or not np.isfinite(flow) or flow < 0 or heavy is not None and heavy > flow:
        return None, None
    if heavy is not None and (not np.isfinite(heavy) or heavy < 0):
        heavy = None
    return flow, heavy


class Countermeasures:
    """Reuse decisions only where every predicate, including threshold equality, has the same truth value."""
    def __init__(self, engine, catalog, cfg, policy, graph):
        self.engine, self.catalog, self.policy, self.graph = engine, catalog, policy, graph
        self.regions = set(cfg["epistemic"]["eligible_regions"])
        self.extra = sum(catalog["ancillary_per_m2"].values())
        self.memo = {}
        # Only use bucketed keys for pass/fail, missing fields and pretreatment.
        # The interactive explanation always evaluates actual values and continuous scores.
        thresholds, exact = defaultdict(set), set()
        for rules in engine.rules.values():
            for rule in rules:
                for term in rule["conditions_ast"]["conditions"]:
                    key = term["field"]
                    exact.update(term.get("when", {}))
                    if ref := term.get("value_from"):
                        exact.update((key, ref["field"]))
                    for value in [term.get("value"), *term.get("grade_values", {}).values()]:
                        for v in value if isinstance(value, list) else [value]:
                            if type(v) in (int,float):
                                thresholds[key].add(v)
        from bisect import bisect_left, bisect_right
        self.encode = {k:(lambda v, cut=sorted(values): (bisect_left(cut,v),bisect_right(cut,v)))
                       for k,values in thresholds.items() if k not in exact}

    def decisions(self, unit, facts, rehab=False, detailed=False):
        data = unit.facts | facts
        key = None
        if not detailed and not rehab:
            key = tuple((k,self.encode[k](v) if k in self.encode else v) for k,v in data.items())
            if key in self.memo:
                return self.memo[key]
        current = replace(unit, facts=data)
        if rehab:
            checks = defaultdict(list)
            for rule in self.engine.rehab_review(current):
                checks[rule["treatment_id"]].append(rule)
            results = []
            for tid, items in checks.items():
                missing = sorted({field for item in items for field in item["missing"]})
                failed = sorted({field for item in items for field in item["obstacles"]})
                region = "NEG" if failed else "pending_verification" if missing else "POS_FULL"
                if not failed and not missing and any(x["advisory_deviations"] for x in items):
                    region = "BND_ADVISORY"
                results.append(dict(id=tid, region=region, gaps=missing, codes=[], obstacles=failed, checks=items))
            return results
        results = []
        for decision in self.engine.screen_unit(current):
            item = dict(id=decision.treatment_id, region=decision.region,
                        gaps=decision.min_verification_set, codes=decision.pretreatment_codes)
            if detailed:
                item.update(obstacles=[x["field"] for x in decision.obstacles],
                            deviations=[x["field"] for x in decision.advisory_deviations],
                            belief=decision.Bel_hard, plausibility=decision.Pl_hard)
            results.append(item)
        if key is not None and len(self.memo) < 8192:
            self.memo[key] = results
        return results

    def evaluate(self, unit, facts, rehab=False, detailed=False, load_class=None):
        for decision in self.decisions(unit, facts, rehab, detailed):
            tid = decision["id"]
            node = self.graph[tid]
            spec = self.catalog["treatments"].get(tid)
            limit = self.policy.method_limits.get(tid,{})
            outside = [k for k,v in limit.items() if k not in facts or facts[k] > v]
            if not node["active"] or decision["region"] == "NEG":
                state = "已排除"
            elif load_class and (node["guidance"] or {}).get("fit",{}).get(load_class) == "不适用":
                state = "交通荷载不适用"
            elif decision["region"] not in self.regions:
                state = "待补证"
            elif outside:
                state = "项目条件待核" if any(k not in facts for k in outside) else "项目条件不符"
            elif not spec:
                state = "待补参数"
            elif unit.pavement_type not in spec.get("pavement_types", [unit.pavement_type]):
                state = "路面不匹配"
            elif (set(decision["codes"]) - self.catalog["pretreatments_per_m2"].keys()
                  or decision["region"] == "POS_PRETREAT" and not decision["codes"]):
                state = "预处理待计价"
            else:
                state = "可比选"
            yield decision | dict(state=state, outside=outside)

    def rate(self, decision):
        spec = self.catalog["treatments"][decision["id"]]
        return spec["price_"+self.policy.cost_basis] + self.extra + sum(
            self.catalog["pretreatments_per_m2"][k] for k in decision["codes"])

    def candidate(self, d, row, paths, i, t):
        tid = d["id"]
        effect = paths.effect(i,t,self.catalog["treatments"][tid])
        return Offer(i,t,tid,round(self.rate(d)*row["area_m2"],2),effect,d["region"],d["codes"],d["gaps"])


def component_after(paths, i, t, spec, key="pci"):
    base = paths.components[key][i,1:]
    gain = (100.-base[t])*spec["recovery"][key]
    return np.minimum(100., base + gain*paths.retention(t,spec)).tolist()


def snapshot(offer, paths, catalog):
    spec = catalog["treatments"][offer.method]
    i,t = offer.index,offer.period
    return dict(id=offer.method,name=spec["name"], year=paths.years[t], estimate_yuan=offer.variable,
                setup_yuan=spec["setup_yuan"], unit_price_source=spec["price_source"],
                region=offer.review, pretreatment=offer.pretreatment, gaps=offer.gaps,
                pci_path=component_after(paths,i,t,spec), score_path=(paths.scores[i,1:]+offer.effect).tolist())


def explain(d, node, raw):
    return dict(**d, name=node["name"], context=context(raw,node["guidance"]),
                missing_labels=[label(k) for k in d["gaps"]], obstacle_labels=[label(k) for k in d["obstacles"]])
