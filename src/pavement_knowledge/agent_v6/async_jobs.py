"""Short-lived local workers. Job, manifest and terminal notification commit together."""
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import json
import re
import sqlite3
from threading import Event, Lock
from time import time
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from .artifact_store import ArtifactStore, connect, new_reference, state_path
from .domain_adapter import DomainResult
from .event_bus import EventBus, EventEnvelope, EventSource, route_safe_point, thread_key
from .schemas import ScopeBinding, Strict, canonical

JobType = Literal["full_forecast", "multi_scenario_plan", "network_screening", "s03_preflight_audit"]
Strategy = Literal["quality", "performance", "economy", "low_carbon", "net_benefit", "service"]
KINDS = {"full_forecast": "forecast", "multi_scenario_plan": "scenario_plan",
         "network_screening": "screening", "s03_preflight_audit": "preflight_audit"}
ACTIVE = ("queued", "running")


class JobOptions(Strict):
    job_type: JobType
    scenarios: list[Strategy] | None = Field(None, min_length=2, max_length=6)

    @model_validator(mode="after")
    def validate_scenarios(self):
        if self.scenarios and (self.job_type != "multi_scenario_plan" or len(set(self.scenarios)) != len(self.scenarios)):
            raise ValueError("多情景规划须使用不同的策略")
        return self


def _mismatch(row, active):
    return (row["scope_digest"] != active.digest or row["budget_yuan"] != active.budget_yuan
            or row["as_of_year"] != (active.as_of_year or active.year))


def job_lineage(meta):
    """Derived manifests contain the transitive union of their input jobs."""
    ids = set(meta.key_metrics.get("parent_job_ids", ()))
    if jid := meta.key_metrics.get("job_id"):
        ids.add(jid)
    return ids


def validate_job_artifact(store, meta, active, *, require_retrieval=False):
    """Check every originating job, including auxiliary citations several derivations deep."""
    ids = job_lineage(meta)
    direct = getattr(meta, "tool_name", None) == "submit_background_job"
    if not ids:
        if direct:
            raise ValueError("cancelled_job_result")
        return
    path = state_path(store.path.parent, "v6_events.sqlite3")
    thread = thread_key(meta.backend, meta.project_id, meta.session_id)
    with connect(path, read_only=True) as db:
        db.row_factory = sqlite3.Row
        for jid in ids:
            row = db.execute("""SELECT * FROM jobs WHERE job_id=? AND thread=?
                AND data_version=? AND parameter_version=?""",
                (jid, thread, meta.data_version, meta.parameter_version)).fetchone()
            if not row or row["status"] != "completed" or not row["artifact_id"]:
                raise ValueError("cancelled_job_result")
            root = store.meta(meta.session_id, row["artifact_id"])
            if (direct and meta.artifact_id != root.artifact_id or root.key_metrics.get("job_id") != jid
                    or root.tool_name != "submit_background_job" or _mismatch(row, active)
                    or row["scope_digest"] != root.scope_digest or root.scope_digest != active.digest
                    or (root.backend, root.project_id, root.data_version, root.parameter_version) !=
                       (meta.backend, meta.project_id, meta.data_version, meta.parameter_version)):
                raise ValueError("stale_job_result")
            if not direct:
                store.read(root.session_id, root.artifact_id)
            if require_retrieval and not db.execute("""SELECT 1 FROM job_retrievals WHERE job_id=? AND thread=?
                    AND artifact_id=? AND scope_digest=? AND data_version=? AND parameter_version=?
                    AND content_sha256=?""", (jid, thread, root.artifact_id, active.digest, root.data_version,
                                               root.parameter_version, root.content_sha256)).fetchone():
                raise ValueError("job_result_not_retrieved")


class AsyncJobManager:
    def __init__(self, state_dir, adapter, *, session_id="cli", artifacts=None, bus=None, max_concurrent_jobs=2,
                 memory=None, enable_project_memory=True):
        if type(max_concurrent_jobs) is not int or max_concurrent_jobs < 1:
            raise ValueError("后台并发额度须为正整数")
        adapter.check_output(state_dir)
        self.adapter, self.session_id = adapter, session_id
        self.binding = {k: getattr(adapter, k) for k in ("project_id", "data_version", "parameter_version")}
        self.backend = adapter.backend
        self.thread = thread_key(self.backend, adapter.project_id, session_id)
        self.bus = bus or EventBus(state_dir)
        self.path = self.bus.path
        self.artifacts = artifacts or ArtifactStore(state_dir)
        if self.path.parent != self.artifacts.path.parent:
            raise ValueError("成果与事件库须位于同一状态目录")
        self.memory = memory
        self.enable_project_memory = enable_project_memory
        self.limit = max_concurrent_jobs
        self._pool = ThreadPoolExecutor(max_workers=self.limit, thread_name_prefix="v6-read")
        self._lock = Lock()
        self._tasks = {}
        self.run_token = uuid4().hex
        self._lease = None
        self._closed = False
        with self._db(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY, thread TEXT NOT NULL, run_token TEXT NOT NULL, job_type TEXT NOT NULL,
                backend TEXT NOT NULL, project_id TEXT NOT NULL, data_version TEXT NOT NULL, parameter_version TEXT NOT NULL,
                scope_digest TEXT NOT NULL, budget_yuan REAL, as_of_year INTEGER NOT NULL, scope TEXT NOT NULL,
                scenarios TEXT NOT NULL, turn INTEGER NOT NULL, position INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed','cancelled','interrupted_recoverable')),
                progress INTEGER NOT NULL, artifact_id TEXT UNIQUE, exit_reason TEXT, cancelled_at_progress INTEGER,
                created_at REAL NOT NULL, finished_at REAL, cancel_requested INTEGER NOT NULL DEFAULT 0)""")
            if "cancel_requested" not in {r[1] for r in db.execute("PRAGMA table_info(jobs)")}:
                db.execute("ALTER TABLE jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
            db.execute("""CREATE TABLE IF NOT EXISTS job_retrievals (
                job_id TEXT PRIMARY KEY, thread TEXT NOT NULL, artifact_id TEXT NOT NULL,
                data_version TEXT NOT NULL, parameter_version TEXT NOT NULL, scope_digest TEXT NOT NULL,
                content_sha256 TEXT NOT NULL, turn INTEGER NOT NULL, retrieved_at REAL NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS jobs_by_thread ON jobs(thread,status)")
            db.execute("""CREATE TRIGGER IF NOT EXISTS job_commission_lock
                BEFORE UPDATE OF job_id, thread, job_type, backend, project_id, data_version, parameter_version,
                    scope, scope_digest, budget_yuan, as_of_year, scenarios, turn, position, created_at ON jobs
                BEGIN SELECT RAISE(ABORT, 'immutable job commission'); END""")
            dead = set()
            for row in db.execute("SELECT * FROM jobs WHERE status IN ('running','queued') OR cancel_requested").fetchall():
                if not self._alive(row["run_token"]):
                    dead.add(row["run_token"])
                    if row["status"] in ACTIVE:
                        self._finish(db, row, "interrupted_recoverable", reason="owner_lost")
                    else:
                        db.execute("UPDATE jobs SET cancel_requested=0 WHERE job_id=?", (row["job_id"],))
        # Never unlink a live worker's inode. Recovery commits before disposing of its dead lease.
        for token in dead:
            if re.fullmatch("[0-9a-f]{32}", token) and not self._alive(token):
                state_path(self.path.parent, ".worker-" + token).unlink(missing_ok=True)

    @contextmanager
    def _db(self, *, write=False, attach=False):
        with connect(self.path, read_only=not write) as db:
            db.row_factory = sqlite3.Row
            if attach:
                db.execute("ATTACH DATABASE ? AS sealed", (str(self.artifacts.path),))
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def _alive(self, token):
        # OS releases the advisory lock even after SIGTERM. No PID reuse or heartbeat timeout.
        if not re.fullmatch("[0-9a-f]{32}", token):
            return False
        path = state_path(self.path.parent, ".worker-" + token)
        try:
            with path.open("rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False

    def _row(self, db, job_id):
        row = db.execute("""SELECT * FROM jobs WHERE thread=? AND job_id=?
            AND data_version=? AND parameter_version=?""",
            (self.thread, job_id, self.binding["data_version"], self.binding["parameter_version"])).fetchone()
        if not row:
            raise ValueError("当前会话与版本无此后台作业")
        return dict(row)

    def _check_binding(self):
        if self.adapter.backend != self.backend or any(getattr(self.adapter, k) != v for k, v in self.binding.items()):
            raise ValueError("作业项目或版本绑定已改变")
        self.adapter._check_binding()

    def effective_scope(self, scope):
        """Resolve an omitted cutoff from the bound release, never from the job being checked."""
        return ScopeBinding.model_validate(scope).with_default_cutoff(self.adapter.latest_year)

    def is_stale(self, row, active_scope):
        return _mismatch(row, self.effective_scope(active_scope))

    def status(self, job_id):
        with self._db() as db:
            return self._row(db, job_id)

    def list(self):
        with self._db() as db:
            return [dict(r) for r in db.execute("""SELECT * FROM jobs WHERE thread=?
                AND data_version=? AND parameter_version=? ORDER BY rowid""",
                (self.thread, self.binding["data_version"], self.binding["parameter_version"]))]

    def pending_completions(self):
        with self._db() as db:
            return db.execute("""SELECT count(*) FROM jobs j JOIN inbox_events i
                ON i.thread=j.thread AND i.correlation=j.job_id AND i.event_type='job.completed'
                LEFT JOIN dispatch_cursors c ON c.event_id=i.event_id
                WHERE j.thread=? AND j.data_version=? AND j.parameter_version=?
                AND j.status='completed' AND c.event_id IS NULL""",
                (self.thread, self.binding["data_version"], self.binding["parameter_version"])).fetchone()[0]

    def result(self, job_id, *, active_scope):
        self._check_binding()
        row = self.status(job_id)
        active = self.effective_scope(active_scope)
        row["stale_for_active_scope"] = _mismatch(row, active)
        if row["stale_for_active_scope"]:
            row.update(artifact_id=None, issue="stale_job_result")
        elif row["status"] == "cancelled":
            row.update(artifact_id=None, issue="cancelled_job_result")
        elif row["status"] == "completed":
            meta = self.artifacts.meta(self.session_id, row["artifact_id"])
            validate_job_artifact(self.artifacts, meta, active)
            self.artifacts.read(self.session_id, row["artifact_id"])
        return row

    def record_retrieval(self, job_id, meta, active, turn):
        """Only a successful, projected result tool receipt grants delivery authority."""
        self._check_binding()
        active = self.effective_scope(active)
        with self._db(write=True) as db:
            job = self._row(db, job_id)
            if job["status"] != "completed" or job["artifact_id"] != meta.artifact_id or _mismatch(job, active):
                raise ValueError("stale_job_result")
            db.execute("""INSERT INTO job_retrievals VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id) DO NOTHING""", (job_id, self.thread, meta.artifact_id, meta.data_version,
                meta.parameter_version, active.digest, meta.content_sha256, turn, time()))

    def submit(self, job_type, *, scope=None, turn=1, position=0, scenarios=None):
        options = JobOptions(job_type=job_type, scenarios=scenarios)
        if job_type == "s03_preflight_audit" and self.backend != "s03":
            raise ValueError("预检审计仅用于 S03 已发布资料")
        self._check_binding()
        active = self.effective_scope(scope or {}).model_copy(deep=True)
        jid = new_reference("job")
        cancel_event = Event()
        with self._lock:
            if self._closed:
                raise ValueError("执行池已关闭")
            if self._lease is None:
                self._lease = state_path(self.path.parent, ".worker-" + self.run_token).open("xb")
                fcntl.flock(self._lease, fcntl.LOCK_EX)
            with self._db(write=True) as db:
                count, = db.execute("""SELECT count(*) FROM jobs
                    WHERE status IN ('running','queued') OR cancel_requested""").fetchone()
                if count >= self.limit:
                    raise ValueError("job_quota_exceeded")
                db.execute("""INSERT INTO jobs(job_id,thread,run_token,job_type,backend,project_id,data_version,
                    parameter_version,scope_digest,budget_yuan,as_of_year,scope,scenarios,turn,position,status,progress,
                    created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',0,?)""",
                    (jid, self.thread, self.run_token, job_type, self.backend, self.binding["project_id"],
                     self.binding["data_version"], self.binding["parameter_version"], active.digest,
                     active.budget_yuan, active.as_of_year or active.year, canonical(active.summary()),
                     canonical(options.scenarios), turn, position, time()))
                handle = self._row(db, jid)
            self._tasks[jid] = (cancel_event, self._pool.submit(self._run, jid, cancel_event))
        return handle

    def _emit(self, db, row, status, progress, artifact_id=None):
        event_type = "job.progress" if status == "running" else "job." + status
        payload = dict(status=status, progress=progress, summary=row["job_type"])
        if artifact_id:
            payload["artifact_id"] = artifact_id
        self.bus._append(db, EventEnvelope(thread=row["thread"], source=EventSource(type="worker", sender="executor"),
            correlation=row["job_id"], kind="state", event_type=event_type, payload=payload,
            dedupe_key=f"job:{row['job_id']}:{status}:{progress}"))

    def _finish(self, db, row, status, *, reason=None, artifact_id=None):
        progress = 100 if status == "completed" else row["progress"]
        db.execute("""UPDATE jobs SET status=?,progress=?,artifact_id=?,exit_reason=?,cancelled_at_progress=?,
            finished_at=? WHERE job_id=?""", (status, progress, artifact_id, reason,
            progress if status == "cancelled" else None, time(), row["job_id"]))
        self._emit(db, row, status, progress, artifact_id)

    def cancel(self, job_id, *, reason="user_cancelled"):
        with self._db(write=True) as db:
            row = self._row(db, job_id)
            if row["status"] in ACTIVE:
                # Publish the irreversible cancellation immediately, but retain its execution slot.
                db.execute("UPDATE jobs SET cancel_requested=1 WHERE job_id=?", (job_id,))
                self._finish(db, row, "cancelled", reason=reason)
        with self._lock:
            if task := self._tasks.get(job_id):
                task[0].set()
        return self.status(job_id)

    def safe_point(self, *, active_scope=None, interrupt=False, independent_read=False):
        affected = [r for r in self.list() if r["status"] in ACTIVE and
                    (interrupt or active_scope is not None and self.is_stale(r, active_scope))]
        strategy = route_safe_point(interrupt=interrupt, scope_conflict=bool(affected), independent_read=independent_read)
        for row in affected:
            self.cancel(row["job_id"], reason="user_cancelled" if interrupt else "scope_conflict")
        return strategy

    def _run(self, jid, cancel_event):
        milestone = 0

        def progress(done, total):
            nonlocal milestone
            if cancel_event.is_set():
                raise CancelledError
            # Check cross-process cancellations at chunk boundaries as well as milestones.
            target = min(3, done * 4 // max(1, total)) * 25
            if target <= milestone and done % 32 and handle["job_type"] in {"full_forecast", "network_screening"}:
                return
            with self._db(write=target > milestone) as db:
                row = self._row(db, jid)
                if row["status"] != "running" or row["run_token"] != self.run_token:
                    raise CancelledError
                while milestone < target:
                    milestone += 25
                    db.execute("UPDATE jobs SET progress=? WHERE job_id=?", (milestone, jid))
                    self._emit(db, row, "running", milestone)

        try:
            with self._db(write=True) as db:
                if not db.execute("""UPDATE jobs SET status='running' WHERE job_id=? AND run_token=?
                                     AND status='queued'""", (jid, self.run_token)).rowcount:
                    return
                handle = self._row(db, jid)
            scope = ScopeBinding.model_validate_json(handle["scope"])
            if _mismatch(handle, scope):
                raise ValueError("作业范围锁不一致")
            self._check_binding()
            result = self._compute(handle, scope, progress)
            progress(1, 1)
            self._check_binding()
            with self._db(write=True, attach=True) as db:
                row = self._row(db, jid)
                if row["status"] != "running" or row["run_token"] != self.run_token or cancel_event.is_set():
                    return
                meta = self.artifacts.put(self.session_id, turn=row["turn"], position=row["position"],
                    tool_name="submit_background_job", artifact_kind=KINDS[row["job_type"]], status=result.status,
                    knowledge_kind=result.knowledge_kind, scope=scope, rows=result.rows,
                    metrics=result.metrics | {"job_id": jid}, backend=self.backend, **self.binding, _db=db)
                self._finish(db, row, "completed", artifact_id=meta.artifact_id)
        except CancelledError:
            with self._db(write=True) as db:
                row = self._row(db, jid)
                if row["status"] in ACTIVE and row["run_token"] == self.run_token:
                    self._finish(db, row, "cancelled", reason="worker_cancelled")
        except Exception as exc:
            with self._db(write=True) as db:
                row = self._row(db, jid)
                if row["status"] in ACTIVE and row["run_token"] == self.run_token:
                    self._finish(db, row, "failed", reason=type(exc).__name__)

        finally:
            with self._db(write=True) as db:
                db.execute("""UPDATE jobs SET cancel_requested=0,finished_at=?
                    WHERE job_id=? AND run_token=? AND cancel_requested""", (time(), jid, self.run_token))

    def _compute(self, job, scope, progress):
        kind = job["job_type"]
        if kind == "full_forecast":
            args = {"horizon_years": scope.horizon_years}
            if scope.decay_model and self.adapter.supports_decay_model:
                args["decay_model"] = scope.decay_model
            return self.adapter.execute("run_performance_forecast", args, scope.summary(), progress=progress)
        if kind == "network_screening":
            return self.adapter.execute("screen_treatments_and_voi", {"voi_budget_yuan": scope.budget_yuan},
                                        scope.summary(), progress=progress)
        rows = []
        if kind == "multi_scenario_plan":
            scenarios = json.loads(job["scenarios"]) or ["quality", "economy"]
            memory = self.memory
            if memory is None and self.enable_project_memory and (self.path.parent / "project_memory.sqlite3").is_file():
                from .project_memory import ProjectMemoryStore
                memory = ProjectMemoryStore(self.path.parent, backend=self.backend, **self.binding)
            premises = memory.state() if memory else None
            metrics = []
            for i, strategy in enumerate(scenarios, 1):
                args = dict(library_years=scope.horizon_years, budget_yuan=scope.budget_yuan, strategy=strategy)
                if scope.decay_model and self.adapter.supports_decay_model:
                    args["decay_model"] = scope.decay_model
                result = self.adapter.execute("generate_maintenance_plan", args, scope.summary())
                conflicts = (premises.check_plan_against_memory(dict(scope=scope.summary(), allocations=result.rows,
                    as_of_year=job["as_of_year"])) if premises else [])
                metrics.append(dict(scenario=strategy, status=result.status,
                                    memory_conflicts=sorted({r["code"] for r in conflicts}), **result.metrics))
                rows.extend(dict(r, scenario=strategy) for r in result.rows)
                progress(i, len(scenarios))
            partial = any(r["status"] != "complete" for r in metrics)
            common = {key: metrics[0][key] for key in ("plan_level", "horizon_years")
                      if metrics[0].get(key) is not None and all(r.get(key) == metrics[0][key] for r in metrics)}
            return DomainResult(rows, {**common, "scenarios": metrics, "scenario_count": len(metrics),
                                "memory_conflict_count": sum(len(r["memory_conflicts"]) for r in metrics),
                                "l1_only_count": sum(r["plan_level"] == "L1" for r in metrics),
                                "strategy_mismatch_count": sum(r["scenario"] != r["strategy"] for r in metrics)},
                                "partial" if partial else "complete", "decision_analysis")
        # A year-only commission still has a knowledge cutoff, as well as a survey-year filter.
        filters = scope.summary() | {"as_of_year": scope.as_of_year or scope.year}
        source = self.adapter._records(filters)
        keys = list(dict.fromkeys(r["row_key"] for r in source if r["state"] != "not_available_at_origin"))
        if keys:
            traced = self.adapter._trace({"row_keys": keys}, filters, audit_progress=progress)
            rows = [{k: r[k] for k in ("fact_id", "row_key", "verified", "metric")} for r in traced.rows]
        return DomainResult(rows, {"verified_count": sum(r["verified"] for r in rows)}, knowledge_kind="source_evidence")

    def wait(self, job_id, timeout=60):
        if task := self._tasks.get(job_id):
            task[1].result(timeout=timeout)
        return self.status(job_id)

    def close(self):
        with self._lock:
            self._closed = True
        self._pool.shutdown(wait=True)
        if self._lease and not self._lease.closed:
            self._lease.close()
            state_path(self.path.parent, ".worker-" + self.run_token).unlink(missing_ok=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
