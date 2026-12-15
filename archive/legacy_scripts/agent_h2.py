"""Run the local H2 research scenario, inspect a unit, or acknowledge a review request."""

import argparse
from collections import Counter
import getpass
import json

import duckdb
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pavement_knowledge.agent.contracts import ReviewReply
from pavement_knowledge.agent.diagnosis import explain
from pavement_knowledge.agent.h2 import CHECKPOINTS, bind, build
from pavement_knowledge.agent.h2_report import open_h2, publish
from pavement_knowledge.agent.review import task_action
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.prediction_v2 import ROOT
from pavement_knowledge.prediction_v2.decision_api import create_decision_app


def _row(directory, name, sid):
    with (directory / name).open() as f:
        return next((r for r in map(json.loads, f) if r["segment_id"] == sid), None)


def execute(args):
    principal, db = getpass.getuser(), ROOT / CHECKPOINTS
    if args.operation == "build":
        bound = bind(ROOT, args.h1_run, principal, args.revision)
        with TestClient(create_decision_app(ROOT)) as client:
            state = build(ROOT, client, bound, db)
        directory = publish(ROOT, bound, state)
        return dict(run_id=directory.name, report=str(directory / "report.md"), **state["audit"])
    directory, bound, manifest = open_h2(ROOT, args.run, principal)
    ctx = bound["ctx"]
    revision = bound["version"]["revision"]
    tasks = json.loads((directory / "tasks.json").read_text())
    if args.operation == "inspect":
        row = _row(directory, "assessments.jsonl", args.segment_id)
        if not row or row["route_id"] not in ctx.allowed_routes:
            raise Rejected("unknown_or_out_of_scope")
        if "need" not in row:
            return row
        return dict(assessment=row, prediction=_row(directory, "predictions.jsonl", args.segment_id),
                    forecast_status=manifest["audit"]["forecast_status"],
                    task_ids=[t["task_id"] for t in tasks if args.segment_id in t["members"]],
                    **explain(ROOT, row, bound["policy"]))
    if args.operation == "status" and not args.task_id:
        states = []
        for t in tasks:
            out = task_action(ctx, db, revision, t, "status")
            states.append(dict(task_id=t["task_id"], route_id=t["route_id"], kind=t["kind"],
                               phase=out.phase, objects=t["member_count"]))
        return dict(run_id=args.run, counts=dict(Counter(s["phase"] for s in states)), tasks=states)
    task = next((t for t in tasks if t["task_id"] == args.task_id), None)
    if task is None:
        raise Rejected("unknown_or_out_of_scope")
    reply = None
    if args.operation == "resume":
        reply = ReviewReply(ticket_id=args.ticket_id, decision=args.decision)
    out = task_action(ctx, db, revision, task, args.operation, reply)
    return dict(task={k: v for k, v in task.items() if k != "members"}, **out.model_dump(mode="json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    make = commands.add_parser("build")
    make.add_argument("--h1-run", required=True)
    make.add_argument("--revision", type=int, default=1)
    for name in ("inspect", "status", "resume"):
        command = commands.add_parser(name)
        command.add_argument("--run", required=True)
        if name == "inspect":
            command.add_argument("--segment-id", required=True)
        else:
            command.add_argument("--task-id", required=name == "resume")
        if name == "resume":
            command.add_argument("--ticket-id", required=True)
            command.add_argument("--decision", choices=["acknowledge_gap", "return_for_check"], required=True)
    try:
        print(json.dumps(execute(parser.parse_args()), ensure_ascii=False, indent=2, allow_nan=False))
    except Rejected as exc:
        parser.error(str(exc))
    except (OSError, ValueError, ValidationError, duckdb.Error, KeyError):
        parser.error("invalid_or_unavailable_h2_input")
