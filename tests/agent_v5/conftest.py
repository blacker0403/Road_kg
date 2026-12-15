"""Real local tools, temporary workspaces and in-process transports only."""
from contextlib import ExitStack, closing
import json
from pathlib import Path
import sqlite3

import httpx
import pytest

from pavement_knowledge.agent_v5.llm_client_v5 import DeepSeekClientV5
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5


@pytest.fixture(autouse=True)
def isolated_v5(tmp_path, monkeypatch):
    connect = sqlite3.connect

    def local(path, *args, **kwargs):
        assert Path(path).resolve().is_relative_to(tmp_path.resolve())
        return connect(path, *args, **kwargs)

    def blocked(*args, **kwargs):
        pytest.fail("External HTTP in offline tests")

    monkeypatch.setattr(sqlite3, "connect", local)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)


@pytest.fixture
def agent(tmp_path):
    with closing(AgentV5(db_dir=tmp_path)) as runtime:
        yield runtime


@pytest.fixture
def mock_agent(tmp_path):
    with ExitStack() as stack:
        def create(*responses, profile="pro", max_calls=None, **kwargs):
            replies = iter(responses)
            requests = []

            def handler(request):
                body = json.loads(request.content)
                card = json.loads(body["messages"][1]["content"])
                requests.append((body, card))
                reply = next(replies, None)
                if reply is None:
                    pytest.fail("Unexpected extra model request")
                if callable(reply):
                    reply = reply(card)
                if isinstance(reply, httpx.Response):
                    return reply
                content = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
                return httpx.Response(200, json={"choices": [{"message": {"content": content,
                                     "reasoning_content": "PRIVATE-REASONING"}}],
                                     "usage": {"prompt_tokens": 7, "completion_tokens": 2}})

            client = DeepSeekClientV5(root=tmp_path, mode="live", profile=profile, max_calls=max_calls,
                                      ledger_path=tmp_path/"usage.sqlite3", transport=httpx.MockTransport(handler))
            client.settings.update(api_key="sk-test-secret", base_url="https://mock.invalid")
            runtime = stack.enter_context(closing(AgentV5(db_dir=tmp_path, client=client, **kwargs)))
            return runtime, requests
        yield create
