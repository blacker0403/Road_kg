"""Private transport tests never contact any model or read a real credential."""
from concurrent.futures import ThreadPoolExecutor
import json
import socket
import pytest
from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q


def settings(tmp_path, monkeypatch, url="https://qwen.lan:9443/v1"):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("192.168.1.2", 9443))])
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("offline"))
    path = tmp_path/"private"
    path.write_text(f"QWEN_MODEL={q.MODEL}\nQWEN_URL={url}\nQWEN_APIKEY=local-fixture-value")
    return q.Endpoint.load(path)


def response(*, content=None, model=None, finish="stop"):
    msg = {"reasoning_content": "hidden-fixture", "content": content or json.dumps({
        "outcome": "answer", "explanation": "查看附表。", "question": ""})}
    return 200, json.dumps({"model": model or q.MODEL, "usage": {"total_tokens": 44},
        "choices": [{"finish_reason": finish, "message": msg}]}).encode()


def test_live_contract_privacy_and_no_thought_retention(tmp_path, monkeypatch):
    endpoint = settings(tmp_path, monkeypatch)
    assert "local-fixture" not in repr(endpoint)
    client = q.PrivateQwen(tmp_path/"ledger.sqlite3", endpoint, max_calls=2)
    sent = []
    def post(ep, body):
        sent.append(json.loads(body))
        return response()
    monkeypatch.setattr(q, "_exchange", post)
    res = client.decide({"委托":"核对表格"}, "abc", 1)
    assert res.explanation == "查看附表。" and len(sent) == 1
    request = sent[0]
    assert request["thinking"] == {"type":"disabled"} and request["model"] == q.MODEL
    assert request["response_format"]["json_schema"]["strict"]
    assert [m["role"] for m in request["messages"]] == ["system","user"]
    assert client.calls == 1 and client.records()[0]["total_tokens"] == 44
    assert client.records()[0]["outcome"] == "ok"
    assert not any(b in client.path.read_bytes() for b in (b"hidden-fixture", b"local-fixture", "核对表格".encode()))
    with pytest.raises(q.InferenceError, match="privacy"):
        client.decide({"委托":"api_key: demo-secret-value"}, "abc", 2)
    assert client.calls == len(sent) == 1


@pytest.mark.parametrize("url", ["http://server/v1", "https://user@server/v1", "https://server/v2",
                                 "https://server/v1?auth=1", "https://server/v1#tag"])
def test_bad_destination(tmp_path, monkeypatch, url):
    with pytest.raises(ValueError):
        settings(tmp_path, monkeypatch, url)


def test_public_or_mixed_answers_disallowed(tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch)
    for ips in [[], ["8.8.8.8"], ["10.1.2.3", "8.8.4.4"], ["169.254.169.254"], ["0.0.0.0"]]:
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2,1,6,"",(x,443)) for x in ips])
        with pytest.raises(ValueError):
            q.Endpoint.load(tmp_path/"private")


@pytest.mark.parametrize("reply, error", [
    ((307,b""), "http_307"), (response(model="unknown"), "wrong_model"),
    (response(finish="length"), "incomplete"), (response(content="oops"), "invalid"),
    (response(content='{"outcome":"answer","question":"","explanation":"x","extra":42}'), "invalid"),
    (response(content='{"outcome":"answer","question":"","explanation":"<think>foo</think>"}'), "invalid"),
    (response(content='{"outcome":"clarify","question":"","explanation":"foo"}'), "invalid"),
    (response(content='{"outcome":"answer","question":"","explanation":"foo","explanation":"bar"}'), "invalid"),
])
def test_refusal_settled_no_retry(tmp_path, monkeypatch, reply, error):
    client = q.PrivateQwen(tmp_path/"ledger.sqlite3", settings(tmp_path, monkeypatch), max_calls=1)
    monkeypatch.setattr(q, "_exchange", lambda *a: reply)
    with pytest.raises(q.InferenceError, match=error):
        client.decide({"委托":"核查"}, "abc", 1)
    with pytest.raises(q.InferenceError, match="quota"):
        client.decide({"委托":"核查"}, "abc", 1)
    assert client.calls == 1 and client.records()[0]["outcome"] == error


def test_atomic_budget_and_scope_separation(tmp_path, monkeypatch):
    ep = settings(tmp_path, monkeypatch)
    path = tmp_path/"ledger.sqlite3"
    clients = [q.PrivateQwen(path, ep, max_calls=2) for _ in range(4)]
    monkeypatch.setattr(q, "_exchange", lambda *a: response())
    def run(n):
        try:
            clients[n%4].decide({"委托":"核查"}, str(n), 1)
            return True
        except q.InferenceError as e:
            assert str(e) == "quota"
            return False
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sum(pool.map(run, range(10))) == 2
    assert clients[0].calls == 2
    with pytest.raises(ValueError):
        q.PrivateQwen(path, ep, max_calls=3)
    with pytest.raises(ValueError):
        q.PrivateQwen(path, ep, max_calls=2, scope="another")


def test_independent_coverage_and_clarification_are_composable(tmp_path, monkeypatch):
    client = q.PrivateQwen(tmp_path/"usage.sqlite3", settings(tmp_path, monkeypatch))
    def reply(ep, body):
        schema = json.loads(body)["response_format"]["json_schema"]["schema"]
        assert list(schema["properties"])[0] == "question"
        assert "clarify" not in schema["properties"]["outcome"]["enum"]
        return response(content=json.dumps(dict(outcome="partial", explanation="缺少计价依据。", question="采用哪一套单价？")))
    monkeypatch.setattr(q, "_exchange", reply)
    out = client.decide({"委托":"比较方案"}, "fixture", 1)
    assert out.outcome == "clarify" and "单价" in out.question


def test_private_response_data_still_rejected(tmp_path, monkeypatch):
    client = q.PrivateQwen(tmp_path/"usage.sqlite3", settings(tmp_path, monkeypatch))
    monkeypatch.setattr(q, "_exchange", lambda *a: response(content=json.dumps(
        dict(outcome="partial", explanation="密码: demo-123456", question="采用哪一套单价？"))))
    with pytest.raises(q.InferenceError):
        client.decide({"委托":"比较方案"}, "fixture", 1)


def test_dns_virtual_range_cannot_be_enabled_by_uploaded_config(tmp_path,monkeypatch):
    settings(tmp_path,monkeypatch)
    monkeypatch.setattr(socket,"getaddrinfo",lambda *a,**k:[(2,1,6,"",("198.18.0.15",443))])
    with pytest.raises(ValueError):
        q.Endpoint.load(tmp_path/"private",surge=True)
