"""The installed SDK is exercised with in-memory create/update endpoints only."""
import json

import langsmith

from pavement_knowledge.agent_v6 import observability as obs
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.transport import (
    DeepSeekTransport, Endpoint, IntranetQwenTransport, MODEL, OfflineMockTransport, qwen, wire_bytes)
from test_audit_protocol import runtime
from test_s01_replay_loop import calls, finish


class MemoryClient:
    def __init__(self):
        self.posts, self.patches = [], []

    def create_run(self, **kwargs):
        self.posts.append(kwargs)

    def update_run(self, **kwargs):
        self.patches.append(kwargs)


def test_manual_sdk_tree_usage_and_no_automatic_capture(runtime, tmp_path, monkeypatch):
    client = MemoryClient()
    flags = FeatureFlags(enable_langsmith=True)
    spy = obs.LangSmithTraceSink(flags, client=client)
    path = tmp_path / "private"
    secret = "never-leave-this-machine"
    replies = iter([calls(("one", "inspect_project_inventory", {})), finish("核对成功。", "inventory")])

    def exchange(endpoint, body):
        assert langsmith.get_tracing_context()["enabled"] is False
        msg = {"role": "assistant", **next(replies)}
        choice = dict(finish_reason="tool_calls" if msg.get("tool_calls") else "stop", message=msg)
        return 200, wire_bytes(dict(model=MODEL, choices=[choice], usage=dict(
            prompt_tokens=100, completion_tokens=25, total_tokens=125,
            prompt_tokens_details={"cached_tokens": 75}, completion_tokens_details={"reasoning_tokens": 7})))

    monkeypatch.setattr(qwen, "_exchange", exchange)
    model = IntranetQwenTransport(path, endpoint=Endpoint("offline.invalid", 443, "10.0.0.1", secret))
    rt = AgentV6Runtime(runtime.registry.adapter, path, model, flags=flags, emitter=obs.TraceEmitter(spy))
    result = rt.run_turn("只盘点测试标签 canary-customer。")
    assert result.delivery_status == "complete" and model.calls == 2
    telemetry = obs.TurnTelemetry.model_validate_json((path / "telemetry.jsonl").read_text())
    assert telemetry.name == "agent_v6.turn" and telemetry.run_type == "chain"
    assert telemetry.flags_sha256 == flags.flags_sha256 and telemetry.prefix_stable
    assert model.last_usage.cached_input_tokens == 75 and model.last_usage.reasoning_tokens == 7
    assert sum(s.usage.total_tokens for s in telemetry.spans if s.usage) == 250
    root, *children = client.posts
    assert root["name"] == "agent_v6.turn" and root["run_type"] == "chain"
    assert {r["name"] for r in children} == {"agent_v6.preflight", "agent_v6.llm_call",
                                             "agent_v6.tool_call", "agent_v6.delivery_gate"}
    assert all(r["parent_run_id"] == root["id"] for r in children)
    assert {p["run_id"] for p in client.patches} == {r["id"] for r in client.posts}
    payload = str([client.posts, client.patches, telemetry])
    for forbidden in (secret, "canary-customer", "核对成功", "reasoning_content", rt.state.project_id,
                      "原始数据", "source_record_id", "检测.csv"):
        assert forbidden not in payload


def test_privacy_blocked_turn_writes_only_redacted_local_event(runtime, tmp_path):
    folder = tmp_path / "redacted"
    rt = AgentV6Runtime(runtime.registry.adapter, folder, DeepSeekTransport())
    assert rt.run_turn("读取 /private/tmp/sensitive-canary.csv").delivery_status == "incomplete"
    event = json.loads((folder / "telemetry.jsonl").read_text())
    assert event["outcome"] == "privacy_blocked" and not list(rt.sessions.wire())
    assert not any("sensitive-canary" in str(p.read_bytes()) for p in folder.rglob("*") if p.is_file())


def test_allowlist_validates_values_and_checks_post_and_patch(runtime, tmp_path, monkeypatch):
    assert obs.langsmith_safe_payload({"turn": 1, "prompt_tokens": 20, "prompt": "hidden",
                                       "unexpected_tokens": "hidden"}) == {"turn": 1, "prompt_tokens": 20}
    for data in ({"tool_name": "arbitrary"}, {"artifact_id": "/tmp/raw"}, {"step": True},
                 {"error_code": "name@example.com"}, {"session_hash": "not-a-digest"}):
        assert not obs.langsmith_safe_payload(data)
    assert not obs.langsmith_safe_payload({"status": "complete"}, secret="complete")
    client = MemoryClient()
    flags = FeatureFlags(enable_langsmith=True)
    sink = obs.LangSmithTraceSink(flags, client=client)
    rt = AgentV6Runtime(runtime.registry.adapter, tmp_path / "check", OfflineMockTransport(),
                        flags=flags, emitter=obs.TraceEmitter(sink))
    monkeypatch.setattr(obs, "private_payload", lambda value: True)
    assert rt.run_turn("盘点").delivery_status == "complete"
    assert not client.posts and not client.patches
    assert "privacy" in (tmp_path / "check" / "telemetry.jsonl").read_text()


def test_offline_and_configuration_switches_and_sdk_timeout(runtime, tmp_path, monkeypatch):
    constructed = []
    monkeypatch.setattr(obs, "Client", lambda **kw: constructed.append(kw) or MemoryClient())
    monkeypatch.setenv("LANGSMITH_API_KEY", "local-test-only")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    flags = FeatureFlags(enable_langsmith=True)
    assert not obs.LangSmithTraceSink(flags, offline=True).enabled
    assert not obs.LangSmithTraceSink(FeatureFlags()).enabled
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    assert not obs.LangSmithTraceSink(flags).enabled
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "")
    assert not obs.LangSmithTraceSink(flags).enabled and not constructed
    monkeypatch.setenv("LANGSMITH_API_KEY", "local-test-only")
    assert obs.LangSmithTraceSink(flags).enabled
    assert constructed[0]["omit_traced_runtime_info"] and constructed[0]["timeout_ms"] == 5000
    client = MemoryClient()
    def timeout(**kwargs):
        raise TimeoutError("do not record this exception")
    client.create_run = timeout
    sink = obs.LangSmithTraceSink(flags, client=client)
    rt = AgentV6Runtime(runtime.registry.adapter, tmp_path / "timeout", OfflineMockTransport(),
                        flags=flags, emitter=obs.TraceEmitter(sink))
    assert rt.run_turn("盘点").delivery_status == "complete"
    assert "do not record" not in (tmp_path / "timeout" / "telemetry.jsonl").read_text()


def test_offline_runtime_does_not_emit_to_noninjected_sink(runtime, tmp_path, monkeypatch):
    client = MemoryClient()
    flags = FeatureFlags(enable_langsmith=True)
    monkeypatch.setattr(obs, "Client", lambda **kwargs: client)
    sink = obs.LangSmithTraceSink(flags, settings={"LANGSMITH_API_KEY": "synthetic-test-only",
                                                  "LANGSMITH_TRACING": "true"})
    assert sink.enabled
    rt = AgentV6Runtime(runtime.registry.adapter, tmp_path / "isolation", OfflineMockTransport(),
                        flags=flags, emitter=obs.TraceEmitter(sink))
    rt.run_turn("盘点")
    assert not client.posts and not client.patches


def test_unknown_tool_span_dropped_with_warning_and_no_sdk_patch(runtime, tmp_path):
    client = MemoryClient()
    flags = FeatureFlags(enable_langsmith=True)
    sink = obs.LangSmithTraceSink(flags, client=client)
    rt = AgentV6Runtime(runtime.registry.adapter, tmp_path / "untrusted",
        OfflineMockTransport([calls(("x", "unknown_customer_input", {})), finish("未取得结果。")]),
        flags=flags, emitter=obs.TraceEmitter(sink))
    rt.run_turn("只读")
    assert "langsmith_privacy_drop" in rt.last_telemetry.warnings
    assert client.posts and not any(c["name"] == "agent_v6.tool_call" for c in client.posts)
    assert len(client.posts) == len(client.patches)
    assert "unknown_customer_input" not in (tmp_path / "untrusted/telemetry.jsonl").read_text()


def test_charged_private_reply_retains_only_usage_and_quota_is_not_a_call(runtime, tmp_path, monkeypatch):
    def exchange(endpoint, body):
        msg = {"role": "assistant", "content": "本地位置 /private/tmp/never-retain-me.csv"}
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(message=msg, finish_reason="stop")],
                                   usage={"prompt_tokens": 23, "completion_tokens": 7}))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    root = tmp_path / "quota"
    model = IntranetQwenTransport(root, max_calls=1,
        endpoint=Endpoint("offline.invalid", 443, "10.0.0.1", "offline-secret"))
    rt = AgentV6Runtime(runtime.registry.adapter, root, model)
    assert rt.run_turn("盘点").gate_failures == ["privacy"]
    assert [s.usage.total_tokens for s in rt.last_telemetry.spans if s.usage] == [30]
    assert not any(b"never-retain-me" in p.read_bytes() for p in root.rglob("*") if p.is_file())
    assert rt.run_turn("盘点").gate_failures == ["quota"]
    assert model.calls == 1 and not any(s.name == "agent_v6.llm_call" for s in rt.last_telemetry.spans)


def test_fixed_width_host_ids_survive_phone_substrings_without_hiding_pii(runtime):
    from pavement_knowledge.agent_v6.transport import _check_egress, InferenceError
    from pavement_knowledge.agent_v6.schemas import ToolReceipt
    from pavement_knowledge.agent_v6.verifiers import PrivacyEgressVerifier, VerificationContext
    import pytest
    phone = "13812345678"
    aid, digest = "art_a13812345678bcde", ("a" + phone + "f"*20)*2
    fields = dict(session_hash=digest, project_hash=digest, artifact_id=aid)
    assert obs.langsmith_safe_payload(fields) == fields
    assert not obs.langsmith_safe_payload(fields, secret=phone)
    card = dict(binding=[digest[:32], "1", digest], artifact_ids=[aid], decisions=[f"见 {aid}"])
    user = f"<handoff>{json.dumps(card)}</handoff>\n<user_request>盘点</user_request>\n<agent_status>{aid}</agent_status>"
    receipt = ToolReceipt(ok=True, tool_name="inspect_project_inventory", artifact_id=aid,
                          artifact_kind="inventory", status="complete", summary="盘点", metrics={"data_version": digest})
    messages = [dict(role="user", content=user), dict(role="assistant", content=aid,
        tool_calls=[{"id": "call_" + digest[:32], "function": {"arguments": json.dumps({"artifact_id": aid})}}]),
        dict(role="tool", content=receipt.model_dump_json())]
    _check_egress(messages)
    trace = {"wire": [dict(kind="request", body=messages, turn=1, step=1)]}
    ctx = VerificationContext(runtime.artifacts, trace, {}, None, {}, {}, langsmith_payloads=[fields])
    assert not PrivacyEgressVerifier().verify(ctx)
    for role in ("user", "assistant"):
        with pytest.raises(InferenceError):
            _check_egress([dict(role=role, content=f"{aid} 联系 {phone}")])
    with pytest.raises(InferenceError):
        _check_egress(messages, secret=phone)


def test_falsy_sdk_client_and_env_replicas_never_escape_injected_destination(runtime, tmp_path, monkeypatch):
    from langsmith import run_trees
    class EmptyClient(MemoryClient):
        def __len__(self):
            return 0
    def unexpected(*args, **kwargs):
        raise AssertionError("default SDK fallback")
    monkeypatch.setattr(run_trees, "get_cached_client", unexpected)
    monkeypatch.setenv("LANGSMITH_RUNS_ENDPOINTS", '{"https://other.invalid":"dummy-key"}')
    client, flags = EmptyClient(), FeatureFlags(enable_langsmith=True)
    sink = obs.LangSmithTraceSink(flags, client=client)
    rt = AgentV6Runtime(runtime.registry.adapter, tmp_path / "sdk", OfflineMockTransport(), flags=flags,
                        emitter=obs.TraceEmitter(sink))
    rt.run_turn("盘点")
    assert len(client.posts) == len(client.patches) > 1 and not rt.last_telemetry.warnings
    assert "other.invalid" not in str(client.posts + client.patches)


def test_local_telemetry_failure_does_not_cancel_checkpoint(runtime, monkeypatch):
    def unavailable(event):
        raise OSError("sensitive-local-path")
    monkeypatch.setattr(runtime.local_trace, "emit", unavailable)
    turn = runtime.run_turn("盘点")
    assert turn.delivery_status == "complete" and runtime.replay() == [turn]
    assert runtime.last_telemetry.warnings == ["local_trace_unavailable"]
