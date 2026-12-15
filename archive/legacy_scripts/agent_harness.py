"""Exercise H0 across processes with a synthetic, deliberately incomplete observation."""

import argparse
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from pavement_knowledge.agent.contracts import (
    ActionOption, ActionProposal, EvidenceRef, Issue, ReviewReply, RunContext, ToolCall, ToolResult,
)
from pavement_knowledge.agent.runtime import Harness
from pavement_knowledge.agent.preflight import check_s1
from pavement_knowledge.agent.tools import ReadTool, Rejected, ToolRegistry, digest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = {"inspection_date": None, "sri": None}


def inspect_sample(call: ToolCall) -> ToolResult:
    gaps = tuple(key for key, value in SAMPLE.items() if value is None)
    return ToolResult(status="needs_review" if gaps else "ok", result_ref=call.subject_id, gaps=gaps)


def example(scenario_id: str):
    ctx = RunContext(
        principal="local-demo", org_scope="demo", allowed_routes=("sample-route",),
        role="A1", capabilities=("read_sample", "review_gap"),
        time_mode="retrospective", fact_cutoff=date(2025, 12, 31), decision_date=date(2026, 1, 1),
        scenario_id=scenario_id, base_plan_version="demo-v1", policy_version="h0-demo-v1",
        artifact_manifest=digest(SAMPLE), review_ttl_seconds=3600,
    )
    issue = Issue(
        issue_id="demo-issue", revision=1, org_scope="demo", route_id="sample-route",
        subject_id="synthetic-observation", stage="demo",
        evidence=(EvidenceRef(evidence_id="sample", content_hash=digest(SAMPLE)),),
        options=(ActionOption(option_id="inspect", tool="inspect_sample", evidence_refs=("sample",)),),
    )
    proposal = ActionProposal(
        issue_id=issue.issue_id, revision=issue.revision, option_id="inspect", evidence_refs=("sample",),
    )
    tool = ReadTool(name="inspect_sample", version="1", roles=("A1",), stages=("demo",),
                    capability="read_sample", handler=inspect_sample)
    return ToolRegistry([tool]), ctx, issue, proposal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "databases/agent/h0_demo.sqlite3")
    parser.add_argument("--scenario", default="h0-demo", help="Use a new ID for a separate run.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check-s1", help="Check the local S1 contract. Requires the prediction extra.")
    commands.add_parser("start")
    commands.add_parser("status")
    review = commands.add_parser("resume")
    review.add_argument("--ticket-id", required=True)
    review.add_argument("--decision", choices=["acknowledge_gap", "return_for_check"], required=True)
    args = parser.parse_args()
    try:
        if args.command == "check-s1":
            try:
                from fastapi.testclient import TestClient
                from pavement_knowledge.prediction_v2.decision_api import create_decision_app
            except ModuleNotFoundError as exc:
                parser.error(f"Missing {exc.name}. Sync the agent environment with --extra prediction.")
            with TestClient(create_decision_app()) as client:
                check_s1(client)
            print('{"decision_contract":"s1","status":"ok","quality_manifest":true}')
            return
        registry, ctx, issue, proposal = example(args.scenario)
        harness = Harness(args.db, registry)
        if args.command == "resume":
            reply = ReviewReply(ticket_id=args.ticket_id, decision=args.decision)
            out = harness.resume(ctx, issue, proposal, reply)
        elif args.command == "status":
            out = harness.status(ctx, issue, proposal)
        else:
            out = harness.start(ctx, issue, proposal)
    except ValidationError:
        parser.error("invalid request fields")
    except (Rejected, ValueError) as exc:
        parser.error(str(exc))
    print(out.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
