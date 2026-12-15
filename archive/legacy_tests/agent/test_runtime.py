import asyncio
from datetime import date
import json
import sqlite3
from pathlib import Path
import subprocess
import sys

import pytest
from pydantic import ValidationError

pytest.importorskip("langgraph.checkpoint.sqlite", reason="H0 uses the environments/agent lock")

from langchain_core.callbacks import BaseCallbackHandler
from langsmith import get_tracing_context

from pavement_knowledge.agent.contracts import ActionReceipt, ReviewReply, ToolResult
from pavement_knowledge.agent.runtime import Harness
from pavement_knowledge.agent.tools import Rejected, ToolRegistry, digest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def db(tmp_path):
    return tmp_path / "runtime" / "local.sqlite3"


def reply(result, decision="acknowledge_gap"):
    return ReviewReply(ticket_id=result.ticket.ticket_id, decision=decision)


def test_restart_and_replay(db, registry, calls, request_data):
    initial = Harness(db, registry).start(*request_data)
    assert initial.phase == "awaiting_review" and initial.review is None
    assert initial.ticket.receipt_hash == digest(initial.receipt.model_dump(mode="json"))
    assert initial.receipt.input_hash == digest(calls[0].model_dump(mode="json"))
    assert initial.receipt.result.gaps == ("inspection_date",)
    assert initial.receipt.evidence_refs == ("E-1",)
    h = Harness(db, registry)
    assert h.status(*request_data) == h.start(*request_data) == initial
    completed = h.resume(*request_data, reply(initial))
    assert completed.phase == "acknowledged"
    assert completed.review.principal == request_data[0].principal
    assert completed.receipt == initial.receipt
    assert h.resume(*request_data, reply(initial)) == h.start(*request_data) == completed
    with pytest.raises(Rejected, match="already_reviewed"):
        h.resume(*request_data, reply(initial, "return_for_check"))
    assert h.status(*request_data) == completed
    assert len(calls) == 1


def test_langchain_tool_takes_only_proposal_and_withholds_ticket(db, registry, calls, request_data):
    ctx, issue, proposal = request_data
    harness = Harness(db, registry)
    submit = harness.action_tool(ctx, issue)
    fields = proposal.model_dump(mode="json")
    schema = submit.get_input_jsonschema()
    assert set(schema["properties"]) == set(fields)
    assert not schema["additionalProperties"]
    with pytest.raises(ValidationError):
        submit.invoke(dict(fields, route_id="unapproved-route"))
    with pytest.raises(Rejected, match="unbound_evidence"):
        submit.invoke(dict(fields, evidence_refs=[]))
    assert calls == []
    out = submit.invoke(fields)
    assert out == dict(phase="awaiting_review", action_id=calls[0].action_id,
                       status="needs_review", gaps=["inspection_date"])
    assert harness.status(*request_data).ticket
    assert submit.invoke(fields) == out and len(calls) == 1


def test_remote_tracing_disabled_before_tool_callbacks(db, registry, request_data):
    seen = []

    class Probe(BaseCallbackHandler):
        def on_tool_start(self, *args, **kwargs):
            seen.append(get_tracing_context()["enabled"])

    ctx, issue, proposal = request_data
    submit = Harness(db, registry).action_tool(ctx, issue)
    fields = proposal.model_dump(mode="json")
    submit.invoke(fields, config={"callbacks": [Probe()]})
    asyncio.run(submit.arun(fields, callbacks=[Probe()]))
    assert seen == [False, False]


def test_malformed_proposal_logs_reason_only(db, registry, calls, request_data):
    ctx, issue, proposal = request_data
    malformed = proposal.model_copy(update={"revision": "private-input"})
    with pytest.raises(ValidationError):
        Harness(db, registry).start(ctx, issue, malformed)
    assert calls == []
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT operation, reason FROM h0_denials").fetchall() == [
            ("start", "invalid_contract")
        ]
    assert b"private-input" not in db.read_bytes()


def test_receipt_requires_exactly_one_outcome(db, registry, request_data):
    receipt = Harness(db, registry).start(*request_data).receipt
    for invalid in ({"result": None}, {"failure": "timeout"}):
        with pytest.raises(ValidationError):
            ActionReceipt.model_validate({**receipt.model_dump(), **invalid})


def test_wrong_reply_does_not_consume_interrupt(db, registry, request_data):
    h = Harness(db, registry)
    pending = h.start(*request_data)
    wrong = reply(pending).model_copy(update={"ticket_id": "0" * 64})
    with pytest.raises(Rejected, match="wrong_ticket"):
        h.resume(*request_data, wrong)
    assert h.status(*request_data) == pending
    result = h.resume(*request_data, reply(pending, "return_for_check"))
    assert result.phase == "returned"
    assert result.receipt.result.status == "needs_review"


def test_recheck_review_capability(db, registry, request_data):
    ctx, issue, choice = request_data
    args = ctx.model_copy(update={"capabilities": ("read_source",)}), issue, choice
    h = Harness(db, registry)
    pending = h.start(*args)
    with pytest.raises(Rejected, match="review_denied"):
        h.resume(*args, reply(pending))
    assert h.status(*args).review is None


def test_expiry_closed_boundary_and_no_auto_renewal(db, registry, request_data, calls):
    now = 100
    h = Harness(db, registry, clock=lambda: now)
    pending = h.start(*request_data)
    assert pending.ticket.expires_at == 160
    now = 99
    with pytest.raises(Rejected, match="expired_ticket"):
        h.resume(*request_data, reply(pending))
    now = 159
    assert h.status(*request_data).phase == "awaiting_review"
    now = 160
    with pytest.raises(Rejected, match="expired_ticket"):
        h.resume(*request_data, reply(pending))
    assert h.status(*request_data).phase == "expired"
    assert h.start(*request_data).ticket == pending.ticket
    assert len(calls) == 1


@pytest.mark.parametrize(("part", "update"), [
    (0, {"scenario_id": "scenario-2"}),
    (0, {"principal": "engineer-2"}),
    (0, {"policy_version": "policy-v2"}),
    (0, {"artifact_manifest": "data-v2"}),
    (0, {"base_plan_version": "plan-v2"}),
    (0, {"time_mode": "retrospective"}),
    (0, {"decision_date": date(2026, 2, 2)}),
    (0, {"allowed_routes": ("route-1", "route-2")}),
    (0, {"capabilities": ("review_gap",)}),
    (1, {"subject_id": "unit-2"}),
])
def test_rebinding_cannot_resume_stale_ticket(db, registry, request_data, calls, part, update):
    h = Harness(db, registry)
    pending = h.start(*request_data)
    args = list(request_data)
    args[part] = args[part].model_copy(update=update)
    with pytest.raises(Rejected):
        h.resume(*args, reply(pending))
    assert h.status(*request_data) == pending and len(calls) == 1


def test_tool_or_evidence_version_change_needs_new_revision(db, registry, tool, request_data):
    h = Harness(db, registry)
    pending = h.start(*request_data)
    ctx, issue, choice = request_data
    changed = issue.evidence[0].model_copy(update={"content_hash": digest("changed")})
    new_issue = issue.model_copy(update={"evidence": (changed,)})
    with pytest.raises(Rejected, match="stale_binding"):
        h.resume(ctx, new_issue, choice, reply(pending))
    other = Harness(db, ToolRegistry([tool.model_copy(update={"version": "v2"})]))
    with pytest.raises(Rejected, match="stale_binding"):
        other.start(*request_data)
    args = ctx, new_issue.model_copy(update={"revision": 2}), choice.model_copy(update={"revision": 2})
    refreshed = other.start(*args)
    assert refreshed.ticket.ticket_id != pending.ticket.ticket_id
    with pytest.raises(Rejected, match="wrong_ticket"):
        other.resume(*args, reply(pending))


@pytest.mark.parametrize("status", ["ok", "no_data", "time_unavailable", "quality_blocked"])
def test_blocked_or_complete_without_review(db, request_data, tool, status):
    read = tool.model_copy(update={"handler": lambda _: ToolResult(status=status, result_ref="ref")})
    harness = Harness(db, ToolRegistry([read]))
    completed = harness.start(*request_data)
    assert completed.phase == ("completed" if status == "ok" else "blocked")
    assert completed.receipt.result.status == status and completed.ticket is None
    with pytest.raises(Rejected, match="no_valid_ticket"):
        harness.resume(*request_data, ReviewReply(ticket_id="b"*64, decision="acknowledge_gap"))


@pytest.mark.parametrize("failure", ["timeout", "tool_error", "invalid_output"])
def test_failure_receipt_has_no_operator_data(db, request_data, tool, failure):
    secret = "never-store-raw-workbook"

    def broken(_):
        if failure == "invalid_output":
            return {"status": "ok", "raw": secret}
        raise (TimeoutError if failure == "timeout" else RuntimeError)(secret)

    harness = Harness(db, ToolRegistry([tool.model_copy(update={"handler": broken})]))
    outcome = harness.start(*request_data)
    assert outcome.phase == "failed" and outcome.receipt.failure == failure
    assert outcome.receipt.result is None and outcome.ticket is None
    assert secret not in outcome.model_dump_json()
    assert secret.encode() not in db.read_bytes()
    assert harness.status(*request_data) == outcome


def test_separate_process_concurrent_start_then_resume(tmp_path):
    db = tmp_path / "process.sqlite3"
    cli = [sys.executable, "-B", str(ROOT / "scripts/agent_harness.py"), "--db", str(db)]

    def pair(*args):
        procs = [subprocess.Popen(cli + list(args), cwd=tmp_path, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for _ in range(2)]
        outputs = []
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=40)
            assert proc.returncode == 0, stderr
            outputs.append(json.loads(stdout))
        assert outputs[0] == outputs[1]
        return outputs[0]

    pending = pair("start")
    assert pending["phase"] == "awaiting_review"
    done = pair("resume", "--ticket-id", pending["ticket"]["ticket_id"],
                "--decision", "acknowledge_gap")
    assert done["phase"] == "acknowledged" and pending["receipt"] == done["receipt"]
    assert json.loads(subprocess.check_output(cli + ["status"], cwd=tmp_path)) == done
    with sqlite3.connect(db) as con:
        for channel in ("receipt", "review"):
            count, = con.execute("SELECT count(*) FROM writes WHERE channel=?", (channel,)).fetchone()
            assert count == 1


def test_new_issue_revision_retires_previous_ticket_even_with_old_context(db, registry, request_data):
    ctx, issue, proposal = request_data
    h = Harness(db, registry)
    old = h.start(*request_data)
    current = (ctx, issue.model_copy(update={"revision": 2}), proposal.model_copy(update={"revision": 2}))
    new = Harness(db, registry).start(*current)
    with pytest.raises(Rejected, match="superseded_issue"):
        h.resume(*request_data, reply(old))
    with pytest.raises(Rejected, match="superseded_issue"):
        h.start(*request_data)
    assert h.status(*request_data).phase == "superseded"
    assert h.resume(*current, reply(new)).phase == "acknowledged"


def test_foreign_database_is_not_modified(db, registry, request_data):
    db.parent.mkdir()
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE other_data (note TEXT)")
    before = db.read_bytes()
    with pytest.raises(Rejected, match="foreign_database"):
        Harness(db, registry).start(*request_data)
    assert db.read_bytes() == before


def test_mislabeled_file_is_not_modified(db, registry, request_data):
    db.parent.mkdir()
    db.write_bytes(b"other file, not a database")
    with pytest.raises(Rejected, match="foreign_database"):
        Harness(db, registry).start(*request_data)
    assert db.read_bytes() == b"other file, not a database"


def test_denied_requests_do_not_create_checkpoints_or_store_raw_payload(db, registry, request_data):
    ctx, issue, choice = request_data
    bad = choice.model_copy(update={"option_id": "UNTRUSTED_PAYLOAD"})
    h = Harness(db, registry)
    with pytest.raises(Rejected, match="unknown_option"):
        h.start(ctx, issue, bad)
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT reason FROM h0_denials").fetchall() == [("unknown_option",)]
        assert not con.execute("SELECT name FROM sqlite_master WHERE name='checkpoints'").fetchall()
    assert b"UNTRUSTED_PAYLOAD" not in db.read_bytes()


def test_abrupt_exit_before_receipt_recovers_same_action(tmp_path):
    # Terminate only the disposable test process, after the read began but before its receipt.
    script = """
import os, sys
from pathlib import Path
from scripts.agent_harness import example, inspect_sample
from pavement_knowledge.agent.runtime import Harness
from pavement_knowledge.agent.tools import ToolRegistry

def read(call):
    with Path("calls").open("a") as log:
        print(call.action_id, file=log)
    if sys.argv[1] == "stop":
        os._exit(17)
    return inspect_sample(call)

registry, ctx, issue, proposal = example("crash")
original = registry.bind(ctx, issue, proposal).tool
registry = ToolRegistry([original.model_copy(update={"handler": read})])
h = Harness(Path("crash.sqlite3"), registry)
print(h.start(ctx, issue, proposal).model_dump_json())
"""
    command = [sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + script]
    stopped = subprocess.run(command + ["stop"], cwd=tmp_path, timeout=30)
    assert stopped.returncode == 17
    after = json.loads(subprocess.check_output(command + ["recover"], cwd=tmp_path, timeout=30))
    replay = json.loads(subprocess.check_output(command + ["repeat"], cwd=tmp_path, timeout=30))
    assert after["phase"] == "awaiting_review" and after == replay
    assert (tmp_path / "calls").read_text().splitlines() == [after["receipt"]["action_id"]] * 2
