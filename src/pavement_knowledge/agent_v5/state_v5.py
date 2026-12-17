"""Checkpointed conversation, independent engineering state and typed turn contracts."""
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
import sqlite3
from typing import Literal
from uuid import uuid4

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from portalocker import Lock
from pydantic import Field, JsonValue, model_validator

from .plan_ledgers import PendingPlan, _PLAN
from .schemas import Contract, TypedClaim
from .engineering_state import (Constraints, EngineeringState, ToolCall,
                                      TurnBase, UpstreamCache, thread_config)
from .receipt_audit import resolve_path
from .decision_loop_v1 import REVIEW
from .decision_loop_v1.goal import Goal
from .agentic_v5_3.schemas import CandidateSummary, HitlCheckpoint, PlanningMission, RecommendationPackage, StepTrace
from .agentic_v5_3.verifier import bound_receipt
from .config_v5 import CONFIG, EMPTY, WORKSPACE, Profile, local_db_path_v5

# local_fallback is retained only for reading earlier checkpoints.
FinalSource = Literal["model_raw", "model_augmented", "model_repaired", "model_partial", "local_direct",
                      "local_fallback", "execution_failed", "partial_results"]
CapabilityTopic = Literal["identity", "profiles", "overview", "tools", "usage", "parameters", "clock"]
DirectOutcome = Literal["not_requested", "preserved", "supplemented", "repaired", "partial", "overridden", "rejected"]
DirectReason = Literal["none", "runtime_facts", "clarification_required", "plan_guard", "verification_failed",
                       "delivery_guard", "delivery_result"]
DraftStatus = Literal["accepted_raw", "accepted_deterministic_repair", "accepted_llm_repair",
                      "partial_degraded", "local_direct", "fallback_after_reject", "failed"]


class DialogueTurn(Contract):
    user: str
    assistant: str
    source: FinalSource
    confidence: Literal["verified", "configured", "unverified", "degraded"]
    profile: Profile


class RankedSegment(Contract):
    segment_id: str
    route_id: str
    receipt_id: str
    tool_name: str
    turn_idx: int
    as_of_year: int


class Referents(Contract):
    last_topic: str | None = None
    last_mode_domain: Literal["capabilities", "domain", "plan"] | None = None
    last_leading_segment: str | None = None
    leaders: dict[Literal["forecast", "decision"], RankedSegment] = {}
    last_tool: str | None = None
    last_catalog: list[str] = []
    last_help_tool: str | None = None
    pending_clarification: str | None = None
    last_route_ids: list[str] = []

    def sync_leader(self):
        # Compatibility for existing clients which can represent only a unique leader.
        ids = {r.segment_id for r in self.leaders.values()}
        self.last_leading_segment = ids.pop() if len(ids) == 1 else None


class ConversationMemoryV5(Contract):
    dialogue_window: list[DialogueTurn] = Field(default_factory=list, max_length=CONFIG["dialogue_window_turns"])
    active_topic: str | None = None
    referents: Referents = Referents()

    def append(self, exchange: DialogueTurn):
        self.dialogue_window = [*self.dialogue_window, exchange][-CONFIG["dialogue_window_turns"]:]


class WorkflowStep(Contract):
    """A user-visible proposed step, with no executable parameters or authority."""
    tool: str = Field(min_length=1, max_length=80)
    purpose: str = Field(min_length=1, max_length=180)


class DirectRevision(Contract):
    answer: str = Field(min_length=1)


class TurnDecisionV5(Contract):
    action_kind: Literal["direct_reply", "clarify", "execute_tools"]
    route_kind: str = Field(min_length=1, max_length=48)
    updates: dict[str, JsonValue] = {}
    actions: list[ToolCall] = Field(default_factory=list, max_length=8)
    needs_followup: bool = Field(False, strict=True)
    direct_answer: str | None = None
    capability_topics: list[CapabilityTopic] = Field(default_factory=list, max_length=7)
    help_tool: str | None = Field(None, min_length=1, max_length=80)
    workflow: list[WorkflowStep] = Field(default_factory=list, max_length=8)
    clarify_question: str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def one_action(self):
        if (self.capability_topics or self.help_tool or self.workflow) and self.action_kind != "direct_reply":
            raise ValueError("Tool explanations and proposed workflows describe a direct reply only")
        if self.action_kind == "execute_tools":
            if not self.actions or self.direct_answer is not None or self.clarify_question is not None:
                raise ValueError("A tool decision needs actions only")
        else:
            if self.actions or self.updates or self.needs_followup:
                raise ValueError("A direct answer or clarification cannot change engineering state")
            text, other = self.direct_answer, self.clarify_question
            if self.action_kind == "clarify":
                text, other = other, text
            if not (text or "").strip() or other is not None:
                raise ValueError("A decision needs exactly one matching reply")
        return self


class GroundedClaimV5(Contract):
    receipt_id: str = Field(pattern=r"^E[1-9]\d*$")
    result_path: str = Field(min_length=1, max_length=160)
    label: str = Field(min_length=1, max_length=60)


class DraftV5(Contract):
    answer: str = Field(min_length=1)
    claims: list[GroundedClaimV5] = Field(default_factory=list, max_length=32)


def claim_unit(path):
    key = path.split(".")[-1]
    if key.endswith("_yuan"):
        return "元/年" if "euac" in key else "元"
    if key.endswith(("_m", "_m2")):
        return "平方米" if key.endswith("_m2") else "米"
    if key == "drop_points" or key.startswith(("pci_", "pqi", "rqi_", "rdi_", "sri_", "pbi_")) and "prob" not in key:
        return "分"
    if key.endswith("_year"):
        return "年"
    return None


def claim_scalar(key, value):
    public_labels = {"segment_id", "route_id", "plan_id", "plan_a", "plan_b", "input_mode", "scenario",
                     "gap_mode", "standard", "clause_number", "region", "treatment_id", "solver_status"}
    return type(value) in (float, int, bool) or isinstance(value, str) and key in public_labels


def resolve_claim(claim: GroundedClaimV5, receipts) -> TypedClaim:
    """Only a scalar from an identified receipt can fill a model-selected slot."""
    try:
        receipt, = [r for r in receipts if r.receipt_id == claim.receipt_id]
        value = resolve_path(receipt.result, claim.result_path)
    except (ValueError, KeyError, TypeError, IndexError):
        raise ValueError("invalid_claim_binding") from None
    if not claim_scalar(claim.result_path.split(".")[-1], value):
        raise ValueError("invalid_claim_binding")
    return TypedClaim(receipt_id=receipt.receipt_id, result_path=claim.result_path, value=value,
                        unit=claim_unit(claim.result_path), execution_mode=receipt.execution_mode,
                        is_counterfactual=receipt.is_counterfactual, evidence_refs=receipt.evidence_refs[:2])


class ExecutionIssue(Contract):
    stage: Literal["planning", "binding", "execution", "synthesis", "verification", "delivery"]
    code: str
    message: str
    next_step: str
    tool: str | None = None


class TurnV5(TurnBase):
    thinking_trace: list[StepTrace] = []
    recommendation: RecommendationPackage | None = None
    hitl_checkpoint: HitlCheckpoint | None = None
    candidate_summaries: list[CandidateSummary] = []
    review_goal: Goal | None = None
    review_plan: bool = False
    review_focus: Literal["funding","models","requests","changes","previous","actions","mileage","recovery"] | None = None
    review_source_turn: int | None = None
    profile: Profile = "offline"
    route_kind: str = ""
    proposed_route: str = "none"
    direct_answer_outcome: DirectOutcome = "not_requested"
    direct_answer_reason: DirectReason = "none"
    capability_topics: list[CapabilityTopic] = []
    local_fact_topics: list[CapabilityTopic] = []
    help_tool: str | None = None
    planned_steps: int = Field(0, ge=0, le=8)
    execution_batches: list[list[str]] = []
    stop_reason: str = ""
    evidence_status: str = "not_applicable"
    draft_status: DraftStatus = "local_direct"
    draft_rejections: list[str] = []
    repair_outcome: str = "not_needed"
    repair_attempts: int = Field(0, ge=0, le=1)
    final_source: FinalSource = "local_direct"
    proposal_vs_actual_diff: list[str] = []
    stage_latencies_ms: dict[str, float] = {}
    execution_issues: list[ExecutionIssue] = []

    def issue(self, stage, code, message, next_step, *, tool=None):
        self.execution_issues.append(ExecutionIssue(stage=stage, code=code, message=message,
                                                    next_step=next_step, tool=tool))

    def incomplete(self, *, partial=False):
        self.final_source = "partial_results" if partial else "execution_failed"
        self.draft_status = "failed"
        if not partial:
            self.evidence_status = "invalid_receipt" if self.receipts else "no_evidence"


class QueryContext(Constraints):
    upstream_cache: UpstreamCache


class SessionStateV5(Contract):
    engineering_state: EngineeringState
    v5_3_mission: PlanningMission | None = None
    v5_3_candidates: list[CandidateSummary] = []
    query_context: QueryContext | None = None
    memory: ConversationMemoryV5 = ConversationMemoryV5()
    turn_count: int = 0
    parameter_version: str = ""
    last_review: Goal | None = None
    proposed_review: Goal | None = None

    def sync_parameters(self, meta):
        """Update defaults for future calculations without editing historical plans or imported measurements."""
        if not meta.parameters or self.parameter_version == meta.parameter_version:
            return
        self.parameter_version = meta.parameter_version
        # Keep the user's previous mandate for an explicit rerun after supplementation.
        # Never execute a proposal that was issued under a different parameter version.
        self.proposed_review = None
        engine = self.engineering_state
        for cache in [engine.upstream_cache, *([self.query_context.upstream_cache] if self.query_context else [])]:
            for stage in ("smaa", "lcca"):
                cache.receipts.pop(stage, None)
        self.memory.referents.leaders.pop("decision", None)
        self.memory.referents.sync_leader()
        if not engine.latest_plan_id:
            engine.update_context(dict(budget_yuan=meta.parameters.budget_yuan,
                                       voi_budget_yuan=meta.parameters.voi_budget_yuan))

    def constraints(self):
        return self.engineering_state.constraints()

    def query_state(self):
        """A read-only query can carry forward its own scope and receipts beside a plan."""
        if self.query_context is None:
            return self.engineering_state
        return self.engineering_state.model_copy(update=dict(self.query_context))

    def apply_query(self, updates):
        state = self.query_state()
        if state.latest_plan_id and self.query_context is None:
            state = state.model_copy(update={"upstream_cache": UpstreamCache()})
            state.update_context({})
        invalidated = state.update_context(updates)
        if state.latest_plan_id:
            self.query_context = QueryContext(**state.constraints(), upstream_cache=state.upstream_cache)
        return state, invalidated

    def activate_portfolio(self, meta=None):
        engine = self.engineering_state
        if plan := engine.plan_registry.get(engine.latest_plan_id):
            # Solver snapshots serialize absent lists as null.
            params = {k: v for k, v in plan.params.items() if k in Constraints.model_fields}
            for key in ("route_ids", "segment_ids", "excluded_treatments"):
                params[key] = params.get(key) or []
            if meta and meta.parameters:
                for key in ("budget_yuan", "voi_budget_yuan"):
                    current = getattr(meta.parameters, key)
                    if current != getattr(plan.project_parameters, key, None):
                        params[key] = current
            engine.update_context(params)
        self.query_context = None
        return engine

    def invalidate_leaders(self, previous, current):
        refs = self.memory.referents
        if any(getattr(previous, k) != getattr(current, k) for k in ("route_ids", "segment_ids", "as_of_year")):
            refs.leaders.clear()
        elif any(getattr(previous, k) != getattr(current, k) for k in (
                "allowed_treatments", "excluded_treatments", "weight_regime", "weight_intervals",
                "custom_weight_order", "boundary", "scenario")):
            refs.leaders.pop("decision", None)
        refs.sync_leader()

    def __getattr__(self, name):
        # Read-only compatibility for callers inspecting the engineering state.
        if name in EngineeringState.model_fields:
            return getattr(self.engineering_state, name)
        return super().__getattr__(name)


class _CompletedTurns(SqliteSaver):
    """LangGraph also checkpoints exceptions on exit. Never resume a half-applied edit."""

    def put(self, config, checkpoint, metadata, new_versions):
        if not checkpoint["channel_values"].get("finalized"):
            return config
        return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):
        # This graph has no interrupts or delta channels. Retry a failed turn from
        # its last committed context, without persisting pending tasks or errors.
        return None


class SessionStoreV5:
    """Pin a project version even before the first message."""

    def __init__(self, db_dir=None):
        path = WORKSPACE["checkpoints"]
        self.path = local_db_path_v5(Path(db_dir)/path.name if db_dir else path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.conn.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY, project_id TEXT, created_at TEXT, data_version TEXT);
            CREATE TABLE IF NOT EXISTS publishing (
                session_id TEXT PRIMARY KEY, plan_id TEXT, device INTEGER, inode INTEGER);
            CREATE TABLE IF NOT EXISTS stage_frames (
                session_id TEXT, stage TEXT, context_key TEXT, pos INTEGER, frame BLOB,
                PRIMARY KEY(session_id,stage,pos));
        """)
        serde = JsonPlusSerializer(allowed_msgpack_modules=[SessionStateV5, TurnV5, TurnDecisionV5])
        self.saver = _CompletedTurns(self.conn, serde=serde)
        self.publish_lock = local_db_path_v5(self.path.with_suffix(".publish.lock"))

    def recover_publication(self, manager):
        if self.conn.execute("SELECT 1 FROM publishing").fetchone():
            with Lock(self.publish_lock, timeout=30):
                self._reconcile(manager)

    def _reconcile(self, manager):
        """The committed checkpoint decides ownership, even after an abrupt process exit."""
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            for sid, pid, device, inode in db.execute("SELECT * FROM publishing").fetchall():
                if not _PLAN.fullmatch(pid):
                    raise ValueError("Invalid pending plan ID")
                root = manager.plans_dir(self.project_id(sid))
                staging, published = root / f".pending-{pid}", root / pid
                candidate = staging / pid
                if staging.is_symlink() or candidate.is_symlink() or published.is_symlink():
                    raise ValueError("Unsafe plan recovery path")
                saved = self.get_session(sid)
                committed = saved is not None and pid in saved.plan_registry
                if published.exists() or candidate.exists():
                    info = (candidate if candidate.exists() else published).stat()
                    if (info.st_dev, info.st_ino) != (device, inode):
                        raise ValueError("Pending plan ownership mismatch")
                    if not committed and not candidate.exists():
                        published.rename(candidate)
                if staging.exists():
                    cleanup = PendingPlan()
                    cleanup.path = candidate
                    cleanup.close()
                db.execute("DELETE FROM publishing WHERE session_id=?", (sid,))

    @contextmanager
    def publish(self, manager, pending, sid):
        # Serialize only the short rename/checkpoint interval. Persist the directory
        # identity before rename so recovery can never remove a different plan.
        with Lock(self.publish_lock, timeout=30):
            self._reconcile(manager)
            info = pending.path.stat()
            with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
                db.execute("INSERT INTO publishing VALUES(?,?,?,?)",
                           (sid, pending.path.name, info.st_dev, info.st_ino))
            try:
                pending.publish()
                yield
            finally:
                pending.path = None  # The journal owns cleanup from this point.
                self._reconcile(manager)

    def create_session(self, project_id=EMPTY, session_id=None, data_version=None):
        sid = session_id or uuid4().hex
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("INSERT OR IGNORE INTO sessions VALUES(?,?,?,?)",
                       (sid, project_id, datetime.now(UTC).isoformat(), data_version))
            project, version = db.execute("SELECT project_id,data_version FROM sessions WHERE session_id=?",
                                          (sid,)).fetchone()
            if project_id != project or version is not None and data_version not in (None, version):
                raise ValueError("Session is bound to a different project or data version")
            if version is None and data_version is not None:
                db.execute("UPDATE sessions SET data_version=? WHERE session_id=?", (data_version, sid))
        return sid

    def close(self):
        self.conn.close()

    def list_sessions(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM sessions ORDER BY created_at DESC")]

    def project_id(self, session_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT project_id FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        return row[0] if row else None

    def binding(self, session_id):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT project_id,data_version FROM sessions WHERE session_id=?",
                              (session_id,)).fetchone()

    def get_session(self, session_id):
        checkpoint = self.saver.get(thread_config(session_id))
        if checkpoint and (data := checkpoint["channel_values"].get("session")):
            return SessionStateV5.model_validate(data)

    def latest_turn(self, session_id):
        checkpoint = self.saver.get(thread_config(session_id))
        if checkpoint and (raw := checkpoint["channel_values"].get("turn")):
            return TurnV5.model_validate(raw)

    def mission_turns(self, mission: PlanningMission):
        """Only original verified pauses in this mission, newest first. Ignore unrelated later chat."""
        for item in self.saver.list(thread_config(mission.session_id)):
            values = item.checkpoint["channel_values"]
            if not values.get("session") or not values.get("turn"):
                continue
            state = SessionStateV5.model_validate(values["session"])
            saved = state.v5_3_mission
            if not saved or saved.mission_id != mission.mission_id:
                break
            turn = TurnV5.model_validate(values["turn"])
            cp = saved.checkpoint
            if (not cp or turn.hitl_checkpoint != cp or cp.turn_idx != turn.turn_idx
                    or turn.route_kind != "agentic_v5_3" or turn.review_source_turn is not None
                    or not turn.verification.ok or turn.execution_issues or not turn.receipts
                    or not mission.session_id == saved.session_id == state.session_id == turn.session_id
                    or not mission.project_id == saved.project_id == state.project_id == turn.project_id
                    or not mission.data_version == saved.data_version == state.input_data_version
                    or not mission.parameter_version == saved.parameter_version == cp.parameter_version
                    or not mission.goal == saved.goal == turn.review_goal
                    or turn.candidate_summaries != state.v5_3_candidates):
                continue
            if len(turn.receipts) == len(turn.tool_calls) and all(
                    bound_receipt(r, mission, a) for r, a in zip(turn.receipts, turn.tool_calls, strict=True)):
                yield turn

    def last_review(self, session_id):
        """Return only an executed, verified decision from this session, newest checkpoint first."""
        for item in self.saver.list(thread_config(session_id)):
            if raw := item.checkpoint["channel_values"].get("turn"):
                turn = TurnV5.model_validate(raw)
                if (turn.review_goal and turn.verification.ok and turn.session_id == session_id
                        and any(r.tool_name == REVIEW for r in turn.receipts)):
                    return turn

    def get_session_history(self, session_id):
        turns = {}
        for item in self.saver.list(thread_config(session_id)):
            if raw := item.checkpoint["channel_values"].get("turn"):
                turn = TurnV5.model_validate(raw)
                turns.setdefault(turn.turn_idx, turn)
        return [turns[k] for k in sorted(turns)]
