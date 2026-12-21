"""Cache invariants are checked against the actual offline wire, not reconstructed turns."""

from hashlib import sha256
import json

from pavement_knowledge.agent_v6.context_manager import ContextManager, bounded_receipt, strip_noise
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.schemas import split_handoff, LedgerEntry, ScopeBinding, SessionState, ToolReceipt
from pavement_knowledge.agent_v6.transport import OfflineMockTransport, wire_bytes
from test_aci_tools import TOOL_NAMES, make_s03
from test_s01_replay_loop import calls, finish


def test_frozen_prefix_and_exact_append_only_wire_across_five_turns(tmp_path):
    root = tmp_path / "s03"
    adapter = DomainAdapter("s03", root, make_s03(root))
    script = []
    for i in range(5):
        script.extend([
            calls((f"{i}-a", "inspect_project_inventory", {})),
            calls((f"{i}-b", "query_measured_records", {"limit": 1})),
            finish("已核对实测。"),
        ])
    transport = OfflineMockTransport(script)
    runtime = AgentV6Runtime(adapter, tmp_path / "state", transport, token_budget=1_000_000)
    for i in range(5):
        result = runtime.run_turn(f"第 {i + 1} 次核对 <PCI>。")
        assert result.delivery_status == "complete" and len(result.receipts) == 2
    requests = [body for _, _, kind, body in runtime.sessions.wire() if kind == "request"]
    assert len(requests) == len(transport.requests) == 15
    previous = []
    for index, (recorded, request) in enumerate(zip(requests, transport.requests, strict=True)):
        messages, tools = request["messages"], request["tools"]
        prefix = wire_bytes([messages[0], tools])
        assert sha256(prefix).hexdigest() == runtime.context.prefix_sha256
        assert prefix == runtime.context.prefix_bytes
        assert [spec["function"]["name"] for spec in tools] == TOOL_NAMES
        assert recorded == wire_bytes(messages)
        assert wire_bytes(messages[:len(previous)]) == wire_bytes(previous)
        turn, step = divmod(index, 3)
        assert sum(m["role"] == "user" for m in messages) == turn + 1
        last = messages[-1]
        assert last["content"].endswith("</agent_status>")
        if step == 0:
            assert last["role"] == "user"
            assert last["content"].startswith("<project_memory>") is (turn == 0)
            assert split_handoff(last["content"])[1].startswith(f"<user_request>第 {turn + 1} 次核对 &lt;PCI&gt;。</user_request>")
        else:
            assert last["role"] == "tool" and last["tool_call_id"] == f"{turn}-{'a' if step == 1 else 'b'}"
            assistant = messages[-2]
            assert assistant["reasoning_content"] == script[index - 1]["reasoning_content"]
            assert assistant["tool_calls"][0]["id"] == last["tool_call_id"]
        previous = messages


def test_l1_clips_preview_without_moving_past_unseen_rows_and_l2_preserves_protocol():
    original = ToolReceipt(
        ok=True, tool_name="inspect_artifact", artifact_id="art_page", status="complete", summary="回看",
        preview=[{"i": i, "note": "勘验记录" * 120} for i in range(15)],
    )
    options = {"filters": {"year": 2025}, "sort_by": "i", "descending": True}
    receipt = bounded_receipt(original, total=100, offset=8, options=options)
    assert len(receipt.model_dump_json()) <= 2500 and 0 < len(receipt.preview) < 15
    assert receipt.pagination.truncated and receipt.pagination.total_rows == 100
    assert receipt.pagination.next_args == {
        "artifact_id": "art_page", "limit": 15, "offset": 8 + len(receipt.preview), **options,
    }
    assert len(original.preview) == 15 and original.pagination is None
    wide = original.model_copy(update={"preview": [{"i": 8, "note": "X" * 6000}]})
    clipped = bounded_receipt(wide, total=1)
    assert clipped.pagination.truncated and clipped.preview[0]["i"] == 8
    assert len(clipped.model_dump_json()) <= 2500
    native = {"role": "assistant", **calls(("id", "inspect_project_inventory", {}))}
    assert strip_noise(native | {"logprobs": {}, "usage": {}, "refusal": None}) == native


def test_l3_only_above_threshold_preserves_recent_pairs_and_l4_carries_decisions():
    state = SessionState(
        session_id="local", project_id="project", data_version="2", parameter_version="fee-3",
        active_scope=ScopeBinding(route="G1", as_of_year=2025), loaded_skills=["data_inventory_audit"],
        artifact_ledger=[LedgerEntry(
            artifact_id="art_ffffffffffffffff", artifact_kind="inventory", created_turn=0,
            status="complete", scope_match=True, row_count=1, summary="清单", deliverable=True,
        )],
    )
    tokens = 75
    context = ContextManager(token_budget=100, token_counter=lambda _: tokens)
    turns = []
    for i in range(5):
        call = calls((f"a{i}", "query_measured_records", {"scope": {"year": 2020 + i}}),
                     (f"b{i}", "inspect_artifact", {"artifact_id": f"art_{i:016x}"}))
        turns.append([
            context.user(f"路段 {i} 预算上限 {i + 1} 万元", state),
            {**call, "role": "assistant", "reasoning_content": f"private-{i}"},
            {"role": "tool", "tool_call_id": f"a{i}", "content": json.dumps({"artifact_id": f"art_{i:016x}"})},
            {"role": "tool", "tool_call_id": f"b{i}", "content": json.dumps({"error": {"code": f"gap-{i}"}})},
            {"role": "assistant", "content": f"保留选项 {i}"},
        ])
    history = [context.system, *sum(turns[:4], [])]
    untouched = wire_bytes(history)
    assert context.compact(history, state) == history
    tokens = 76
    compact = context.compact(history, state)
    assert wire_bytes(history) == untouched
    assert compact[0] == context.system and compact[1]["content"].startswith("<handoff>")
    assert compact[1]["role"] == "user" and compact[1]["content"].endswith("\n" + turns[2][0]["content"])
    assert compact[2:] == turns[2][1:] + turns[3]
    assert b"private-0" not in wire_bytes(compact) and b"private-1" not in wire_bytes(compact)
    compact = context.compact(compact + turns[4], state)
    assert compact[1]["role"] == "user" and compact[1]["content"].endswith("\n" + turns[3][0]["content"])
    assert compact[2:] == turns[3][1:] + turns[4]
    handoff = context.handoff(compact, state)
    assert handoff["binding"] == ["project", "2", "fee-3"]
    assert handoff["active_scope"] == state.active_scope.summary()
    assert handoff["loaded_skills"] == state.loaded_skills
    assert set(handoff["artifact_ids"]) == {"art_ffffffffffffffff", *(f"art_{i:016x}" for i in range(5))}
    assert handoff["decisions"] == [f"保留选项 {i}" for i in range(5)]
    assert [row["code"] for row in handoff["failures"]] == [f"gap-{i}" for i in range(5)]
    assert "路段 0 预算上限 1 万元" in handoff["constraints"]
    assert turns[0][1]["tool_calls"][0]["function"] in handoff["constraints"]
    assert b"private-" not in wire_bytes(handoff)


def test_native_transport_pins_budget_and_preserves_thinking_without_network(tmp_path, monkeypatch):
    import pytest
    from pavement_knowledge.agent_v6.transport import (
        DeepSeekTransport, Endpoint, InferenceError, IntranetQwenTransport, MODEL, qwen,
    )

    sent = []
    native = {"role": "assistant", **calls(("audit", "inspect_project_inventory", {}))}

    def exchange(endpoint, body):
        sent.append(json.loads(body))
        choice = (dict(finish_reason="tool_calls", message=native) if len(sent) == 1 else
                  dict(finish_reason="stop", message={"role": "assistant", "content": "已核对。"}))
        return 200, wire_bytes(dict(model=MODEL, choices=[choice]))

    monkeypatch.setattr(qwen, "_exchange", exchange)
    endpoint = Endpoint("local.invalid", 443, "10.0.0.1", "local-test-placeholder")
    client = IntranetQwenTransport(tmp_path / "ledger", endpoint=endpoint, max_calls=2)
    messages = [{"role": "user", "content": "盘点"}]
    tools = ContextManager().tools
    messages.append(client.complete(messages, tools))
    messages.append({"role": "tool", "tool_call_id": "audit", "content": '{"ok":true}'})
    assert client.complete(messages, tools)["content"] == "已核对。"
    assert sent[1]["messages"][1] == native
    assert sent[0]["tools"] == sent[1]["tools"] == tools
    assert sent[1]["thinking"]["type"] == "enabled"
    assert [r["finish"] for r in client.records()] == ["tool_calls", "stop"]
    with pytest.raises(InferenceError, match="quota"):
        client.complete(messages, tools)
    with pytest.raises(InferenceError, match="privacy"):
        client.complete([{"role": "tool", "content": '{"artifact_kind":"cell_trace","preview":[{}]}'}], tools)
    with pytest.raises(InferenceError, match="deepseek_unconfigured"):
        DeepSeekTransport().complete(messages, tools)
    assert client.calls == len(sent) == 2
