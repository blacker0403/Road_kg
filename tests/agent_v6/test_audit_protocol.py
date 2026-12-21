"""The native chat template distinguishes a real commission from delivery feedback."""
import json

import pytest

from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from test_aci_tools import make_s03
from test_s01_replay_loop import calls, finish


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "source"
    adapter = DomainAdapter("s03", root, make_s03(root))
    return AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport())


def test_gate_retry_keeps_rejected_assistant_then_user_feedback_and_real_turn_boundary(runtime):
    bad = finish("交付预测。", "forecast") | {"reasoning_content": "对照委托"}
    runtime.transport = OfflineMockTransport([
        calls(("ready", "assess_planning_readiness", {})), bad,
        calls(("forecast", "run_performance_forecast", {})), finish("部分可推演。", "forecast"),
    ])
    result = runtime.run_turn("做五年预测。")
    assert result.delivery_status == "partial" and len(result.gate_failures) == 1
    requests = [r["messages"] for r in runtime.transport.requests]
    assert [m[-1]["role"] for m in requests] == ["user", "tool", "user", "tool"]
    assert requests[2][-2] == {"role": "assistant", **bad}
    feedback = requests[2][-1]["content"]
    assert feedback.startswith("<delivery_check>") and "</delivery_check>\n<agent_status>" in feedback
    assert sum(m["role"] == "user" for m in requests[-1]) == 2
    ctx = ContextManager(token_budget=100, token_counter=lambda _: 80)
    old = [ctx.user("旧轮", result.state), {"role": "assistant", "content": "旧结论"}]
    recent = [*runtime.messages[1:], ctx.user("新轮", result.state)]
    compacted = ctx.compact([ctx.system, *old, *recent], result.state)
    assert compacted[1]["role"] == "user" and compacted[1]["content"].endswith("\n" + recent[0]["content"])
    assert compacted[2:] == recent[1:]
    assert feedback not in ctx.handoff(runtime.messages, result.state)["constraints"]


def test_all_segments_respects_inventory_opt_out_view_and_continuation(runtime):
    first = runtime.run_turn("请做五年预测。", scope={"route": "G1"})
    forecast = first.receipts[-1].artifact_id
    for prompt, tool in (("只盘点全部路段。", "inspect_project_inventory"),
                         ("全部路段，不预测。", "inspect_project_inventory"),
                         ("请打开已有的全部路段五年预测表。", "inspect_artifact"),
                         ("给我看看全部路段的上轮预测表。", "inspect_artifact")):
        result = runtime.run_turn(prompt)
        assert "forecast" not in result.state.required and not result.gate_failures
        assert [r.tool_name for r in result.receipts] == [tool]
        if tool == "inspect_artifact":
            assert result.receipts[0].artifact_id == forecast
    expanded = runtime.run_turn("将范围扩大到全部路段。")
    assert expanded.state.required == ["forecast"]
    assert expanded.receipts[0].tool_name == "run_performance_forecast"
    assert expanded.receipts[0].artifact_id != forecast


def test_artifact_extraction_requires_strict_identifier_boundaries(runtime):
    state = runtime.state
    ordinary = "start_m 和 restart_measure，xxart_0123456789abcdef，art_0123456789abcdef_more。"
    assert not runtime.gate.check(ordinary, state)[1]
    aid = "art_0123456789abcdef"
    assert runtime.gate.check("打开" + aid + "。", state)[1]
    history = [runtime.context.user(ordinary, state), {"role": "assistant", "content": "见（" + aid + "）。"}]
    assert runtime.context.handoff(history, state)["artifact_ids"] == [aid]


def test_handoff_is_bounded_and_compaction_rechecks_last_two_turns(runtime):
    from pavement_knowledge.agent_v6.transport import wire_bytes

    state = runtime.state
    ctx = ContextManager(tools=[], token_budget=10000, token_counter=len)
    history = [ctx.system]
    for index in range(80):
        key = f"c{index}"
        aid = f"art_{index:016x}"
        history.extend([ctx.user(f"保留范围 {index} " + "A"*500, state),
                        {"role": "assistant", **calls((key, "inspect_artifact", {"artifact_id": aid})),
                         "reasoning_content": f"reason-{index}"},
                        {"role": "tool", "tool_call_id": key, "content": json.dumps({
                            "artifact_id": aid, "preview": [{"derived": "x"*6500}],
                            "error": {"code": f"gap-{index}", "message": "y"*400}})},
                        {"role": "assistant", "content": f"决策 {index} " + "z"*600}])
    history.pop()
    raw = wire_bytes(history)
    handoff = ctx.handoff(history, state)
    assert len(wire_bytes(handoff)) <= 10000
    assert len(handoff["artifact_ids"]) == 80 and "决策 78" in str(handoff["decisions"])
    compact = ctx.compact(history, state)
    assert wire_bytes(history) == raw and len(wire_bytes([ctx.tools, compact])) <= ctx.token_budget
    assert compact[-1]["tool_call_id"] == "c79" and compact[-2]["reasoning_content"] == "reason-79"
    assert [c["id"] for r in compact for c in r.get("tool_calls", [])] == [
        r["tool_call_id"] for r in compact if r["role"] == "tool"]
    assert len(ctx.handoff(compact, state)["artifact_ids"]) == 80
    # A single oversized active trajectory has no earlier user boundary to cut at.
    active = [ctx.system, *history[-3:]]
    ctx.token_budget = len(wire_bytes([ctx.tools, active])) - 4000
    slim = ctx.compact(active, state)
    assert len(wire_bytes([ctx.tools, slim])) <= ctx.token_budget
    assert slim[2] == active[2] and slim[3]["tool_call_id"] == "c79"


def test_unfit_frozen_prefix_never_sends_an_over_budget_request(runtime):
    runtime.context.token_budget = 8
    result = runtime.run_turn("盘点。")
    assert result.delivery_status == "incomplete" and "预算" in result.answer
    assert runtime.transport.requests == [] and not list(runtime.sessions.wire())


def test_cli_verifies_all_turns_and_wire_bindings_before_show(runtime, tmp_path, capsys):
    from copy import deepcopy
    from scripts.agent_v6.run_cli import main

    runtime.run_turn("盘点。")
    runtime.run_turn("查询实测。")
    original = runtime.sessions.trace()
    path = tmp_path / "trace.json"
    args = ["--backend", "s03", "--project-id", runtime.state.project_id, "--state-dir", str(tmp_path / "unused"),
            "--replay-file", str(path)]
    path.write_text(json.dumps(original, ensure_ascii=False))
    main(args)
    assert "[complete]" in capsys.readouterr().out and not (tmp_path / "unused").exists()
    for mutate in (lambda t: t["turns"][1].update(answer="篡改"),
                   lambda t: t["turns"][1]["receipts"][0].update(summary="伪造"),
                   lambda t: t["turns"].reverse(),
                   lambda t: t["wire"][0].update(turn=2),
                   lambda t: t["wire"][1].update(step=4),
                   lambda t: t["wire"][0]["body"][-1].update(content="旧请求"),
                   lambda t: t["wire"].pop(),
                   lambda t: t.pop("wire"),
                   lambda t: t.pop("turns_sha256")):
        corrupted = deepcopy(original)
        mutate(corrupted)
        path.write_text(json.dumps(corrupted, ensure_ascii=False))
        with pytest.raises(SystemExit):
            main(args)
        captured = capsys.readouterr()
        assert not captured.out and "回放" in captured.err


def test_handoff_prioritizes_artifact_ids_over_optional_history(runtime):
    from pavement_knowledge.agent_v6.transport import wire_bytes

    references = [f"art_{i:016x}" for i in range(250)]
    history = [{"role": "assistant", "content": f"见 {aid} " + "已保留" * 100} for aid in references]
    card = runtime.context.handoff(history, runtime.state)
    assert card["artifact_ids"] == references and len(wire_bytes(card)) <= 10000
    assert card["archived"]["decisions"] > 0
