"""Trace only structured operational metrics. Both remote transports are mocked."""
from contextlib import closing
import json
from unittest.mock import Mock

import httpx
import pytest

from pavement_knowledge.agent_v4 import ROAD, tracing
from pavement_knowledge.agent_v4.orchestrator import AgentV4
from pavement_knowledge.agent_v4.planner import FACTS, SCREEN


def test_local_settings_and_isolation(tmp_path, monkeypatch):
    for key in ("LANGSMITH_TRACING", "LANGSMITH_AGENT_ID", "LANGSMITH_AGENT_ENVIRONMENT", "LANGSMITH_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    client = Mock()
    monkeypatch.setattr(tracing, "Client", client)
    (tmp_path/".env").write_text('LANGSMITH_TRACING = true\nLANGSMITH_API_KEY="fake"\n'
                                 'LANGSMITH_AGENT_ID=roadkg\nLANGSMITH_AGENT_ENVIRONMENT=local\n')
    with closing(AgentV4(db_dir=tmp_path, mode="live")) as a:
        assert a.tracer is None
    with closing(AgentV4(db_dir=tmp_path, mode="offline")) as a:
        assert a.tracer is None
    client.assert_not_called()
    config = tracing.open_tracer(tmp_path)
    assert config["address"] == dict(kind="AGENT", id="roadkg", environment="LOCAL")
    assert client.call_args.kwargs["api_key"] == "fake"
    assert client.call_args.kwargs["omit_traced_runtime_info"]
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    assert tracing.open_tracer(tmp_path) is None
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "")
    assert tracing.open_tracer(tmp_path) is None
    client.assert_called_once()


def test_parallel_tools_and_rejected_draft_are_private(tmp_path):
    def handler(request):
        card = json.loads(json.loads(request.content)["messages"][1]["content"])
        obj = {"actions": []} if "tools" in card else {"answer": "模型私有草稿 [E99]"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(obj)}}],
                                         "usage": {"prompt_tokens": 8, "completion_tokens": 3}})

    remote = Mock()
    with closing(AgentV4(db_dir=tmp_path, mode="live")) as agent:
        agent.client.settings.update(base_url="https://mock.invalid", model="test-model", api_key="fake-key")
        agent.client.transport = httpx.MockTransport(handler)
        agent.tracer = dict(ls_client=remote, project_name="mock")
        turn = agent.chat("分析广云的养护需求", project_id=ROAD, session_id="private-session")
        assert turn.verification.ok and turn.llm_mode == "offline"
        assert "unknown_receipt" in turn.diagnostics
    calls = [call.kwargs for call in remote.update_run.call_args_list]
    root, = [c for c in calls if c["parent_run_id"] is None]
    assert root["outputs"]["draft_rejections"] == ["unknown_receipt"]
    assert root["outputs"]["verified"] and root["outputs"]["tool_calls"] == 2
    assert all(c["trace_id"] == root["run_id"] for c in calls)
    tools = [c for c in calls if c["run_type"] == "tool"]
    execution, = [c for c in calls if c["name"] == "execute_tools"]
    assert {c["name"] for c in tools} == {FACTS, SCREEN}
    assert all(c["parent_run_id"] == execution["run_id"] for c in tools)
    llms = [c for c in calls if c["run_type"] == "llm"]
    assert len(llms) == len(turn.llm_usage) > 0
    assert all(c["outputs"]["usage_metadata"]["total_tokens"] == 11 for c in llms)
    for secret in (turn.message, turn.session_id, ROAD, "模型私有草稿", "fake-key", "G80_GUANGYUN", "E99"):
        assert secret not in str(remote.mock_calls)
    remote.close.assert_called_once()
    assert tracing.current.get() is None


def test_trace_failures_do_not_replace_results_or_exceptions(tmp_path, caplog):
    remote = Mock()
    with closing(AgentV4(db_dir=tmp_path, mode="live")) as agent:
        agent.tracer = dict(ls_client=remote, project_name="mock")
        remote.create_run.side_effect = RuntimeError("private client message")
        assert agent.chat("你是什么模型？").intent == "identity"
        remote.create_run.side_effect = None
        remote.update_run.side_effect = RuntimeError("private client message")
        agent.graph.invoke = Mock(side_effect=ValueError("private graph message"))
        with pytest.raises(ValueError, match="private graph"):
            agent.chat("你是什么模型？")
    assert remote.update_run.call_args.kwargs["error"] == "exception"
    assert "private" not in caplog.text and "private graph" not in str(remote.mock_calls)
    assert tracing.current.get() is None


def test_transport_failure_and_blocked_input(tmp_path):
    remote = Mock()
    with closing(AgentV4(db_dir=tmp_path, mode="live")) as agent:
        agent.tracer = dict(ls_client=remote, project_name="mock")
        agent.client.settings.update(base_url="https://mock.invalid", model="test-model", api_key="fake-key")
        agent.client.transport = httpx.MockTransport(lambda _: httpx.Response(400, text="private response"))
        assert not agent.chat("source_file: private.xlsx").llm_usage
        turn = agent.chat("如何理解检测口径？")
        assert turn.llm_mode == "offline"
    llm, = [c.kwargs for c in remote.update_run.call_args_list if c.kwargs["run_type"] == "llm"]
    assert llm["error"] == "http_400"
    assert "private" not in str(remote.mock_calls)
    assert tracing.rejection_codes(["E1:numeric_mismatch:12345", "private"]) == ["numeric_mismatch", "other"]


def test_workbench_and_cli_enable_tracing_only_for_live_turns(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from pavement_knowledge.agent_v4 import orchestrator
    from pavement_knowledge.agent_v4.server import create_agent_v4_app
    from pavement_knowledge.agent_v4.session_state import SessionStore
    from scripts.agent_v4.cli_chat import main

    remote = Mock()
    monkeypatch.setattr(orchestrator, "SessionStore", lambda _: SessionStore(tmp_path))
    monkeypatch.setattr(tracing, "open_tracer", lambda: dict(ls_client=remote, project_name="mock"))
    with TestClient(create_agent_v4_app(projects_root=tmp_path/"projects", ledger_path=tmp_path/"tmp.sqlite3")) as http:
        sid = http.post("/api/v4/sessions", json={}).json()["session_id"]
        path = f"/api/v4/sessions/{sid}/chat"
        for mode in ("offline", "live"):
            assert http.post(path, json={"message": "你是什么模型？", "mode": mode}).status_code == 200
            assert remote.create_run.called == (mode == "live")
    assert main(["--prompt", "你是什么模型？"]) == 0
    roots = [c.kwargs for c in remote.create_run.call_args_list if c.kwargs["name"] == "AgentV4.chat"]
    assert len(roots) == 2 and roots[0]["trace_id"] != roots[1]["trace_id"]
    assert remote.close.call_count == 2
