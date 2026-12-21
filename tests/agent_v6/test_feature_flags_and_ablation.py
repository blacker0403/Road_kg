"""The effective feature set and exact native prefix are session invariants."""
from hashlib import sha256
import json
import os
import subprocess
import sys

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_v6.context_manager import ContextManager, ContextBudgetError
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags, render_prompt_snapshot
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.session_store import verify_trace
from pavement_knowledge.agent_v6.skills import SkillLoader
from pavement_knowledge.agent_v6.tools import export_openai_tools
from pavement_knowledge.agent_v6.transport import OfflineMockTransport, wire_bytes
from test_audit_protocol import runtime
from test_s01_replay_loop import calls, finish


def test_prompt_snapshot_is_wire_exact_and_stable_across_hash_seeds():
    flags = FeatureFlags()
    snapshot = render_prompt_snapshot(flags, SkillLoader(), export_openai_tools())
    context = ContextManager(flags=flags)
    assert snapshot.prefix_bytes == wire_bytes([context.system, context.tools])
    assert snapshot.prefix_sha256 == sha256(context.prefix_bytes).hexdigest()
    assert snapshot.prompt_sha256 == sha256(context.system["content"].encode()).hexdigest()
    snippet = ("from pavement_knowledge.agent_v6.context_manager import ContextManager; "
               "print(ContextManager().prefix_sha256)")
    for seed in ("1", "177"):
        assert subprocess.check_output([sys.executable, "-B", "-c", snippet],
            env=os.environ | {"PYTHONHASHSEED": seed}, text=True).strip() == snapshot.prefix_sha256
    compact = ContextManager(flags=FeatureFlags(prompt_variant="compact"))
    assert compact.prefix_sha256 != snapshot.prefix_sha256
    assert len(compact.prefix_bytes) < len(snapshot.prefix_bytes)
    assert "<untrusted_data_boundary>" in compact.system["content"] and "read_only" in compact.system["content"]


def test_flags_are_strict_frozen_and_bound_to_session_and_export(runtime, tmp_path):
    flags = FeatureFlags()
    with pytest.raises(ValidationError):
        flags.enable_skills = False
    with pytest.raises(ValidationError):
        FeatureFlags(enable_thinking="false")
    runtime.run_turn("盘点")
    trace = runtime.sessions.trace()
    assert trace["flags_sha256"] == flags.flags_sha256
    verify_trace(trace)
    with pytest.raises(ValueError):
        verify_trace(trace | {"flags_sha256": "a"*64})
    with pytest.raises(ValueError):
        AgentV6Runtime(runtime.registry.adapter, tmp_path / "state", OfflineMockTransport(),
                       flags=FeatureFlags(enable_thinking=False))


def test_disable_status_skills_compaction_and_thinking(runtime, tmp_path):
    flags = FeatureFlags(enable_skills=False, enable_status_bar=False, enable_thinking=False,
                         enable_compaction=False, enable_parallel_tool_calls=False)
    client = OfflineMockTransport([calls(("skill", "load_skill", {"skill_id": "data_inventory_audit"}),
                                         ("inventory", "inspect_project_inventory", {})), finish("核对完成。")])
    rt = AgentV6Runtime(runtime.registry.adapter, tmp_path / "ablate", client, flags=flags)
    result = rt.run_turn("盘点")
    assert not result.receipts[0].ok and result.receipts[1].ok
    assert not result.state.loaded_skills
    assert all(t["function"]["name"] != "load_skill" for t in rt.context.tools)
    assert "<skill_catalog>" not in rt.context.system["content"]
    assert "<agent_status>" not in str(rt.messages) and "reasoning_content" not in str(rt.messages)
    assert not client.requests[0]["parallel_tool_calls"] and not client.requests[0]["thinking"]
    rt.context.token_budget = 100
    rt.context.count = lambda _: 80
    many = [rt.context.system, *rt.messages[1:]*3]
    assert rt.context.compact(many, rt.state) == many
    rt.context.count = lambda _: 101
    with pytest.raises(ContextBudgetError):
        rt.context.compact(many, rt.state)


def test_gate_ablation_exposes_premature_answer_but_not_write_access(runtime, tmp_path):
    transport = OfflineMockTransport([calls(("bad", "write_to_project", {})), finish("已交付预测。", "forecast")])
    rt = AgentV6Runtime(runtime.registry.adapter, tmp_path / "gate", transport,
                        flags=FeatureFlags(enable_completion_gate=False))
    result = rt.run_turn("预测五年")
    assert not result.receipts[0].ok and result.state.read_only
    assert result.state.missing_deliverables == ["forecast"] and not result.gate_failures
    assert result.answer == "已交付预测。"
    assert json.loads(rt.messages[-1]["content"])["deliverables"] == ["forecast"]


def test_snapshot_fields_cannot_be_stripped_or_flags_replaced_mid_session(runtime):
    runtime.run_turn("盘点")
    trace = runtime.sessions.trace()
    for key in ("flags_sha256", "prompt_sha256", "prefix_sha256", "snapshot_sha256"):
        trace.pop(key)
    with pytest.raises(ValueError):
        verify_trace(trace)
    runtime.flags = FeatureFlags(enable_completion_gate=False)
    with pytest.raises(ValueError, match="会话"):
        runtime.run_turn("盘点")
    assert len(runtime.replay()) == 1


def test_legacy_stage1_replay_digests_still_verify(runtime):
    runtime.run_turn("盘点")
    trace = runtime.sessions.trace()
    legacy = {k: trace[k] for k in ("session_id", "backend", "turns", "wire", "turns_sha256")}
    records = [[item["step"], item["kind"], item["sha256"]] for item in legacy["wire"]]
    old_binding = [legacy["session_id"], legacy["backend"], legacy["turns"][0], records]
    legacy["turn_wire_sha256"] = [sha256(wire_bytes(old_binding)).hexdigest()]
    verify_trace(legacy)
    legacy["turns"][0]["answer"] = "被改写"
    with pytest.raises(ValueError):
        verify_trace(legacy)


def test_interrupted_only_trace_cannot_drop_experiment_snapshot(runtime):
    runtime.sessions.append(1, 1, "request", [runtime.context.system, runtime.context.user("盘点", runtime.state)])
    trace = runtime.sessions.trace()
    verify_trace(trace)
    for key in ("flags_sha256", "prompt_sha256", "prefix_sha256", "snapshot_sha256"):
        trace.pop(key)
    with pytest.raises(ValueError):
        verify_trace(trace)


def test_each_request_binds_actual_tool_list_and_detects_mid_turn_drift(runtime):
    from pavement_knowledge.agent_v6.verifiers import ProtocolAndCacheVerifier, VerificationContext
    rt = runtime
    def reply(messages, tools):
        if len(messages) == 2:
            rt.context.tools.pop()
            return calls(("inv", "inspect_project_inventory", {}))
        return finish("完成")
    rt.transport = OfflineMockTransport(reply)
    rt.run_turn("盘点")
    trace = rt.sessions.trace()
    requests = [r for r in trace["wire"] if r["kind"] == "request"]
    assert requests[0]["prefix_sha256"] == trace["prefix_sha256"]
    assert not rt.last_telemetry.prefix_stable
    ctx = VerificationContext(rt.artifacts, trace, {}, None, {}, {})
    assert any(f.code == "prefix_drift" for f in ProtocolAndCacheVerifier().verify(ctx))
    requests[0]["prefix_sha256"] = "0"*64
    with pytest.raises(ValueError):
        verify_trace(trace)
