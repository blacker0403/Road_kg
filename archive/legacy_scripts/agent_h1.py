"""H1 local research CLI. Read the released network or follow one authorized work item."""

import argparse
from collections import Counter
import csv
from datetime import date
import getpass
import json

import duckdb
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pavement_knowledge.agent.contracts import ReviewReply
from pavement_knowledge.agent.h1 import build, local_session
from pavement_knowledge.agent.h1_report import CHECKPOINTS, open_run, publish
from pavement_knowledge.agent.review import inspect, task_action
from pavement_knowledge.agent.s1 import CUTOFF
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.prediction_v2 import CFG, ROOT


def local_s1():
    try:
        from pavement_knowledge.prediction_v2.decision_api import create_decision_app
    except ModuleNotFoundError:
        raise Rejected("sync environments/agent with --extra prediction") from None
    return TestClient(create_decision_app())


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    build_cmd = commands.add_parser("build", help="Reconcile a scoped operational snapshot.")
    build_cmd.add_argument("--route", action="append", help="Exact route_id, repeat to narrow scope.")
    build_cmd.add_argument("--decision-date", required=True, type=date.fromisoformat)
    build_cmd.add_argument("--cutoff", default=CUTOFF, type=date.fromisoformat)
    build_cmd.add_argument("--time-mode", default="operational_forecast",
                           choices=["operational_forecast", "strict_as_of", "retrospective"])
    build_cmd.add_argument("--revision", type=int, default=1)
    for op in ("inspect", "status", "resume"):
        cmd = commands.add_parser(op)
        cmd.add_argument("--run", required=True)
        if op == "inspect":
            cmd.add_argument("--segment-id", required=True)
        else:
            cmd.add_argument("--task-id", required=op == "resume")
        if op == "resume":
            cmd.add_argument("--ticket-id", required=True)
            cmd.add_argument("--decision", choices=["acknowledge_gap", "return_for_check"], required=True)
    return parser, parser.parse_args()


def execute(args):
    principal = getpass.getuser()
    db = ROOT / CHECKPOINTS
    if args.operation == "build":
        with duckdb.connect(str(ROOT / CFG["database"]), read_only=True) as conn:
            routes = args.route or [r[0] for r in conn.execute("SELECT route_id FROM routes").fetchall()]
        session = local_session(ROOT, principal, routes, args.decision_date, revision=args.revision,
                                cutoff=args.cutoff, time_mode=args.time_mode)
        with local_s1() as client:
            state = build(ROOT, client, session, db)
        directory = publish(ROOT, session, state)
        return dict(run_id=session.run_id, report=str(directory / "report.md"), **state["audit"])

    directory, session, manifest = open_run(ROOT, args.run, principal)
    if args.operation == "inspect":
        with (directory / "units.jsonl").open() as stream:
            unit = next((u for u in map(json.loads, stream) if u["segment_id"] == args.segment_id), None)
        if unit is None:
            raise Rejected("unknown_or_out_of_scope")
        route = next(r for r in manifest["routes"] if r["route_id"] == unit["route_id"])
        with local_s1() as client:
            result = inspect(ROOT, client, session.a2, db, session.revision, unit, route,
                             manifest["snapshot"]["snapshot_id"], session.skill, directory / "lookups")
        with (directory / "members.csv").open(encoding="utf-8-sig", newline="") as stream:
            result["related_tasks"] = [
                dict(task_id=r["task_id"], kind=r["kind"], gaps=json.loads(r["gaps"]))
                for r in csv.DictReader(stream) if r["subject_id"] == unit["segment_id"]
            ]
        return dict(segment_id=unit["segment_id"], source_locator=unit["source_locator"], **result)
    tasks = json.loads((directory / "tasks.json").read_text())
    if args.operation == "status" and not args.task_id:
        rows = []
        for task in tasks:
            result = task_action(session.a2, db, session.revision, task, "status")
            rows.append(dict(task_id=task["task_id"], route_id=task["route_id"], kind=task["kind"],
                             objects=task["member_count"], phase=result.phase))
        return dict(run_id=session.run_id, counts=dict(Counter(r["phase"] for r in rows)), tasks=rows)
    task = next((t for t in tasks if t["task_id"] == args.task_id), None)
    if task is None:
        raise Rejected("unknown_or_out_of_scope")
    reply = None
    if args.operation == "resume":
        reply = ReviewReply(ticket_id=args.ticket_id, decision=args.decision)
    result = task_action(session.a2, db, session.revision, task, args.operation, reply)
    return dict(task=task, **result.model_dump(mode="json"))


if __name__ == "__main__":
    parser, arguments = parse_args()
    try:
        output = execute(arguments)
    except ValidationError:
        parser.error("invalid_contract")
    except Rejected as exc:
        parser.error(str(exc))
    except (OSError, duckdb.Error, ValueError):
        parser.error("local_artifact_unavailable")
    print(json.dumps(output, ensure_ascii=False, indent=2))

