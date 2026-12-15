"""Isolated what-if scheduling on H4 membership. No trial input can enter the live register."""

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from .contracts import Contract, Id
from .economics import amount, number, yuan
from .plan_library import ROUTING
from .portfolio import Window, available
from .ranking import rank_groups
from .scenario import Factor, Money
from .tools import Rejected, digest


class Slot(Window):
    construction_verified: bool | None
    traffic_verified: bool | None


class ExtraWork(Contract):
    work_id: Id
    work: Id
    quantity: float = Field(gt=0, allow_inf_nan=False)
    unit: Id
    rate_yuan: Money | None
    responsible: Id
    recheck: date
    slot: Slot | None


class Pool(Contract):
    pool: Id
    kind: Literal["total", "preventive"]
    budget_yuan: Money | None
    inspection_yuan: Money | None = None
    routine_yuan: Money | None = None
    reserved_yuan: Money | None = None
    committed_net_yuan: Money | None = None
    separate_routine_available_yuan: Money | None = None
    factors: dict[Literal["cost_yuan", "lane_m"], Factor] = Field(min_length=1)

    @model_validator(mode="after")
    def check_purpose(self):
        if self.kind == "total" and self.separate_routine_available_yuan is not None:
            raise ValueError("total already includes routine funding")
        if self.kind == "preventive" and any(v is not None for v in (
                self.inspection_yuan, self.routine_yuan, self.reserved_yuan, self.committed_net_yuan)):
            raise ValueError("use a net preventive allocation")
        return self


class TrialLine(Contract):
    project_id: Id
    method: Id
    pool: Id
    priority: Literal["priority", "normal"] | None
    threshold_confirmed: bool | None
    prior: Literal["new", "carry", "completed", "cancelled", "unknown"]
    cost_yuan: Money | None  # total including prework, traffic control and non-duplicated charges
    quantity_km: float | None = Field(gt=0, allow_inf_nan=False)
    slots: tuple[Slot, ...]
    survey: dict[Id, Id]
    finding: Literal["new_measurement", "cause", "method", "price", "quantity", "budget", "window", "unchanged"] | None
    enhancement: ExtraWork | None


class AnnualTrial(Contract):
    plan_id: Id
    source: Id
    year: int
    basis: Id
    previous_review: Id | None
    pools: tuple[Pool, ...] = Field(min_length=1)
    items: tuple[TrialLine, ...] = Field(min_length=1)


def slot_issues(slot, occupied, year):
    if slot is None:
        return ["construction:missing", "traffic:missing", "environment:missing"]
    if slot.start.year != year or slot.end > date(year+1, 1, 1):
        raise Rejected("slot_outside_year")
    gaps = []
    for key, value in (("construction", slot.construction_verified), ("traffic", slot.traffic_verified),
                       ("environment", slot.permits_verified)):
        if value is not True:
            gaps.append(key + (":conflict" if value is False else ":missing"))
    for pid, other in occupied:
        if slot.start < other.end and other.start < slot.end:
            if slot.crew == other.crew:
                gaps.append("construction:crew:" + pid)
            if slot.diversion == other.diversion:
                gaps.append("traffic:diversion:" + pid)
    return gaps


def simulate(trial, snapshot):
    """Consider pools in submitted order, priorities then MRI within each. Preserve every skipped item."""
    t = AnnualTrial.model_validate(trial)
    if t.plan_id != snapshot["plan_id"] or t.year != snapshot["years"][0]:
        raise Rejected("trial_version_or_year_mismatch")
    items = {i.project_id: i for i in t.items}
    pools = {p.pool: p for p in t.pools}
    if (len(pools) != len(t.pools) or len(items) != len(t.items)
            or set(pools) != {i.pool for i in t.items}):
        raise Rejected("duplicate_or_missing_trial_binding")
    projects = {p["project_id"]: p for p in snapshot["projects"]}
    ranking, ledgers, owners, work_ids = [], {}, {}, set()
    for i in t.items:
        p = projects.get(i.project_id)
        if (not p or p["status"] != "candidate" or i.method not in p["methods"]
                or p["proposed_year"] not in (None, t.year) or p["proposed_method"] not in (None, i.method)
                or (p.get("carry_from") is not None and i.prior != "carry")):
            raise Rejected("trial_outside_h4_draft")
        if owners.setdefault(i.pool, p["owner"]) != p["owner"]:
            raise Rejected("trial_cross_owner_pool")
        if i.quantity_km is not None and number(i.quantity_km)*1000 > number(p["lane_m"]):
            raise Rejected("trial_quantity_outside_scope")
        if i.prior in ("completed", "cancelled") and i.threshold_confirmed:
            raise Rejected("inconsistent_previous_status")
        if set(i.survey) - snapshot["survey"].keys():
            raise Rejected("unknown_survey_item")
        if i.enhancement:
            if i.enhancement.work_id in work_ids or i.enhancement.recheck.year != t.year:
                raise Rejected("duplicate_or_mistimed_work")
            work_ids.add(i.enhancement.work_id)
        for slot in i.slots:
            slot_issues(slot, [], t.year)
        if i.prior not in ("completed", "cancelled"):
            ranking.append(dict(project_id=i.project_id, year=t.year, pool=i.pool, priority=i.priority,
                                factors=dict(cost_yuan=i.cost_yuan, lane_m=p["lane_m"])))
    policies = {}
    for k, pool in pools.items():
        policies[t.year, k] = dict(evidence=t.source, factors={n: f.model_dump() for n, f in pool.factors.items()})
        balance = available(pool.kind, pool.budget_yuan, inspection=pool.inspection_yuan,
                            routine=pool.routine_yuan, reserved=pool.reserved_yuan, committed_net=pool.committed_net_yuan)
        ledgers[k] = dict(kind=pool.kind, funding=pool.model_dump(exclude={"pool","kind","factors"}),
                          available_yuan=None if balance is None else yuan(balance),
                          engineering_yuan="0.00", enhanced_yuan="0.00", gaps=[])
    ranked = rank_groups(ranking, policies)
    occupied, lines, extras = [], {}, []
    for key, pool in pools.items():
        account = ledgers[key]
        group = ranked.get((t.year, key), {"projects": {}, "gaps": []})
        account["ranking"] = group
        # The only candidate needs no relative order. Ties require explicit human resolution.
        def order(i):
            return group["projects"].get(i.project_id, {}).get("rank") or 0

        for item in sorted((i for i in t.items if i.pool == key), key=order):
            pid = item.project_id
            gaps, attempts = [], []
            row = lines[pid] = dict(pool=key, prior=item.prior, status="pending", gaps=gaps, attempts=attempts,
                                    method=item.method, cost_yuan=item.cost_yuan, quantity_km=item.quantity_km,
                                    needs=projects[pid]["need_ids"], route_id=projects[pid]["route_id"],
                                    survey=item.survey, finding=item.finding,
                                    next_role="A4", selected_slot=None, released=False)
            if not t.previous_review or item.prior == "unknown":
                gaps.append("previous_execution_missing")
            if item.prior in ("completed", "cancelled"):
                row["status"] = "prior_closed" if not gaps else "pending"
                continue
            if item.threshold_confirmed is not True:
                gaps.append("threshold_unconfirmed")
            if item.cost_yuan is None or item.quantity_km is None:
                gaps.append("quantity_or_price_missing")
            if item.priority is None or (len(group["projects"]) > 1 and group["gaps"]):
                gaps.append("ranking_pending")
            if group["projects"][pid]["tied"]:
                gaps.append("tie_review")
            if account["available_yuan"] is None:
                gaps.append("funding:missing")
            elif (item.cost_yuan is not None and number(account["engineering_yuan"])+amount(item.cost_yuan)
                  > number(account["available_yuan"])):
                gaps.append("funding:shortfall")
            changes = set(projects[pid].get("pending_findings", []))
            if item.finding and ROUTING[item.finding] != "A4":
                changes.add(item.finding)
            if changes:
                row["next_role"] = min(ROUTING[k] for k in changes)
                gaps.extend("repeat_review:" + k for k in sorted(changes))
            checks = projects[pid].get("upstream_checks", [])
            if checks:
                gaps.extend("upstream:" + check for check in checks)
                row["next_role"] = "A2" if "safety_recheck" in checks or "rehab_review" in checks else "A1"
            if row["next_role"] != "A4":
                row["status"] = "return_for_review"
                continue
            if not gaps:
                for slot in item.slots or (None,):
                    issues = slot_issues(slot, occupied, t.year)
                    attempts.append(dict(slot=slot.model_dump(mode="json") if slot else None, issues=issues))
                    if not issues:
                        row["selected_slot"] = attempts[-1]["slot"]
                        break
                if row["selected_slot"] is None:
                    gaps.extend(issue for a in attempts for issue in a["issues"])
            if gaps:
                row["status"] = "deferred" if item.threshold_confirmed else "pending"
                continue
            row["status"] = "initial_pending_survey"
            row["missing_survey"] = sorted(snapshot["survey"].keys()-item.survey.keys())
            if row["missing_survey"] or item.finding is None:
                gaps.append("survey_incomplete")
            else:
                row["status"] = "conditional_suggestion"
                account["engineering_yuan"] = yuan(number(account["engineering_yuan"])+amount(item.cost_yuan))
                occupied.append((pid, slot))

    for pid, row in lines.items():
        item = items[pid]
        if row["status"] == "conditional_suggestion" or item.threshold_confirmed is not True:
            continue
        work, account = item.enhancement, ledgers[item.pool]
        issues = slot_issues(work.slot if work else None, occupied, t.year)
        cost = None
        if not work:
            issues.append("enhanced_work_required")
        elif work.rate_yuan is None:
            issues.append("enhanced_price_missing")
        else:
            cost = yuan(amount(work.quantity)*amount(work.rate_yuan))
            account["enhanced_yuan"] = yuan(number(account["enhanced_yuan"])+number(cost))
        if work and work.slot and work.slot.end.toordinal()-1 > work.recheck.toordinal():
            issues.append("recheck_before_work_ends")
        if not issues:
            occupied.append((work.work_id, work.slot))
        extras.append(dict(project_id=pid, pool=item.pool, reasons=row["gaps"], work=work.model_dump(mode="json")
                           if work else None, resource_issues=issues, required_yuan=cost,
                           owner=projects[pid]["owner"], needs=projects[pid]["need_ids"]))
        account["gaps"].extend(pid + ":" + issue for issue in issues)
    for key, a in ledgers.items():
        unknown = any(x["pool"] == key and x["required_yuan"] is None for x in extras)
        if unknown:
            a["enhanced_yuan"] = None
        base = None if a["available_yuan"] is None else number(a["available_yuan"])-number(a["engineering_yuan"])
        extra = a["enhanced_yuan"]
        separate = pools[key].separate_routine_available_yuan
        if a["kind"] == "preventive":
            routine = None if separate is None or unknown else amount(separate)-number(extra)
            if unknown or (number(extra) > 0 and routine is None):
                a["gaps"].append("routine_funding_missing")
            elif routine is not None and routine < 0:
                a["gaps"].append("routine_funding_shortfall")
            a["separate_routine_remaining_yuan"] = None if routine is None else yuan(routine)
        else:
            base = None if unknown or base is None else base-number(extra)
        a["remaining_yuan"] = None if base is None else yuan(base)
        if base is None or base < 0:
            a["gaps"].append("funding_unknown" if base is None else "unfunded_gap")
    resource_review = any(a["gaps"] for a in ledgers.values()) or any(
        g.startswith(("funding:", "traffic:", "construction:", "environment:"))
        for row in lines.values() for g in row["gaps"])
    all_suggested = all(r["status"] == "conditional_suggestion" for r in lines.values())
    status = "conditional_only" if all_suggested else "review_required"
    if any(a["gaps"] for a in ledgers.values()):
        status = "resource_gap"
    return dict(kind="hypothesis_only", plan_id=t.plan_id, year=t.year, source=t.source, basis=t.basis,
                previous_review=t.previous_review,
                input_hash=digest(t.model_dump(mode="json")), pool_order=list(pools), ledgers=ledgers, lines=lines,
                outside_subset=len(projects)-len(lines), enhanced=extras, released=False,
                resource_review_required=resource_review, status=status, all_suggested=all_suggested)
