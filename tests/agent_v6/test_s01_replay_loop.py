"""Replay the five S01 commissions through native assistant and tool messages."""

import json
from threading import Barrier, Event

import pytest

from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.transport import OfflineMockTransport, wire_bytes
from test_aci_tools import fingerprint, make_s03


def calls(*specs):
    return {
        "content": None,
        "reasoning_content": "核对当前委托与已生成成果",
        "tool_calls": [
            {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for cid, name, args in specs
        ],
    }


def finish(answer, *deliverables):
    return {"content": json.dumps({
        "answer": answer, "deliverables": list(deliverables), "artifact_ids": []
    }, ensure_ascii=False)}


def test_s01_replay_resume_and_cell_trace(tmp_path, monkeypatch):
    root, state_dir = tmp_path / "s03", tmp_path / "v6"
    pid = make_s03(root)
    before = fingerprint(root)
    store = ArtifactStore(state_dir)
    session = "s01"
    adapter = DomainAdapter("s03", root, pid)
    transport = OfflineMockTransport([
        calls(("inventory", "inspect_project_inventory", {})),
        finish("资料覆盖 2023–2025 年。"),
        calls(("preflight", "assess_planning_readiness", {})),
        finish("五年预测表已交付。", "forecast"),
        calls(("predict", "run_performance_forecast", {"horizon_years": 5})),
        finish("已生成五年预测表。10 段有预测，另 2 段缺基期。", "forecast"),
    ])
    runtime = AgentV6Runtime(adapter, state_dir, transport, session_id=session)
    first = runtime.run_turn("先盘点资料和缺项。")
    assert [r.artifact_kind for r in first.receipts] == ["inventory"]
    scope = {"route": "G1", "as_of_year": 2025, "metric": "PCI"}
    second = runtime.run_turn("用现有资料预测 G1 未来五年。", scope=scope, required=["forecast"])
    assert second.gate_failures and second.delivery_status == "partial"
    assert [r.artifact_kind for r in second.receipts] == ["readiness", "forecast"]
    forecast = second.receipts[-1]
    assert forecast.status == "partial"
    assert forecast.metrics["forecastable_segments"] == 10
    assert forecast.metrics["missing_baseline_segments"] == 2
    assert forecast.metrics["valid_values"] == 50
    original = forecast.artifact_id
    assert store.meta(session, original).knowledge_kind == "model_prediction"
    rows = sorted(store.read(session, original), key=lambda row: row["start_m"])
    assert len(rows) == 12
    for i, row in enumerate(rows):
        assert (row["direction"], row["start_m"], row["end_m"]) == ("上行", i * 100, (i + 1) * 100)
        if i < 10:
            assert [(p["year"], p["pci"]) for p in row["yearly"]] == [
                (2025 + h, 92 - i - 2 * h) for h in range(1, 6)
            ]
        else:
            assert not row["yearly"] and row["reason"]
    # Restart at a real boundary. Replaying history must never invoke a model or a domain engine.
    resumed = OfflineMockTransport([
        calls(("view", "inspect_artifact", {"artifact_id": original})),
        finish(f"已打开 {original}，共 50 个预测值。"),
        calls(("expand", "run_performance_forecast", {"scope": {"all_segments": True}})),
        finish("全部 12 段已列明，10 段可预测，2 段缺基期。", "forecast"),
    ])
    adapter = DomainAdapter("s03", root, pid)
    restarted = AgentV6Runtime(adapter, state_dir, resumed, session_id=session)
    assert wire_bytes(restarted.messages) == wire_bytes(runtime.messages)
    with monkeypatch.context() as patch:
        def no_compute(*args, **kwargs):
            raise AssertionError("replay or view tried to recompute")

        patch.setattr(adapter, "execute", no_compute)
        assert restarted.replay() == [first, second]
        assert not resumed.requests
        third = restarted.run_turn("把刚才的预测表打开。")
    assert third.state.active_scope.inherited_from_turn == 2
    assert [r.tool_name for r in third.receipts] == ["inspect_artifact"]
    assert third.receipts[0].artifact_id == original and third.receipts[0].ok
    assert len(store.list(session)) == 3
    fourth = restarted.run_turn("把范围扩至全部路段。", required=["forecast"])
    assert fourth.state.active_scope.all_segments and fourth.state.active_scope.route is None
    assert fourth.state.active_scope.as_of_year == 2025
    expanded = fourth.receipts[-1].artifact_id
    ledger = {entry.artifact_id: entry for entry in fourth.state.artifact_ledger}
    assert expanded != original and ledger[expanded].scope_match
    assert not ledger[original].scope_match and ledger[original].status == "superseded"
    assert ledger[expanded].row_count == 12
    assert fourth.delivery_status == "partial"
    assert len(store.read(session, original)) == 12

    audit = OfflineMockTransport([
        calls(("audit", "inspect_artifact", {"artifact_id": expanded}),
              ("cell", "trace_source_cells", {"artifact_id": expanded, "row_indices": [0]})),
        finish(f"上轮成果 {expanded} 部分完成，已核对基期原格。"),
    ])
    final = AgentV6Runtime(adapter, state_dir, audit, session_id=session)
    fifth = final.run_turn("上轮到底完成了多少？请核对第一段的原始单元格。")
    assert fifth.delivery_status != "incomplete" and not fifth.gate_failures
    assert [r.tool_name for r in fifth.receipts] == ["inspect_artifact", "trace_source_cells"]
    assert fifth.receipts[0].artifact_id == expanded
    cell = store.read(session, fifth.receipts[1].artifact_id)[0]
    assert cell["verified"] and cell["cell"] == "H26" and ">92</untrusted_source>" in cell["raw_value"]
    assert [m["tool_call_id"] for m in audit.requests[-1]["messages"] if m["role"] == "tool"][-2:] == [
        "audit", "cell"
    ]
    users = [m["content"] for m in final.messages if m["role"] == "user"]
    assert users[0].startswith("<project_memory>") and users[0].count("<user_request>") == 1
    assert sum(t.startswith("<user_request>") for t in users[1:]) == 4
    assert len(users) == 6 and users[2].startswith("<delivery_check>")
    saved = fingerprint(state_dir)
    assert final.replay() == [first, second, third, fourth, fifth]
    assert fingerprint(state_dir) == saved
    assert fingerprint(root) == before


def test_step_exhaustion_cannot_deliver_readiness_as_forecast(tmp_path):
    root = tmp_path / "s03"
    adapter = DomainAdapter("s03", root, make_s03(root))
    model = OfflineMockTransport([
        calls(("readiness", "assess_planning_readiness", {})),
        finish("五年预测表已交付。", "forecast"),
    ])
    runtime = AgentV6Runtime(adapter, tmp_path / "state", model, session_id="budget", max_steps=2)
    result = runtime.run_turn("生成五年预测表。", required=["forecast"])
    assert result.delivery_status == "incomplete" and result.gate_failures
    assert result.state.step == 2 and result.state.tool_calls == 1
    assert "forecast" in result.state.missing_deliverables
    assert "五年预测表已交付" not in result.answer


def test_parallel_reads_preserve_wire_order_and_project_binding(tmp_path, monkeypatch):
    root, state_dir = tmp_path / "source", tmp_path / "state"
    source_a, source_b = make_s03(root), make_s03(root)
    adapter = DomainAdapter("s03", root, source_a)
    original = adapter.execute
    together, second_done = Barrier(2, timeout=5), Event()

    def reverse_completion(name, args, scope):
        together.wait()
        if name == "inspect_project_inventory":
            assert second_done.wait(5)
        result = original(name, args, scope)
        if name == "query_measured_records":
            second_done.set()
        return result

    monkeypatch.setattr(adapter, "execute", reverse_completion)
    model = OfflineMockTransport([
        calls(("first", "inspect_project_inventory", {}), ("second", "query_measured_records", {})),
        finish("资料清单和实测明细已列出。"),
    ])
    runtime = AgentV6Runtime(adapter, state_dir, model, session_id="paired")
    result = runtime.run_turn("盘点并查询实测。")
    assert [r.tool_name for r in result.receipts if r.ok] == [
        "inspect_project_inventory", "query_measured_records"
    ]
    tools = [m for m in model.requests[-1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tools] == ["first", "second"]
    assert ["<agent_status>" in m["content"] for m in tools] == [False, True]
    with pytest.raises(ValueError):
        AgentV6Runtime(DomainAdapter("s03", root, source_b), state_dir, model, session_id="paired")


def test_offline_cli_trace_is_deterministic_and_read_only(tmp_path, capsys):
    from scripts.agent_v6.run_cli import main

    source, replay = tmp_path / "source", tmp_path / "requests.json"
    pid = make_s03(source)
    before = fingerprint(source)
    replay.write_text(json.dumps([
        "盘点资料和缺项。",
        {"text": "预测 G1 未来五年。", "scope": {"route": "G1", "as_of_year": 2025}},
        "查阅预测表。", "将范围扩大到全部路段。", "到底完成多少？请核验上轮第一段原格。",
    ]), encoding="utf-8")
    traces = []
    for i in range(2):
        state, trace = tmp_path / f"state{i}", tmp_path / f"trace{i}.json"
        args = ["--backend", "s03", "--source-dir", str(source), "--project-id", pid,
                "--state-dir", str(state), "--mode", "offline"]
        main([*args, "--replay-file", str(replay), "--trace-file", str(trace)])
        output = capsys.readouterr().out
        traces.append(trace.read_bytes())
        assert "10/12" in output and "H26" in output
        assert len(json.loads(traces[-1])["turns"]) == 5
        saved = fingerprint(state)
        main([*args, "--replay-file", str(trace)])
        assert capsys.readouterr().out == output and fingerprint(state) == saved
    assert traces[0] == traces[1]
    assert fingerprint(source) == before


def test_source_cannot_be_selected_as_state_and_batch_cannot_overrun_budget(tmp_path):
    import pytest
    source = tmp_path / "source"
    adapter = DomainAdapter("s03", source, make_s03(source))
    before = fingerprint(source)
    with pytest.raises(ValueError):
        AgentV6Runtime(adapter, source / "nested", OfflineMockTransport())
    assert not (source / "nested").exists() and fingerprint(source) == before
    model = OfflineMockTransport([calls(("a", "inspect_project_inventory", {}), ("b", "query_measured_records", {}))])
    runtime = AgentV6Runtime(adapter, tmp_path / "state", model, max_tool_calls_per_turn=1)
    result = runtime.run_turn("盘点和查询实测")
    assert result.delivery_status == "incomplete" and result.state.tool_calls == 0
    assert not runtime.artifacts.list("test") and not any(m.get("tool_calls") for m in runtime.messages)


def test_host_scope_and_five_year_delivery_cannot_be_narrowed_by_a_tool(tmp_path):
    root = tmp_path / "s03"
    adapter = DomainAdapter("s03", root, make_s03(root))
    model = OfflineMockTransport([
        calls(("short", "run_performance_forecast", {"horizon_years": 1})),
        finish("已生成预测。", "forecast"),
        calls(("subset", "run_performance_forecast", {"scope": {"end_m": 200}})),
        finish("已生成五年预测。", "forecast"),
        calls(("full", "run_performance_forecast", {"scope": {"all_segments": True}})),
        finish("12 段中有 10 段完成五年预测。", "forecast"),
    ])
    runtime = AgentV6Runtime(adapter, tmp_path / "state", model)
    result = runtime.run_turn("做全路段五年预测。")
    assert result.delivery_status == "partial" and len(result.gate_failures) == 2
    assert result.state.active_scope.all_segments and result.state.active_scope.horizon_years == 5
    assert [r.deliverable for r in result.state.artifact_ledger] == [False, False, True]
