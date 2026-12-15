"""H2 LangGraph. A verified H1 run is the only source of scope and measured scores."""

from collections import Counter, defaultdict
import csv
from datetime import date
import json
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
import yaml

from pavement_knowledge.audits.manifest_guard import sha256

from .condition import read_condition, verify_sources
from .contracts import RunContext
from .diagnosis import SKILL, review_tasks
from .evidence_audit import reference as reference_grid
from .h1_report import open_run
from .inventory import ACTIVE
from .needs import REFERENCE, assess, reference
from .preventive import forecast, methods, observed_screen, reviewed
from .review import task_action
from .s1 import authorize
from .tools import Rejected, digest

CHECKPOINTS = Path("databases/agent/h2.sqlite3")
REPORTS = Path("results/research/agent_h2")
CODE = ("h2.py", "h2_report.py", "condition.py", "diagnosis.py", "needs.py", "preventive.py")


def bind(root, h1_id, principal, revision):
    if type(revision) is not int or revision < 1:
        raise Rejected("invalid_revision")
    directory, parent, manifest = open_run(root, h1_id, principal)
    policy = reference(root)
    if parent.a2.decision_date < date.fromisoformat(policy["effective_from"]):
        raise Rejected("reference_not_effective")
    registry = reviewed(root, manifest["snapshot"]["snapshot_id"])
    taxonomy = root / "ontology/treatment_taxonomy.yaml"
    policy["labels"] = {t["id"]: t["standard_name"] for t in yaml.safe_load(taxonomy.read_text())["treatments"]}
    version = dict(h1_id=h1_id, h1_hash=sha256(directory / "manifest.json"), revision=revision,
                   registry_id=registry["registry_id"], policy_hash=sha256(root / REFERENCE),
                   skill_hash=sha256(root / SKILL), taxonomy_hash=sha256(taxonomy),
                   code={k: sha256(Path(__file__).with_name(k)) for k in CODE})
    ctx = RunContext(**{**parent.a2.model_dump(),
        "scenario_id": "h2-" + h1_id, "policy_version": "h2-" + digest(version),
        "capabilities": ("review_bundle", "review_gap", "assess_condition", "prescreen_preventive")})
    return dict(directory=directory, ctx=ctx, version=version, policy=policy, registry=registry,
                routes=manifest["routes"], scoped=methods(registry, ctx.decision_date))


class Batch(TypedDict, total=False):
    evidence: dict
    observed: list
    forecast: dict
    tasks: list
    tickets: dict
    audit: dict


def _load(root, bound):
    directory, ctx = bound["directory"], bound["ctx"]
    with (directory / "units.jsonl").open() as stream:
        units = list(map(json.loads, stream))
    groups = defaultdict(list)
    with (directory / "members.csv").open(encoding="utf-8-sig", newline="") as stream:
        for r in csv.DictReader(stream):
            groups[r["subject_id"]].append(r["task_id"])
    for u in units:
        authorize(ctx, "A2", "assess_condition", u["route_id"])
        u["h1_tasks"] = sorted(groups[u["segment_id"]] + groups[u["route_id"]])
    expected, _ = reference_grid(root, ctx.allowed_routes)
    actual = {u["segment_id"]: (u["route_id"], u["status"], u["source_record_id"]) for u in units}
    if len(actual) != len(units) or actual != expected:
        raise Rejected("h1_scope_mismatch")
    return units


def _observed(unit, data, bound):
    sid = unit["segment_id"]
    row = {k: unit[k] for k in ("route_id", "segment_id", "direction_code", "lane_code", "start_stake_m",
            "end_stake_m", "segment_length_m", "status", "source_record_id", "source_locator", "h1_tasks")}
    if unit["status"] not in ACTIVE:
        return row
    detail = data["details"][sid]
    history = data["history"].get(sid, {})
    need = assess(unit, detail, history, bound["policy"], bound["ctx"].decision_date)
    matrix = observed_screen(need, bound["scoped"])
    # A numeric obstacle rules a method out of the comparison list. Unknowns stay visible.
    alternatives = []
    if "preventive_review" in need["actions"]:
        alternatives = [k for k, v in matrix.items() if v["status"] in ("certain_pass", "insufficient_data")]
    return dict(row, need=need, detail=detail, history=list(history.values()), observed_methods=matrix,
                conditional_options=alternatives, approved_options=[], human_review_required=True)


def verify(rows, prediction, data, bound):
    active = {r["segment_id"] for r in rows if r["status"] in ACTIVE}
    if (len(rows) != sum(r["grid_units"] + r["variants"] for r in bound["routes"])
            or len({r["segment_id"] for r in rows}) != len(rows)
            or set(data["details"]) != active or (prediction["status"] == "ok" and set(prediction["units"]) != active)
            or (prediction["status"] != "ok" and prediction["units"])):
        raise Rejected("incomplete_h2_coverage")
    for row in rows:
        sid = row["segment_id"]
        if sid not in active:
            if {"need", "detail", "observed_methods", "history", "conditional_options"} & row.keys():
                raise Rejected("withheld_evidence_leak")
            continue
        if (row["need"]["released"] is not False or row["approved_options"] or not row["h1_tasks"]
                or (row["conditional_options"] and row["need"]["preventive_reference"]["status"] != "yes")
                or row["observed_methods"].keys() != bound["scoped"].keys()
                or any(row["observed_methods"][k]["status"] in ("certain_trigger", "rule_conflict")
                       for k in row["conditional_options"])):
            raise Rejected("unverified_release")
        if prediction["status"] == "ok":
            pred = prediction["units"][sid]
            expected = set(bound["scoped"]) if row["status"] == "full_5" else set()
            if pred["methods"].keys() != expected or pred["knowledge_kind"] != "model_prediction":
                raise Rejected("forecast_scope_mismatch")
    return dict(grid=sum(r["status"] != "historical_variant" for r in rows), operational=len(active),
                observed_comparisons=len(active)*len(bound["scoped"]), checked_rows=data["checked_rows"],
                direction_rows=len(data["directions"]), forecast_status=prediction["status"],
                forecast_pages=prediction["pages"], prescreen_checks=prediction["api_checks"],
                forecast_comparisons=sum(len(p["methods"]) for p in prediction["units"].values()),
                reference=dict(Counter(r["need"]["preventive_reference"]["status"] for r in rows if "need" in r)),
                actions=dict(Counter(k for r in rows if "need" in r for k in r["need"]["actions"])),
                measured_verdicts=dict(Counter(v["status"] for r in rows for v in r.get("observed_methods", {}).values())),
                predicted_verdicts=dict(Counter(v["status"] for p in prediction["units"].values()
                                                for v in p["methods"].values())),
                released=0)


def build(root, client, bound, db):
    units = _load(root, bound)
    ctx, version = bound["ctx"], bound["version"]

    def condition(_):
        return dict(evidence=read_condition(root, units, ctx.allowed_routes))

    def diagnose(state):
        return dict(observed=[_observed(u, state["evidence"], bound) for u in units])

    def predict(_):
        try:
            return dict(forecast=dict(status="ok", **forecast(client, ctx, units, bound["registry"], bound["scoped"])))
        except Rejected as exc:
            if str(exc) != "s1_unavailable":
                raise
            return dict(forecast=dict(status="s1_unavailable", units={}, pages=0, api_checks=0))

    def reconcile(state):
        data, rows = state["evidence"], state["observed"]
        audit = verify(rows, state["forecast"], data, bound)
        if bind(root, version["h1_id"], ctx.principal, version["revision"])["version"] != version:
            raise Rejected("stale_h2_binding")
        verify_sources(root, data["files"])
        return dict(audit=audit, tasks=review_tasks(rows, data["directions"], bound["routes"]))

    def queue(state):
        tickets = {}
        for t in state["tasks"]:
            run = task_action(ctx, db, version["revision"], t)
            tickets[t["task_id"]] = dict(thread_id=run.thread_id, ticket=run.ticket.model_dump(mode="json"))
        return dict(tickets=tickets)

    with tracing_context(enabled=False):
        graph = StateGraph(Batch)
        for name, func in (("condition", condition), ("diagnose", diagnose), ("forecast_s1", predict),
                           ("verify", reconcile), ("open_reviews", queue)):
            graph.add_node(name, func)
        graph.add_edge(START, "condition")
        graph.add_edge(START, "forecast_s1")
        graph.add_edge("condition", "diagnose")
        graph.add_edge(["diagnose", "forecast_s1"], "verify")
        graph.add_edge("verify", "open_reviews")
        graph.add_edge("open_reviews", END)
        return graph.compile().invoke({})
