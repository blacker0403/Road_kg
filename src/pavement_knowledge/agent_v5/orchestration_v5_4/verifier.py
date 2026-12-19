"""Positive and negative invariants over typed results, independent of conversational wording."""
from collections import Counter, defaultdict
from math import fsum
from operator import eq, ge, gt, le, lt
from decimal import Decimal, ROUND_HALF_UP
from math import isclose

from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span
from ..workspace_manager import records
from .schemas import TurnStatusV5_4

_ABSENT = object()
_OBSERVATION_YEAR_FIELDS = {
    "as_of_year", "evaluation_year", "traffic_year", "reported_year", "source_eval_year",
    "after_eval_year", "review_year", "available_year", "trained_through",
}
_OBSERVATION_YEAR_LISTS = {"observed_years","history_years","series_years","available_years"}


def observation_years(value):
    """Inspect dated evidence only. Forecast target years and design lives are not observations."""
    if isinstance(value,dict):
        for key,item in value.items():
            if key in _OBSERVATION_YEAR_FIELDS | _OBSERVATION_YEAR_LISTS and item is not None:
                values = item if key in _OBSERVATION_YEAR_LISTS else [item]
                if not isinstance(values,list) or any(type(y) not in (int,float) or not float(y).is_integer() for y in values):
                    raise ValueError("无效的观测年份")
                yield from values
            elif isinstance(item,(list,dict)):
                yield from observation_years(item)
    elif isinstance(value,list):
        for row in value:
            yield from observation_years(row)


def verify_assertions(*, before=None, after=None, authorized=None, required_groups=None, actual_groups=None,
                      facts=(), origin=None, observed_years=(), anchors=(), assets_before=None, assets_after=None,
                      expected_units=None, actual_units=None, expected_definitions=None, actual_definitions=None):
    errors = []
    before, after, authorized = before or {}, after or {}, authorized or {}
    if any(after.get(k,_ABSENT) != v for k,v in authorized.items()):
        errors.append("authorized_change")
    if any(before.get(k,_ABSENT) != after.get(k,_ABSENT) for k in (before.keys()|after.keys())-authorized.keys()):
        errors.append("unauthorized_change")
    if required_groups is not None and Counter(required_groups) != Counter(actual_groups or ()):
        errors.append("group_coverage")
    if origin is not None and any(y > origin for y in observed_years if y is not None):
        errors.append("future_leakage")
    if any(not check_span(loc,excerpt) for loc,excerpt in anchors):
        errors.append("anchor")
    if assets_before != assets_after:
        errors.append("asset_drift")
    if expected_units != actual_units:
        errors.append("unit")
    if expected_definitions != actual_definitions:
        errors.append("metric_definition")
    for fact in facts:
        kind = fact.get("knowledge_kind")
        label = "counterfactual" if fact.get("is_counterfactual") else kind
        promoted = fact.get("adoptable") or fact.get("is_observed") or fact.get("is_settlement")
        if kind == "model_prediction" and (fact.get("label") != label or promoted):
            errors.append("prediction_label")
        if kind == "reference_price" and (fact.get("label") != label or promoted):
            errors.append("price_label")
        if fact.get("is_counterfactual") and (promoted or fact.get("adoptable") is not False or fact.get("recommended")
                or fact.get("label") != "counterfactual"):
            errors.append("counterfactual")
    return list(dict.fromkeys(errors))


def _matches(row, condition):
    value, op = row[condition.field], condition.op
    if op in ("is_null", "not_null"):
        return (value is None) == (op == "is_null")
    if value is None:
        return False
    if op == "in":
        return value in condition.value
    return {"eq":eq, "lt":lt, "gt":gt, "gte":ge, "lte":le}[op](value,condition.value)


def _union_length(block, lane):
    spans = defaultdict(list)
    for r in block:
        start, end = r["start_m"], r["end_m"]
        if start is None or end is None or not 0 <= start < end:
            continue
        scope = (r["route_id"],)
        if lane:
            scope += (r["direction_code"],r["lane_code"])
            if None in scope:
                continue
        spans[scope].append((start,end))
    if not spans:
        return None
    length = 0.
    for intervals in spans.values():
        right = 0.
        for start,end in sorted(intervals):
            length += max(0.,end-max(start,right))
            right = max(right,end)
    return length/1000 if lane else length


def _expected(metric, block):
    if metric.op == "count_rows":
        return len(block)
    if metric.op == "count_null":
        return sum(r[metric.field] is None for r in block)
    if metric.op in ("sum_dedup_length_m","sum_lane_km"):
        return _union_length(block,metric.op=="sum_lane_km")
    if metric.op == "weighted_mean":
        pairs = [(r[metric.field],r[metric.weight]) for r in block
                 if r[metric.field] is not None and r[metric.weight] is not None]
        den = fsum(w for _,w in pairs)
        return fsum(v*w for v,w in pairs)/den if den else None
    field = metric.field or "segment_length_m"
    values = [r[field] for r in block if r[field] is not None]
    if not values:
        return None
    return {"sum":fsum,"sum_length_m":fsum,"mean":lambda nums:fsum(nums)/len(nums),
            "min":min,"max":max}[metric.op](values)


def verify_table(rows, query, frame):
    """Independent row selection and interval sweep. Do not reuse SQL expressions or SQL counts."""
    grouped = defaultdict(list)
    for row in records(frame):
        if row["as_of_year"] != query.as_of_year:
            raise ValueError("future_leakage")
        if all(_matches(row, f) for f in query.filters):
            grouped[tuple(row[g] for g in query.group_by)].append(row)
    keys = [tuple(r[g] for g in query.group_by) for r in rows]
    if Counter(grouped.keys()) != Counter(keys):
        raise ValueError("group_coverage")
    missing = count = 0
    observed = Counter()
    for key,row in zip(keys,rows,strict=True):
        block = grouped[key]
        if Counter(row["source_locators"]) != Counter(r["source_locator"] for r in block):
            raise ValueError("row_reconciliation")
        count += len(block)
        observed.update(r["pci_observation_status"] for r in block)
        missing += sum(r["pci_standard_t"] is None for r in block)
        domains = {(r.get("pavement_type"),r.get("pci_domain")) for r in block if r["pci_standard_t"] is not None}
        if "mixed_pci_basis" in row and row["mixed_pci_basis"] != (len(domains)>1):
            raise ValueError("metric_reconciliation:pci_basis")
        for metric in query.metrics:
            incompatible = len(domains)>1 and metric.field=="pci_standard_t" and metric.op!="count_null"
            expected = None if incompatible else _expected(metric,block)
            actual = row[metric.alias]
            if expected is None or actual is None:
                ok = expected is actual
            else:
                ok = isclose(expected,actual,rel_tol=1e-11,abs_tol=1e-8)
            if not ok:
                raise ValueError("metric_reconciliation:" + metric.alias)
    if observed["measured"] != count-missing:
        raise ValueError("pci_observation_status")
    return count,missing,dict(observed)


def verify_budget(before, after, ratio, summary, rows, *, original=None):
    target = (Decimal(str(before["total_yuan"]))*Decimal(str(ratio))).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    errors = verify_assertions(before=before, after=after, authorized={"total_yuan":float(target)})
    if not isclose(summary["total_yuan"],float(target), rel_tol=0, abs_tol=.001):
        errors.append("budget_binding")
    if summary["spend_yuan"] > float(target) + .001:
        errors.append("budget_exceeded")
    if summary["parameters"]["planning"]["annual_yuan"] != before["annual_yuan"]:
        errors.append("annual_caps")
    if any(summary.get(k) != before[k] for k in ("route_id","horizon","metric","strategy","decay_model") if k in before):
        errors.append("scope_binding")
    if original is not None:
        initial = original["parameters"]
        expected = initial | {"planning":initial["planning"] | {"total_yuan":float(target)}}
        if summary["parameters"] != expected:
            errors.append("unauthorized_parameter")
        base = original["candidate_constraints"] | {"base_candidate_id":original["candidate_id"]}
        if summary["candidate_constraints"] != base or summary["origin"] != original["origin"]:
            errors.append("unauthorized_constraint")
    spent = defaultdict(float)
    for r in rows:
        if r.get("allocated_yuan") is not None:
            if r["year"] not in range(summary["origin"]+1,summary["origin"]+1+len(before["annual_yuan"])):
                errors.append("unbound_year")
            spent[r["year"]] += r["allocated_yuan"]
    if not isclose(fsum(spent.values()),summary["spend_yuan"],abs_tol=.01,rel_tol=0):
        errors.append("spend_reconciliation")
    years = {row["year"]:row for row in summary["years"]}
    if len(years)!=len(before["annual_yuan"]) or len(years)!=len(summary["years"]):
        errors.append("annual_coverage")
    for i, cap in enumerate(before["annual_yuan"]):
        year = summary["origin"]+i+1
        # An unspecified cap stays null in the mandate. The solver may spend up to the total
        # in that year, subject to the single cross-year ceiling (library_allocation.allowances).
        effective_cap = float(target) if cap is None else cap
        if (year not in years or years[year]["cap_yuan"]!=effective_cap or
                not isclose(years[year]["spend_yuan"],spent[year],abs_tol=.01,rel_tol=0)):
            errors.append("annual_reconciliation")
        if spent[year] > effective_cap+.01:
            errors.append("annual_cap_exceeded")
    if errors:
        raise ValueError(",".join(errors))


def statuses(items, checkpoint=None):
    delivered = sum(i.delivery_status == "delivered" for i in items)
    useful = any(i.delivery_status in ("delivered","partial") for i in items)
    all_done = bool(items) and delivered == len(items)
    operations = {i.op_status for i in items}
    checks = {i.verify_status for i in items}
    # A completed computation can fail verification. An outstanding decision need not block other deliveries.
    operation = next(iter(operations)) if len(operations) == 1 else "partial" if items else "pending"
    verification = next((s for s in ("failed", "pending", "passed") if s in checks), "not_applicable")
    if verification == "not_applicable" and "paused" in operations:
        verification = "pending"
    return TurnStatusV5_4(
        op_status=operation, verify_status=verification,
        delivery_status="delivered" if all_done else "partial" if useful else "paused_hitl" if any(
                            i.delivery_status=="paused_hitl" for i in items) else "blocked_missing_data" if any(i.delivery_status == "blocked_missing_data" for i in items) else "failed",
        hitl_status=checkpoint.hitl_id if checkpoint else "none")

