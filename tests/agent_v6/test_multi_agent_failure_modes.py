"""Adversarial tests cross the same tool, wire and ledger boundaries as a real delegation."""
from hashlib import sha256
import json
from threading import Event, Thread, current_thread

import pytest

from pavement_knowledge.agent_v6.artifact_store import connect
from pavement_knowledge.agent_v6.schemas import canonical
from pavement_knowledge.agent_v6.subagents import SubagentManager, _identifier
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from test_s01_replay_loop import calls
from test_subagents import rt


AUDIT = {"role": "evidence_auditor", "goal": "核对委托范围内证据"}


@pytest.mark.parametrize("change", [
    {"route": "G2"}, {"direction": "上行"}, {"lane": "1"}, {"start_m": 100.0},
    {"metric": "RQI"}, {"year": 2025}, {"as_of_year": 2024},
])
def test_rebinding_existing_measurements_cannot_launder_scope(rt, change):
    reg = rt.registry
    original = {"route": "G1", "as_of_year": 2025}
    measured = reg.call("query_measured_records", {}, scope=original)
    assert measured.ok and measured.preview
    task = dict(AUDIT, input_artifact_ids=[measured.artifact_id])
    other = ({"route": "G1"} if "year" in change else original) | change
    rejected = reg.call("delegate_subagent", task, scope=other)
    assert not rejected.ok and rejected.error.code == "stale_version_conflict"
    assert not reg.subagents.list()
    valid = reg.call("delegate_subagent", task, scope=original)
    assert valid.ok and valid.preview[0]["verified_facts"][0]["artifact_id"] == measured.artifact_id
    assert not reg.call("inspect_artifact", {"artifact_id": valid.artifact_id}, scope=other).ok


@pytest.mark.parametrize("private,field,payload", [
    (False, "reasoning_content", canonical([{"route": "G1", "PCI": 91}, {"route": "G1", "PCI": 88}])),
    (True, "reasoning_content", "route,PCI\nG1,91\nG1,88"),
    (True, "content", canonical({"raw_value": "92.31"})),
    (False, "reasoning_content", None),
])
def test_private_reply_never_reaches_wire_next_request_tool_or_handoff(rt, private, field, payload):
    manager = rt.registry.subagents
    payload = payload or manager.canary_guid
    bad = calls(("a", "inspect_project_inventory", {})) | {field: payload}
    client = OfflineMockTransport([bad, {"content": "{}"}], private=private)
    manager.transport_factory = lambda _: client
    receipt = rt.registry.call("delegate_subagent", AUDIT)
    row, = manager.list()
    assert not receipt.ok and row["error_code"] == "privacy"
    assert len(client.requests) == row["calls"] == 1 and row["tool_calls"] == 0
    wire = (manager.state_dir / "subagents" / row["subagent_id"] / "messages.jsonl").read_text()
    assert [json.loads(line)["kind"] for line in wire.splitlines()] == ["handoff", "request"]
    assert payload not in canonical(client.requests) + receipt.model_dump_json() + wire
    assert row["prompt_tokens"] and row["completion_tokens"]


@pytest.mark.parametrize("external", [False, True])
def test_forced_reclamation_counts_dispatched_call_and_settles_late_usage(rt, external):
    manager = rt.registry.subagents
    entered, release = Event(), Event()
    workers, receipts = [], []

    def blocked(messages, tools):
        workers.append(current_thread())
        entered.set()
        release.wait(5)
        return calls(("late", "inspect_project_inventory", {}))

    child = OfflineMockTransport(blocked)
    manager.transport_factory = lambda _: child
    caller = Thread(target=lambda: receipts.append(rt.registry.call("delegate_subagent", AUDIT)))
    caller.start()
    try:
        assert entered.wait(3)
        running, = manager.list(active_only=True)
        sid = running["subagent_id"]
        assert running["calls"] == manager.budget.calls == 1
        host = (SubagentManager(manager.state_dir, backend=rt.registry.backend,
            project_id=rt.registry.binding["project_id"], session_id=manager.session_id) if external else manager)
        forced = host.cancel(sid, timeout=0)
        caller.join(2)
        assert not caller.is_alive() and not receipts[0].ok
        assert forced["forced_reclaim"] and not forced["cancel_acked"] and forced["status"] == "cancelled"
        assert forced["calls"] == 1 and forced["latency_ms"] > 0
        assert not manager.list(active_only=True)
        before = (manager.state_dir / "subagents" / sid / "messages.jsonl").read_bytes()
    finally:
        release.set()
        caller.join(3)
        for worker in workers:
            worker.join(3)
    row, = manager.list()
    assert row["calls"] == 1 and not row["tool_calls"] and not row["report_artifact_id"]
    assert row["prompt_tokens"] == child.last_usage.prompt_tokens > 0
    assert row["completion_tokens"] == child.last_usage.completion_tokens > 0
    assert manager.budget.tokens == child.last_usage.total_tokens
    with connect(manager.path, read_only=True) as db:
        digest, = db.execute("SELECT wire_sha256 FROM subagent_runs WHERE subagent_id=?", (sid,)).fetchone()
    assert digest == sha256(before).hexdigest()
    assert before == (manager.state_dir / "subagents" / sid / "messages.jsonl").read_bytes()
    assert row["forced_reclaim"] and not row["cancel_acked"]


def test_omitted_checks_preserve_partial_evidence_and_cannot_win(rt):
    def early_stop(messages, tools):
        if len(messages) == 2:
            return calls(("i", "inspect_project_inventory", {}))
        return {"content": canonical({"status": "completed", "evidence_artifact_ids": [
            json.loads(messages[-1]["content"])["artifact_id"]]})}

    reg = rt.registry
    reg.subagents.transport_factory = lambda _: OfflineMockTransport(early_stop)
    task = dict(AUDIT, constraints={"checks": ["inventory", "measured_query", "cell_trace"]})
    partial = reg.call("delegate_subagent", task)
    assert partial.ok and partial.status == "partial"
    row, = reg.store.read(reg.session_id, partial.artifact_id)
    assert row["verified_facts"] and set(row["missing_evidence"]) == {"measured_query", "cell_trace"}
    race = reg.call("delegate_subagent", {"mode": "first_valid_winner", "branches": [task, task]})
    assert not race.ok
    assert not reg.subagents.group(reg.subagents.list()[-1]["group_id"]).winner_subagent_id


@pytest.mark.parametrize("action", ["cancel", "pause", "submit", "receive", None])
def test_reviewer_background_job_mutations_are_blocked(action):
    with pytest.raises(PermissionError):
        SubagentManager.check_tool_allowed("delivery_reviewer", "manage_background_job", {"action": action})
    for permitted in ("status", "list"):
        assert SubagentManager.check_tool_allowed("delivery_reviewer", "manage_background_job", {"action": permitted})


@pytest.mark.parametrize("prefix", ["sub_evidence_", "grp_"])
def test_id_generation_retries_phone_collision(monkeypatch, prefix):
    suffixes = iter(["ab13800138000def", "abcde12345678abc"])
    monkeypatch.setattr("pavement_knowledge.agent_v6.subagents.token_hex", lambda _: next(suffixes))
    assert _identifier(prefix) == prefix + "abcde12345678abc"


def test_published_fact_id_cannot_bypass_report_version_lock(rt, monkeypatch):
    reg = rt.registry
    scope = {"route": "G1"}
    result = reg.call("delegate_subagent", dict(AUDIT, constraints={"checks": ["measured_query"]}), scope=scope)
    assert result.ok
    fact, = result.preview[0]["verified_facts"]
    source_id = fact["artifact_id"]
    assert reg.call("inspect_artifact", {"artifact_id": source_id}, scope=scope).ok
    assert not reg.call("inspect_artifact", {"artifact_id": source_id}, scope={"route": "G2"}).ok
    monkeypatch.setattr(reg.adapter, "current_versions", lambda: ("changed", "new-parameters"))
    for aid in (result.artifact_id, source_id):
        receipt = reg.call("inspect_artifact", {"artifact_id": aid}, scope=scope)
        assert not receipt.ok and receipt.error.code == "stale_version_conflict"
    assert not reg.call("delegate_subagent", dict(AUDIT, input_artifact_ids=[source_id]), scope=scope).ok


def test_report_bound_to_old_route_cannot_satisfy_implicit_delivery(rt):
    from test_s01_replay_loop import finish
    rt.transport = OfflineMockTransport([calls(("audit", "delegate_subagent", dict(
        AUDIT, constraints={"checks": ["measured_query"]}))), finish("已核对", "subagent_report"),
        finish("沿用前轮成果", "subagent_report")], private=True)
    first = rt.run_turn("核查 G1 实测", scope={"route": "G1"}, required=["subagent_report"])
    assert first.receipts[0].ok and first.delivery_status == "complete"
    other = rt.run_turn("改为 G2", scope={"route": "G2"}, required=["subagent_report"])
    assert other.delivery_status == "incomplete" and "missing_artifact" in other.gate_codes


def test_mislabelled_prediction_is_not_published_as_observed(rt):
    reg = rt.registry
    source = reg.call("run_performance_forecast", {"horizon_years": 1}, scope={"as_of_year": 2025})
    assert source.ok
    aid = source.artifact_id
    fact = {"artifact_id": aid, "knowledge_kind": "model_prediction", "qualifier": "observed",
            "row_count": reg.store.meta(reg.session_id, aid).row_count}
    reg.subagents.transport_factory = lambda _: OfflineMockTransport([
        calls(("read", "inspect_artifact", {"artifact_id": aid})),
        {"content": canonical({"verified_facts": [fact]})}])
    receipt = reg.call("delegate_subagent", dict(AUDIT, input_artifact_ids=[aid]),
                       scope={"as_of_year": 2025, "horizon_years": 1})
    row, = reg.subagents.list()
    assert not receipt.ok and row["error_code"] == "cascade_qualifier_loss"
    assert not row["report_artifact_id"]


def test_three_running_slots_reject_fourth_and_cancel_tree_acks_each(rt):
    manager = rt.registry.subagents
    from threading import Barrier
    running = Barrier(4)
    def waiting(messages, tools):
        running.wait(timeout=5)
        manager.cancellation_tree.wait(current_thread().name, 5)
        return calls(("unused", "inspect_project_inventory", {}))

    manager.transport_factory = lambda _: OfflineMockTransport(waiting)
    args = {"mode": "all_required", "branches": [AUDIT] * 3}
    caller = Thread(target=rt.registry.call, args=("delegate_subagent", args))
    caller.start()
    try:
        running.wait(timeout=5)
        active = manager.list(active_only=True)
        assert len(active) == 3 and all(r["calls"] == 1 for r in active)
        extra = rt.registry.call("delegate_subagent", AUDIT)
        assert not extra.ok and extra.error.code == "subagent_concurrency_cap"
        assert manager.cancel_tree(timeout=2) == {r["subagent_id"]: True for r in active}
    finally:
        manager.cancel_tree()
        caller.join(4)
    assert not caller.is_alive() and not manager.list(active_only=True)
    assert manager.budget.calls == 3
    assert all(r["status"] == "cancelled" and not r["report_artifact_id"] for r in manager.list())


def test_reopen_replays_committed_winner_intent_without_inventing_ack(rt):
    reg = rt.registry
    manager = reg.subagents
    assert reg.call("delegate_subagent", {"mode": "first_valid_winner", "branches": [AUDIT, AUDIT]}).ok
    loser, = [row for row in manager.list() if row["cancel_acked"]]
    group = manager.group(loser["group_id"])
    # Simulate a process exit between CAS commit and sibling acknowledgement.
    with connect(manager.path) as db:
        db.execute("UPDATE subagent_cancel_intents SET acknowledged_at=NULL,created_at=created_at-10")
        db.execute("""UPDATE subagent_runs SET status='running',finished_at=NULL,cancel_acked=0,
                   cancel_requested=0 WHERE subagent_id=?""", (loser["subagent_id"],))
    reopened = SubagentManager(manager.state_dir, backend=reg.backend, project_id=reg.binding["project_id"],
                               session_id=reg.session_id)
    assert reopened.group(group.group_id) == group
    assert not reopened.list(active_only=True) and not reopened.replay_cancel_intents()
    recovered, = [r for r in reopened.list() if r["subagent_id"] == loser["subagent_id"]]
    assert recovered["forced_reclaim"] and recovered["cancel_requested"] and not recovered["cancel_acked"]
    assert recovered["status"] == "cancelled" and not recovered["report_artifact_id"]
    assert sum(bool(r["report_artifact_id"]) for r in reopened.list()) == 1
