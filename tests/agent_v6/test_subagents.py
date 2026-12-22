"""Public tool, transport, ledger and cancellation contracts for Stage 5."""
from hashlib import sha256
import json
from threading import Event, Thread
from time import monotonic

import pytest

from pavement_knowledge.agent_v6.artifact_store import connect
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.parametric import build_fixture
from pavement_knowledge.agent_v6.schemas import canonical
from pavement_knowledge.agent_v6.subagents import ROLE_TOOL_ALLOWLIST, SubagentBudget, SubagentResultPacket
from pavement_knowledge.agent_v6.tools import export_mcp_tools, export_openai_tools
from pavement_knowledge.agent_v6.transport import OfflineMockTransport, wire_bytes
from test_s01_replay_loop import calls, finish


@pytest.fixture
def rt(tmp_path):
    adapter, _, _ = build_fixture("s03_standard", tmp_path / "source")
    runtime = AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport(private=True))
    yield runtime
    runtime.close()


def test_registry_branch_wire_and_isolation(rt):
    schema = export_openai_tools()[-1]["function"]
    assert len(export_mcp_tools()) == 19 and schema["name"] == "delegate_subagent"
    assert export_mcp_tools()[-1]["annotations"]["readOnlyHint"]
    assert "anyOf" not in canonical(schema["parameters"]["properties"]["role"])
    assert "branches" in schema["parameters"]["properties"]
    script = [finish("仅存在主控的前轮私有讨论"), calls(("a", "delegate_subagent", {
        "role": "evidence_auditor", "goal": "核对原格", "constraints": {"checks": ["measured_query", "cell_trace"]}})),
        finish("完成委托", "subagent_report")]
    rt.transport = OfflineMockTransport(script, private=True)
    rt.run_turn("先不要查询")
    result = rt.run_turn("核对原格")
    assert result.delivery_status in {"complete", "partial"}
    report = result.receipts[0]
    assert report.ok and report.artifact_kind == "subagent_report"
    row, review = rt.registry.subagents.list()
    assert review["role"] == "delivery_reviewer" and review["status"] == "completed"
    assert review["calls"] == 2 and review["tool_calls"] == 1
    scratch = rt.artifacts.path.parent / "subagents" / row["subagent_id"]
    raw = (scratch / "messages.jsonl").read_text()
    assert "仅存在主控" not in raw and "先不要查询" not in raw
    assert sha256((scratch / "prefix.json").read_bytes()).hexdigest() == row["prefix_sha256"]
    assert row["prefix_sha256"] != rt.context.prefix_sha256
    assert row["calls"] == 3 and row["tool_calls"] == 2 and row["prompt_tokens"] > 0
    sealed, = rt.artifacts.read(rt.state.session_id, report.artifact_id)
    packet = SubagentResultPacket.model_validate(sealed)
    assert {rt.artifacts.meta(rt.state.session_id, f.artifact_id).artifact_kind
            for f in packet.verified_facts} == {"measured_query", "cell_trace"}
    assert rt.last_telemetry.role_usage["evidence_auditor"]["calls"] == 3
    assert rt.last_telemetry.coordinator_peak_prompt_tokens > 0
    assert rt.registry.subagents.budget.calls == 5 + review["calls"]
    assert "messages.jsonl" not in canonical(rt.transport.requests)
    with connect(rt.registry.bus.path, read_only=True) as db:
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_type LIKE 'subagent.%'").fetchone()[0] >= 2


def test_strict_caps_and_current_scope(rt):
    reg = rt.registry
    for change in ({"depth": 2}, {"max_steps": 6}, {"max_tool_calls": 7}, {"scope": {"route": "G2"}},
                   {"candidate_delivery": {"answer": "泄露讨论"}}, {"mode": "first_valid_winner"}):
        result = reg.call("delegate_subagent", {"role": "evidence_auditor", "goal": "核查", **change},
                          scope={"route": "G1"})
        assert not result.ok and result.error
    assert not reg.subagents.list()


def test_all_required_real_branches_and_first_winner(rt):
    reg = rt.registry
    args = {"mode": "all_required", "branches": [
        {"role": "evidence_auditor", "goal": "清点", "constraints": {"checks": ["inventory"]}},
        {"role": "normative_case_analyst", "goal": "查记忆", "constraints": {"checks": ["project_memory"]}}]}
    report = reg.call("delegate_subagent", args)
    assert report.ok
    rows = reg.subagents.list()
    assert {r["outcome"] for r in rows} == {"completed_with_evidence", "checked_no_match"}
    assert len({r["group_id"] for r in rows}) == 1
    assert len({r["report_artifact_id"] for r in rows}) == 2
    assert len(report.preview) == 2
    args.update(mode="first_valid_winner")
    args["branches"][1] = {"role": "evidence_auditor", "goal": "查实测", "constraints": {"checks": ["measured_query"]}}
    assert reg.call("delegate_subagent", args).ok
    rows = reg.subagents.list()[-2:]
    group = reg.subagents.group(rows[0]["group_id"])
    winner, = [r for r in rows if r["status"] == "completed"]
    assert winner["subagent_id"] == group.winner_subagent_id
    other, = [r for r in rows if r != winner]
    assert other["status"] == "cancelled" and other["cancel_acked"]
    assert not other["report_artifact_id"]
    reg.subagents.replay_cancel_intents()
    assert reg.subagents.group(group.group_id) == group


def test_timeout_reclaims_slots_and_late_result_never_visible(rt):
    manager = rt.registry.subagents
    started, release = Event(), Event()

    def blocked(messages, tools):
        started.set()
        release.wait(5)
        return calls(("a", "inspect_project_inventory", {}))

    manager.transport_factory = lambda spec: OfflineMockTransport(blocked)
    try:
        then = monotonic()
        receipt = rt.registry.call("delegate_subagent", {"role": "evidence_auditor", "goal": "限时核对",
                                                        "timeout_seconds": .15})
        assert started.is_set() and not receipt.ok and monotonic() - then < 1.5
        row, = manager.list()
        assert row["status"] == "timed_out" and row["forced_reclaim"] and not row["cancel_acked"]
        assert not manager.list(active_only=True)
    finally:
        release.set()
    manager.transport_factory = None
    assert rt.registry.call("delegate_subagent", {"role": "evidence_auditor", "goal": "继续核查"}).ok
    assert len([r for r in manager.list() if r["report_artifact_id"]]) == 1


def test_six_spawns_per_turn_and_budget(rt):
    reg = rt.registry
    for _ in range(6):
        assert reg.call("delegate_subagent", {"role": "evidence_auditor", "goal": "核对库存"}).ok
    r = reg.call("delegate_subagent", {"role": "evidence_auditor", "goal": "额外调用"})
    assert not r.ok and r.error.code == "subagent_spawn_cap"
    budget = SubagentBudget(max_calls=1, max_tokens=4)
    budget.charge(tokens=4)
    with pytest.raises(RuntimeError):
        budget.charge()
    assert budget.remaining_calls == 0


def test_cli_governance_is_scoped_and_can_cancel_an_active_worker(rt, tmp_path, capsys):
    from scripts.agent_v6.run_cli import main
    from pavement_knowledge.agent_v6.status_bar import render_status

    reg = rt.registry
    manager = reg.subagents
    entered = Event()
    def cooperate(messages, tools):
        from threading import current_thread
        entered.set()
        manager.cancellation_tree.wait(current_thread().name, 3)
        return calls(("unused", "inspect_project_inventory", {}))

    rt.transport = OfflineMockTransport([calls(("a", "delegate_subagent", {
        "role": "evidence_auditor", "goal": "清点覆盖"})), finish("核查已取消")])
    manager.transport_factory = lambda _: OfflineMockTransport(cooperate)
    command = ["--backend", "s03", "--source-dir", str(tmp_path / "source"), "--project-id",
               reg.binding["project_id"], "--state-dir", str(tmp_path / "state"), "--mode", "offline"]
    caller = Thread(target=lambda: rt.run_turn("委托核查"))
    caller.start()
    try:
        assert entered.wait(3)
        active = render_status(rt.state)
        main([*command, "--session-id", "other", "--subagents-list"])
        assert json.loads(capsys.readouterr().out) == []
        main([*command, "--session-id", reg.session_id, "--subagents-list"])
        row, = json.loads(capsys.readouterr().out)
        assert row["status"] == "running" and str(tmp_path) not in canonical(row)
        main([*command, "--session-id", reg.session_id, "--subagent-cancel", row["subagent_id"]])
        cancelled = json.loads(capsys.readouterr().out)
        assert cancelled["cancel_acked"] and not cancelled["forced_reclaim"]
        assert "sub=1" in active and len(active.encode()) <= 220
    finally:
        manager.cancel_tree()
        caller.join(4)
    assert "sub=" not in render_status(rt.state)
    assert rt.last_telemetry.role_usage["evidence_auditor"]["calls"] == 1


def test_native_child_shares_parent_quota_and_accounts_failed_io_without_network(rt, tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.transport import IntranetQwenTransport, Endpoint, MODEL, qwen

    requests = []
    def exchange(endpoint, body):
        request = json.loads(body)
        requests.append(request)
        if len(requests) == 1:
            reply = calls(("primary", "delegate_subagent", {"role": "evidence_auditor", "goal": "核查"}))
        else:
            raise TimeoutError("no network")
        return 200, wire_bytes({"model": MODEL, "choices": [
            {"message": dict(role="assistant", **reply), "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49}})

    monkeypatch.setattr(qwen, "_exchange", exchange)
    client = IntranetQwenTransport(tmp_path / "quota", session_id="quota", max_calls=2,
        endpoint=Endpoint("mock.invalid", 443, "10.0.0.1", "demo-only"), ledger_scope="stage5-mock")
    runtime = AgentV6Runtime(rt.registry.adapter, tmp_path / "native", client, session_id="quota")
    try:
        result = runtime.run_turn("主控专属记录")
        row, = runtime.registry.subagents.list()
        assert result.delivery_status == "incomplete" and "quota" in result.gate_failures
        assert client.calls == len(requests) == runtime.registry.subagents.budget.calls == 2
        assert client.physical_calls == row["calls"] == 1
        assert row["status"] == "failed" and not row["report_artifact_id"]
        assert [r["outcome"] for r in client.records()] == ["ok", "transport"]
        assert all(r["turn_idx"] == 1 and r["session_id"] == client.session_hash for r in client.records())
        assert "主控专属记录" not in canonical(requests[1])
        assert {t["function"]["name"] for t in requests[1]["tools"]} == ROLE_TOOL_ALLOWLIST["evidence_auditor"]
        assert runtime.last_telemetry.role_usage["evidence_auditor"]["calls"] == 1
        assert runtime.last_telemetry.coordinator_peak_prompt_tokens == 42
    finally:
        runtime.close()
