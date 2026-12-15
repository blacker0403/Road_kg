"""Opt-in LangSmith metrics. Never serialize graph state, messages, errors or tool payloads."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
import logging
import os

from langsmith import Client, agent_address
from langsmith.run_trees import RunTree

from pavement_knowledge.config import read_local_env

from . import ROOT

_log = logging.getLogger(__name__)
current = ContextVar("agent_v4_run", default=None)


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
        return dict(ls_client=client, tags=["agent-v4"], **destination)
    except Exception as exc:
        _warning(exc)
        return None


@contextmanager
def span(name, kind="chain", *, parent=None, root=None, metadata=None):
    """Keep the manual trace separate from LangGraph's automatic callbacks."""
    run = None
    try:
        extra = dict(metadata=metadata or {})
        if root:
            run = RunTree(name=name, extra=extra, **root)
        elif parent is not None:
            run = parent.create_child(name, run_type=kind, extra=extra)
        if run is not None:
            run.post()
    except Exception as exc:
        _warning(exc)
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
            try:
                outcome = metrics.get("outcome", "ok")
                run.end(outputs=metrics, error=None if outcome == "ok" else outcome)
                run.patch()
            except Exception as exc:
                _warning(exc)


def trace_turn(tracer, sid):
    thread = sha256(sid.encode()).hexdigest()
    return span("AgentV4.chat", root=tracer, metadata=dict(thread_id=thread))


def rejection_codes(errors):
    # Verifier details can include a plan ID, evidence ID or actual engineering value.
    allowed = {"numeric_mismatch", "invalid_claim_binding", "unknown_receipt", "claim_value",
               "execution_mode", "execution_mode_mismatch", "evidence_refs", "inactive_plan",
               "pci_fallback_pqi", "mixed_plan_versions", "ungrounded_sparse_intervention_effect"}
    return sorted({next((part for part in error.split(":") if part in allowed), "other") for error in errors})


def trace_node(fn):
    @wraps(fn)
    def invoke(state, runtime):
        with span(fn.__name__, parent=current.get()) as metrics:
            result = fn(state, runtime)
            if fn.__name__ == "plan_turn":
                metrics.update(actions=len(result["step"].actions))
            return result

    return invoke


def llm_call(purpose, model):
    return span(purpose, "llm", parent=current.get(),
                metadata=dict(ls_provider="deepseek", ls_model_name=model))
