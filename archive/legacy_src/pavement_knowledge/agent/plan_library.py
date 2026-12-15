"""A4 draft changes. A project owns whole H3 atoms. Evidence receipts never confer approval."""

from copy import deepcopy
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .contracts import Contract, Id, Ids
from .quantities import contiguous
from .tools import Rejected, digest

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\r\n]+$")]
ROUTING = {"new_measurement": "A1", "cause": "A2", "method": "A3", "price": "A3", "quantity": "A3",
           "budget": "A3", "window": "A4", "unchanged": "A4"}


class Receipt(Contract):
    record_id: Id
    observed_on: date


class WorkOrder(Receipt):
    kind: Literal["routine"]
    route_id: Id
    work_id: Id
    measurement: Id
    assessment: Id


class Completion(Receipt):
    kind: Literal["completion"]
    approval: Id
    actual_scope: Id
    quantities: Id
    started_on: date


class Inspection(Receipt):
    kind: Literal["inspection"]
    completion_id: Id
    method: Id
    stage: Literal["handover", "final", "combined"]
    unit_division: Id
    quality_record: Id


class Assessment(Receipt):
    kind: Literal["assessment"]
    completion_id: Id
    before: Id
    after: Id
    conditions: Id
    interference: Id


class Change(Contract):
    action_id: Id
    action: Literal["withdraw", "add", "merge", "split", "method", "move", "carry", "resurvey", "feedback"]
    projects: Ids
    reason: Text
    evidence: Ids = Field(min_length=1)
    method: Id | None = None
    year: int | None = None
    finding: Literal["new_measurement", "cause", "method", "price", "quantity", "budget", "window", "unchanged"] | None = None
    feedback: Annotated[WorkOrder | Completion | Inspection | Assessment, Field(discriminator="kind")] | None = None

    @model_validator(mode="after")
    def fields_for_action(self):
        required = {"method": {"method"}, "move": {"year"}, "carry": {"year"},
                    "resurvey": {"finding"}, "feedback": {"feedback"}}
        daily = isinstance(self.feedback, WorkOrder)
        fields = {k for k in ("method", "year", "finding", "feedback")
                  if getattr(self, k) is not None}
        if fields != required.get(self.action, set()):
            raise ValueError("unexpected or missing change fields")
        if self.action == "merge":
            if len(self.projects) < 2:
                raise ValueError("multiple projects required")
        elif len(self.projects) != (0 if daily else 1):
            raise ValueError("one project or one daily work item required")
        return self


def candidate(pid, atoms):
    return dict(project_id=pid, members=sorted(atoms), status="candidate", proposed_year=None,
                proposed_method=None, carry_from=None, review_route="A3", pending_findings=[], annual="pending",
                design="unverified", implementation="unverified", released=False)


def initial(atoms):
    return {pid: candidate(pid, [pid]) for pid in sorted(atoms)}


def check_partition(register, atoms):
    if len({p["need_id"] for p in atoms.values()}) != len(atoms):
        raise Rejected("duplicate_underlying_need")
    seen = set()
    for pid, p in register.items():
        members = p["members"]
        if (p["project_id"] != pid or not members or len(set(members)) != len(members)
                or not set(members) <= atoms.keys() or p["released"] is not False
                or p["annual"] != "pending" or p["status"] not in ("candidate", "withdrawn")
                or p["implementation"] != "unverified" or p["design"] != "unverified"
                or seen.intersection(members)):
            raise Rejected("invalid_project_partition")
        seen.update(members)
    if seen != atoms.keys():
        raise Rejected("lost_underlying_need")


def revise(previous, atoms, change, years, as_of, routes, feedback=(), draft_work_ids=()):
    """Versions retain the old grouping. Removing a draft never deletes a need or its evidence."""
    c = Change.model_validate(change)
    check_partition(previous, atoms)
    out = deepcopy(previous)
    if not set(c.projects) <= out.keys():
        raise Rejected("unknown_or_retired_project")
    rows = [out[i] for i in c.projects]
    members = sorted(m for row in rows for m in row["members"])
    sources = [atoms[m] for m in members]
    if c.action != "feedback" and any((r["status"] == "withdrawn") != (c.action == "add") for r in rows):
        raise Rejected("incompatible_project_state")
    current = rows[0] if rows else None
    next_role = "A3"
    if c.action == "merge":
        runs = contiguous(sources, possible=True)
        if (len(runs) != 1 or sorted(runs[0]["project_ids"]) != members
                or len({(r["proposed_method"], r["proposed_year"], r["carry_from"],
                         tuple(r["pending_findings"])) for r in rows}) != 1):
            raise Rejected("incompatible_merge")
        key = "G-" + digest(members)[:20]
        out[key] = {**current, "project_id": key, "members": members}
        for pid in c.projects:
            del out[pid]
    elif c.action == "split":
        if len(members) < 2:
            raise Rejected("split_requires_reconciled_atoms")
        del out[c.projects[0]]
        for pid in members:
            out[pid] = {**current, "project_id": pid, "members": [pid]}
    elif c.action in ("add", "withdraw"):
        current.update(status="withdrawn" if c.action == "withdraw" else "candidate",
                       proposed_year=None, proposed_method=None, carry_from=None)
    elif c.action == "method":
        if any(c.method not in {o["treatment_id"] for o in p["options"]} for p in sources):
            raise Rejected("method_outside_h3_options")
        current.update(proposed_method=c.method)
    elif c.action in ("move", "carry"):
        if c.action == "carry" and c.year != years[0]-1:
            raise Rejected("wrong_previous_year")
        if c.action == "move" and c.year not in years:
            raise Rejected("outside_plan_horizon")
        if c.action == "carry":
            current.update(carry_from=c.year, proposed_year=years[0])
        else:
            current.update(proposed_year=c.year)
        next_role = "A4"
    elif c.action == "resurvey":
        next_role = ROUTING[c.finding]
        if next_role != "A4":
            current["pending_findings"] = sorted(set(current["pending_findings"]) | {c.finding})
    elif c.action == "feedback":
        rec = c.feedback
        prior = {x["change"]["feedback"]["record_id"]: x for x in feedback}
        if rec.observed_on > as_of or rec.record_id in prior:
            raise Rejected("unbound_or_future_feedback")
        if isinstance(rec, WorkOrder):
            if (rec.route_id not in routes or rec.work_id in draft_work_ids
                    or rec.measurement == rec.assessment):
                raise Rejected("actual_work_order_required")
        elif isinstance(rec, Completion):
            if rec.started_on > rec.observed_on:
                raise Rejected("invalid_completion_period")
        else:
            item = prior.get(rec.completion_id)
            receipt = item["change"]["feedback"] if item else {}
            if (receipt.get("kind") != "completion" or item["atoms"] != members
                    or date.fromisoformat(receipt["observed_on"]) > rec.observed_on):
                raise Rejected("matching_completion_required")
            if isinstance(rec, Assessment) and rec.before == rec.after:
                raise Rejected("independent_observations_required")
        next_role = "A1"
    affected = sorted(pid for pid, p in out.items() if set(members).intersection(p["members"]))
    for pid in affected:
        unresolved = [ROUTING[k] for k in out[pid]["pending_findings"]]
        out[pid]["review_route"] = min([next_role, *unresolved])
    if out == previous and c.action not in ("resurvey", "feedback"):
        raise Rejected("unchanged_draft")
    check_partition(out, atoms)
    routes = sorted({p["route_id"] for p in sources} |
                    ({c.feedback.route_id} if isinstance(c.feedback, WorkOrder) else set()))
    delta = dict(change=c.model_dump(mode="json", exclude_none=True), before=list(c.projects), after=affected,
                 routes=routes, atoms=members, next_role=next_role, review="pending", released=False,
                 invalidate=["membership_and_ranking", "funding_and_shared_resources", "annual_and_report"])
    if isinstance(c.feedback, Inspection):
        delta["quality_basis"] = {"TRT_MICRO_SURFACING": "5220 5.3", "TRT_HOT_IN_PLACE_RECYCLING": "5220 5.5"}.get(
            c.feedback.method, "5220 第 3 章及附录 A，具体工法和设计待核")
    return out, delta


def refresh(previous, old_atoms, atoms):
    """Reopen review, without silently restoring a need explicitly withdrawn from this series."""
    check_partition(previous, old_atoms)
    old = {p["need_id"]: pid for pid, p in old_atoms.items()}
    new = {p["need_id"]: pid for pid, p in atoms.items()}
    if len(new) != len(atoms):
        raise Rejected("duplicate_underlying_need")
    withdrawn = {old_atoms[m]["need_id"] for p in previous.values() if p["status"] == "withdrawn"
                 for m in p["members"]} & new.keys()
    register = initial(atoms)
    for need in withdrawn:
        register[new[need]]["status"] = "withdrawn"
    return register, dict(added=sorted(new.keys()-old.keys()), removed=sorted(old.keys()-new.keys()),
                          recheck=sorted(new.keys() & old.keys()), retained_withdrawals=sorted(withdrawn),
                          before=sorted(previous), after=sorted(atoms), review="pending", released=False,
                          next_role="A3", invalidate=["membership_and_ranking", "funding_and_shared_resources",
                                                     "annual_and_report"])
