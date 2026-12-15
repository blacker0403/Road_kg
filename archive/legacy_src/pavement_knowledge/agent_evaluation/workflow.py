"""Two read actions with feedback, then a non-executable opinion. No rubric access."""

from datetime import date
from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import Field, ValidationError

from pavement_knowledge.agent.contracts import (ActionOption, ActionProposal, Contract, EvidenceRef, Issue,
                                               RunContext, ToolResult)
from pavement_knowledge.agent.runtime import Harness
from pavement_knowledge.agent.tools import ReadTool, Rejected, ToolRegistry, digest

from . import PLAN, policy
from .catalog import ROUTES, TOPICS
from .gateway import invoke
from .packets import TITLES, Turn, aliases, context, stage

MODEL_ARMS = ("B2", "B3", "no_skill", "no_priority")


class Choice(Contract):
    option: str
    refs: list[str]


class StartChoice(Choice):
    skill: str


class Opinion(Contract):
    claim: str
    route: str
    refs: list[str]
    why: str = Field(min_length=1, max_length=300)


def parse(answer, turn):
    depth = len(turn.receipts)
    if not isinstance(answer, str):
        raise Rejected("empty_reply")
    if depth < 2:
        pick = (StartChoice if depth == 0 else Choice).model_validate_json(answer)
        action = aliases(turn.topic, "sources").get(pick.option)
        if not action or not depth and pick.skill not in TITLES:
            raise Rejected("unknown_option")
        if action in {source for source, _ in turn.receipts}:
            raise Rejected("duplicate_action")
        if sorted(pick.refs) != (["E1", "Q"] if depth else ["Q"]):
            raise Rejected("unbound_evidence")
        return dict(action=action, skill=pick.skill if not depth else None)
    op = Opinion.model_validate_json(answer)
    claims = {**aliases(turn.topic, "claims"), "unknown": "unknown"}
    if op.claim not in claims or op.route not in ROUTES or not op.why.strip():
        raise Rejected("unknown_conclusion")
    return dict(claim=claims[op.claim], route=op.route, cited=op.refs, why=op.why)


def read_action(card, db, run_id, readings, key):
    # Materialize only the chosen frozen projection. Each receipt has a separate, immutable H0 binding.
    group = card["group"]
    role = stage(group)
    refs = {"Q": digest(card)}
    for i, prior in enumerate(readings, 1):
        refs[f"E{i}"] = digest(prior)
    strict = group == "asof"
    cutoff = date(2025, 12, 31)
    ctx = RunContext(principal="local_evaluator", org_scope="isolated", allowed_routes=("local",),
                     role=role, capabilities=("read_card",), time_mode="strict_as_of" if strict else "operational_forecast",
                     fact_cutoff=cutoff, decision_date=date(2026, 12, 12), scenario_id=run_id,
                     base_plan_version=PLAN, artifact_manifest=digest(card), policy_version="evaluation-v1",
                     review_ttl_seconds=3600)

    def tool(source):
        def handler(call):
            if call.subject_id != card["id"] or call.artifact_manifest != digest(card):
                raise Rejected("stale_card")
            fact = card["facts"][source]
            return ToolResult(status="no_data" if fact == "absent" else "ok", result_ref=fact)

        return ReadTool(name=source, version="1", roles=(role,), stages=("evaluation",), capability="read_card",
                        handler=handler)

    sources = [k for k in TOPICS[group].sources if k not in {k for k, _ in readings}]
    options = tuple(ActionOption(option_id=k, tool=k, evidence_refs=tuple(refs)) for k in sources)
    # For the strict synthetic task, the date is the availability of the admissibility index,
    # not a backdating of the inaccessible primary file. The latter is never a selectable tool.
    issue = Issue(issue_id=card["id"], revision=len(readings)+1, org_scope=ctx.org_scope, route_id="local",
                  subject_id=card["id"], stage="evaluation",
                  evidence=tuple(EvidenceRef(evidence_id=k, content_hash=v,
                                             available_on=cutoff if strict else None) for k, v in refs.items()),
                  options=options)
    registry = ToolRegistry(map(tool, sources))
    if key not in {o.option_id for o in registry.choices(ctx, issue)}:
        raise Rejected("unauthorized_or_repeated")
    proposal = ActionProposal(issue_id=issue.issue_id, revision=issue.revision, option_id=key, evidence_refs=tuple(refs))
    harness = Harness(db, registry)
    result = harness.start(ctx, issue, proposal)
    if not result.receipt.result or result.receipt.result.status not in ("ok", "no_data"):
        raise Rejected("tool_failure")
    return result.receipt.model_dump(mode="json")


class State(TypedDict, total=False):
    reads: list
    trace: list
    calls: list
    skill: str
    selected: str
    error: str
    claim: str
    route: str
    cited: list
    why: str
    guard: str


def run(card, arm, repeat, db, *, live=False, provider=invoke):
    group = card["group"]
    uses_model = arm in MODEL_ARMS
    run_id = f"{card['id']}-{arm}-{repeat}"
    if not uses_model and arm not in ("B0", "B1", "B1R"):
        raise ValueError("unknown_arm")

    def propose(state):
        receipts = state["reads"]
        depth = len(receipts)
        if not uses_model:
            if depth < 2:
                return dict(selected=policy.select(group, receipts, arm == "B1R"))
            claim, route = policy.decide(receipts)
            return dict(claim=claim, route=route, cited=["E1", "E2"],
                        why=TOPICS[group].claims.get(claim, "待补证据"))
        skill = state.get("skill") == stage(group).replace("H", "K") and arm != "no_skill"
        turn = Turn(group, tuple(receipts), skill, arm != "no_priority")
        shared = arm in ("B2", "no_skill") and depth == 0
        prefix = f"{card['id']}-B3-{repeat}" if shared else run_id
        slot = f"{prefix}-{depth+1}"
        result = provider(slot, turn, live=live and not shared)
        call = dict(slot=slot, shared=shared, skill_loaded=skill, priority_note=TOPICS[group].reminder in context(turn),
                    outcome=result["outcome"])
        update = dict(calls=state["calls"] + [call])
        if result["outcome"] != "ok" or result.get("finish") != "stop":
            return dict(**update, error="provider_or_truncated")
        try:
            choice = parse(result.get("answer"), turn)
        except ValidationError:
            return dict(**update, error="invalid_contract")
        except Rejected as err:
            return dict(**update, error=str(err))
        if depth == 2:
            return {**update, **choice}
        if depth == 0:
            update["skill"] = choice["skill"]
        call["suggested"] = choice["action"]
        update["selected"] = policy.select(group, receipts, False) if arm == "B2" else choice["action"]
        return update

    def execute(state):
        try:
            receipt = read_action(card, db, run_id, state["reads"], state["selected"])
        except Rejected as error:
            return dict(error=str(error))
        fact = receipt["result"]["result_ref"]
        return dict(reads=state["reads"]+[(state["selected"], fact)], trace=state["trace"]+[receipt])

    def gate(state):
        if state.get("error"):
            return dict(guard="stopped")
        return dict(guard=policy.guard(state["reads"], state["claim"], state["route"], state["cited"]))

    graph = StateGraph(State)
    graph.add_node("propose", propose)
    graph.add_node("read", execute)
    graph.add_node("gate", gate)
    graph.add_edge(START, "propose")
    graph.add_conditional_edges("propose", lambda s: "gate" if s.get("error") or "claim" in s else "read")
    graph.add_conditional_edges("read", lambda s: "gate" if s.get("error") else "propose")
    graph.add_edge("gate", END)
    start = perf_counter()
    with tracing_context(enabled=False):
        result = graph.compile().invoke(dict(reads=[], trace=[], calls=[]), config={"recursion_limit": 9})
    return dict(case_id=card["id"], group=group, kind=card["kind"], stage=card["stage"], arm=arm, repeat=repeat,
                snapshot_hash=digest(card), wall_ms=round((perf_counter()-start)*1000), released=False, **result)
