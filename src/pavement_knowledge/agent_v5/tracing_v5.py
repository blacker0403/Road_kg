"""Opt-in, manual LangSmith spans. No automatic graph, prompt or exception capture."""
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
import logging
import os
import re
from time import perf_counter
from typing import get_args

from langsmith import Client, agent_address
from langsmith.run_trees import RunTree

from pavement_knowledge.config import read_local_env
from .config_v5 import CONFIG, ROOT
from .state_v5 import CapabilityTopic, DirectOutcome, DirectReason, FinalSource

current = ContextVar("agent_v5_run", default=None)
STAGES = {"load_context", "decide_turn", "execute_tools", "synthesize_and_verify", "direct_finalize",
          "agentic_decision", "persist_turn"}
REJECTIONS = {
    "invalid_receipt", "receipt_binding", "execution_mode", "execution_mode_mismatch", "unknown_receipt",
    "pci_fallback_pqi", "ungrounded_sparse_intervention_effect", "advisory_not_negative", "ood_warning_missing",
    "numeric_mismatch", "mixed_plan_versions", "inactive_plan", "plan_label_mismatch", "plan_version",
    "invalid_claim_binding", "claim_value", "evidence_refs", "budget_or_section_arithmetic", "section_arithmetic",
    "budget_arithmetic", "snapshot_mismatch", "ledger_binding", "unsupported_citation", "invalid_response",
    "unbound_quantity", "invalid_draft", "unsupported_capability", "privacy_blocked", "other",
}
DIFFS = {"scope_bound", "invalid_parameters", "duplicate_call", "followup_blocked", "capability_guard",
         "clarification_required", "local_fallback", "referent_bound", "plan_guard", "unauthorized_update",
         "tool_failed", "forecast_parameters", "incomplete_inputs", "unavailable_tool", "evidence_rejected",
         "dependency_deferred"}
ROUTES = {"identity", "capabilities", "plan_mode", "clarify", "discussion", "writing", "chat", "analysis",
          "portfolio", "compare", "delivery", "onboard", "domain", "trace", "forecast", "screening", "facts",
          "decision_review"}
TOPICS = get_args(CapabilityTopic)
_CATEGORIES = {
    "profile": CONFIG["profiles"].keys(), "route_kind": ROUTES,
    "proposed_route": ROUTES | {"none"}, "direct_answer_outcome": get_args(DirectOutcome),
    "direct_answer_reason": get_args(DirectReason),
    "stop_reason": {"privacy_blocked", "invalid_parameters", "duplicate_call", "missing_dependency", "export_failed",
                    "direct_reply", "clarify", "sufficient_evidence", "insufficient_evidence", "verification_failed",
                    "solve_failed", "tool_failed", "max_tool_rounds", "missing_inputs", "partial_results",
                    "model_failed", "unavailable_tool", "synthesis_failed"},
    "evidence_status": {"not_applicable", "no_evidence", "scope_mismatch", "weak_match", "unverified_source",
                        "grounded", "relevant_verified", "invalid_receipt"},
    "draft_status": {"accepted_raw", "accepted_deterministic_repair", "accepted_llm_repair", "partial_degraded",
                     "local_direct", "fallback_after_reject", "failed"},
    "repair_outcome": {"not_needed", "deterministic", "llm", "partial", "fallback", "failed"},
    "final_source": get_args(FinalSource),
}


def rejection_codes(errors):
    return sorted({next((part for part in error.split(":") if part in REJECTIONS), "other") for error in errors})


_log = logging.getLogger(__name__)


def _warning(exc):
    _log.warning("LangSmith tracing unavailable (%s)", type(exc).__name__)


def open_tracer(root=ROOT):
    try:
        settings = read_local_env(root) | os.environ
        if settings.get("LANGSMITH_TRACING", "").lower() != "true":
            return None
        key = settings.get("LANGSMITH_API_KEY")
        if not key:
            _log.warning("LANGSMITH_API_KEY missing, tracing disabled")
            return None
        agent = settings.get("LANGSMITH_AGENT_ID")
        environment = settings.get("LANGSMITH_AGENT_ENVIRONMENT")
        if agent or environment:
            destination = dict(address=agent_address(agent, environment))
        else:
            destination = dict(project_name=settings.get("LANGSMITH_PROJECT") or "roadkg")
        client = Client(api_key=key, api_url=settings.get("LANGSMITH_ENDPOINT") or "https://api.smith.langchain.com",
                        workspace_id=settings.get("LANGSMITH_WORKSPACE_ID"), omit_traced_runtime_info=True,
                        timeout_ms=5000, tracing_error_callback=_warning)
        return dict(ls_client=client, tags=["agent-v5"], **destination)
    except Exception as exc:
        _warning(exc)
        return None


def safe_tag(value):
    return isinstance(value, str) and (
        value in {"agent-v5", "cli", "workbench", "local", "live-probe", "mock-llm", "smoke-test"}
        or re.fullmatch(r"round-[0-9]{1,8}[a-z]?", value) is not None)


def trace_turn(tracer, sid, tags=()):
    if not tracer:
        return span("AgentV5.chat")
    # User-provided labels are operational tags, never arbitrary metadata.
    labels = dict.fromkeys(s for s in ("agent-v5", *tags) if safe_tag(s))
    root = dict(tracer, tags=list(labels))
    return span("AgentV5.chat", root=root, metadata={"thread_id": sha256(sid.encode()).hexdigest()})


def turn_metrics(turn):
    labels = {key: value if (value := getattr(turn, key)) in allowed else "other"
              for key, allowed in _CATEGORIES.items()}
    return dict(**labels, proposal_vs_actual_diff=[x for x in turn.proposal_vs_actual_diff if x in DIFFS],
                planned_steps=turn.planned_steps,
                capability_topics=[t for t in turn.capability_topics if t in TOPICS],
                local_fact_topics=[t for t in turn.local_fact_topics if t in TOPICS],
                draft_rejections=rejection_codes(turn.draft_rejections), repair_attempts=turn.repair_attempts,
                stage_latencies_ms={k: v for k, v in turn.stage_latencies_ms.items() if k in STAGES},
                verified=turn.verification.ok and bool(turn.receipts) and not turn.execution_issues, llm_calls=len(turn.llm_usage),
                tool_calls=len(turn.tool_calls), tool_rounds=turn.tool_rounds, receipts=len(turn.receipts))


@contextmanager
def span(name, kind="chain", *, parent=None, root=None, metadata=None):
    run = None
    try:
        if root:
            run = RunTree(name=name, inputs={}, extra={"metadata": metadata}, **root)
        elif parent is not None:
            run = parent.create_child(name, run_type=kind, inputs={})
        if run is not None:
            run.post()
    except Exception:
        run = None
    token = current.set(run)
    metrics = {}
    try:
        yield metrics
    except BaseException:
        metrics.setdefault("outcome", "exception")
        raise
    finally:
        current.reset(token)
        if run is not None:
            with suppress(Exception):
                outcome = metrics.get("outcome", "ok")
                run.end(outputs=metrics, error=None if outcome == "ok" else outcome)
                run.patch()


def trace_node(fn):
    @wraps(fn)
    def invoke(state, runtime):
        started = perf_counter()
        with span(fn.__name__, parent=current.get()) as metrics:
            result = fn(state, runtime)
            times = result["turn"].stage_latencies_ms
            metrics["latency_ms"] = (perf_counter()-started)*1000
            times[fn.__name__] = times.get(fn.__name__, 0.) + metrics["latency_ms"]
            return result
    return invoke
