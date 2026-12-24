"""Durable local inbox, turn acknowledgements and idempotent outbound intents."""
from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import sha256
import json
from time import time
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import ConfigDict, Field, model_validator

from .artifact_store import connect, session_key, state_path
from .schemas import ArtifactID, Strict, Text, canonical


def thread_key(backend, project_id, session_id):
    if backend not in ("workspace", "s03", "closed_scenario") or not project_id or ":" in project_id:
        raise ValueError("无效事件租户")
    return f"{backend}:{project_id}:{session_key(session_id)}"


def route_safe_point(*, interrupt=False, scope_conflict=False, independent_read=False):
    if interrupt or scope_conflict:
        return "cancellation"
    return "parallel" if independent_read else "queued"


def append_only(db, table):
    # SQLite REPLACE can bypass DELETE triggers when recursive_triggers is off.
    collision = ("seq=NEW.seq OR event_id=NEW.event_id OR (thread=NEW.thread AND dedupe_key=NEW.dedupe_key)"
                 if table == "inbox_events" else "rowid=NEW.rowid OR request_id=NEW.request_id OR "
                 "(backend=NEW.backend AND project_id=NEW.project_id AND idempotency_key=NEW.idempotency_key)")
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_replace BEFORE INSERT ON {table}
                   WHEN EXISTS (SELECT 1 FROM {table} WHERE {collision})
                   BEGIN SELECT RAISE(ABORT, 'append-only log'); END""")
    for operation in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{operation}
                       BEFORE {operation} ON {table}
                       BEGIN SELECT RAISE(ABORT, 'append-only log'); END""")


class EventSource(Strict):
    model_config = ConfigDict(frozen=True)
    type: Literal["host", "worker", "system", "user"]
    sender: Text
    verified: bool = False

    @model_validator(mode="after")
    def host_only(self):
        if self.verified and self.type != "host":
            raise ValueError("只有宿主可以签发已核验事件")
        return self


class EventSummary(Strict):
    """No arbitrary nested objects, rows, locators, reviewer input or decision reasons."""
    message: Text | None = None
    summary: Text | None = None
    progress: int | None = Field(None, ge=0, le=100)
    status: Literal["queued", "running", "completed", "failed", "cancelled", "interrupted_recoverable",
                    "pending", "approved", "rejected", "expired", "input_received"] | None = None
    artifact_id: ArtifactID | None = None
    approved: bool | None = None
    timeout: bool | None = None
    fallback_policy: Literal["hold_l1_only", "pause_dependent_steps"] | None = None

    @model_validator(mode="after")
    def no_raw_text(self):
        from .project_memory import check_ingress
        for value in (self.message, self.summary):
            if value:
                check_ingress(value)
                if any(marker in value.casefold() for marker in ("<", ">", "hitl.decision")):
                    raise ValueError("禁止嵌套宿主事件")
        return self


EventID = Annotated[str, Field(pattern=r"^evt_[0-9a-f]{32}$")]
Code = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")]


class _EventView(Strict):
    model_config = ConfigDict(frozen=True)
    event_id: EventID
    kind: Literal["state", "message"]
    event_type: Code
    correlation: Code
    payload: dict

    @model_validator(mode="after")
    def allowlist(self):
        EventSummary.model_validate(self.payload)
        if not self.event_type.startswith(("hitl.", "job.")) and (
                self.correlation.startswith(("job_", "hitl_")) or set(self.payload) - {"message", "summary", "progress"}):
            raise ValueError("保留的作业或确认字段")
        return self


class EventEnvelope(_EventView):
    event_id: EventID = Field(default_factory=lambda: "evt_" + uuid4().hex)
    source: EventSource
    dedupe_key: Text
    thread: str = Field(pattern=r"^(s03|workspace|closed_scenario):[^:\s]+:[A-Za-z0-9_-]{1,96}$")
    occurred_at: float = Field(default_factory=time)
    expires_at: float | None = None


class PendingEvent(_EventView):
    label: Text
    verified: bool

    @model_validator(mode="after")
    def authority(self):
        if (self.event_type == "hitl.decision") != self.verified:
            raise ValueError("确认事件须由宿主签发")
        return self


def validate_event_card(body):
    rows = json.loads(body)
    if not isinstance(rows, list) or not rows or canonical(rows) != body:
        raise ValueError("无效事件卡")
    seen = set()
    for index, row in enumerate(rows, 1):
        event = PendingEvent.model_validate(row)
        if event.label != f"[未处理事件 {index}/{len(rows)}]" or event.event_id in seen:
            raise ValueError("无效事件编号")
        seen.add(event.event_id)
    return rows


@dataclass(frozen=True)
class EventBatch:
    thread: str
    events: list[EventEnvelope]
    statuses: dict[str, str]
    dispatched_at: float

    @property
    def expired_skipped(self):
        return list(self.statuses.values()).count("expired_skipped")

    @property
    def coalesced_superseded(self):
        return list(self.statuses.values()).count("coalesced_superseded")

    def render(self):
        if not self.events:
            return ""
        rows = [PendingEvent(**e.model_dump(include=set(_EventView.model_fields)),
                             label=f"[未处理事件 {i}/{len(self.events)}]", verified=e.source.verified).model_dump()
                for i, e in enumerate(self.events, 1)]
        return "<pending_events>" + canonical(rows) + "</pending_events>"

    def acknowledge(self, db, turn):
        # Conflicts must abort the whole attached checkpoint, never silently double-consume.
        db.executemany("""INSERT INTO dispatch_cursors(event_id,thread,turn,status,dispatched_at)
                          VALUES(?,?,?,?,?)""",
                       [(eid, self.thread, turn, status, self.dispatched_at) for eid, status in self.statuses.items()])


class EventBus:
    def __init__(self, state_dir, *, enable_event_coalescing=True):
        self.path = state_path(state_dir, "v6_events.sqlite3")
        self.enable_event_coalescing = enable_event_coalescing
        with connect(self.path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS inbox_events (
                    seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, thread TEXT NOT NULL,
                    dedupe_key TEXT NOT NULL, kind TEXT NOT NULL, event_type TEXT NOT NULL,
                    correlation TEXT NOT NULL, envelope TEXT NOT NULL, UNIQUE(thread,dedupe_key));
                CREATE TABLE IF NOT EXISTS dispatch_cursors (
                    event_id TEXT PRIMARY KEY, thread TEXT NOT NULL, turn INTEGER NOT NULL,
                    status TEXT CHECK(status IN ('dispatched','expired_skipped','coalesced_superseded')),
                    dispatched_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS outbox_intents (
                    idempotency_key TEXT PRIMARY KEY, channel TEXT NOT NULL, target TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL, status TEXT NOT NULL
                    CHECK(status IN ('pending','sent','needs_human_check')), receipt TEXT);
            """)
            db.execute("BEGIN IMMEDIATE")
            if "dispatched_at" not in {r[1] for r in db.execute("PRAGMA table_info(dispatch_cursors)")}:
                # Leave legacy time unknown. Inventing a time would falsely attest an expiry.
                db.execute("ALTER TABLE dispatch_cursors ADD COLUMN dispatched_at REAL")
            append_only(db, "inbox_events")

    def publish(self, event):
        from .project_memory import check_ingress
        event = EventEnvelope.model_validate(event.model_dump() if isinstance(event, EventEnvelope) else event)
        if (event.source.verified or event.event_type.casefold().startswith(("hitl.", "job."))
                or event.dedupe_key.casefold().startswith(("hitl:", "job:"))):
            raise ValueError("宿主专用事件")
        check_ingress([event.event_type, event.correlation])
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            return self._append(db, event)

    @staticmethod
    def _append(db, event):
        """Internal transaction hook for verified host decisions and worker transitions."""
        row = db.execute("SELECT envelope FROM inbox_events WHERE thread=? AND dedupe_key=?",
                         (event.thread, event.dedupe_key)).fetchone()
        if not row:
            db.execute("""INSERT INTO inbox_events(event_id,thread,dedupe_key,kind,event_type,correlation,envelope)
                          VALUES(?,?,?,?,?,?,?)""", (event.event_id, event.thread, event.dedupe_key, event.kind,
                          event.event_type, event.correlation, event.model_dump_json()))
            return event
        stored = EventEnvelope.model_validate_json(row[0])
        identity = {"kind", "event_type", "correlation", "payload", "source", "expires_at"}
        if stored.model_dump(include=identity) != event.model_dump(include=identity):
            raise ValueError("事件去重键与原始内容不符")
        return stored

    def prepare(self, thread, *, now=None, limit=None, _db=None):
        """Snapshot only. A failed model preflight or crash must leave the batch pending."""
        now = time() if now is None else now
        with (connect(self.path, read_only=True) if _db is None else nullcontext(_db)) as db:
            rows = db.execute("""SELECT envelope FROM inbox_events i WHERE thread=?
                AND NOT EXISTS (SELECT 1 FROM dispatch_cursors c WHERE c.event_id=i.event_id)
                ORDER BY seq""", (thread,)).fetchall()
        statuses, pending, latest = {}, [], {}
        for raw, in rows:
            item = EventEnvelope.model_validate_json(raw)
            if item.expires_at is not None and item.expires_at <= now:
                statuses[item.event_id] = "expired_skipped"
                continue
            pending.append(item)
            if self.enable_event_coalescing and item.kind == "state":
                key = (item.correlation, item.event_type)
                prior = latest.get(key)
                if prior is None or item.occurred_at >= prior.occurred_at:
                    latest[key] = item
        visible = []
        for item in pending:
            if item.kind == "state" and latest.get((item.correlation, item.event_type), item) != item:
                statuses[item.event_id] = "coalesced_superseded"
            elif limit is None or len(visible) < limit:
                visible.append(item)
                statuses[item.event_id] = "dispatched"
        return EventBatch(thread, visible, statuses, now)

    def dispatch(self, thread, *, turn, now=None):
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            batch = self.prepare(thread, now=now, _db=db)
            batch.acknowledge(db, turn)
        return batch

    def intent(self, *, idempotency_key, channel, target, payload):
        digest = sha256(canonical(payload).encode()).hexdigest()
        with connect(self.path) as db:
            db.execute("""INSERT INTO outbox_intents VALUES(?,?,?,?,'pending',NULL)
                          ON CONFLICT(idempotency_key) DO NOTHING""", (idempotency_key, channel, target, digest))
            row = self._intent(db, idempotency_key)
            if (channel, target, digest) != (row["channel"], row["target"], row["payload_sha256"]):
                raise ValueError("幂等键已绑定其他出站内容")
            return row

    @staticmethod
    def _intent(db, key):
        cur = db.execute("SELECT * FROM outbox_intents WHERE idempotency_key=?", (key,))
        row = cur.fetchone()
        if not row:
            raise ValueError("未知出站意图")
        return dict(zip((d[0] for d in cur.description), row, strict=True))

    def begin_send(self, key):
        # Persist uncertainty BEFORE invoking the channel. Only a receipt settles it.
        with connect(self.path) as db:
            return bool(db.execute("""UPDATE outbox_intents SET status='needs_human_check'
                WHERE idempotency_key=? AND status='pending'""", (key,)).rowcount)

    def record_receipt(self, key, receipt):
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._intent(db, key)
            if not receipt or row["status"] == "pending" or row["receipt"] not in (None, receipt):
                raise ValueError("无效渠道回执")
            db.execute("UPDATE outbox_intents SET status='sent',receipt=? WHERE idempotency_key=?", (receipt, key))
            return self._intent(db, key)
