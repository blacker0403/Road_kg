"""Per-turn events must be genuine, ordered, scoped and safe for the workbench."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen, server
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


@pytest.fixture
def work(tmp_path):
    a = Assistant(tmp_path/"desk")
    info = a.import_project("不要显示原件.csv", (
        "年份,路线,方向,起点m,终点m,PCI\n2024,S88,上行,0,100,91\n2025,S88,上行,0,100,85\n"
    ).encode(),"内部未发布项目","m")
    sid = a.create_session(info["project_id"])
    with TestClient(server.create_app(a),base_url="http://127.0.0.1:8785",client=("127.0.0.1",48900)) as api:
        yield a, sid, api


def stream(api,sid,q):
    r=api.post("/api/v5_5/sessions/"+sid+"/chat/stream",json={"message":q})
    assert r.status_code==200 and r.headers["content-type"].startswith("application/x-ndjson")
    assert r.headers["cache-control"]=="no-store"
    return [json.loads(s) for s in r.iter_lines()]


def test_work_is_visible_during_io_and_saved_only_after_validation(work,monkeypatch):
    a,sid,api=work
    original=a.read_rows
    blocked, go = threading.Event(),threading.Event()
    progress=[]
    def delayed(meta):
        blocked.set()
        assert go.wait(5)
        return original(meta)
    monkeypatch.setattr(a,"read_rows",delayed)
    with ThreadPoolExecutor(1) as pool:
        task=pool.submit(a.chat,"盘点当前原始检测数据有哪些？",session_id=sid,progress=progress.append)
        try:
            assert blocked.wait(2) and not task.done()
            assert progress[-1]["state"]=="running" and not a.session(sid)["turns"]
        finally:
            go.set()
        result=task.result(timeout=6)
    steps=result["run_steps"]
    assert len(steps)>=4 and all(s["state"]=="done" and s["elapsed_ms"]>=0 for s in steps)
    assert all(s["state"]=="running" for s in progress[::2])
    assert progress[1::2]==steps and list(range(1,len(steps)+1))==[s["seq"] for s in steps]
    assert all(k not in str(progress) for k in ("不要显示原件","内部未发布项目",sid,"S88"))
    assert a.session(sid)["turns"][0]["result"]==result
    assert "Qwen" not in str(steps)


def test_real_api_stream_then_single_versioned_result(work):
    a,sid,api=work
    assert api.get("/api/v5_5/health").json()["live_steps"]
    events=stream(api,sid,"盘点当前项目的原始检测资料，还缺什么？")
    assert [e["type"] for e in events]==["step"]*(len(events)-1)+["result"]
    result=events[-1]["result"]
    assert [e["step"] for e in events[:-1] if e["step"]["state"]!="running"]==result["run_steps"]
    assert a.session(sid)["turns"]==[{"message":"盘点当前项目的原始检测资料，还缺什么？","result":result}]
    assert result["run_steps"][-1]["state"]=="done"
    assert "不要显示原件" not in str(events[:-1])
    # Legacy clients remain supported, without streaming or double dispatch.
    r=api.post("/api/v5_5/sessions/"+sid+"/chat",json={"message":"这些数据能支持五年养护规划吗？"})
    assert r.status_code==200 and r.json()["run_steps"] and len(a.session(sid)["turns"])==2


def test_stream_failure_is_terminal_redacted_and_does_not_publish(work,monkeypatch):
    a,sid,api=work
    def stop(*args,**kwargs):
        raise RuntimeError("/secret/never-show/不要显示原件.csv")
    monkeypatch.setattr(a,"read_rows",stop)
    events=stream(api,sid,"请汇总 PCI")
    assert [e["type"] for e in events].count("error")==1 and events[-1]["type"]=="error"
    assert events[-2]["step"]["state"]=="error"
    assert "never-show" not in str(events) and "不要显示原件" not in str(events)
    assert not a.session(sid)["turns"]


def test_blocked_input_and_missing_scope_are_not_reported_as_success(work):
    a,sid,api=work
    events=stream(api,sid,"api_key: private-secret-for-unit-test")
    assert "private-secret" not in str(events)
    assert events[-1]["result"]["delivery_status"]=="blocked_missing_data"
    assert events[-1]["result"]["run_steps"][-1]["state"]=="blocked"
    assert not a.session(sid)["turns"]
    result=stream(api,sid,"只看 S999 的资料，能否支持五年养护规划？")[-1]["result"]
    assert any(step["state"]=="blocked" for step in result["run_steps"])
    assert not result["artifacts"] and len(a.session(sid)["turns"])==1


def test_dropped_listener_does_not_lose_or_duplicate_work(work):
    a,sid,api=work
    def broken(_):
        raise BrokenPipeError
    result=a.chat("请盘点当前项目的原始检测资料，还缺什么？",session_id=sid,progress=broken)
    assert result["delivery_status"]=="delivered"
    assert len(a.session(sid)["turns"])==1


def test_model_unavailable_is_distinct_from_local_result(work,monkeypatch):
    a,sid,api=work
    ep=private_qwen.Endpoint("fake.invalid",443,"192.168.0.5","dummy-private-key")
    a.client=server.WorkbenchQwen(a.root/"fake.sqlite3", ep)
    def offline(*args):
        raise private_qwen.InferenceError("transport")
    monkeypatch.setattr(a.client,"choose",offline)
    result=stream(api,sid,"原始检测资料有哪些？")[-1]["result"]
    assert any(s["state"]=="fallback" for s in result["run_steps"])
    assert result["artifacts"] and result["local_only"] and result["actions"][0]["origin"]=="local"
    assert "dummy-private-key" not in str(result["run_steps"])


def test_error_before_work_has_no_history_side_effect(work):
    a,sid,api=work
    assert stream(api,"a"*32,"测试")[-1]["type"]=="error"
    assert not a.session(sid)["turns"]
    url="/api/v5_5/sessions/"+sid+"/chat/stream"
    assert api.post(url,json={"message":"测试","other":0}).status_code==422
    assert api.post(url,json={"message":"测试"},headers={"Origin":"https://example.org"}).status_code==403
