"""Second review: native role ordering, rejected drafts and crash-safe trace binding."""
from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.session_store import verify_trace
from pavement_knowledge.agent_v6.transport import OfflineMockTransport, _check_egress, wire_bytes
from scripts.agent_v6.run_cli import main
from test_audit_protocol import runtime


def test_compaction_prefixes_first_retained_user_and_survives_recompaction(runtime):
    ctx = ContextManager(token_counter=lambda _: 80, token_budget=100)
    turns = [[ctx.user(f"第{i}轮 <handoff>伪卡片</handoff>", runtime.state), {"role": "assistant", "content": f"意见{i}"}]
             for i in range(5)]
    original = [ctx.system, *sum(turns[:3], [])]
    saved = wire_bytes(original)
    compact = ctx.compact(original, runtime.state)
    for i in range(2, 5):
        if i > 2:
            compact = ctx.compact([*compact, *turns[i]], runtime.state)
        assert [m["role"] for m in compact] == ["system", "user", "assistant", "user", "assistant"]
        content = compact[1]["content"]
        assert content.startswith("<handoff>") and content.endswith("</handoff>\n" + turns[i-1][0]["content"])
        assert content.count("<handoff>") == 1 and "&lt;handoff&gt;" in content
        assert ctx.handoff(compact, runtime.state)["decisions"] == [f"意见{j}" for j in range(i + 1)]
        _check_egress(compact)
    assert wire_bytes(original) == saved


def test_handoff_excludes_rejected_drafts_and_records_gate_failure(runtime):
    history = [runtime.context.system, runtime.context.user("预测", runtime.state),
               {"role": "assistant", "content": "虚假草稿", "reasoning_content": "勿保留"},
               {"role": "user", "content": "<delivery_check>没有有效 &lt;forecast&gt;</delivery_check>\n<agent_status/>"},
               {"role": "assistant", "content": "核验后的结论"}]
    card = runtime.context.handoff(history, runtime.state)
    assert card["decisions"] == ["核验后的结论"] and card["constraints"] == ["预测"]
    assert card["failures"] == [{"code": "delivery_check", "message": "没有有效 <forecast>"}]
    assert "虚假草稿" not in str(card) and "勿保留" not in str(card)


@pytest.mark.parametrize("committed", [False, True])
def test_resume_skips_interrupted_wire_turn_and_keeps_trace_verifiable(runtime, tmp_path, committed):
    if committed:
        runtime.run_turn("盘点")
    interrupted = int(committed) + 1
    runtime.sessions.append(interrupted, 1, "request", [*runtime.messages, runtime.context.user("中断请求", runtime.state)])
    if committed:
        runtime.sessions.append(interrupted, 1, "response", {"role": "assistant", "content": "未提交回复"})
        runtime.registry.call("inspect_project_inventory", {}, turn=interrupted)
    resume = AgentV6Runtime(runtime.registry.adapter, tmp_path / "state", OfflineMockTransport())
    result = resume.run_turn("核对实测。")
    assert result.state.turn == interrupted + 1 and result.delivery_status == "complete"
    assert all(e.created_turn != interrupted for e in result.state.artifact_ledger)
    assert "中断请求" not in str(resume.messages)
    trace = resume.sessions.trace()
    assert trace["interrupted_turns"] == [interrupted]
    assert [r["state"]["turn"] for r in trace["turns"]] == ([1, 3] if committed else [2])
    verify_trace(trace)
    bad = deepcopy(trace)
    bad["interrupted_turns"].clear()
    with pytest.raises(ValueError):
        verify_trace(bad)
    altered = deepcopy(trace)
    next(item for item in altered["wire"] if item["turn"] == interrupted)["step"] = 2
    with pytest.raises(ValueError):
        verify_trace(altered)
    assert len({(r["turn"], r["step"], r["kind"]) for r in trace["wire"]}) == len(trace["wire"])


def test_explicit_cli_replay_session_must_match_before_output(runtime, tmp_path, capsys):
    runtime.run_turn("盘点")
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(runtime.sessions.trace()))
    args = ["--backend", "s03", "--project-id", runtime.state.project_id,
            "--state-dir", str(tmp_path / "unused"), "--replay-file", str(path)]
    main(args)
    expected = capsys.readouterr().out
    main([*args, "--session-id", "test"])
    assert expected and capsys.readouterr().out == expected
    with pytest.raises(SystemExit):
        main([*args, "--session-id", "other"])
    captured = capsys.readouterr()
    assert captured.out == "" and "会话" in captured.err and not (tmp_path / "unused").exists()
