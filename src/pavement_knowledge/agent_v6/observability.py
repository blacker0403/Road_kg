"""Manual, payload-free tracing. SDK failures never decide a research result."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import isfinite
import os
import re
from threading import Lock
from time import perf_counter
from typing import Literal

from langsmith import Client, agent_address
from langsmith.run_trees import RunTree
from pydantic import Field

from ..agent_v5.orchestration_v5_4.privacy import private_payload
from .artifact_store import state_path
from .schemas import ExperienceIDs, Strict, canonical


class CallUsage(Strict):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    latency_ms: float = 0.
    finish_reason: str | None = None
    model: str = "unknown"
    estimated: bool = False

    @classmethod
    def from_native(cls, usage, model, finish, elapsed):
        def count(name, group=None):
            parent = usage.get(group) if group else usage
            v = parent.get(name) if isinstance(parent, dict) else None
            return v if type(v) is int and 0 <= v <= 10_000_000 else None
        prompt, completion = count("prompt_tokens"), count("completion_tokens")
        total = count("total_tokens")
        if total is None and prompt is not None and completion is not None:
            total = prompt + completion
        cached = count("cached_tokens", "prompt_tokens_details")
        reasoning = count("reasoning_tokens", "completion_tokens_details")
        return cls(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total,
                   cached_input_tokens=cached if cached is not None else count("cached_input_tokens"),
                   reasoning_tokens=reasoning if reasoning is not None else count("reasoning_tokens"),
                   latency_ms=elapsed, finish_reason=finish, model=model)


_SPANS = {"agent_v6.turn": "chain", "agent_v6.preflight": "chain", "agent_v6.llm_call": "llm",
          "agent_v6.tool_call": "tool", "agent_v6.delivery_gate": "chain"}


class SpanRecord(Strict):
    name: Literal["agent_v6.turn", "agent_v6.preflight", "agent_v6.llm_call",
                  "agent_v6.tool_call", "agent_v6.delivery_gate"]
    run_type: Literal["chain", "tool", "llm"]
    step: int
    offset_ms: float
    latency_ms: float
    attributes: dict = Field(default_factory=dict)
    usage: CallUsage | None = None
    exportable: bool = True


class TurnTelemetry(Strict):
    policy_version: str = Field("pol_0000", pattern=r"^pol_[0-9]{4,}$", frozen=True)
    experience_version: str = Field("ev_0000", pattern=r"^ev_[0-9]{4,}$", frozen=True)
    activated_experience_ids: ExperienceIDs = Field((), frozen=True)
    loaded_skills: list[str] = Field(default_factory=list)
    name: Literal["agent_v6.turn"] = "agent_v6.turn"
    run_type: Literal["chain"] = "chain"
    session_hash: str
    project_hash: str
    backend: str
    turn: int
    started_at: datetime
    prefix_sha256: str
    prompt_sha256: str
    flags_sha256: str
    prefix_stable: bool = True
    outcome: str = "ok"
    delivery_status: str = "incomplete"
    latency_ms: float = 0.
    spans: list[SpanRecord] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    coordinator_peak_prompt_tokens: int = 0
    role_usage: dict[str, dict[str, int | float]] = Field(default_factory=dict)


_HASHES = {"session_hash", "project_hash", "prefix_sha256", "flags_sha256", "prompt_sha256"}
_COUNTS = {"turn", "step", "row_count", "prompt_tokens", "completion_tokens", "total_tokens",
           "cached_input_tokens", "reasoning_tokens"}
_ENUMS = {
    "backend": {"s03", "workspace", "closed_scenario"},
    "outcome": {"ok", "privacy_blocked", "error", "context_budget"},
    "delivery_status": {"complete", "partial", "incomplete"},
    "status": {"ok", "complete", "partial", "empty", "error", "blocked", "accepted", "rejected", "disabled"},
    "error_code": {"invalid_arguments", "unknown_tool", "invalid_json", "circuit_open", "tool_error",
                   "privacy", "privacy_rejected", "context_budget", "transport", "quota", "other", "disabled"},
    "rejection_code": {"delivery_check", "budget", "authority", "missing_artifact", "other",
                       "invalid_delivery_json", "horizon_unsupported", "level_mismatch"},
    "artifact_kind": {"forecast", "plan", "readiness", "screening", "comparison", "measured_query",
                      "inventory", "cell_trace", "normative_refs", "project_memory", "project_documents",
                      "historical_cases", "background_job", "hitl_request", "scenario_plan", "preflight_audit",
                      "subagent_report", "review_report"},
    "role": {"evidence_auditor", "normative_case_analyst", "delivery_reviewer"},
}


def langsmith_safe_payload(data, *, secret=None):
    """Project typed values, never reasoning, prompts, exception text or arbitrary labels."""
    from .tools import _REGISTRY
    safe = {}
    for k, v in data.items():
        if v is None:
            continue
        if k in _COUNTS:
            valid = type(v) is int and v >= 0
        elif k == "latency_ms":
            valid = type(v) in (int, float) and isfinite(v) and v >= 0
        elif k == "prefix_stable":
            valid = type(v) is bool
        elif k in _HASHES:
            valid = isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
        elif k == "artifact_id":
            valid = isinstance(v, str) and re.fullmatch("art_[a-f0-9]{16}", v)
        elif k == "tool_name":
            valid = isinstance(v, str) and v in _REGISTRY
        elif k in _ENUMS:
            valid = isinstance(v, str) and v in _ENUMS[k]
        else:
            continue
        if not valid:
            return {}
        safe[k] = v
    # Only the validated, fixed-width identifiers are exempt from the phone heuristic.
    screened = {k: v for k, v in safe.items() if k not in _HASHES and k != "artifact_id"}
    if private_payload(screened) or secret and secret.encode() in canonical(safe).encode():
        return {}
    return safe


class LocalTraceSink:
    def __init__(self, state_dir):
        self.path = state_path(state_dir, "telemetry.jsonl")

    def emit(self, trace):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(trace.model_dump_json(exclude_none=True) + "\n")


class LangSmithTraceSink:
    """Only an explicitly injected test client may bypass the environment/offline gates."""
    def __init__(self, flags, *, offline=False, client=None, secret=None, settings=None):
        self.client = None
        self.injected = client is not None
        self.captured = []
        self.destination = {"project_name": "roadkg-v6"}
        env = os.environ if settings is None else settings
        key = env.get("LANGSMITH_API_KEY", "").strip()
        self.secrets = [s for s in (secret, key) if s]
        if not flags.enable_langsmith:
            return
        if client is None and (offline or not key or env.get("LANGSMITH_TRACING", "").lower() != "true"):
            return
        try:
            agent, environment = env.get("LANGSMITH_AGENT_ID"), env.get("LANGSMITH_AGENT_ENVIRONMENT")
            if agent or environment:
                self.destination = {"address": agent_address(agent, environment)}
            self.client = client if self.injected else Client(
                api_key=key, api_url=env.get("LANGSMITH_ENDPOINT") or "https://api.smith.langchain.com",
                workspace_id=env.get("LANGSMITH_WORKSPACE_ID"), omit_traced_runtime_info=True, timeout_ms=5000,
                tracing_error_callback=lambda exc: None)
        except Exception:
            self.client = None

    @property
    def enabled(self):
        return self.client is not None

    def _safe(self, trace, data):
        safe = langsmith_safe_payload(data)
        if not safe or any(key.encode() in canonical(safe).encode() for key in self.secrets):
            trace.warnings.append("langsmith_privacy_drop")
            return None
        return safe

    def _post(self, run):
        # RunTree normalizes a falsy injected client to None on both root and child.
        run.ls_client = self.client
        if run.replicas or run.ls_client is not self.client or run.client is not self.client:
            raise ValueError("unexpected tracing destination")
        run.post()

    def emit(self, trace):
        self.captured.clear()
        if not self.enabled or trace.outcome == "privacy_blocked":
            return
        try:
            base = trace.model_dump(include=_HASHES | {"turn", "backend", "prefix_stable"})
            root_data = self._safe(trace, base | dict(outcome=trace.outcome, delivery_status=trace.delivery_status,
                                                     latency_ms=trace.latency_ms))
            if not root_data:
                return
            root = RunTree(name=trace.name, run_type=trace.run_type, ls_client=self.client, replicas=[],
                           start_time=trace.started_at, inputs={}, extra={"metadata": root_data}, **self.destination)
            self._post(root)
            self.captured.append(root_data)
            for span in trace.spans:
                if not span.exportable:
                    continue
                values = span.attributes | dict(step=span.step, latency_ms=span.latency_ms)
                if span.usage:
                    values.update(span.usage.model_dump(include=_COUNTS))
                fields = self._safe(trace, root_data | values)
                if not fields:
                    continue
                start = trace.started_at + timedelta(milliseconds=span.offset_ms)
                child = root.create_child(span.name, run_type=_SPANS[span.name], start_time=start,
                                          inputs={}, extra={"metadata": fields})
                self._post(child)
                self.captured.append(fields)
                if self._safe(trace, fields):
                    child.end(outputs=fields, end_time=start + timedelta(milliseconds=span.latency_ms))
                    child.patch()
            if self._safe(trace, root_data):
                root.end(outputs=root_data, end_time=trace.started_at + timedelta(milliseconds=trace.latency_ms))
                root.patch()
        except Exception:
            trace.warnings.append("langsmith_unavailable")


class TraceEmitter:
    def __init__(self, *sinks):
        self.sinks = list(sinks)

    def emit(self, trace, *, offline=False, allow_langsmith=True):
        for sink in self.sinks:
            try:
                if isinstance(sink, LangSmithTraceSink) and (
                        not allow_langsmith or offline and not sink.injected):
                    continue
                sink.emit(trace)
            except Exception:
                trace.warnings.append("sink_unavailable")


class TurnRecorder:
    """One recorder per turn, keeping only bounded protocol dimensions."""
    def __init__(self, state, backend, snapshot):
        self._lock = Lock()
        self._closed = False
        self.start = perf_counter()
        self.event = TurnTelemetry(
            policy_version=state.policy_version, experience_version=state.experience_version,
            activated_experience_ids=state.activated_experience_ids, loaded_skills=list(state.loaded_skills),
            session_hash=sha256(state.session_id.encode()).hexdigest(),
            project_hash=sha256(state.project_id.encode()).hexdigest(), backend=backend,
            turn=state.turn, started_at=datetime.now(timezone.utc), prefix_sha256=snapshot.prefix_sha256,
            prompt_sha256=snapshot.prompt_sha256, flags_sha256=snapshot.flags_sha256)

    def span(self, name, step, start, *, usage=None, **attrs):
        with self._lock:
            if not self._closed:
                self._record(name, step, start, usage, attrs)

    def _record(self, name, step, start, usage, attrs):
        full = "agent_v6." + name
        attributes = langsmith_safe_payload(attrs)
        if not attributes:
            self.event.warnings.append("langsmith_privacy_drop")
        self.event.spans.append(SpanRecord(name=full, run_type=_SPANS[full], step=step,
            offset_ms=max(0., (start-self.start)*1000), latency_ms=(perf_counter()-start)*1000,
            attributes=attributes, usage=usage, exportable=bool(attributes)))
        role = attrs.get("role")
        if not role and usage and usage.prompt_tokens is not None:
            self.event.coordinator_peak_prompt_tokens = max(self.event.coordinator_peak_prompt_tokens,
                                                            usage.prompt_tokens)
        if role:
            stats = self.event.role_usage.setdefault(role, {"calls": 0, "tool_calls": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "cached_input_tokens": 0, "latency_ms": 0.0})
            stats["calls"] += int(name == "llm_call")
            stats["tool_calls"] += int(name == "tool_call")
            stats["latency_ms"] += (perf_counter()-start)*1000
            if usage:
                for key in ("prompt_tokens", "completion_tokens", "cached_input_tokens"):
                    stats[key] += getattr(usage, key) or 0

    def finish(self, result):
        with self._lock:
            self._closed = True
        event = self.event
        event.latency_ms = (perf_counter()-self.start)*1000
        if result is None:
            event.outcome = "error"
            return event
        event = self.event = event.model_copy(update={
            "activated_experience_ids": result.state.activated_experience_ids,
            "loaded_skills": list(result.state.loaded_skills)})
        event.delivery_status = result.delivery_status
        if "privacy" in result.gate_failures:
            event.outcome = "privacy_blocked"
            # Preflight blocks cost nothing. A blocked reply still consumed a physical request.
            event.spans = [s.model_copy(update={"attributes": {}, "exportable": False})
                           for s in event.spans if s.usage is not None]
        elif "context_budget" in result.gate_failures:
            event.outcome = "context_budget"
        elif result.delivery_status == "incomplete":
            event.outcome = "error"
        return event
