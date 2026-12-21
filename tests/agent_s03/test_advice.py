from contextlib import closing
import json
import sqlite3

from .support import HEADER, ROW, Work, ok

from pavement_knowledge.agent_s03 import server
from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as transport


def test_offline_analysis_is_optional_and_keeps_user_edits(work):
    d = work.upload(work.create(), ROW)
    assert d["analysis"] is None
    edit = ok(work.post(d, "edit", sheet_id=d["sheets"][0]["id"], edits={"locked": True}))
    result = ok(work.post(edit, "analyze"))
    assert result["analysis"]["model_calls"] == 0
    assert result["sheets"] == edit["sheets"]
    assert result["events"][-1]["seq"] == len(result["events"])
    assert result["events"][-1]["status"] == "completed"


def test_native_analysis_deduplicates_signatures_counts_failures_and_never_sends_rows(tmp_path, monkeypatch):
    endpoint = transport.Endpoint("synthetic.invalid", 443, "192.168.1.20", "synthetic-test-key")
    ledger = tmp_path / "v55-workbench-qwen.sqlite3"
    transport.PrivateQwen(ledger, endpoint, max_calls=500, scope="v55-local-workbench")
    monkeypatch.setattr(server, "TRIAL", ledger)
    monkeypatch.setattr(transport.Endpoint, "load", lambda **_: endpoint)
    calls = []

    def exchange(ep, body):
        calls.append(json.loads(body))
        if len(calls) == 2:
            raise OSError("PRIVATE_ERROR")
        fn = calls[-1]["tools"][0]["function"]
        args = {k: "unresolved" for k in fn["parameters"]["properties"]}
        args.update(role="survey", review="locations")
        tool = dict(type="function", function=dict(name=fn["name"], arguments=json.dumps(args)))
        msg = dict(role="assistant", content=None, reasoning_content="PRIVATE_REASON", tool_calls=[tool])
        return 200, json.dumps(
            dict(model=transport.MODEL, choices=[dict(finish_reason="tool_calls", message=msg)])
        ).encode()

    monkeypatch.setattr(transport, "_exchange", exchange)
    with closing(Work(tmp_path / "work", "qwen")) as w:
        d = w.create(name="私人项目")
        for extra in ("甲", "甲", "乙", "丙"):
            d = w.upload(
                d,
                ROW.replace("G1", "PRIVATE_ROUTE") + ",私密值",
                header=HEADER + ",私人列路线" + extra,
                name="PRIVATE_FILE.csv",
            )
        result = ok(w.post(d, "analyze"))
        assert result["sheets"] == d["sheets"] and not w.boot()["projects"]
        analysis = result["analysis"]
        assert analysis["model_calls"] == len(calls) == 2
        assert analysis["failures"] == 1 and analysis["fallback"]
        assert len(analysis["sheets"]) == 4
        assert analysis["sheets"][0]["role"] == analysis["sheets"][1]["role"] == "年度检测表"
        assert "PRIVATE_" not in json.dumps(analysis) and "PRIVATE_" not in json.dumps(result["events"])
        for call in calls:
            assert [t["function"]["name"] for t in call["tools"]] == ["propose_import_mapping"]
            text = json.dumps(call, ensure_ascii=False)
            assert all(k not in text for k in ("私人", "PRIVATE_", "私密值", "12100", d["project_id"]))
        with closing(sqlite3.connect(ledger)) as db:
            assert db.execute("SELECT count(*) FROM calls").fetchone()[0] == 2


def test_duplicate_analysis_claim_survives_other_clients_and_allows_cancellation(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started, resume = Event(), Event()
    calls = []

    class Paused:
        def _send(self, body, sid, turn, expected, parse, trace):
            trace["model_calls"] += 1
            calls.append(sid)
            started.set()
            resume.wait(3)
            raise transport.InferenceError("transport")

    monkeypatch.setattr(server.planner, "make_model", lambda _: Paused())
    with closing(Work(tmp_path, "qwen")) as w, ThreadPoolExecutor(2) as pool:
        d = w.upload(w.create(), ROW)
        d = w.upload(d, ROW + ",1", header=HEADER + ",补充")
        first = pool.submit(w.post, d, "analyze")
        assert started.wait(2)
        with closing(Work(tmp_path, "qwen")) as second:
            try:
                assert second.post(d, "analyze").status_code == 409
                assert len(calls) == 1
                current = ok(second.c.get(second.path(d)))
                assert current["events"][-1]["status"] == "running"
                assert second.post(current, "analyze").status_code == 409
                assert ok(second.post(d, "cancel"))["status"] == "cancelled"
            finally:
                resume.set()
        assert first.result().status_code == 409
        assert len(calls) == 1
        assert not w.boot()["projects"]
