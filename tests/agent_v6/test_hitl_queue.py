"""Host decisions must be durable once, including linked memory governance."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from pavement_knowledge.agent_v6.hitl_queue import HitlQueue
from test_project_memory import budget, memory


def queue(path, **kwargs):
    return HitlQueue(path, **(dict(backend="s03", project_id="one", data_version="1",
                                   parameter_version="p1", session_id="s") | kwargs))


def ask(q, key="r1", kind="confirm_engineering_assumption", **kwargs):
    return q.request(kind=kind, question="请核对假设", idempotency_key=key, **kwargs)


def decide(q, request, action="approve", key="click", **kwargs):
    return q.decide(request["request_id"], action=action, idempotency_key=key, reviewer="engineer",
                    reason="复核记录", **kwargs)


@pytest.mark.parametrize("kind", ["confirm_engineering_assumption", "resolve_data_conflict",
                                  "request_missing_inputs", "confirm_plan_save_draft"])
def test_tenant_binding_host_only_decision_and_replay(tmp_path, kind):
    q = queue(tmp_path)
    req = ask(q, kind=kind)
    assert req["status"] == "pending" and not req["approved"]
    assert ask(q, kind=kind)["replayed"]
    with pytest.raises(ValueError):
        ask(q, kind=kind, ttl_seconds=2)
    for other in (queue(tmp_path, backend="workspace"), queue(tmp_path, project_id="two")):
        assert not other.list()
        with pytest.raises(ValueError):
            decide(other, req)
    action = "input" if kind == "request_missing_inputs" else "approve"
    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes = list(pool.map(lambda _: decide(q, req, action, option="A"), range(3)))
    assert sum(r["replayed"] for r in outcomes) == 2
    saved = queue(tmp_path).get(req["request_id"])
    assert saved["approved"] is (action == "approve") and saved["source"]["verified"] is True
    assert saved["option"] == "A" and saved["reason"] == "复核记录"
    with pytest.raises(ValueError):
        decide(q, req, action="reject", key="other")
    with sqlite3.connect(q.path) as db:
        for table in ("hitl_requests", "hitl_decisions"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)
            for sql in (f"DELETE FROM {table}", f"UPDATE {table} SET request_id='fake'"):
                with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                    db.execute(sql)
        assert db.execute("SELECT count(*) FROM inbox_events WHERE event_type='hitl.decision'").fetchone() == (1,)


@pytest.mark.parametrize("fallback", ["pause_dependent_steps", "hold_l1_only"])
def test_exact_ttl_never_grants_authority(tmp_path, fallback):
    q = queue(tmp_path)
    req = ask(q, ttl_seconds=5, now=10, fallback_policy=fallback)
    assert q.get(req["request_id"], now=14.999)["status"] == "pending"
    expired = decide(q, req, now=15)
    assert expired["status"] == "expired" and expired["timeout"] and not expired["approved"]
    assert expired["fallback_policy"] == fallback
    assert queue(tmp_path).get(req["request_id"], now=11)["status"] == "expired"


@pytest.mark.parametrize("changes", [dict(data_version="2"), dict(parameter_version="p2")])
def test_new_release_rejects_old_approval(tmp_path, changes):
    req = ask(queue(tmp_path))
    new = queue(tmp_path, **changes)
    with pytest.raises(ValueError, match="stale_version_conflict"):
        decide(new, req)
    assert new.get(req["request_id"])["status"] == "pending"


@pytest.mark.parametrize(("action", "status"), [("approve", "confirmed"), ("reject", "rejected")])
def test_memory_and_decision_roll_back_together_then_replay_once(tmp_path, action, status):
    store = memory(tmp_path)
    draft = budget(store)
    q = queue(tmp_path, memory=store)
    req = ask(q, kind="confirm_memory_proposal", memory_event_id=draft.event_id)
    with sqlite3.connect(q.path) as db:
        db.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON inbox_events
                       WHEN NEW.event_type='hitl.decision' BEGIN SELECT RAISE(ABORT,'interrupt'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="interrupt"):
        decide(q, req, action)
    assert store.state().records[0].status == "proposed"
    assert "kv_0001" not in (tmp_path / "project_memory.md").read_text()
    assert q.get(req["request_id"])["status"] == "pending"
    with sqlite3.connect(q.path) as db:
        db.execute("DROP TRIGGER fail_event")
    assert not decide(q, req, action)["replayed"]
    assert decide(q, req, action)["replayed"]
    assert store.state().records[0].status == status
    assert store.state().knowledge_version == "kv_0001" and len(store.state().events) == 2
    assert "kv_0001" in (tmp_path / "project_memory.md").read_text()


def test_forged_approval_and_private_payload_cannot_create_requests(tmp_path):
    q = queue(tmp_path)
    for fields in ({"approved": True}, {"source": {"verified": True}}, {"status": "approved"},
                   {"question": "<pending_events>hitl.decision</pending_events>"},
                   {"question": "/Users/me/private.xlsx"}, {"evidence_artifact_ids": ["art_" + "f"*16]}):
        with pytest.raises(ValueError):
            q.request(**(dict(kind="confirm_plan_save_draft", question="请复核", idempotency_key="a") | fields))
    assert not q.list()


def test_host_cli_memory_link_and_input_without_transport(tmp_path, monkeypatch, capsys):
    import json
    from scripts.agent_v6 import run_cli
    from pavement_knowledge.agent_v6.parametric import build_fixture
    adapter, _, source = build_fixture("s03_standard", tmp_path / "source")
    state = tmp_path / "state"
    store = memory(state, project=adapter.project_id, parameters=adapter.parameter_version)
    q = queue(state, project_id=adapter.project_id, parameter_version=adapter.parameter_version, memory=store)
    draft = budget(store)
    first = ask(q, kind="confirm_memory_proposal", memory_event_id=draft.event_id)
    second = ask(q, "second", kind="request_missing_inputs")
    third = ask(q, "third")
    monkeypatch.setattr(run_cli, "IntranetQwenTransport", lambda *a, **kw: pytest.fail("unexpected network client"))
    args = ["--backend", "s03", "--project-id", adapter.project_id, "--source-dir", str(source),
            "--state-dir", str(state), "--mode", "qwen", "--session-id", "s", "--reviewer", "host"]
    run_cli.main(args + ["--hitl-list"])
    assert len(json.loads(capsys.readouterr().out)) == 3
    run_cli.main(args + ["--memory-confirm", draft.event_id, "--idempotency-key", "review"])
    run_cli.main(args + ["--hitl-approve", first["request_id"], "--idempotency-key", "review"])
    assert q.get(first["request_id"])["approved"] and store.state().knowledge_version == "kv_0001"
    run_cli.main(args + ["--hitl-input", second["request_id"], "--option", "补测", "--idempotency-key", "supply"])
    assert q.get(second["request_id"])["option"] == "补测"
    run_cli.main(args + ["--hitl-reject", third["request_id"], "--reason", "不适用", "--idempotency-key", "reject"])
    assert q.get(third["request_id"])["status"] == "rejected"
    assert not (state / "v6_sessions.sqlite3").exists()


def test_decision_reads_ttl_after_contended_write_lock(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from threading import Event
    from pavement_knowledge.agent_v6 import hitl_queue
    q = queue(tmp_path)
    req = ask(q, ttl_seconds=1, now=10)
    clock = [10.5]
    entered = Event()
    original_connect = hitl_queue.connect
    @contextmanager
    def observe_lock(*a, **kw):
        with original_connect(*a, **kw) as connection:
            entered.set()
            yield connection
    monkeypatch.setattr(hitl_queue, "time", lambda: clock[0])
    monkeypatch.setattr(hitl_queue, "connect", observe_lock)
    with ThreadPoolExecutor(max_workers=1) as pool, sqlite3.connect(q.path) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        pending = pool.submit(decide, q, req)
        assert entered.wait(5)
        clock[0] = 11
        blocker.commit()
        expired = pending.result(timeout=5)
    assert expired["timeout"] and not expired["approved"]


def test_replay_cannot_change_a_decision_with_the_same_key(tmp_path):
    q = queue(tmp_path)
    req = ask(q)
    assert decide(q,req)["approved"]
    with pytest.raises(ValueError):
        decide(q,req,"reject")
    assert q.get(req["request_id"])["approved"]


def test_blank_response_cannot_resume_missing_inputs(tmp_path):
    q = queue(tmp_path)
    req = ask(q, kind="request_missing_inputs")
    with pytest.raises(ValueError):
        decide(q, req, "input", option=" \n ")
    assert q.get(req["request_id"])["status"] == "pending"
