"""C1 acceptance through the public local HTTP API. All stores and providers are disposable."""

import json
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.agent_client.context import redact
from pavement_knowledge.agent_client.model import Choice
from pavement_knowledge.agent_client.server import create_app
from pavement_knowledge.agent_client.workspace import Workspace

ROOT = Path(__file__).resolve().parents[2]
QUERY = {"tool": "query", "filters": ["safety", "projects"], "group": "route", "sort": "ratio"}


class Offline:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.cards = []

    def status(self):
        return {"ready": True, "used": len(self.cards), "limit": 20}

    async def choose(self, card):
        self.cards.append(card)
        return Choice.model_validate(next(self.answers))


@contextmanager
def client(ws, folder, model=None):
    api = create_app(ROOT, model=model or Offline(), storage_dir=folder, workspace=ws)
    with TestClient(api, base_url="http://127.0.0.1") as c:
        meta = c.get("/api/workspace").json()
        c.headers["x-workspace"] = meta["token"]
        c.plan = meta["plan"]
        yield c


def body(c, prev=None, **fields):
    return dict(
        request_id=uuid.uuid4().hex, expected_revision=prev["revision"] if prev else 0, plan=c.plan, **fields
    )


def path(prev, verb="turns"):
    return f"/api/tasks/{prev['task_id']}/{verb}" if prev else "/api/tasks"


def get_task(c, key):
    for _ in range(400):
        data = c.get(f"/api/tasks/{key}").raise_for_status().json()
        if data["state"] not in ("accepted", "running"):
            return data
        time.sleep(0.01)
    pytest.fail("worker did not reach a stable boundary")


def submit(c, prev=None, **fields):
    reply = c.post(path(prev), json=body(c, prev, **fields)).raise_for_status().json()
    return get_task(c, reply["task_id"])


def last(task, kind):
    return next(e for e in reversed(task["events"]) if e["type"] == kind)


def selection(view, page=1, **fields):
    return dict(artifact_id=view["artifact_id"], view_id=view["view_id"], page=page, **fields)


def artifact(c, view, page=1):
    return (
        c.get("/api/artifacts/" + view["artifact_id"], params={"view_id": view["view_id"], "page": page})
        .raise_for_status()
        .json()
    )


def test_c1_01_02_restart_and_distinct_orders(ws, tmp_path):
    m = Offline()
    with client(ws, tmp_path, m) as c:
        a = submit(c, action="query", query=QUERY)
        v1 = last(a, "result")["result"]
        assert a["state"] == "completed"
        row = artifact(c, v1)["rows"][1]
        assert row["cells"][:4] == ["新博 G0422", "62", "2156", "2.88%"]
        assert row["row_kind"] == "route_group"
    with client(ws, tmp_path, m) as c:
        assert c.get("/api/threads").json()["threads"][0]["task_id"] == a["task_id"]
        b = submit(c, a, text="原表第二行")
        found = last(b, "done")["citation"]
        assert found["row_key"] == row["row_key"] and found["view_id"] == v1["view_id"]
        assert "新博" in last(b, "done")["answer"] and not b["context"]["ref"]
        d = submit(c, b, text="改按数量排序")
        v2 = last(d, "result")["result"]
        assert v2["view_id"] != v1["view_id"] and v1["plan"] == v2["plan"]
        assert v2["root_view_id"] == v1["view_id"]
        e = submit(c, d, text="原表的第二行")
        f = submit(c, e, text="当前表第二行")
        assert "新博" in last(e, "done")["answer"] and "广云" in last(f, "done")["answer"]
        assert last(f, "done")["citation"]["view_id"] == v2["view_id"]
        assert artifact(c, v1)["rows"][1] == row
        assert not m.cards


def test_c1_03_page_disambiguation_and_scope(ws, tmp_path):
    with client(ws, tmp_path) as c:
        a = submit(c, action="safety", limit=26)
        v = last(a, "result")["result"]
        rows = artifact(c, v, 2)["rows"]
        first = submit(c, a, text="第 2 行", selection=selection(v, 2))
        second = submit(c, first, text="本页第 2 行", selection=selection(v, 2))
        assert last(first, "done")["citation"]["display_ordinal"] == 2
        assert last(second, "done")["citation"]["display_ordinal"] == 14
        assert second["context"]["ref"] == rows[1]["ref"] != first["context"]["ref"]
        bad = submit(c, second, text="本页第十三行", selection=selection(v, 2))
        assert bad["state"] == "failed" and "范围" in last(bad, "pause")["message"]
        assert (
            c.get(
                "/api/artifacts/" + v["artifact_id"], params={"view_id": v["view_id"], "page": 4}
            ).status_code
            == 422
        )
        b = submit(c, bad, action="projects", limit=26)
        ambiguous = submit(c, b, text="第二行")
        assert ambiguous["state"] == "waiting_input" and ambiguous["pending"]["kind"] == "view"
        response = (
            c.post(
                path(ambiguous, "resume"),
                json=body(c, ambiguous, question_id=ambiguous["pending"]["question_id"], choice=v["view_id"]),
            )
            .raise_for_status()
            .json()
        )
        done = get_task(c, response["task_id"])
        assert last(done, "done")["citation"]["row_key"] == last(first, "done")["citation"]["row_key"]
        new = submit(c, done, action="overview", route="G80_GUANGYUN")
        assert not new["context"]["ref"] and not new["context"].get("citation")
        assert c.post(path(new), json=body(c, new, text="第二行", selection=selection(v))).status_code == 409


def test_c1_04_pending_recovered_consumed_once(ws, tmp_path):
    m = Offline({"answer": "先核底册。"})
    q = "S14有哪些需求"
    with client(ws, tmp_path, m) as c:
        a = submit(c, text=q, preview=redact(ws, q))
        assert a["state"] == "waiting_input" and not m.cards
    with client(ws, tmp_path, m) as c:
        pending = get_task(c, a["task_id"])["pending"]
        assert pending == a["pending"] and len(pending["choices"]) == 2
        payload = body(c, a, question_id=pending["question_id"], choice=pending["choices"][0]["id"])
        assert c.post(path(a, "resume"), json={**payload, "choice": "not_here"}).status_code == 409
        good = c.post(path(a, "resume"), json=payload).raise_for_status().json()
        assert c.post(path(a, "resume"), json=payload).json() == good
        assert c.post(path(a, "resume"), json={**payload, "request_id": "new_id"}).status_code == 409
        done = get_task(c, a["task_id"])
        assert done["state"] == "completed" and len(m.cards) == 1
        assert done["context"]["route"] == payload["choice"] and not done["pending"]
        assert "S14" not in json.dumps(m.cards, ensure_ascii=False)


def test_c1_05_read_twice_without_reexecution(ws, tmp_path, monkeypatch):
    calls = []
    original = ws.run

    def count(*a, **kw):
        calls.append(a[0])
        return original(*a, **kw)

    monkeypatch.setattr(ws, "run", count)
    model = Offline({"actions": [{"tool": "overview"}]}, {"answer": "请核现场。[E1]"})
    with client(ws, tmp_path, model) as c:
        receipt = c.post("/api/tasks", json=body(c, text="核查底册", preview="核查底册")).json()
        a = get_task(c, receipt["task_id"])
        url = path(a, "events") + "?after=1"
        one = c.get(url).json()
        assert c.get(url).json() == one
        assert [e["seq"] for e in one["events"]] == list(range(2, a["latest_seq"] + 1))
        assert len({e["event_id"] for e in one["events"]}) == len(one["events"])
        assert c.get(path(a, "events") + f"?after={a['latest_seq']}").json()["events"] == []
        assert c.get(path(a, "events") + "?after=99999").status_code == 409
        assert calls == ["overview"] and len(model.cards) == 2
        assert a["state"] == "completed"


def test_c1_06_cas_and_idempotency(ws, tmp_path):
    with client(ws, tmp_path) as c:
        payload = body(c, action="overview")
        first = c.post("/api/tasks", json=payload).json()
        task = get_task(c, first["task_id"])
        assert c.post("/api/tasks", json=payload).json() == first
        assert c.post("/api/tasks", json={**payload, "action": "annual"}).status_code == 409

        def attempt(cmd):
            return c.post(path(task), json=cmd)

        options = [body(c, task, action="annual"), body(c, task, action="rolling")]
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(attempt, options))
        assert sorted(r.status_code for r in replies) == [200, 409]
        n = next(i for i, r in enumerate(replies) if r.status_code == 200)
        assert attempt(options[n]).json() == replies[n].json()
        assert attempt({**options[n], "action": "daily"}).status_code == 409
        assert get_task(c, first["task_id"])["revision"] == 2


def test_c1_07_isolation_digest_and_version(ws, tmp_path, monkeypatch):
    with client(ws, tmp_path) as c:
        a = submit(c, action="safety", limit=5)
        b = submit(c, action="overview")
        v = last(a, "result")["result"]
        url = f"/api/artifacts/{v['artifact_id']}?view_id={v['view_id']}"
        assert c.get(url, headers={"X-Workspace": "not-valid"}).status_code == 403
        assert c.get(url, headers={"Origin": "https://other.invalid"}).status_code == 403
        assert c.delete("/api/threads/" + a["thread_id"], headers={"X-Workspace": "x"}).status_code == 403
        assert c.post(path(b), json=body(c, b, text="第二行", selection=selection(v))).status_code == 404
        with monkeypatch.context() as mp:
            mp.setattr(ws, "current", lambda: False)
            assert c.get(url).status_code == 200 and get_task(c, a["task_id"])["read_only"]
            assert c.post(path(a), json=body(c, a, text="原表第二行")).status_code == 409
        with monkeypatch.context() as mp:
            mp.setattr("pavement_knowledge.agent_client.session_store.getuser", lambda: "other")
            assert c.get(url).status_code == 404
            assert c.get("/api/tasks/" + a["task_id"]).status_code == 404
        with sqlite3.connect(tmp_path / "sessions.sqlite3") as db:
            db.execute("UPDATE artifacts SET body=? WHERE artifact_id=?", (b"{}", v["artifact_id"]))
        assert c.get(url).status_code == 409
        assert c.post(path(a), json=body(c, a, text="第二行", selection=selection(v))).status_code == 409


def test_c1_08_preferences_memory_deletion(ws, tmp_path):
    m = Offline({"answer": "先核依据。再复查。"}, {"answer": "摘要已压缩。"}, {"answer": "先明确用途。"})
    with client(ws, tmp_path, m) as c:
        before = submit(c, action="trial", budget=55750)
        a = submit(c, before, text="以后都用两句话汇报")
        assert c.get("/api/preferences").json() == {"report": "two_sentences"}
        assert c.put("/api/preferences/report", json={"style": "budget", "amount": 55750}).status_code == 422
        assert c.put("/api/preferences/report", json={"style": "checklist"}).json()["report"] == "checklist"
        c.put("/api/preferences/report", json={"style": "two_sentences"}).raise_for_status()
    with client(ws, tmp_path, m) as c:
        b = submit(c, text="请讨论养护目标", preview="请讨论养护目标")
        assert m.cards[-1]["report_style"] == "两句话汇报" and not m.cards[-1]["budget_set"]
        assert "55750" not in json.dumps(m.cards, ensure_ascii=False)
        assert c.delete("/api/preferences/report").json() == {"report": None}
    with client(ws, tmp_path, m) as c:
        d = submit(c, b, text="请压缩", preview="请压缩")
        assert m.cards[-1]["memory"][-1]["answer"] == "先核依据。再复查。"
        assert "report_style" not in m.cards[-1]
        submit(c, text="新话题", preview="新话题")
        assert not m.cards[-1]["memory"] and "report_style" not in m.cards[-1]
        with sqlite3.connect(tmp_path / "sessions.sqlite3") as db:
            keys = [
                r[0]
                for r in db.execute("SELECT execution_id FROM revisions WHERE task_id=?", (a["task_id"],))
            ]
        assert c.delete("/api/threads/" + a["thread_id"]).status_code == 200
        assert c.get("/api/tasks/" + a["task_id"]).status_code == 404
        assert c.get("/api/tasks/" + d["task_id"]).status_code == 200
        with sqlite3.connect(tmp_path / "checkpoints.sqlite3") as db:
            for table in ("checkpoints", "writes"):
                for key in keys:
                    assert not db.execute(f"SELECT 1 FROM {table} WHERE thread_id=?", (key,)).fetchone()
        with sqlite3.connect(tmp_path / "sessions.sqlite3") as db:
            for table in ("events", "requests", "revisions", "artifacts", "operations"):
                assert not db.execute(f"SELECT 1 FROM {table} WHERE task_id=?", (a["task_id"],)).fetchone()


@pytest.mark.parametrize(
    "action",
    [
        "daily",
        "standards",
        "overview",
        "materials",
        "annual",
        "rolling",
        "projects",
        "safety",
        "blocked",
        "repair",
        "decline",
        "trial",
    ],
)
def test_local_receipts_have_stable_distinct_keys(ws, tmp_path, action):
    with client(ws, tmp_path) as c:
        a = submit(c, action=action)
        assert a["state"] == "completed", a["events"][-1]
        v = last(a, "result")["result"]
        rows = artifact(c, v)["rows"]
        assert len({r["row_key"] for r in rows}) == len(rows)
        if action == "daily":
            assert rows[0]["row_kind"] == "daily_window"
        if action == "projects":
            assert rows[0]["row_kind"] == "project"
            methods = submit(c, a, action="methods", selection=selection(v, display_ordinal=1))
            assert artifact(c, last(methods, "result")["result"])["rows"][0]["row_kind"] == "method"


def crash_child(directory, stage):
    """Run only in a disposable child, bypassing orderly ASGI shutdown."""
    import os

    from pavement_knowledge.agent_client.session_store import SessionStore

    ws = Workspace(ROOT)

    class StopAfterReservation(Offline):
        async def choose(self, card):
            (directory / "invoked").write_text("once")
            os._exit(73)

    emit = SessionStore.emit

    def stop(self, *args, **kwargs):
        if kwargs.get("artifact") and stage == "before":
            os._exit(73)
        emit(self, *args, **kwargs)
        if kwargs.get("artifact") and stage == "after":
            os._exit(73)

    SessionStore.emit = stop
    with client(ws, directory, StopAfterReservation()) as c:
        if stage == "reserved":
            submit(c, text="请提出讨论事项", preview="请提出讨论事项")
        if stage == "waiting":
            a = submit(c, action="query", query=QUERY)
            assert a["state"] == "completed"
            q = "S14有哪些需求"
            b = submit(c, text=q, preview=redact(ws, q))
            assert b["state"] == "waiting_input"
            os._exit(73)
        submit(c, action="overview")
    raise AssertionError("child did not reach the requested interruption")


@pytest.mark.parametrize("stage", ["reserved", "before", "after", "waiting"])
def test_c1_09_process_exit_around_receipt(ws, tmp_path, stage):
    import subprocess
    import sys

    exit_code = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), str(tmp_path), stage],
        cwd=ROOT,
        timeout=60,
        check=False,
    ).returncode
    assert exit_code == 73
    m = Offline({"answer": "核对当前范围。"})
    with client(ws, tmp_path, m) as c:
        threads = c.get("/api/threads").json()["threads"]
        t = get_task(c, threads[0]["task_id"])
        if stage == "waiting":
            assert t["state"] == "waiting_input"
            choice = t["pending"]["choices"][0]["id"]
            c.post(
                path(t, "resume"), json=body(c, t, question_id=t["pending"]["question_id"], choice=choice)
            ).raise_for_status()
            done = get_task(c, t["task_id"])
            assert done["state"] == "completed" and done["context"]["route"] == choice
            assert len(m.cards) == 1
            old = get_task(c, threads[1]["task_id"])
            follow = submit(c, old, text="原表第二行")
            assert "新博" in last(follow, "done")["answer"]
            return
        if stage == "reserved":
            assert t["state"] == "reconciliation_required" and (tmp_path / "invoked").read_text() == "once"
            assert "未自动重发" in last(t, "pause")["message"]
        elif stage == "before":
            assert t["state"] == "failed" and not any(e["type"] == "result" for e in t["events"])
        else:
            assert t["state"] == "completed" and "未重复运行" in last(t, "done")["answer"]
            assert sum(e["type"] == "result" for e in t["events"]) == 1
            assert artifact(c, last(t, "result")["result"])["row_count"] == 7
        assert not m.cards
    with client(ws, tmp_path, m) as c:
        assert get_task(c, t["task_id"])["events"] == t["events"] and not m.cards


def test_cancel_prevents_late_reply_and_replay(ws, tmp_path):
    import asyncio
    import threading

    started = threading.Event()

    class Slow(Offline):
        async def choose(self, card):
            started.set()
            try:
                await asyncio.sleep(15)
            except asyncio.CancelledError:
                return Choice(answer="迟到的答复")

    with client(ws, tmp_path, Slow()) as c:
        a = c.post("/api/tasks", json=body(c, text="请说明", preview="请说明")).json()
        assert started.wait(5)
        cmd = body(c, a)
        response = c.post(path(a, "cancel"), json=cmd).raise_for_status().json()
        assert c.post(path(a, "cancel"), json=cmd).json() == response
        assert get_task(c, a["task_id"])["state"] == "cancelled"
        b = submit(c, a, action="overview")
        assert b["state"] == "completed" and "迟到的答复" not in str(b["events"])


if __name__ == "__main__":
    import sys

    crash_child(Path(sys.argv[1]), sys.argv[2])
