"""A single read action per thread, with durable gap review and local replay."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import sqlite3
from time import monotonic, time
from typing import TypedDict

from langchain_core.tools import StructuredTool
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from langsmith import tracing_context
import portalocker
from pydantic import ValidationError

from .contracts import (
    ActionProposal, ActionReceipt, Issue, ReviewRecord, ReviewReply, ReviewTicket,
    RunContext, RunResult, ToolResult,
)
from .tools import Binding, Rejected, ToolRegistry, digest


class RunState(TypedDict, total=False):
    # JSON primitives only. Live handlers, permissions and raw documents stay in context.
    scope_hash: str
    phase: str
    receipt: dict
    ticket: dict
    review: dict


class _LocalActionTool(StructuredTool):
    # LangChain sets up callbacks before calling the wrapped function.
    def run(self, *args, **kwargs):
        with tracing_context(enabled=False):
            return super().run(*args, **kwargs)

    async def arun(self, *args, **kwargs):
        with tracing_context(enabled=False):
            return await super().arun(*args, **kwargs)


def _call(binding: Binding, clock: Callable[[], float]) -> ActionReceipt:
    started = monotonic()
    result = failure = None
    try:
        response = binding.tool.handler(binding.call)
    except TimeoutError:
        failure = "timeout"
    except Exception:
        # The checkpoint must not receive an exception containing sensitive input.
        failure = "tool_error"
    else:
        try:
            result = ToolResult.model_validate(response)
        except ValidationError:
            failure = "invalid_output"
    return ActionReceipt(
        action_id=binding.call.action_id, tool=binding.tool.name, tool_version=binding.tool.version,
        input_hash=digest(binding.call.model_dump(mode="json")),
        evidence_refs=binding.call.evidence_refs, result=result, failure=failure,
        elapsed_ms=int((monotonic() - started) * 1000), recorded_at=int(clock()),
    )


def _ticket(binding: Binding, receipt: ActionReceipt) -> ReviewTicket:
    fields = dict(
        issue_id=binding.issue.issue_id, revision=binding.issue.revision,
        scope_hash=binding.scope_hash, receipt_hash=digest(receipt.model_dump(mode="json")),
        base_plan_version=binding.context.base_plan_version,
        expires_at=receipt.recorded_at + binding.context.review_ttl_seconds,
    )
    return ReviewTicket(ticket_id=digest(fields), **fields)


def _check_reply(binding: Binding, result: RunResult, reply: ReviewReply, now: int):
    if "review_gap" not in binding.context.capabilities:
        raise Rejected("review_denied")
    if result.ticket is None or result.ticket != _ticket(binding, result.receipt):
        raise Rejected("no_valid_ticket")
    if reply.ticket_id != result.ticket.ticket_id:
        raise Rejected("wrong_ticket")
    if result.review:
        if result.review.decision != reply.decision:
            raise Rejected("already_reviewed")
    elif not result.receipt.recorded_at <= now < result.ticket.expires_at:
        raise Rejected("expired_ticket")


def _result(state: RunState, binding: Binding) -> RunResult:
    if state["scope_hash"] != binding.scope_hash:
        raise Rejected("stale_binding")
    result = RunResult.model_validate(dict(
        thread_id=binding.thread_id, phase=state["phase"], receipt=state["receipt"],
        ticket=state.get("ticket"), review=state.get("review"),
    ))
    receipt = result.receipt
    if (receipt.action_id != binding.call.action_id
            or receipt.input_hash != digest(binding.call.model_dump(mode="json"))
            or receipt.evidence_refs != binding.call.evidence_refs
            or (receipt.tool, receipt.tool_version) != (binding.tool.name, binding.tool.version)):
        raise Rejected("stale_action")
    if receipt.result and receipt.result.status == "needs_review":
        if result.ticket != _ticket(binding, receipt):
            raise Rejected("no_valid_ticket")
    return result


def _graph(saver: SqliteSaver, clock):
    def execute(state: RunState, runtime: Runtime[Binding]):
        binding = runtime.context
        if state["scope_hash"] != binding.scope_hash:
            raise Rejected("stale_binding")
        receipt = _call(binding, clock)
        updates = {"receipt": receipt.model_dump(mode="json")}
        if receipt.failure:
            return dict(updates, phase="failed")
        if receipt.result.status == "needs_review":
            ticket = _ticket(binding, receipt)
            return dict(updates, phase="awaiting_review", ticket=ticket.model_dump(mode="json"))
        return dict(updates, phase="completed" if receipt.result.status == "ok" else "blocked")

    def review(state: RunState, runtime: Runtime[Binding]):
        # LangGraph runs this node again on resume. There are no writes before interrupt.
        record = ReviewRecord.model_validate(interrupt(state["ticket"]))
        binding = runtime.context
        if record.principal != binding.context.principal:
            raise Rejected("review_denied")
        _check_reply(binding, _result(state, binding), record, record.recorded_at)
        phase = "acknowledged" if record.decision == "acknowledge_gap" else "returned"
        return dict(phase=phase, review=record.model_dump(mode="json"))

    graph = StateGraph(RunState, context_schema=Binding)
    graph.add_node("execute", execute)
    graph.add_node("review", review)
    graph.add_edge(START, "execute")
    graph.add_conditional_edges(
        "execute", lambda s: "review" if s["phase"] == "awaiting_review" else END
    )
    graph.add_edge("review", END)
    return graph.compile(checkpointer=saver)


def _prepare(db: sqlite3.Connection):
    # Refuse other SQLite files before the LangGraph saver changes journal mode or schema.
    try:
        application_id, = db.execute("PRAGMA application_id").fetchone()
    except sqlite3.DatabaseError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_NOTADB:
            raise Rejected("foreign_database") from None
        raise
    if application_id == 0x524B4830:  # RKH0
        return
    if application_id or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        raise Rejected("foreign_database")
    db.executescript("""
        BEGIN;
        CREATE TABLE h0_revisions (issue_key TEXT PRIMARY KEY, revision INTEGER NOT NULL);
        CREATE TABLE h0_denials (
            actor_hash TEXT NOT NULL, operation TEXT NOT NULL, reason TEXT NOT NULL,
            recorded_at INTEGER NOT NULL
        );
        PRAGMA application_id = 0x524B4830;
        COMMIT;
    """)


def _revision(db: sqlite3.Connection, binding: Binding, operation: str) -> bool:
    """Retire all old options of the same issue when a new revision begins."""
    key = digest([binding.context.org_scope, binding.context.scenario_id, binding.issue.issue_id])
    row = db.execute("SELECT revision FROM h0_revisions WHERE issue_key=?", (key,)).fetchone()
    revision = binding.issue.revision
    if row and row[0] > revision:
        if operation != "status":
            raise Rejected("superseded_issue")
        return False
    if operation == "start" and (not row or row[0] < revision):
        with db:
            db.execute("INSERT OR REPLACE INTO h0_revisions VALUES (?, ?)", (key, revision))
    return True


class Harness:
    """Synchronous local host. Rebind trusted inputs on start, reads and resume."""

    def __init__(self, db: Path, registry: ToolRegistry, *, clock: Callable[[], float] = time):
        self.db = Path(db).resolve()
        if self.db.suffix not in (".sqlite", ".sqlite3"):
            raise ValueError("use a dedicated SQLite checkpoint file")
        self.registry = registry
        self.clock = clock

    def action_tool(self, ctx: RunContext, issue: Issue) -> StructuredTool:
        """Short-lived LangChain entry point. Only the host can review or change scope."""
        def submit(**fields):
            outcome = self.start(ctx, issue, ActionProposal.model_validate(fields))
            result = outcome.receipt.result
            return dict(phase=outcome.phase, action_id=outcome.receipt.action_id,
                        status=result.status if result else outcome.receipt.failure,
                        gaps=list(result.gaps) if result else [])

        return _LocalActionTool.from_function(
            submit, name="submit_read_action", args_schema=ActionProposal,
            description="选择本问题已授权的只读动作，完整引用它绑定的证据 ID。",
        )

    def start(self, ctx: RunContext, issue: Issue, proposal: ActionProposal) -> RunResult:
        """Start once, return an existing receipt or recover an unfinished step."""
        return self._run("start", ctx, issue, proposal)

    def status(self, ctx: RunContext, issue: Issue, proposal: ActionProposal) -> RunResult:
        return self._run("status", ctx, issue, proposal)

    def resume(self, ctx: RunContext, issue: Issue, proposal: ActionProposal,
               reply: ReviewReply) -> RunResult:
        return self._run("resume", ctx, issue, proposal, reply)

    def _run(self, operation, ctx, issue, proposal, reply=None):
        ctx = RunContext.model_validate(ctx)
        self.db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Serialize check + dispatch, including across CLI processes. Never hold a lock
        # while waiting for a person: interrupt returns before this context exits.
        with tracing_context(enabled=False), portalocker.Lock(str(self.db) + ".lock", timeout=10):
            if not self.db.exists():
                self.db.touch(mode=0o600, exist_ok=False)
            with SqliteSaver.from_conn_string(str(self.db)) as saver:
                _prepare(saver.conn)
                try:
                    binding = self.registry.bind(ctx, issue, proposal)
                    if operation == "resume":
                        reply = ReviewReply.model_validate(reply)
                    current = _revision(saver.conn, binding, operation)
                    return self._dispatch(saver, binding, operation, reply, current)
                except (Rejected, ValidationError) as exc:
                    reason = str(exc) if isinstance(exc, Rejected) else "invalid_contract"
                    actor = digest([ctx.org_scope, ctx.principal])
                    with saver.conn:
                        saver.conn.execute("INSERT INTO h0_denials VALUES (?, ?, ?, ?)",
                                           (actor, operation, reason, int(self.clock())))
                    raise

    def _dispatch(self, saver, binding, operation, reply, current):
        graph = _graph(saver, self.clock)
        config = {"configurable": {"thread_id": binding.thread_id}, "recursion_limit": 6}
        saved = graph.get_state(config)
        if not saved.values:
            if operation != "start":
                raise Rejected("unknown_thread")
            command = dict(scope_hash=binding.scope_hash)
        elif saved.values.get("scope_hash") != binding.scope_hash:
            raise Rejected("stale_binding")
        elif saved.next and not saved.interrupts:
            if operation != "start":
                raise Rejected("recovery_required")
            command = None
        else:
            result = _result(saved.values, binding)
            now = int(self.clock())
            if not current:
                return result.model_copy(update={"phase": "superseded"})
            if operation != "resume":
                if result.phase == "awaiting_review" and now >= result.ticket.expires_at:
                    return result.model_copy(update={"phase": "expired"})
                return result
            # Refuse invalid replies before LangGraph persists a resume value.
            _check_reply(binding, result, reply, now)
            if result.review is not None:
                return result
            record = ReviewRecord(**reply.model_dump(), principal=binding.context.principal,
                                  recorded_at=now)
            command = Command(resume=record.model_dump(mode="json"))
        state = graph.invoke(command, config, context=binding, durability="sync")
        return _result(state, binding)
