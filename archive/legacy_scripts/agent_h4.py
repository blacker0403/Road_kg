"""A4 local research drafts. No approval, publication, dispatch or project-system credentials."""

import argparse
import getpass
import json
from pathlib import Path

import duckdb

from pavement_knowledge.agent.annual_review import investigate
from pavement_knowledge.agent.annual_trial import AnnualTrial, simulate
from pavement_knowledge.agent.contracts import ReviewReply
from pavement_knowledge.agent.h4_store import create, open_plan, read_snapshot, review
from pavement_knowledge.agent.plan_library import Change
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.prediction_v2 import ROOT


def execute(args):
    op, actor = args.operation, getpass.getuser()
    if op in ("build", "revise", "roll"):
        path = create(ROOT, actor, parent=getattr(args, "run", None), h3_id=getattr(args, "h3_run", None),
                      change=Change.model_validate_json(args.change.read_text()) if op == "revise" else None,
                      refresh_reason=getattr(args, "reason", None))
        manifest = json.loads((path / "manifest.json").read_text())
        return dict(plan_id=path.name, report=str(path / "report.md"), workbench=str(path / "workbench.html"),
                    **manifest["audit"])
    if op in ("status", "resume"):
        reply = ReviewReply(ticket_id=args.ticket_id, decision=args.decision) if op == "resume" else None
        return review(ROOT, actor, args.run, args.task_id, reply)
    path, manifest, entries = open_plan(ROOT, args.run, actor)
    if op == "history":
        return dict(requested=args.run, current=entries[-1]["plan_id"], revisions=entries)
    if op == "verify":
        return dict(plan_id=path.name, current=entries[-1]["plan_id"], files=len(manifest["files"]),
                    verified=True, audit=manifest["audit"])
    data = read_snapshot(path)
    if op == "simulate":
        return simulate(AnnualTrial.model_validate_json(args.trial.read_text()), data)
    if args.segment_id:
        unit = next((u for u in data["units"]+data["variants"] if u["segment_id"] == args.segment_id), None)
        if not unit:
            raise Rejected("unknown_or_out_of_scope")
        if not unit["project_id"]:
            return dict(plan_id=args.run, unit=unit)
        args.project_id = unit["project_id"]
    project = next((p for p in data["projects"] if p["project_id"] == args.project_id), None)
    if not project:
        raise Rejected("unknown_or_retired_project")
    units = [u for u in data["units"] if u["project_id"] == args.project_id]
    delta = data["delta"]
    changed = project["pending_findings"] or (args.project_id in delta["after"] and delta["parent"])
    change = project["review_route"] if changed else None
    return dict(plan_id=args.run, project=project, units=units,
                evidence=[data["atoms"][m] for m in project["members"]], required_survey=data["survey"],
                review=[t for t in data["tasks"] if t["route_id"] == project["route_id"]],
                first=investigate(ROOT, data["revision"], changed=change,
                                  safety=any("safety_recheck" in u["actions"] for u in units)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for name in ("build", "revise", "roll", "history", "verify", "inspect", "simulate", "status", "resume"):
        cmd = commands.add_parser(name)
        if name != "build":
            cmd.add_argument("--run", required=True)
        if name in ("build", "roll"):
            cmd.add_argument("--h3-run", required=True)
        if name == "roll":
            cmd.add_argument("--reason", required=True)
        if name == "revise":
            cmd.add_argument("--change", required=True, type=Path)
        if name == "simulate":
            cmd.add_argument("--trial", required=True, type=Path)
        if name == "inspect":
            selector = cmd.add_mutually_exclusive_group(required=True)
            selector.add_argument("--project-id")
            selector.add_argument("--segment-id")
        if name in ("status", "resume"):
            cmd.add_argument("--task-id", required=name == "resume")
        if name == "resume":
            cmd.add_argument("--ticket-id", required=True)
            cmd.add_argument("--decision", choices=["acknowledge_gap", "return_for_check"], required=True)
    try:
        print(json.dumps(execute(parser.parse_args()), ensure_ascii=False, indent=2, allow_nan=False))
    except Rejected as exc:
        parser.error(str(exc))
    except (OSError, ValueError, KeyError, duckdb.Error):
        parser.error("invalid_or_unavailable_h4_input")
