"""H4 LangGraph. Only a bound local A4 host creates draft revisions."""

from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
import yaml

from pavement_knowledge.audits.manifest_guard import sha256

from .annual_evidence import forecast, forecast_source, read_rows, scope_rows
from .annual_review import SKILL, task_action, tasks_for
from .annual_snapshot import assemble, daily_work
from .contracts import RunContext
from .h3_report import open_h3
from .plan_library import initial, refresh, revise
from .s1 import authorize
from .tools import Rejected, digest

REFERENCE = Path("configs/agent/h4_reference.yaml")
CODE = ("annual_evidence.py", "annual_review.py", "annual_snapshot.py", "annual_trial.py", "plan_library.py",
        "h4.py", "h4_store.py", "h4_report.py")
ASSETS = ("app/annual_plan.js", "app/annual_plan.css", "scripts/agent_h4.py")


def binding(root, h3_id, principal):
    directory, parent, manifest = open_h3(root, h3_id, principal)
    policy = yaml.safe_load((root / REFERENCE).read_text())
    _, meta, instructions = (root / SKILL).read_text().split("---", 2)
    skill = yaml.safe_load(meta)
    if (skill["name"] != SKILL.parent.name or not instructions.strip()
            or policy["scope"] != "local_research_only" or policy["years"] != 5
            or set(manifest["scope"]) != {r["route_id"] for r in parent["routes"]}):
        raise Rejected("invalid_h4_policy")
    for ref in policy["standards"]:
        if "local" in ref and sha256(root / ref["local"]) != ref["sha256"]:
            raise Rejected("changed_standard")
    inputs = dict(h3_id=h3_id, h3_hash=sha256(directory / "manifest.json"), principal=principal,
                  scope=list(parent["ctx"].allowed_routes), decision_date=manifest["decision_date"],
                  fact_cutoff=manifest["fact_cutoff"], policy_hash=sha256(root / REFERENCE),
                  skill=dict(name=skill["name"], version=skill["metadata"]["version"], sha256=sha256(root / SKILL)),
                  forecasts=forecast_source(root), code={k: sha256(Path(__file__).with_name(k)) for k in CODE},
                  assets={k: sha256(root / k) for k in ASSETS})
    start = parent["ctx"].decision_date.year+1
    return dict(inputs=inputs, h3=directory, h2=parent["directory"], policy=policy, upstream=parent["ctx"],
                routes=parent["routes"], years=list(range(start, start+policy["years"])),
                audit={**parent["audit"], **manifest["audit"]})


def bind_version(bound, parent, revision, request, series):
    version = dict(inputs=bound["inputs"], parent=parent, revision=revision, request=request, series=series)
    pid = digest(version)[:24]
    ctx = RunContext(**{**bound["upstream"].model_dump(), "role": "A4", "base_plan_version": pid,
                       "capabilities": ("read_plan", "draft_plan", "review_plan", "review_gap"),
                       "policy_version": "h4-"+digest(bound["inputs"]), "scenario_id": "h4-"+series})
    return dict(**bound, parent=parent, revision=revision, version=version, plan_id=pid, ctx=ctx)


class State(TypedDict, total=False):
    units: list
    variants: list
    daily: list
    atoms: dict
    register: dict
    delta: dict
    feedback: list
    forecast: dict
    snapshot: dict
    tasks: list


def build(root, bound, previous=None, change=None):
    ctx = bound["ctx"]
    for rid in bound["inputs"]["scope"]:
        authorize(ctx, "A4", "draft_plan", rid)

    def reconcile(_):
        units, variants, repairs = scope_rows(bound["h2"], ctx)
        daily = daily_work(bound["routes"], bound["years"][0], repairs)
        atoms = {p["project_id"]: p for p in read_rows(bound["h3"] / "projects.jsonl")}
        if any(p["route_id"] not in ctx.allowed_routes for p in atoms.values()):
            raise Rejected("outside_scope")
        return dict(units=units, variants=variants, daily=daily, atoms=atoms)

    def change_projects(s):
        atoms = s["atoms"]
        feedback = []
        if previous is None:
            register = initial(atoms)
            delta = dict(before=[], after=sorted(atoms), review="pending", released=False, next_role="A3")
        else:
            old = previous["register"]
            feedback = list(previous["feedback"])
            if change:
                register, delta = revise(old, atoms, change, bound["years"], ctx.decision_date,
                                         ctx.allowed_routes, feedback, {w["work_id"] for w in s["daily"]})
                if change.action == "feedback":
                    feedback.append(dict(plan_id=bound["plan_id"], **delta))
            else:
                register, delta = refresh(old, previous["atoms"], atoms)
        delta.update(parent=bound["parent"], plan_id=bound["plan_id"], principal=ctx.principal,
                     request=bound["version"]["request"])
        return dict(register=register, delta=delta, feedback=feedback)

    def predict(s):
        data = forecast(root, ctx, s["units"], bound["years"], bound["inputs"]["forecasts"])
        return dict(forecast=data, units=s["units"])

    def compile_draft(s):
        snapshot = assemble(bound, s)
        snapshot["register"] = s["register"]
        tasks = list(tasks_for(snapshot["routes"], bound["plan_id"]))
        snapshot["audit"]["materials"] = len(tasks)
        snapshot["tasks"] = tasks
        return dict(snapshot=snapshot, tasks=tasks)

    def verify(s):
        actual = binding(root, bound["h3"].name, ctx.principal)
        current = bind_version(actual, bound["parent"], bound["revision"], bound["version"]["request"],
                               bound["version"]["series"])
        if current != bound or s["snapshot"]["released"] is not False:
            raise Rejected("stale_h4_binding")
        return {}

    with tracing_context(enabled=False):
        graph = StateGraph(State)
        graph.add_node("reconcile_scope", reconcile)
        graph.add_node("revise_drafts", change_projects)
        graph.add_node("check_outlook", predict)
        graph.add_node("compile_suggestions", compile_draft)
        graph.add_node("verify_sources", verify)
        graph.add_edge(START, "reconcile_scope")
        graph.add_edge("reconcile_scope", "revise_drafts")
        graph.add_edge("reconcile_scope", "check_outlook")
        graph.add_edge(["revise_drafts", "check_outlook"], "compile_suggestions")
        graph.add_edge("compile_suggestions", "verify_sources")
        graph.add_edge("verify_sources", END)
        return graph.compile().invoke({})["snapshot"]


def queue(bound, snapshot, db):
    tickets = {}
    for t in snapshot["tasks"]:
        run = task_action(bound["ctx"], db, bound["revision"], t)
        tickets[t["task_id"]] = dict(thread_id=run.thread_id, ticket=run.ticket.model_dump(mode="json"))
    return tickets
