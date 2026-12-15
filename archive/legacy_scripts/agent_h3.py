"""Local H3 investment research, review and read-only sensitivity trials."""

import argparse
from collections import Counter
import getpass
import json
from pathlib import Path

import duckdb

from pavement_knowledge.agent.contracts import ReviewReply
from pavement_knowledge.agent.h3 import CHECKPOINTS, bind, build
from pavement_knowledge.agent.h3_report import open_h3, publish
from pavement_knowledge.agent.investment_review import investigate, task_action
from pavement_knowledge.agent.scenario import Scenario, compare_scenarios, simulate
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.prediction_v2 import ROOT


def execute(args):
    principal, db = getpass.getuser(), ROOT / CHECKPOINTS
    if args.operation == "build":
        bound = bind(ROOT, args.h2_run, principal, args.revision)
        state = build(ROOT, bound, db)
        directory = publish(ROOT, bound, state)
        return dict(run_id=directory.name, report=str(directory / "report.md"), **state["audit"])
    directory, bound, manifest = open_h3(ROOT, args.run, principal)
    ctx, rev = bound["ctx"], bound["version"]["revision"]
    tasks = json.loads((directory / "tasks.json").read_text())
    if args.operation in ("inspect", "simulate"):
        with (directory / "projects.jsonl").open() as stream:
            projects = list(map(json.loads, stream))
        if any(p["route_id"] not in ctx.allowed_routes for p in projects):
            raise Rejected("outside_scope")
        if args.operation == "simulate":
            scenario = Scenario.model_validate_json(args.scenario.read_text())
            if args.against:
                before = Scenario.model_validate_json(args.against.read_text())
                return compare_scenarios(before, scenario, args.run, projects, decision_date=ctx.decision_date)
            return simulate(scenario, args.run, projects, decision_date=ctx.decision_date)
        p = next((p for p in projects if p["project_id"] == args.project_id or p["segment_id"] == args.segment_id), None)
        if not p:
            raise Rejected("unknown_or_out_of_scope")
        return dict(project=p, investigation=investigate(ROOT, p), limitations=manifest["limitations"],
                    tasks=[t["task_id"] for t in tasks if p["project_id"] in t["members"]])
    if args.operation == "status" and not args.task_id:
        states = []
        for t in tasks:
            res = task_action(ctx, db, rev, t, "status")
            states.append(dict(task_id=t["task_id"], route_id=t["route_id"], kind=t["kind"],
                               phase=res.phase, count=t["member_count"]))
        return dict(run_id=args.run, counts=dict(Counter(r["phase"] for r in states)), tasks=states)
    task = next((t for t in tasks if t["task_id"] == args.task_id), None)
    if task is None:
        raise Rejected("unknown_or_out_of_scope")
    reply = ReviewReply(ticket_id=args.ticket_id, decision=args.decision) if args.operation == "resume" else None
    out = task_action(ctx, db, rev, task, args.operation, reply)
    return dict(task=task, **out.model_dump(mode="json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    make = commands.add_parser("build")
    make.add_argument("--h2-run", required=True)
    make.add_argument("--revision", type=int, default=1)
    for name in ("inspect", "simulate", "status", "resume"):
        command = commands.add_parser(name)
        command.add_argument("--run", required=True)
        if name == "inspect":
            selector = command.add_mutually_exclusive_group(required=True)
            selector.add_argument("--project-id")
            selector.add_argument("--segment-id")
        elif name == "simulate":
            command.add_argument("--scenario", required=True, type=Path)
            command.add_argument("--against", type=Path, help="baseline scenario for the same needs and account")
        else:
            command.add_argument("--task-id", required=name == "resume")
        if name == "resume":
            command.add_argument("--ticket-id", required=True)
            command.add_argument("--decision", choices=["acknowledge_gap", "return_for_check"], required=True)
    try:
        print(json.dumps(execute(parser.parse_args()), ensure_ascii=False, indent=2, allow_nan=False))
    except Rejected as exc:
        parser.error(str(exc))
    except (OSError, ValueError, duckdb.Error, KeyError):
        parser.error("invalid_or_unavailable_h3_input")
