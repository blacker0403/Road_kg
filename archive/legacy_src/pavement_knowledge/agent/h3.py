"""H3 LangGraph: assemble evidence and costs, check scope, then open A3 reviews."""

from collections import Counter, defaultdict
import json
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
import yaml

from pavement_knowledge.audits.manifest_guard import sha256

from .condition import verify_sources
from .contracts import RunContext
from .economics import evaluate, number
from .h2_report import open_h2
from .h3_examples import controls
from .investment_review import SKILL, requests, task_action
from .quantities import candidates, contiguous, daily_accounts, draft, read_sources
from .ranking import appendix_d
from .tools import Rejected, digest

CHECKPOINTS = Path("databases/agent/h3.sqlite3")
REPORTS = Path("results/research/agent_h3")
REFERENCE = Path("configs/agent/h3_reference.yaml")
CODE = ("h3.py", "h3_report.py", "h3_examples.py", "quantities.py", "economics.py", "portfolio.py",
        "ranking.py", "investment_review.py", "scenario.py")


def bind(root, h2_id, principal, revision):
    if type(revision) is not int or revision < 1:
        raise Rejected("invalid_revision")
    directory, parent, manifest = open_h2(root, h2_id, principal)
    policy = yaml.safe_load((root / REFERENCE).read_text())
    source = policy["price_source"]
    path = (root / source["path"]).resolve()
    if (policy["scope"] != "local_research_only" or not path.is_relative_to((root / "data/raw").resolve())
            or path.suffix != ".docx" or sha256(path) != source["sha256"]):
        raise Rejected("unverified_price_document")
    version = dict(h2_id=h2_id, h2_hash=sha256(directory / "manifest.json"), revision=revision,
                   policy_hash=sha256(root / REFERENCE), skill_hash=sha256(root / SKILL),
                   cli_hash=sha256(root / "scripts/agent_h3.py"),
                   code={k: sha256(Path(__file__).with_name(k)) for k in CODE})
    ctx = RunContext(**{**parent["ctx"].model_dump(), "role": "A3",
                        "scenario_id": "h3-" + h2_id, "policy_version": "h3-" + digest(version),
                        "capabilities": ("compare_investment", "review_investment", "review_gap")})
    if set(ctx.allowed_routes) != set(manifest["scope"]):
        raise Rejected("h2_scope_mismatch")
    return dict(directory=directory, ctx=ctx, version=version, policy=policy, labels=parent["policy"]["labels"],
                routes=parent["routes"], audit=manifest["audit"])


class Batch(TypedDict, total=False):
    projects: list
    prices: dict
    files: dict
    daily: dict
    adjacent: list
    limitations: dict
    tasks: list
    tickets: dict
    audit: dict
    example: dict
    synthetic: dict


def _projects(root, bound):
    rows = candidates(bound)
    data = read_sources(root, bound, rows)
    upstream = defaultdict(list)
    for t in json.loads((bound["directory"] / "tasks.json").read_text()):
        for sid in t["members"]:
            upstream[t["route_id"], sid].append(t["task_id"])
    owners = {r["route_id"]: r["management_unit"] for r in bound["routes"]}
    projects = []
    for r in rows:
        rid, sid = r["route_id"], r["segment_id"]
        projects.append(draft(r, data["measurements"][sid], owners[rid], data["prices"], bound["labels"],
                              upstream[rid, sid]))
    _link_forecasts(bound, projects)
    return dict(projects=projects, prices=data["prices"], files=data["files"])


def _link_forecasts(bound, projects):
    """Attach separate H2 uncertainty flags only after freezing membership and trial costs."""
    expected = {p["segment_id"]: p for p in projects}
    if bound["audit"]["forecast_status"] != "ok":
        for p in projects:
            p["forecast"] = None
        return
    matched = set()
    with (bound["directory"] / "predictions.jsonl").open() as stream:
        for row in map(json.loads, stream):
            sid = row["segment_id"]
            if sid not in expected:
                continue
            p = expected[sid]
            if (sid in matched or row["source_record_id"] != p["score_source"]
                    or row["knowledge_kind"] != "model_prediction"
                    or row["target_year"] != bound["ctx"].fact_cutoff.year + 1):
                raise Rejected("wrong_forecast_source")
            matched.add(sid)
            info = {k: row[k] for k in ("knowledge_kind", "target_year", "model", "basis", "source_record_id")}
            info["methods"] = {}
            if row["basis"] == "joint_5":
                for o in p["options"]:
                    tid = o["treatment_id"]
                    info["methods"][tid] = {k: row["methods"][tid][k] for k in ("status", "boundaries")}
            p["forecast"] = info
    if matched != expected.keys():
        raise Rejected("missing_forecast_source")


def reconcile(projects, accounts, adjacent, bound):
    options = [o for p in projects for o in p["options"]]
    if (len(projects) != bound["audit"]["reference"].get("yes", 0)
            or any(len({p[k] for p in projects}) != len(projects) for k in ("project_id", "need_id", "segment_id"))
            or len({o["option_id"] for o in options}) != len(options)
            or {r["route_id"] for r in accounts} != set(bound["ctx"].allowed_routes)
            or len(accounts) != len(bound["ctx"].allowed_routes)):
        raise Rejected("h3_coverage_mismatch")
    for p in projects:
        if (not p["h2_tasks"] or p["released"] is not False or p["status"] != "research_only"
                or any(p[k] is not None for k in ("mri", "pool", "window", "year"))
                or p["route_id"] not in bound["ctx"].allowed_routes):
            raise Rejected("unreviewed_project")
        for o in p["options"]:
            if (o["released"] is not False or any(o[k] is not None for k in (
                    "approved_quantity", "approved_cost_yuan", "contract_coverage", "extra_yuan"))
                    or bool(o["main_trial"]) == bool(o["reference_gap"])
                    or (o["main_trial"] and (p["area_gaps"] or not o["cost_ref_id"]))):
                raise Rejected("unverified_price_release")
    repairs = [item for a in accounts for item in a["repair_checks"]]
    if (len({item["distress_id"] for item in repairs}) != len(repairs)
            or len({item["segment_id"] for item in repairs}) != bound["audit"]["actions"].get("repair_inspection", 0)):
        raise Rejected("repair_account_mismatch")
    eligible = [p for p in projects if not p["area_gaps"]]
    return dict(projects=len(projects), options=len(options), routes=len(accounts),
                lane_m=sum(p["lane_m"] for p in projects),
                checked_area_m2=sum(p["measurement"]["area_m2"] for p in projects if p["measurement"]["area_m2"] is not None),
                eligible_roadbed=len(eligible), roadbed_m2=sum(p["measurement"]["area_m2"] for p in eligible),
                structure_boundaries=sum("structure_boundary" in p["area_gaps"] for p in projects),
                traffic_sections_mapped=sum(len(p["measurement"]["traffic"]) == 1 for p in projects),
                forecast_status=bound["audit"]["forecast_status"],
                forecast_crossings=sum(bool(m["boundaries"]) for p in projects if p["forecast"]
                                       for m in p["forecast"]["methods"].values()),
                matched_prices=sum(bool(o["cost_ref_id"]) for o in options),
                reference_trials=sum(bool(o["main_trial"]) for o in options),
                priced_choices=dict(Counter(str(sum(bool(o["main_trial"]) for o in p["options"])) for p in projects)),
                h2_actions=dict(Counter(k for p in projects for k in p["actions"])),
                adjacent_runs=len(adjacent), adjacent_members=sum(len(r["project_ids"]) for r in adjacent),
                road_km=str(sum(number(a["road_km"]) for a in accounts)),
                bridge_m=sum(a["bridge_m"] for a in accounts), tunnel_m=sum(a["tunnel_m"] for a in accounts),
                structure_rows=sum(len(a["structures"]) for a in accounts),
                calendar_windows=sum(sum(a["calendar"].values()) for a in accounts),
                repair_items=len(repairs), repair_units=len({i["segment_id"] for i in repairs}),
                released=0, ranked=0, approved_costs=0, benefit_estimates=0)


def build(root, bound, db):
    ctx, v = bound["ctx"], bound["version"]

    def compare(state):
        projects = state["projects"]
        adjacent = contiguous(projects, possible=True)
        accounts = state["daily"]["accounts"]
        audit = reconcile(projects, accounts, adjacent, bound)
        limits = dict(economics=evaluate(), budget_yuan=None, available_yuan=None,
                      ranking_gaps=["threshold_and_priority_review", "year_and_pool", "approved_factors_and_weights"],
                      resource_gaps=["construction_window", "crew", "diversion", "environment"],
                      approved_combinations=None)
        return dict(adjacent=adjacent, limitations=limits, audit=audit, tasks=requests(projects, bound["routes"], accounts))

    def verify(state):
        current = bind(root, v["h2_id"], ctx.principal, v["revision"])
        if (current["version"] != v or current["ctx"] != ctx or current["policy"] != bound["policy"]
                or current["directory"] != bound["directory"] or current["routes"] != bound["routes"]):
            raise Rejected("stale_h3_binding")
        verify_sources(root, state["files"])
        verify_sources(root, state["daily"]["files"])
        return dict(example=appendix_d(bound["policy"]["example_d4"]), synthetic=controls())

    def queue(state):
        tickets = {}
        for t in state["tasks"]:
            run = task_action(ctx, db, v["revision"], t)
            tickets[t["task_id"]] = dict(thread_id=run.thread_id, ticket=run.ticket.model_dump(mode="json"))
        return dict(tickets=tickets)

    with tracing_context(enabled=False):
        graph = StateGraph(Batch)
        graph.add_node("measure_options", lambda _: _projects(root, bound))
        graph.add_node("check_daily_scope", lambda _: dict(daily=daily_accounts(root, bound)))
        graph.add_node("compare", compare)
        graph.add_node("verify", verify)
        graph.add_node("open_reviews", queue)
        graph.add_edge(START, "measure_options")
        graph.add_edge(START, "check_daily_scope")
        graph.add_edge(["measure_options", "check_daily_scope"], "compare")
        graph.add_edge("compare", "verify")
        graph.add_edge("verify", "open_reviews")
        graph.add_edge("open_reviews", END)
        return graph.compile().invoke({})
