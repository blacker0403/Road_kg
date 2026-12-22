"""Real publication, executor, SQLite ownership and process termination tests."""
import json
import os
import signal
import sqlite3
import subprocess
import sys
from threading import Event

import pytest

from pavement_knowledge.agent_v6.async_jobs import AsyncJobManager
from pavement_knowledge.agent_v6.guardrails import CompletionGate
from pavement_knowledge.agent_v6.parametric import build_fixture
from pavement_knowledge.agent_v6.schemas import ScopeBinding, SessionState
from pavement_knowledge.agent_v6.status_bar import refresh
from pavement_knowledge.agent_v6.verifiers import source_hashes


@pytest.fixture
def manager(tmp_path):
    adapter, _, root = build_fixture("s03_standard", tmp_path / "source")
    before = source_hashes(root)
    with AsyncJobManager(tmp_path / "state", adapter, session_id="s") as jobs:
        yield jobs
    assert before == source_hashes(root)


@pytest.mark.parametrize("kind", ["full_forecast", "multi_scenario_plan", "network_screening", "s03_preflight_audit"])
def test_job_seals_real_output_and_only_emits_milestones(manager, kind):
    handle = manager.submit(kind, scope=ScopeBinding(as_of_year=2025, budget_yuan=100000))
    assert handle["status"] == "queued" and handle["job_id"].startswith("job_")
    result = manager.wait(handle["job_id"])
    assert result["status"] == "completed" and result["progress"] == 100
    assert result["budget_yuan"] == 100000 and result["as_of_year"] == 2025
    data = manager.artifacts.read("s", result["artifact_id"])
    assert data
    if kind == "full_forecast":
        assert len(data) == 12 and sum(len(r["yearly"]) for r in data) == 50
        assert all(r["knowledge_kind"] == "model_prediction" for r in data)
    elif kind == "multi_scenario_plan":
        assert len({r["scenario"] for r in data}) >= 2 and all("priority_rank" in r for r in data)
    elif kind == "network_screening":
        assert all(r["L1"] and r["L3"] == "field_verification" for r in data)
    else:
        assert len(data) == 36 and all(r["verified"] for r in data)
    with sqlite3.connect(manager.path) as db:
        events = [json.loads(r[0]) for r in db.execute("SELECT envelope FROM inbox_events ORDER BY seq")]
    assert [e["payload"]["progress"] for e in events] == [25, 50, 75, 100]
    assert [e["event_type"] for e in events] == ["job.progress"] * 3 + ["job.completed"]
    assert events[-1]["payload"]["artifact_id"] == result["artifact_id"]
    assert all(set(e["payload"]) <= {"status", "summary", "progress", "artifact_id"} for e in events)


def test_parallel_reads_quota_cancellation_and_live_owner(manager, monkeypatch):
    started, release = Event(), Event()
    forecast = manager.adapter._forecast
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return forecast(*args, **kwargs)
    monkeypatch.setattr(manager.adapter, "_forecast", slow)
    try:
        one = manager.submit("full_forecast")["job_id"]
        assert started.wait(5)
        two = manager.submit("full_forecast")["job_id"]
        assert manager.adapter.execute("inspect_project_inventory", {}, {}).metrics["total_segments"] == 12
        with pytest.raises(ValueError, match="job_quota_exceeded"):
            manager.submit("full_forecast")
        with AsyncJobManager(manager.path.parent, manager.adapter, session_id="s") as peer:
            assert peer.status(one)["status"] == "running"
            assert peer.cancel(one)["status"] == "cancelled"
            assert manager.cancel(one)["status"] == "cancelled"
    finally:
        release.set()
    cancelled = manager.wait(one)
    assert cancelled["exit_reason"] == "user_cancelled" and cancelled["cancelled_at_progress"] == 0
    assert cancelled["artifact_id"] is None and manager.wait(two)["status"] == "completed"
    assert len(manager.artifacts.list("s")) == 1
    assert [e.event_type for e in manager.bus.prepare(manager.thread).events if e.correlation == one] == ["job.cancelled"]


def test_scope_conflict_only_cancels_affected_jobs(manager, monkeypatch):
    started, release = Event(), Event()
    forecast = manager.adapter._forecast
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return forecast(*args, **kwargs)
    monkeypatch.setattr(manager.adapter, "_forecast", slow)
    try:
        one = manager.submit("full_forecast", scope={"as_of_year": 2024})["job_id"]
        assert started.wait(5)
        two = manager.submit("full_forecast", scope={"as_of_year": 2025})["job_id"]
        assert manager.safe_point(active_scope=ScopeBinding(as_of_year=2025)) == "cancellation"
    finally:
        release.set()
    assert manager.wait(one)["exit_reason"] == "scope_conflict"
    assert manager.wait(two)["status"] == "completed"


@pytest.mark.parametrize("change", [{"budget_yuan": 1}, {"route": "G2"}, {"as_of_year": 2024}])
def test_stale_late_result_blocked_at_retrieval_and_gate(manager, change):
    scope = ScopeBinding(as_of_year=2025, budget_yuan=0)
    handle = manager.submit("full_forecast", scope=scope)
    saved = manager.wait(handle["job_id"])
    assert manager.result(handle["job_id"], active_scope=scope)["artifact_id"] == saved["artifact_id"]
    current = scope.model_copy(update=change)
    stale = manager.result(handle["job_id"], active_scope=current)
    assert stale["stale_for_active_scope"] and stale["issue"] == "stale_job_result" and not stale["artifact_id"]
    state = SessionState(session_id="s", active_scope=current, **manager.binding)
    refresh(state, manager.artifacts.list("s"))
    assert state.artifact_ledger[0].stale_for_active_scope and not state.artifact_ledger[0].deliverable
    answer = json.dumps({"answer": "结果", "artifact_ids": [saved["artifact_id"]]})
    accepted, reason, _ = CompletionGate(manager.artifacts).check(answer, state)
    assert not accepted and "stale_job_result" in reason


def test_failed_job_has_no_deliverable_and_configurable_limit(manager, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("sensitive /Users/person/private.xlsx")
    monkeypatch.setattr(manager.adapter, "_forecast", fail)
    failed = manager.wait(manager.submit("full_forecast")["job_id"])
    assert failed["status"] == "failed" and failed["artifact_id"] is None and not manager.artifacts.list("s")
    assert "private" not in manager.bus.prepare(manager.thread).render()
    with pytest.raises(ValueError):
        AsyncJobManager(manager.path.parent, manager.adapter, max_concurrent_jobs=0)


def test_real_sigterm_leaves_recoverable_job_without_false_completion(tmp_path):
    adapter, _, source = build_fixture("s03_standard", tmp_path / "source")
    state = tmp_path / "state"
    script = """
import sys
from threading import Event
from pavement_knowledge.agent_v6.async_jobs import AsyncJobManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
source, pid, state = sys.argv[1:]
a = DomainAdapter("s03", source, pid)
started = Event()
def block(*args, **kwargs):
    started.set()
    Event().wait(60)
a._forecast = block
m = AsyncJobManager(state, a, session_id="s")
job_id = m.submit("full_forecast")["job_id"]
assert started.wait(10)
print(job_id, flush=True)
Event().wait(60)
"""
    child = subprocess.Popen([sys.executable, "-B", "-c", script, str(source), adapter.project_id, str(state)],
                             stdout=subprocess.PIPE, text=True)
    try:
        import select
        assert select.select([child.stdout], [], [], 25)[0]
        jid = child.stdout.readline().strip()
        assert jid.startswith("job_")
        os.kill(child.pid, signal.SIGTERM)
        assert child.wait(timeout=10) == -signal.SIGTERM
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
        child.stdout.close()
    with AsyncJobManager(state, adapter, session_id="s") as recovered:
        assert recovered.status(jid)["status"] == "interrupted_recoverable"
        assert not list(state.glob(".worker-*"))
        assert not recovered.artifacts.list("s")
        assert [e.event_type for e in recovered.bus.prepare(recovered.thread).events] == ["job.interrupted_recoverable"]
        assert recovered.wait(recovered.submit("full_forecast")["job_id"])["status"] == "completed"


def test_jobs_cli_cancels_another_live_manager(manager, monkeypatch, capsys):
    from scripts.agent_v6 import run_cli
    release, entered = Event(), Event()
    forecast = manager.adapter._forecast
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return forecast(*args, **kwargs)
    monkeypatch.setattr(manager.adapter, "_forecast", slow)
    args = ["--backend", "s03", "--project-id", manager.adapter.project_id, "--source-dir", str(manager.adapter.store.root),
            "--state-dir", str(manager.path.parent), "--session-id", "s"]
    try:
        jid = manager.submit("full_forecast")["job_id"]
        assert entered.wait(5)
        run_cli.main(args + ["--jobs-list"])
        assert json.loads(capsys.readouterr().out)[0]["status"] == "running"
        run_cli.main(args + ["--job-cancel", jid])
        assert json.loads(capsys.readouterr().out)["status"] == "cancelled"
    finally:
        release.set()
    assert manager.wait(jid)["artifact_id"] is None


def test_submit_handle_is_not_the_workers_mutable_commission(manager, monkeypatch):
    started, release = Event(), Event()
    run = manager._run
    def pause(*a, **kw):
        started.set()
        assert release.wait(10)
        return run(*a, **kw)
    monkeypatch.setattr(manager,"_run",pause)
    try:
        handle = manager.submit("full_forecast", scope={"as_of_year":2025})
        assert started.wait(5)
        handle.update(job_type="network_screening", scope='{"as_of_year":2024}')
    finally:
        release.set()
    result = manager.wait(handle["job_id"])
    meta = manager.artifacts.meta("s", result["artifact_id"])
    rows = manager.artifacts.read("s",meta.artifact_id)
    assert meta.knowledge_kind == "model_prediction" and meta.scope_summary["as_of_year"] == 2025
    assert all("yearly" in row for row in rows)


def test_worker_cancellation_exception_cannot_strand_running_row(manager, monkeypatch):
    from concurrent.futures import CancelledError
    def abort(*a, **kw):
        raise CancelledError()
    monkeypatch.setattr(manager.adapter,"_forecast",abort)
    state = manager.wait(manager.submit("full_forecast")["job_id"])
    assert state["status"] == "cancelled" and state["cancelled_at_progress"] == 0
    assert state["exit_reason"] and not manager.artifacts.list("s")


def test_binding_change_during_work_cannot_seal_a_result(manager, monkeypatch):
    original = manager._compute

    def changed(*args):
        result = original(*args)
        monkeypatch.setattr(manager.adapter, "parameter_version", "changed")
        return result

    monkeypatch.setattr(manager, "_compute", changed)
    state = manager.wait(manager.submit("full_forecast")["job_id"])
    assert state["status"] == "failed" and state["artifact_id"] is None
    assert not manager.artifacts.list("s")
    assert not any(e.event_type == "job.completed" for e in manager.bus.prepare(manager.thread).events)


def test_workspace_scenarios_preserve_effective_strategy_and_budget(tmp_path):
    adapter, _, root = build_fixture("workspace_regional", tmp_path / "source")
    before = source_hashes(root)
    with AsyncJobManager(tmp_path / "state", adapter, session_id="w") as jobs:
        scope = ScopeBinding(as_of_year=adapter.latest_year, budget_yuan=500000)
        job = jobs.wait(jobs.submit("multi_scenario_plan", scope=scope)["job_id"])
        assert job["status"] == "completed"
        with sqlite3.connect(jobs.path) as db:
            with pytest.raises(sqlite3.IntegrityError, match="immutable job commission"):
                db.execute("UPDATE jobs SET budget_yuan = 0")
        metrics = jobs.artifacts.meta("w", job["artifact_id"]).key_metrics
        assert metrics["scenario_count"] == 2 and not metrics["strategy_mismatch_count"]
        assert {r["strategy"] for r in metrics["scenarios"]} == {"quality", "economy"}
        assert all(r["plan_level"] == "L2" and 0 < r["spend_yuan"] <= 500000 for r in metrics["scenarios"])
    assert source_hashes(root) == before
