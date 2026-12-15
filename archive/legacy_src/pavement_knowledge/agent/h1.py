"""Local LangGraph orchestration. Only independent review threads are checkpointed."""

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from .contracts import RunContext
from .evidence import group_requests
from .evidence_audit import audit
from .inventory import inventory, release
from .review import skill, task_action
from .s1 import CUTOFF, authorize
from .tools import Rejected, digest
from .workbook import verify_rows


@dataclass(frozen=True)
class Session:
    a1: RunContext
    a2: RunContext
    revision: int
    skill: dict

    @property
    def run_id(self):
        return digest([self.a1.model_dump(mode="json"), self.a2.model_dump(mode="json"),
                       self.revision, self.skill])[:24]


def local_session(root: Path, principal: str, routes, decision_date: date, *, revision=1,
                  cutoff=CUTOFF, time_mode="operational_forecast"):
    """Local research host only. Service deployments must supply their own authenticated grants."""
    if type(revision) is not int or revision < 1:
        raise Rejected("invalid_revision")
    metadata, _ = skill(root)
    common = dict(principal=principal, org_scope="local_research", allowed_routes=tuple(routes),
                  fact_cutoff=cutoff, decision_date=decision_date, time_mode=time_mode,
                  scenario_id="h1-" + digest([sorted(routes), decision_date.isoformat()])[:20],
                  base_plan_version="no_plan", policy_version="h1-v1-" + metadata["sha256"],
                  artifact_manifest=digest(release(root)), review_ttl_seconds=7 * 86400)
    a1 = RunContext(**common, role="A1", capabilities=("inventory_read",))
    a2 = RunContext(**common, role="A2", capabilities=("review_bundle", "review_gap", "inspect_source"))
    return Session(a1, a2, revision, metadata)


class Batch(TypedDict, total=False):
    inventory: dict
    verification: dict
    groups: dict
    audit: dict
    tickets: dict


def build(root: Path, client, session: Session, db: Path) -> Batch:
    """No model sees batch state. A failed verification cannot issue a review ticket."""
    a1, a2 = session.a1, session.a2
    scope = {"role", "capabilities"}
    if a1.model_dump(exclude=scope) != a2.model_dump(exclude=scope):
        raise Rejected("handoff_scope_mismatch")
    for rid in a1.allowed_routes:
        authorize(a2, "A2", "review_bundle", rid)

    def cover(_):
        return dict(inventory=inventory(root, client, a1))

    def investigate(state):
        data = state["inventory"]
        checked = verify_rows(root, data["units"], data["routes"])
        return dict(verification=checked, groups=group_requests(data))

    def verify(state):
        result = audit(root, state["inventory"], state["groups"])
        if session.skill != skill(root)[0] or digest(release(root)) != a2.artifact_manifest:
            raise Rejected("stale_binding")
        return dict(audit=result)

    def queue(state):
        tickets = {}
        for task in state["groups"]["tasks"]:
            run = task_action(a2, db, session.revision, task)
            tickets[task["task_id"]] = dict(thread_id=run.thread_id,
                                            ticket=run.ticket.model_dump(mode="json"))
        return dict(tickets=tickets)

    with tracing_context(enabled=False):
        graph = StateGraph(Batch)
        graph.add_node("a1_inventory", cover)
        graph.add_node("a2_evidence", investigate)
        graph.add_node("verify", verify)
        graph.add_node("open_reviews", queue)
        graph.add_edge(START, "a1_inventory")
        graph.add_edge("a1_inventory", "a2_evidence")
        graph.add_edge("a2_evidence", "verify")
        graph.add_edge("verify", "open_reviews")
        graph.add_edge("open_reviews", END)
        return graph.compile().invoke({})
