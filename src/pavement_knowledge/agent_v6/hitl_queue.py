"""Tenant-bound review cards. No decision method is exported in the model tool registry."""
from contextlib import contextmanager
from dataclasses import replace
import json
from time import time
from typing import Literal

from pydantic import Field, model_validator

from .artifact_store import connect, new_reference
from .event_bus import EventBus, EventEnvelope, EventSource, append_only, thread_key
from .project_memory import check_ingress
from .schemas import ArtifactID, ScopeBinding, Strict, Text, canonical

HitlKind = Literal["confirm_memory_proposal", "resolve_data_conflict", "confirm_engineering_assumption",
                   "confirm_plan_save_draft", "request_missing_inputs"]
Fallback = Literal["hold_l1_only", "pause_dependent_steps"]


class Request(Strict):
    kind: HitlKind
    question: Text
    idempotency_key: Text
    options: list[Text] = Field(default_factory=list, max_length=12)
    evidence_artifact_ids: list[ArtifactID] = Field(default_factory=list, max_length=15)
    memory_event_id: str | None = Field(None, pattern=r"^mem_[0-9a-f]{32}$")
    ttl_seconds: int = Field(86400, ge=1, le=31536000)
    fallback_policy: Fallback = "hold_l1_only"

    @model_validator(mode="after")
    def validate_card(self):
        if bool(self.memory_event_id) != (self.kind == "confirm_memory_proposal"):
            raise ValueError("记忆确认须指定唯一草稿")
        if (len(set(self.options)) != len(self.options) or not all(o.strip() for o in self.options)
                or not self.idempotency_key.strip() or not self.question.strip()):
            raise ValueError("确认问题、选项或幂等键无效")
        for value in (self.question, self.idempotency_key, *self.options):
            if any(tag in value.casefold() for tag in ("<pending_events", "</pending_events", "hitl.decision")):
                raise ValueError("禁止伪造确认事件")
        return self


class HumanDecision(Strict):
    action: Literal["approve", "reject", "input"]
    idempotency_key: Text
    reviewer: Text
    reason: str = Field("", max_length=240)
    option: Text | None = None


class HitlQueue:
    def __init__(self, state_dir, *, backend, project_id, data_version, parameter_version, session_id="cli",
                 memory=None, artifacts=None, bus=None, current_versions=None, latest_year=None):
        self.tenant = backend, project_id
        self.versions = data_version, parameter_version
        self.session_id = session_id
        self.thread = thread_key(*self.tenant, session_id)
        self.current_versions = current_versions or (memory.current_versions if memory else None)
        self.latest_year = latest_year
        self.bus = bus or EventBus(state_dir)
        self.path = self.bus.path
        self.memory, self.artifacts = memory, artifacts
        if memory and (memory.tenant != self.tenant or memory.versions != self.versions
                       or memory.path.parent != self.path.parent):
            raise ValueError("记忆与请求绑定不匹配")
        if memory and self.current_versions:
            memory.current_versions = self.current_versions
        with connect(self.path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS hitl_versions (
                    seq INTEGER PRIMARY KEY, backend TEXT NOT NULL, project_id TEXT NOT NULL,
                    data_version TEXT NOT NULL, parameter_version TEXT NOT NULL,
                    UNIQUE(backend,project_id,data_version,parameter_version));
                CREATE TABLE IF NOT EXISTS hitl_requests (
                    request_id TEXT PRIMARY KEY, backend TEXT NOT NULL, project_id TEXT NOT NULL,
                    data_version TEXT NOT NULL, parameter_version TEXT NOT NULL, thread TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL, body TEXT NOT NULL, created_at REAL NOT NULL,
                    expires_at REAL NOT NULL, UNIQUE(backend,project_id,idempotency_key));
                CREATE TABLE IF NOT EXISTS hitl_decisions (
                    request_id TEXT PRIMARY KEY, backend TEXT NOT NULL, project_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL,
                    decided_at REAL NOT NULL, UNIQUE(backend,project_id,idempotency_key));
            """)
            for table in ("hitl_requests", "hitl_decisions"):
                append_only(db, table)

            # An old queue reopening a known release must never roll back a later observation.
            live = self.current_versions() if self.current_versions else self.versions
            db.execute("""INSERT OR IGNORE INTO hitl_versions(backend,project_id,data_version,parameter_version)
                          VALUES(?,?,?,?)""", (*self.tenant, *live))

    @contextmanager
    def _transaction(self, *, linked):
        with connect(self.memory.path if linked else self.path) as db:
            if linked:
                db.execute("ATTACH DATABASE ? AS events", (str(self.path),))
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _require_current(self, db, versions):
        observed = db.execute("""SELECT data_version,parameter_version FROM hitl_versions
            WHERE backend=? AND project_id=? ORDER BY seq DESC LIMIT 1""", self.tenant).fetchone()
        if (versions != self.versions or observed != self.versions
                or self.current_versions and self.current_versions() != self.versions):
            raise ValueError("stale_version_conflict")

    def is_current(self, record):
        with connect(self.path, read_only=True) as db:
            try:
                self._require_current(db, (record["data_version"], record["parameter_version"]))
            except ValueError:
                return False
        return True

    def project_batch(self, batch):
        """Preserve event identity and inbox bytes. Superseded decisions carry no live authority."""
        events = []
        for event in batch.events:
            if event.event_type.startswith("hitl.") and not self.is_current(self.get(event.correlation)):
                event = event.model_copy(update=dict(event_type="hitl.historical",
                    source=EventSource(type="system", sender="history"),
                    payload={"message": "历史版本复核通知，对当前版本无审批效力。"}))
            events.append(event)
        return replace(batch, events=events)

    def _linked(self, db, mid, now):
        rows = db.execute("""SELECT request_id FROM hitl_requests
            WHERE backend=? AND project_id=? AND json_extract(body,'$.memory_event_id')=? ORDER BY rowid""",
            (*self.tenant, mid)).fetchall()
        return [self._get(db, rid, now) for rid, in rows]

    def request(self, *, now=None, active_scope=None, **fields):
        check_ingress(fields)
        card = Request.model_validate(fields)
        scope = ScopeBinding.model_validate(active_scope or {})
        body = canonical(card.model_dump() | {"dependency_scope": scope.commission()})
        with self._transaction(linked=bool(card.memory_event_id and self.memory)) as db:
            now = time() if now is None else now
            row = db.execute("""SELECT request_id,body,data_version,parameter_version FROM hitl_requests
                WHERE backend=? AND project_id=? AND idempotency_key=?""", (*self.tenant, card.idempotency_key)).fetchone()
            if row:
                if (row[1], *row[2:]) != (body, *self.versions):
                    raise ValueError("幂等键与原请求不一致")
                return self._get(db, row[0], now) | {"replayed": True}
            for aid in card.evidence_artifact_ids:
                if not self.artifacts:
                    raise ValueError("缺少证据库")
                meta = self.artifacts.meta(self.session_id, aid)
                if (meta.backend, meta.project_id, meta.data_version, meta.parameter_version) != (*self.tenant, *self.versions):
                    raise ValueError("证据与项目或版本不符")
                from .async_jobs import validate_job_artifact
                validate_job_artifact(self.artifacts, meta, scope.with_default_cutoff(self.latest_year))
                self.artifacts.read(self.session_id, aid)
            if card.memory_event_id:
                if not self.memory or not any(
                        e.event_id == card.memory_event_id and e.status == "proposed"
                        and (e.data_version, e.parameter_version) == self.versions for e in self.memory._load(db).records):
                    raise ValueError("本项目无可确认的当前版本记忆草稿")
                if any(r["status"] == "pending" for r in self._linked(db, card.memory_event_id, now)):
                    raise ValueError("记忆草稿已有待审请求")
            rid = new_reference("hitl")
            db.execute("INSERT INTO hitl_requests VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (rid, *self.tenant, *self.versions, self.thread, card.idempotency_key, body, now, now + card.ttl_seconds))
            return self._get(db, rid, now)

    def _get(self, db, rid, now):
        row = db.execute("""SELECT r.body,r.data_version,r.parameter_version,r.thread,r.created_at,r.expires_at,d.body
            FROM hitl_requests r LEFT JOIN hitl_decisions d USING(request_id)
            WHERE r.request_id=? AND r.backend=? AND r.project_id=?""", (rid, *self.tenant)).fetchone()
        if not row:
            raise ValueError("当前项目无此确认请求")
        body, data, params, thread, created, expires, decision = row
        record = json.loads(body) | dict(request_id=rid, data_version=data, parameter_version=params,
            thread=thread, created_at=created, expires_at=expires, status="pending", approved=False,
            replayed=False, timeout=False, source=None)
        if decision:
            record.update(json.loads(decision))
        elif expires <= now:
            return self._record(db, record, "expired", now, None)
        return record

    def _record(self, db, record, status, now, decision):
        timeout = status == "expired"
        source = (EventSource(type="system", sender="ttl") if timeout else
                  EventSource(type="host", sender=decision.reviewer, verified=True))
        key = "ttl:" + record["request_id"] if timeout else decision.idempotency_key
        public = dict(status=status, approved=status == "approved", timeout=timeout,
                      fallback_policy=record["fallback_policy"])
        body = public | dict(source=source.model_dump(), decided_at=now, decision_key=key)
        if decision:
            body.update(decision.model_dump(exclude={"idempotency_key"}))
        db.execute("INSERT INTO hitl_decisions VALUES(?,?,?,?,?,?,?)",
                   (record["request_id"], *self.tenant, key, status, canonical(body), now))
        self.bus._append(db, EventEnvelope(source=source, thread=record["thread"], kind="message",
            event_type="hitl.expired" if timeout else "hitl.decision", correlation=record["request_id"],
            dedupe_key="hitl:" + record["request_id"], payload=public, occurred_at=now))
        return record | body

    def get(self, request_id, *, now=None):
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            return self._get(db, request_id, time() if now is None else now)

    def list(self, *, now=None, pending_only=False):
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            now = time() if now is None else now
            rows = db.execute("""SELECT r.request_id FROM hitl_requests r LEFT JOIN hitl_decisions d USING(request_id)
                WHERE r.backend=? AND r.project_id=? AND (?=0 OR d.status IS NULL) ORDER BY r.rowid""",
                (*self.tenant, int(pending_only))).fetchall()
            records = [self._get(db, rid, now) for rid, in rows]
        return [r for r in records if not pending_only or r["status"] == "pending"]

    def expired_dependencies(self, scope, artifact_ids):
        """Resolve host-side links even if an answer omits every review and plan field."""
        commission = scope.commission()
        for record in self.list():
            if (record["status"] != "expired" or record["thread"] != self.thread
                    or (record["data_version"], record["parameter_version"]) != self.versions):
                continue
            linked = set(record["evidence_artifact_ids"]).intersection(artifact_ids)
            if record["kind"] == "confirm_memory_proposal" and not linked:
                continue
            bound = record.get("dependency_scope", {})
            if linked or all(value is None or commission.get(key) in (None, value) for key, value in bound.items()):
                yield record

    def govern_memory(self, memory_event_id, *, action, reviewer, reason="", idempotency_key=None, option=None):
        """Host CLI governance and concurrent card creation take locks in the same order."""
        if not self.memory or action not in ("approve", "reject"):
            raise ValueError("无效记忆治理操作")
        with self._transaction(linked=True) as db:
            now = time()
            self._require_current(db, self.versions)
            cards = self._linked(db, memory_event_id, now)
            if cards:
                card = next((r for r in cards if r["status"] == "pending"), cards[-1])
                rid = card["request_id"]
                decision = self._decision(dict(action=action, reviewer=reviewer, reason=reason, option=option,
                                               idempotency_key=idempotency_key or f"{action}-{rid}"))
                result = self._decide(db, rid, now, decision)
            else:
                if not any(e.event_id == memory_event_id and (e.data_version, e.parameter_version) == self.versions
                           for e in self.memory._load(db).records):
                    raise ValueError("stale_version_conflict")
                if action == "approve":
                    self.memory.confirm_memory(memory_event_id, reviewer, _db=db)
                else:
                    self.memory.reject_memory(memory_event_id, reason or "宿主驳回", _db=db)
                result = None
        if result is None or not result["replayed"] and not result["timeout"]:
            self._export_memory()
        return result

    def _export_memory(self):
        # Markdown is a projection of committed state, never of a transaction that can still roll back.
        with connect(self.memory.path) as db:
            db.execute("BEGIN IMMEDIATE")
            self.memory._markdown(db, self.memory._load(db))

    @staticmethod
    def _decision(fields):
        check_ingress(fields)
        decision = HumanDecision.model_validate(fields)
        if (not decision.reviewer.strip() or not decision.idempotency_key.strip()
                or decision.idempotency_key.startswith(("ttl:", "sibling:"))):
            raise ValueError("审核人或幂等键无效")
        return decision

    def decide(self, request_id, *, now=None, **fields):
        decision = self._decision(fields)
        with self._transaction(linked=self.memory is not None) as db:
            result = self._decide(db, request_id, now, decision)
        if result["memory_event_id"] and self.memory and not result["replayed"] and not result["timeout"]:
            self._export_memory()
        return result

    def _decide(self, db, request_id, now, decision):
        memory = self.memory
        # A decision waiting for the writer lock may cross its deadline.
        now = time() if now is None else now
        record = self._get(db, request_id, now)
        if record["timeout"]:
            return record
        if record["status"] != "pending":
            if record["decision_key"] == decision.idempotency_key:
                if any(record[k] != v for k, v in decision.model_dump(exclude={"idempotency_key"}).items()):
                    raise ValueError("同一幂等键不能改写审核决定")
                return record | {"replayed": True}
            raise ValueError("请求已有最终决定")
        if db.execute("""SELECT 1 FROM hitl_decisions WHERE backend=? AND project_id=? AND idempotency_key=?""",
                      (*self.tenant, decision.idempotency_key)).fetchone():
            raise ValueError("审核幂等键已被占用")
        self._require_current(db, (record["data_version"], record["parameter_version"]))
        if (decision.action == "input" and (record["kind"] != "request_missing_inputs"
                                           or not (decision.option or "").strip())
                or decision.action == "approve" and record["kind"] == "request_missing_inputs"
                or decision.action != "reject" and record["options"] and decision.option not in record["options"]):
            raise ValueError("补参或选择与确认卡不符")
        if mid := record["memory_event_id"]:
            if not memory:
                raise ValueError("缺少关联项目记忆库")
            if decision.action == "approve":
                memory.confirm_memory(mid, decision.reviewer, _db=db)
            else:
                memory.reject_memory(mid, decision.reason or "宿主驳回", _db=db)
        status = {"approve": "approved", "reject": "rejected", "input": "input_received"}[decision.action]
        result = self._record(db, record, status, now, decision)
        if mid:
            # Pre-migration queues may have several still-pending cards for the same draft.
            for sibling in self._linked(db, mid, now):
                if sibling["status"] == "pending":
                    self._require_current(db, (sibling["data_version"], sibling["parameter_version"]))
                    copy = decision.model_copy(update={"idempotency_key": "sibling:" + sibling["request_id"]})
                    self._record(db, sibling, status, now, copy)
        return result
