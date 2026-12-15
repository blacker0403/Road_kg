"""Per-project conversation state. Only completed turns are checkpointed."""
from contextlib import closing
from datetime import UTC, datetime
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Literal
from uuid import uuid4

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
import pandas as pd
from pydantic import Field, JsonValue, field_validator

from . import EMPTY, ROOT, WORKSPACE
from .capability_gate import CAPABILITIES
from .schemas import Contract, ExecutionMode, PlanSnapshotV4, ToolReceiptV4, TypedClaimV4


class ConstraintsV4(Contract):
    route_ids: list[str] = []
    segment_ids: list[str] = []
    as_of_year: int | None = Field(None, gt=0)
    horizon_years: int = Field(1, gt=0)
    budget_yuan: float | None = Field(None, gt=0, strict=True)
    excluded_treatments: list[str] = []
    allowed_treatments: list[str] | None = None
    safety_policy: Literal["mandatory_preempt", "unconstrained_tradeoff"] = "mandatory_preempt"
    safety_budget_cap_ratio: float = Field(.35, ge=0, le=1)
    skid_priority_tilt: float = Field(0., ge=0)
    gap_mode: Literal["allow_gap_bridging", "pure_candidates"] = "allow_gap_bridging"
    weight_regime: Literal["W_ordinal", "W_uniform", "W_interval"] = "W_ordinal"
    custom_weight_order: list[str] | None = None
    cost_basis: Literal["lo", "mid", "hi"] = "hi"
    route_equity_cap: float = Field(1., gt=0, le=1)
    min_length_override_m: float | None = Field(None, ge=0)
    bel_eff_threshold: float = Field(0., ge=0, le=1)
    voi_budget_yuan: float | None = Field(None, gt=0)
    boundary: Literal["strict_upper_open", "inclusive_boundary"] = "strict_upper_open"
    scenario: Literal["Scenario-Full", "Scenario-Block-Clean"] = "Scenario-Full"
    weight_intervals: dict[str, tuple[float, float]] | None = None

    @field_validator("route_ids", "segment_ids", "excluded_treatments", "allowed_treatments")
    @classmethod
    def unique_ids(cls, value):
        return sorted(set(value)) if value is not None else None


class ToolCallV4(Contract):
    tool: str
    params: dict[str, JsonValue] = {}

    @field_validator("tool")
    @classmethod
    def registered(cls, name):
        if name not in CAPABILITIES:
            raise ValueError("Unregistered tool")
        return name


class PlanStep(Contract):
    intent: Literal["chat", "onboard", "analysis", "portfolio", "compare", "delivery"] = "analysis"
    updates: dict[str, JsonValue] = {}
    actions: list[ToolCallV4] = Field(default_factory=list, max_length=8)


class DialogueReply(Contract):
    answer: str = Field(min_length=1)


class ReplyV4(DialogueReply):
    claims: list[TypedClaimV4] = []


class VerificationV4(Contract):
    ok: bool = True
    errors: list[str] = []
    warnings: list[str] = []


class TurnV4(Contract):
    session_id: str
    project_id: str
    turn_idx: int
    message: str
    answer: str = ""
    intent: str = ""
    tool_rounds: int = 0
    tool_calls: list[ToolCallV4] = []
    receipts: list[ToolReceiptV4] = []
    execution_modes: dict[str, ExecutionMode] = {}
    plan_events: list[dict[str, JsonValue]] = []
    latest_plan_id: str | None = None
    verification: VerificationV4 = VerificationV4()
    claims: list[TypedClaimV4] = []
    latency_ms: float = 0.
    llm_mode: Literal["offline", "live"] = "offline"
    llm_usage: list[dict[str, JsonValue]] = []
    invalidated: list[str] = []
    reused: list[str] = []
    diagnostics: list[str] = []
    delivery: dict[str, JsonValue] | None = None


class UpstreamCache(Contract):
    facts_key: str = ""
    forecast_key: str = ""
    smaa_key: str = ""
    lcca_key: str = ""
    milp_key: str = ""
    receipts: dict[str, ToolReceiptV4] = {}


class SessionStateV4(ConstraintsV4):
    session_id: str
    project_id: str
    input_data_version: str
    plan_registry: dict[str, PlanSnapshotV4] = {}
    latest_plan_id: str | None = None
    previous_plan_id: str | None = None
    upstream_cache: UpstreamCache = UpstreamCache()
    messages: list[dict[str, str]] = []

    def constraints(self):
        return self.model_dump(include=set(ConstraintsV4.model_fields), mode="json")

    def update_context(self, updates):
        new = ConstraintsV4.model_validate(self.constraints() | updates)
        for key in ConstraintsV4.model_fields:
            setattr(self, key, getattr(new, key))
        parts = [self.project_id, self.input_data_version]
        changes = []
        for stage, names in (
            ("facts", "route_ids segment_ids as_of_year"),
            ("forecast", "horizon_years"),
            ("smaa", "excluded_treatments allowed_treatments weight_regime custom_weight_order weight_intervals "
                     "boundary scenario gap_mode"),
            ("lcca", "cost_basis skid_priority_tilt min_length_override_m"),
            ("milp", "budget_yuan safety_policy safety_budget_cap_ratio route_equity_cap bel_eff_threshold voi_budget_yuan"),
        ):
            parts.extend(getattr(self, k) for k in names.split())
            key = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            old = getattr(self.upstream_cache, stage + "_key")
            if old and old != key:
                changes.append(stage)
                self.upstream_cache.receipts.pop(stage, None)
            setattr(self.upstream_cache, stage + "_key", key)
        return changes


def local_db_path(path):
    path = Path(path).resolve()
    if path.is_relative_to(ROOT) and not path.is_relative_to(ROOT / "databases/agent_v4"):
        raise ValueError("Repository state must stay in databases/agent_v4")
    return path


@lru_cache(maxsize=None)
def session_lock(database, session_id):
    return RLock()


def thread_config(session_id):
    return {"configurable": {"thread_id": session_id}}


class SessionStore:
    def __init__(self, db_dir=None):
        self.path = local_db_path(Path(db_dir) / "checkpoints.sqlite3" if db_dir else WORKSPACE["checkpoints"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.conn.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY, project_id TEXT, created_at TEXT);
            CREATE TABLE IF NOT EXISTS stage_frames (
                session_id TEXT, stage TEXT, context_key TEXT, pos INTEGER, frame BLOB,
                PRIMARY KEY(session_id,stage,pos));
        """)
        serde = JsonPlusSerializer(allowed_msgpack_modules=[SessionStateV4, TurnV4, PlanStep])
        self.saver = SqliteSaver(self.conn, serde=serde)

    def close(self):
        self.conn.close()

    def create_session(self, project_id=EMPTY, session_id=None):
        sid = session_id or uuid4().hex
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("INSERT OR IGNORE INTO sessions VALUES(?,?,?)",
                       (sid, project_id, datetime.now(UTC).isoformat()))
            if db.execute("SELECT project_id FROM sessions WHERE session_id=?", (sid,)).fetchone()[0] != project_id:
                raise ValueError("Session is bound to a different project")
        return sid

    def list_sessions(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM sessions ORDER BY created_at DESC")]

    def project_id(self, session_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT project_id FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        return row[0] if row else None

    def get_session(self, session_id):
        checkpoint = self.saver.get(thread_config(session_id))
        if checkpoint:
            return SessionStateV4.model_validate(checkpoint["channel_values"]["session"])

    def get_session_history(self, session_id):
        turns = {}
        for item in self.saver.list(thread_config(session_id)):
            turn = item.checkpoint["channel_values"].get("turn")
            if turn:
                t = TurnV4.model_validate(turn)
                turns.setdefault(t.turn_idx, t)
        return [turns[k] for k in sorted(turns)]


class SolverCache:
    """Keep only the latest compact Parquet frames per stage, outside conversation checkpoints."""
    def __init__(self, store, session):
        self.path, self.sid = store.path, session.session_id
        keys = session.upstream_cache
        self.keys = dict(forecast=json.dumps([keys.forecast_key, session.boundary, session.scenario, session.gap_mode]),
                         smaa=keys.smaa_key, lcca=keys.lcca_key, voi=json.dumps([keys.smaa_key, session.voi_budget_yuan]))
        self.reused = []

    def frames(self, stage, build):
        key = self.keys[stage]
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            rows = db.execute("SELECT frame FROM stage_frames WHERE session_id=? AND stage=? AND context_key=? "
                              "ORDER BY pos", (self.sid, stage, key)).fetchall()
            if rows:
                self.reused.extend(["facts", "forecast"] if stage == "forecast" else [stage])
                return tuple(pd.read_parquet(BytesIO(data)) for data, in rows)
            frames = build()
            blobs = [f.to_parquet(compression="zstd") for f in frames]
            db.execute("DELETE FROM stage_frames WHERE session_id=? AND stage=?", (self.sid, stage))
            db.executemany("INSERT INTO stage_frames VALUES(?,?,?,?,?)",
                           [(self.sid, stage, key, i, blob) for i, blob in enumerate(blobs)])
            return frames
