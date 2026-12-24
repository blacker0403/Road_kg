"""Native multi-call ReAct, with host-owned state transitions and delivery checks."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from html import escape
import json
from time import perf_counter

import langsmith

from .artifact_store import ArtifactStore
from .context_manager import ContextBudgetError, ContextManager, strip_noise
from .document_excerpts import DocumentExcerpts, permits_excerpts
from .feature_flags import FeatureFlags
from .experience_bank import render_experience_hints, session_policy
from .skills import child_requests, visible_skills
from .guardrails import (CircuitBreaker, CompletionGate, Delivery, continue_forecast, failure, has_host_delivery,
                         horizon_in, job_notices, render_host_delivery, requested)
from .observability import LangSmithTraceSink, LocalTraceSink, TraceEmitter, TurnRecorder
from .reviewer_loop import candidate_key
from .subagents import SubagentBudget
from .schemas import Commission, SPATIAL, ScopeBinding, SessionState, TurnResult, canonical, split_experience_hints, split_host_cards
from .session_store import SessionStore
from .status_bar import refresh, render_status
from .tools import ToolRegistry
from .transport import InferenceError, IntranetQwenTransport, ModelTransport, OfflineMockTransport, private_tool_arguments, wire_bytes


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("重复键")
    return result


class AgentV6Runtime:
    _session_policy = staticmethod(session_policy)

    def __init__(self, adapter, state_dir, transport: ModelTransport, *, session_id="test",
                 max_steps=10, max_tool_calls_per_turn=18, token_budget=65536, max_concurrent_jobs=2,
                 flags: FeatureFlags | None = None, emitter: TraceEmitter | None = None,
                 reviewer_transport=None, subagent_transport_factory=None, canary_guid=None, subagent_budget=None,
                 evolution_db=None, policy_version=None):
        if min(max_steps, max_tool_calls_per_turn) <= 0:
            raise ValueError("预算必须为正")
        adapter.check_output(state_dir)
        self.transport = transport
        self.artifacts = ArtifactStore(state_dir)
        self.flags = flags or FeatureFlags(enable_thinking=getattr(transport, "thinking", True),
                                         enable_parallel_tool_calls=getattr(transport, "parallel_tool_calls", True))
        self.policy = self._session_policy(state_dir, session_id, evolution_db, policy_version)
        if evolution_db is not None:
            # Local verifier locator only. Never serialize a filesystem path into a trace or prompt.
            self.artifacts.evolution_db = evolution_db
        self._versions = dict(policy_version=self.policy.policy_version, experience_version=self.policy.experience_version)
        self.registry = ToolRegistry(adapter, self.artifacts, session_id, flags=self.flags,
                                     overlay_dir=self.policy.overlay_dir,
                                     max_concurrent_jobs=max_concurrent_jobs)
        self.gate = CompletionGate(self.artifacts, validate_knowledge=self.registry.validate_knowledge,
                                   hitl=self.registry.hitl, jobs=self.registry.jobs)
        self.reviewer_loop = self.registry.reviewer_loop
        self.reviewer_loop.reviewer_transport = reviewer_transport
        self.context = ContextManager(token_budget=token_budget, skills=self.registry.skills, flags=self.flags,
                                      overlay_dir=self.policy.overlay_dir)
        self.subagent_budget = subagent_budget
        if manager := self.registry.subagents:
            manager.parent_prefix_sha256 = self.context.prefix_sha256
            manager.parent_transport = transport
            manager.transport_factory = subagent_transport_factory
            manager.canary_guid = canary_guid or manager.canary_guid
        offline = isinstance(transport, OfflineMockTransport)
        self._state_binding = self.registry.binding | {"backend": adapter.backend}
        binding = self._state_binding | {"offline": offline}
        if self.policy.overlay_dir:
            binding.update(self._versions, policy_digest=self.policy.digest,
                           enable_experience_bank=self.flags.enable_experience_bank,
                           enable_evolution_overlay=self.flags.enable_evolution_overlay)
        self.sessions = SessionStore(state_dir, session_id, binding, self.context.prefix_bytes, flags=self.flags)
        self.emitter = emitter or TraceEmitter()
        if emitter is None and self.flags.enable_langsmith:
            self.emitter.sinks.append(LangSmithTraceSink(self.flags, offline=offline,
                secret=getattr(getattr(transport, "endpoint", None), "secret", None)))
        self.local_trace = LocalTraceSink(state_dir)
        self.last_telemetry = None
        latest, messages = self.sessions.latest()
        self.interrupted = set(self.sessions.interrupted_turns())
        self.messages = messages or [self.context.system]
        self.state = self._restore_state(latest)
        self.documents = DocumentExcerpts(self.registry, self.sessions)
        self.documents.restore(legacy=bool(latest) and not offline)
        if isinstance(transport, IntranetQwenTransport):
            transport.live_document_ids = lambda: self.documents.live_ids(self.state.active_scope)
            transport.document_view = self._current_document_view
        if manager:
            manager.documents = self.documents
        self.max_steps, self.max_calls = max_steps, max_tool_calls_per_turn

    def _restore_state(self, latest):
        if not latest:
            return SessionState(session_id=self.sessions.sid, **self._state_binding, **self._versions)
        state = latest.state
        if state.backend not in (None, self.registry.backend):
            raise ValueError("会话后端绑定不一致")
        return state.model_copy(update={"backend": self.registry.backend})

    def cancel_tree(self):
        if self.registry.subagents:
            return self.registry.subagents.cancel_tree()
        return {}

    def _review(self, delivery, receipts, text):
        state = self.state
        loop = self.reviewer_loop
        # Explicit reviews remain authoritative about unresolved risk even when
        # automatic dispatch is disabled for an ablation.
        if loop.stop_reason == "escalate_hitl" or not self.flags.enable_reviewer_loop:
            state.review_risk = loop.stop_reason
            return None
        ids = state.validated_artifact_ids
        domains = {}
        for aid in ids:
            meta = self.registry._meta(aid)
            if meta.artifact_kind == "subagent_report":
                packet, = self.artifacts.read(state.session_id, aid)
                for source in {fact["artifact_id"] for fact in packet["verified_facts"]}:
                    domains[source] = self.registry._meta(source)
            else:
                domains[aid] = meta
        kinds = {m.artifact_kind for m in domains.values()}
        conflicts = any(r.metrics.get("conflict_count") or r.metrics.get("memory_conflict_count") or
                        any(i.code in {"memory_conflict", "budget_exceeded", "rejected_treatment",
                                       "normative_conflict", "standard_conflict"} for i in r.issues) or
                        any(edge.get("relation_type") == "CONFLICTS_WITH" for row in r.preview
                            for edge in row.get("related_edges", [])) for r in receipts)
        conflicts |= any(m.key_metrics.get("conflict_count") or m.key_metrics.get("memory_conflict_count")
                         or m.artifact_kind == "normative_refs" and any(
                             edge.get("relation_type") == "CONFLICTS_WITH"
                             for row in self.artifacts.read(state.session_id, m.artifact_id)
                             for edge in row.get("related_edges", [])) for m in domains.values())
        key = candidate_key(delivery, ids)
        if not loop.should_review(key, deliverables=delivery.deliverables, artifact_kinds=kinds,
                                  unresolved_conflicts=conflicts):
            if key in loop.passed:
                self.registry.validate_knowledge(self.registry._meta(loop.passed[key]), state.active_scope)
            return None
        if not loop.can_start(key):
            state.review_risk = loop.stop_reason
            return None
        targets = []
        if "L2" in text or "L3" in text:
            targets.append("levels")
        if "逐项" in text:
            targets.append("itemized")
        if conflicts:
            targets.append("conflict")
        state.active_review_round = len(loop.history) + 1
        cited_reads = {entry.artifact_id for entry in state.artifact_ledger
                       if entry.citation_only and entry.deliverable and entry.artifact_id in ids}
        receipt = self.registry.review(delivery, ids, state.active_scope, state.turn, targets,
                                       domain_scopes=state.active_scopes, cited_reads=cited_reads)
        if not receipt.ok or not loop.history:
            state.review_risk = "unverified"
        elif loop.stop_reason:
            state.review_risk = loop.stop_reason
        elif loop.history[-1].verdict == "revise":
            if state.step < self.max_steps:
                return loop.feedback()
            state.review_risk = "unverified"
        return None

    def close(self):
        self.cancel_tree()
        if self.registry.jobs:
            self.registry.jobs.close()

    def replay(self):
        return self.sessions.replay()

    def _refresh(self):
        if self.registry.subagents:
            self.state.active_subagents = len(self.registry.subagents.list(active_only=True))
        if self.registry.jobs:
            jobs = self.registry.jobs.list()
            self.state.max_concurrent_jobs = self.registry.jobs.limit
            self.state.active_jobs = sum(j["status"] in ("queued", "running") for j in jobs)
            self.state.completed_jobs = self.registry.jobs.pending_completions()
        if self.registry.hitl:
            pending = [r["request_id"] for r in self.registry.hitl.list(pending_only=True)
                       if r["thread"] == self.registry.thread and self.registry.hitl.is_current(r)]
            self.state.pending_hitl = len(pending)
            self.state.review_request_ids = list(dict.fromkeys(self.state.review_request_ids + pending))
        refresh(self.state, self.artifacts.committed(self.state.session_id, self.interrupted),
                latest_year=self.registry.adapter.latest_year)

    def _batch(self, calls, breaker, bound_scope, *, inferred=False):
        state = self.state

        def execute(item):
            index, call = item
            fn = call["function"]
            name = fn["name"]
            if name == "load_skill" and not self.flags.enable_skills:
                return failure(name, "disabled", "本会话已关闭技能")
            try:
                args = json.loads(fn["arguments"], object_pairs_hook=_unique)
                canonical(args)
            except (TypeError, ValueError, RecursionError):
                return breaker.run(name, str(fn.get("arguments")), lambda: failure(
                    name, "invalid_json", "工具参数必须为无重复键的有限 JSON 对象", retryable=True))
            if state.main_commission and (name in {"submit_background_job", "propose_project_memory"}
                    or name == "manage_background_job" and isinstance(args, dict) and args.get("action") == "cancel"
                    or name == "request_human_confirmation" and isinstance(args, dict) and args.get("action") != "status"):
                return failure(name, "independent_read_only", "并行查询只允许独立读取")
            kind = {"generate_maintenance_plan": "plan", "run_performance_forecast": "forecast"}.get(name)
            return breaker.run(name, args, lambda: self.registry.call(
                name, args, scope=state.scope_for(kind), turn=state.turn, position=state.tool_calls + index))

        def one(item):
            started = perf_counter()
            with langsmith.tracing_context(enabled=False, parent=False):
                receipt = execute(item)
            self.recorder.span("tool_call", state.step, started, tool_name=receipt.tool_name,
                status=receipt.status, artifact_kind=receipt.artifact_kind, artifact_id=receipt.artifact_id,
                row_count=receipt.pagination.total_rows if receipt.pagination else None,
                error_code=receipt.error.code if receipt.error else None)
            return receipt

        # A draft followed by a read must have the same order on every replay.
        writes = any(c["function"]["name"] in {"delegate_subagent", "propose_project_memory", "submit_background_job",
                     "manage_background_job", "request_human_confirmation"} for c in calls)
        if self.flags.enable_parallel_tool_calls and len(calls) > 1 and not writes:
            with ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
                results = list(pool.map(one, enumerate(calls)))
        else:
            results = list(map(one, enumerate(calls)))
        state.tool_calls += len(calls)
        companions = []
        derived_scope_set = False
        for call, receipt in zip(calls, results, strict=True):
            if not receipt.ok:
                continue
            if receipt.tool_name == "submit_background_job":
                job = self.registry.jobs.status(receipt.metrics["job_id"])
                actual = ScopeBinding.model_validate_json(job["scope"])
                kind = {"full_forecast": "forecast", "multi_scenario_plan": "plan"}.get(job["job_type"])
                expected = state.active_scope
                if bound_scope and any(getattr(actual, k) != v for k, v in bound_scope.items()):
                    continue
                if inferred and kind in state.required:
                    scenarios = json.loads(job["scenarios"]) or ["quality", "economy"]
                    if (actual.horizon_years != (state.requested_horizon or expected.horizon_years)
                            or actual.metric != expected.metric
                            or any(getattr(actual, k) != getattr(expected, k) for k in SPATIAL)
                            or expected.commission()["origin"] not in (None, actual.commission()["origin"])
                            or expected.budget_yuan not in (None, actual.budget_yuan)
                            or kind == "plan" and expected.strategy and expected.strategy not in scenarios):
                        continue
                    state.required.remove(kind)
                    state.required_job_ids.append(job["job_id"])
                # A background lookup seals the latest year for the worker only.
                # Concurrent inventory and the next turn retain the undated selection.
                if (kind is None and expected.commission()["origin"] is None
                        and actual.digest == expected.with_default_cutoff(self.registry.adapter.latest_year).digest
                        and not json.loads(call["function"]["arguments"]).get("scope", {}).get("as_of_year")):
                    continue
                state.active_scope = actual
                if job["job_type"] == "full_forecast":
                    state.active_scopes["forecast"] = actual
            elif receipt.tool_name == "request_human_confirmation":
                rid = receipt.metrics["request_id"]
                if rid not in state.review_request_ids:
                    state.review_request_ids.append(rid)
            elif receipt.tool_name == "load_skill":
                state.loaded_skills = sorted(set(state.loaded_skills) | {receipt.metrics["skill_id"]})
            elif receipt.tool_name in {"query_measured_records", "run_performance_forecast", "generate_maintenance_plan",
                                       "screen_treatments_and_voi", "assess_planning_readiness", "inspect_project_inventory"}:
                meta = self.artifacts.meta(state.session_id, receipt.artifact_id)
                kind = meta.artifact_kind
                actual = ScopeBinding(**meta.scope_summary)
                # A supporting query can use a narrower scope. It must not change
                # the host's commission or certify delivery for a wider scope.
                if bound_scope:
                    bound = dict(bound_scope)
                    if kind in {"forecast", "screening", "plan", "readiness"}:
                        origin = bound.pop("as_of_year", None) or bound.get("year")
                        bound.pop("year", None)
                        if origin is not None and origin != actual.commission()["origin"]:
                            continue
                    if any(meta.scope_summary.get(k) != v for k, v in bound.items()):
                        continue
                    if any(k in bound_scope for k in SPATIAL) and any(
                            meta.scope_summary.get(k) != getattr(state.active_scope, k) for k in SPATIAL):
                        continue
                if state.required and kind not in state.required:
                    if kind in {"forecast", "plan"}:
                        companions.append((kind, actual))
                    continue
                # Parallel calls all read the pre-batch selection. A later inventory
                # must not overwrite the origin or constraints a foreground tool just set.
                if kind == "inventory" and derived_scope_set:
                    continue
                if (not state.scope_bound and not state.required
                        and (kind == "inventory" or kind == "readiness" and meta.status == "empty")):
                    # Neither exploratory filters nor a failed section lookup bind the
                    # next read. Preserve any explicit historical availability limit.
                    cutoff = json.loads(call["function"]["arguments"]).get("scope", {}).get("as_of_year")
                    if cutoff is not None and state.active_scope.commission()["origin"] is None:
                        state.active_scope = state.active_scope.merge(as_of_year=cutoff)
                    continue
                if kind in {"forecast", "plan", "screening", "readiness"}:
                    derived_scope_set = True
                if kind == "measured_query":
                    if kind not in state.required:
                        # A supporting read belongs to its receipt, not the next turn's commission.
                        continue
                    # A year-only read seals an availability cutoff for that artifact. It
                    # must not impose a new session cutoff on the next survey-year selection.
                    if (actual.year is not None and state.active_scope.as_of_year is None
                            and json.loads(call["function"]["arguments"]).get("scope", {}).get("as_of_year") is None):
                        actual = actual.merge(as_of_year=None)
                if kind in {"forecast", "plan"}:
                    state.active_scopes[kind] = actual
                    if state.requested_horizon is None and len({"plan", "forecast"}.intersection(state.required)) == 1:
                        state.requested_horizon = meta.key_metrics.get("requested_horizon", meta.key_metrics["horizon_years"])
                if state.active_scope.digest != actual.digest:
                    state.active_scope = actual
        # The required tool can establish the origin later in the same parallel batch.
        for kind, actual in companions:
            if actual.commission() == state.active_scope.commission():
                state.active_scopes[kind] = actual
        self._refresh()
        return results, self._observations(calls, results, state)

    def _observations(self, calls, results, state):
        pairs = [(call["id"], r) for call, r in zip(calls, results, strict=True)]
        excerpts = permits_excerpts(self.transport)
        return self.context.observations(pairs, state, private=getattr(self.transport, "private", True),
            allow_intranet_document_excerpts=excerpts, secret=self.transport.endpoint.secret if excerpts else None)

    def _current_document_view(self, messages):
        if not self.documents.issued and not isinstance(self.transport, IntranetQwenTransport):
            return messages
        return self.documents.project(messages, self.state.active_scope, self.transport)

    def _blocked(self, prior, clean, code="privacy"):
        # Keep a turn number for audit and resume, without retaining even a fragment
        # of the rejected candidate, its scope, receipts or exception text.
        self.messages = clean
        self.state = state = prior.model_copy(update=dict(turn=self.state.turn, step=self.state.step,
            tool_calls=self.state.tool_calls, required=[], requested_horizon=None, missing_deliverables=[]))
        reason = {"privacy": "外送检查未通过", "context_budget": "当前轮次超过上下文预算",
                  "prefix_drift": "系统提示或工具定义已变化"}[code]
        result = TurnResult(answer=f"本轮未完成交付。{reason}。", delivery_status="incomplete",
                            state=state, gate_failures=[code])
        self.sessions.checkpoint(result, clean)
        return result

    def run_turn(self, text, *, scope=None, required=None, requested_horizon=None, interrupt=False, independent_read=False):
        return self._invoke(text, scope=scope, required=required, requested_horizon=requested_horizon,
                            interrupt=interrupt, independent_read=independent_read)

    def step_prefix(self, text, *, prefix=(), scope=None, required=None, requested_horizon=None,
                    freeze=False, frozen=None):
        """Stop before sampling to seal the prefix, or sample one action in an isolated fork."""
        return self._invoke(text, prefix=tuple(prefix), scope=scope, required=required,
                            requested_horizon=requested_horizon, freeze=freeze, frozen=frozen)

    def _invoke(self, text, **kwargs):
        with self.sessions.writer(), langsmith.tracing_context(enabled=False, parent=False):
            # An instance may have been constructed before a peer committed or died mid-turn.
            latest, messages = self.sessions.latest()
            self.interrupted = set(self.sessions.interrupted_turns())
            if latest or self.interrupted:
                self.state = self._restore_state(latest)
                self.messages = messages or [self.context.system]
                self.documents.restore()
            if any(getattr(self.state, k) != v for k, v in self._versions.items()):
                raise ValueError("会话策略版本不一致")
            if self.flags != self.context.flags or self.flags.flags_sha256 != self.sessions.snapshot["flags_sha256"]:
                raise ValueError("禁止中途替换会话特性，请使用独立会话")
            if isinstance(self.transport, (OfflineMockTransport, IntranetQwenTransport)):
                self.transport.thinking = self.flags.enable_thinking
                self.transport.parallel_tool_calls = self.flags.enable_parallel_tool_calls
            self.recorder = result = None
            try:
                result = self._run_turn(text, **kwargs)
                return result
            finally:
                if self.registry.subagents:
                    self.registry.subagents.scope_provider = None
                    self.registry.subagents.on_active = None
                if self.recorder and not kwargs.get("freeze"):
                    self.last_telemetry = self.recorder.finish(result)
                    self.emitter.emit(self.last_telemetry, offline=isinstance(self.transport, OfflineMockTransport),
                                      allow_langsmith=self.flags.enable_langsmith)
                    try:
                        self.local_trace.emit(self.last_telemetry)
                    except Exception:
                        self.last_telemetry.warnings.append("local_trace_unavailable")

    def _run_turn(self, text, *, scope, required, requested_horizon, prefix=None, freeze=False, frozen=None,
                  interrupt=False, independent_read=False):
        event_batch = None
        prior = self.state
        clean = self.messages
        if frozen is not None:
            messages, saved, manifest = json.loads(frozen)
            state = SessionState.model_validate(saved)
            if state.backend is None:  # A pre-binding checkpoint inherits the actual host adapter.
                state = state.model_copy(update={"backend": self.registry.backend})
            if (prior.turn or state.session_id != prior.session_id or
                    any(getattr(state, k) != v for k, v in self._versions.items()) or
                    any(getattr(state, k) != v for k, v in self._state_binding.items()) or
                    manifest != [m.model_dump(mode="json") for m in self.gate.artifacts.list(state.session_id)]):
                raise ValueError("决策快照绑定不符")
            # A frozen fork is an input, not a trusted source of host cards.
            from html import unescape
            from .schemas import real_request
            requests = [i for i, msg in enumerate(messages) if real_request(msg)]
            if not requests:
                raise ValueError("invalid_frozen_request")
            visible_ids = []
            for index, msg in enumerate(messages):
                content = msg.get("content") or ""
                if msg["role"] != "user":
                    if "<experience_hints" in content.casefold():
                        raise ValueError("invalid_frozen_hint")
                    continue
                _, hints, _, body = split_host_cards(content, include_experience=True)
                question = unescape(body.removeprefix("<user_request>").partition("</user_request>")[0])
                if index == requests[-1] and question != text:
                    raise ValueError("invalid_frozen_question")
                if hints:
                    expected = render_experience_hints(self.policy.entries, question)
                    if (not self.flags.enable_experience_bank or index != 1 or
                            expected != "<experience_hints>" + canonical(hints) + "</experience_hints>"):
                        raise ValueError("invalid_frozen_hint")
                    visible_ids = [r["entry_id"] for r in hints["items"]]
            if tuple(visible_ids) != state.activated_experience_ids:
                raise ValueError("invalid_frozen_activation")
            # This fork logs one decision. The replayed observations never consume its quota.
            self.state = state = state.model_copy(update={"turn": 1})
            pending = [self.context.system, *messages[1:]]
            if not (self.flags.enable_project_memory and self.flags.enable_memory_summary_card):
                handoff, hints, memory, body = split_host_cards(pending[1]["content"], include_experience=True)
                if memory:
                    head = "<handoff>" + canonical(handoff) + "</handoff>\n" if handoff else ""
                    if hints:
                        head += "<experience_hints>" + canonical(hints) + "</experience_hints>\n"
                    pending[1] = dict(pending[1], content=head + body)
            if not self.flags.enable_status_bar:
                pending = [dict(m, content=m["content"].partition("\n<agent_status>")[0])
                           if m["role"] in {"tool", "user"} else m for m in pending]
        else:
            needs = ([] if self.registry.backend == "closed_scenario" else requested(text)) if required is None else required
            explicit_scope = bool(scope)
            main = prior.main_commission or Commission(turn=prior.turn, active_scope=prior.active_scope,
                                                       active_scopes=prior.active_scopes)
            if scope is None and any(word in text for word in ("全部路段", "所有路段", "全路段")):
                scope = {"all_segments": True}
                if (not needs and required is None and continue_forecast(text)
                        and any(r.artifact_kind == "forecast" for r in prior.artifact_ledger)):
                    needs = ["forecast"]
                    previous = main.active_scopes.get("forecast", main.active_scope)
                    requested_horizon = requested_horizon or horizon_in(text) or previous.horizon_years
            if requested_horizon is None and set(needs).intersection({"forecast", "plan"}):
                requested_horizon = horizon_in(text)
            patch = dict(scope or {})
            options = {k: patch.pop(k) for k in ("budget_yuan", "strategy", "horizon_years", "decay_model") if k in patch}
            active = main.active_scope.merge(patch, **options, inherited_from_turn=None if scope else main.turn or None)
            if self.registry.jobs:
                self.last_route = self.registry.jobs.safe_point(active_scope=active if scope and not independent_read else None,
                    interrupt=interrupt, independent_read=independent_read)
            turn = max(prior.turn, max(self.interrupted, default=0)) + 1
            experience_card = ""
            activated = list(prior.activated_experience_ids)
            if turn == 1 and self.flags.enable_experience_bank and self.policy.entries:
                experience_card = render_experience_hints(self.policy.entries, text)
                if experience_card:
                    hints, _ = split_experience_hints(experience_card + "\n<user_request></user_request>")
                    activated = [item["entry_id"] for item in hints["items"]]
            self.state = state = SessionState(session_id=prior.session_id, **self._state_binding,
                **self._versions, activated_experience_ids=activated,
                turn=turn, active_scope=active, scope_bound=explicit_scope,
                active_scopes=main.active_scopes, loaded_skills=prior.loaded_skills,
                main_commission=main if independent_read and not interrupt else None,
                required=needs, requested_horizon=requested_horizon,
                max_steps=self.max_steps, max_tool_calls_per_turn=self.max_calls)
            self._refresh()
            memory_card = ""
            if state.turn == 1 and self.flags.enable_project_memory and self.flags.enable_memory_summary_card:
                memory_card = self.registry.memory.state().render_l0_card(
                    scope=active.summary(), as_of_year=active.as_of_year or active.year)
            if not freeze:
                event_batch = self.registry.bus.prepare(self.registry.thread, limit=32)
                if event_batch.statuses:
                    state.dispatched_at = event_batch.dispatched_at
                if self.registry.hitl:
                    queue = self.registry.hitl
                    event_batch = queue.project_batch(event_batch)
                    existing = [rid for rid in prior.review_request_ids if queue.is_current(queue.get(rid))]
                    notified = [e.correlation for e in event_batch.events
                                if e.event_type in {"hitl.decision", "hitl.expired"}]
                    state.review_request_ids = list(dict.fromkeys(existing + state.review_request_ids + notified))
            pending = [*clean, self.context.user(text, state, memory_card=memory_card,
                                                        experience_card=experience_card, event_batch=event_batch)]
        self.recorder = TurnRecorder(state, self.registry.adapter.backend, self.context.prompt_snapshot)
        self.reviewer_loop.begin_turn()
        manager = self.registry.subagents
        if manager:
            recorder = self.recorder
            manager.scope_provider = lambda: state.active_scope
            manager.on_active = lambda count: setattr(state, "active_subagents", count)
            manager.begin_turn(state.turn, budget=self.subagent_budget or SubagentBudget(),
                parent_transport=self.transport, span=lambda name, start, **kw: recorder.span(name, state.step, start, **kw))
        if isinstance(self.transport, IntranetQwenTransport):
            self.transport.turn_index = state.turn
        receipts, rejections, codes = [], [], []
        references_seen = set()
        breaker = CircuitBreaker()
        answer = ""
        status = "incomplete"
        for state.step in range(1, self.max_steps + 1):
            started = perf_counter()
            try:
                current = self._current_document_view(pending)
                candidate = current if frozen is not None else self.context.compact(current, state)
                self.transport.check_egress(candidate)
            except ContextBudgetError:
                return self._blocked(prior, clean, "context_budget")
            except InferenceError:
                return self._blocked(prior, clean)
            actual_prefix = sha256(wire_bytes([candidate[0], self.context.tools])).hexdigest()
            if actual_prefix != self.context.prefix_sha256:
                self.recorder.event.prefix_stable = False
                return self._blocked(prior, clean, "prefix_drift")
            if freeze and state.step == len(prefix)+1:
                return wire_bytes([candidate, state.model_dump(mode="json"),
                                   [m.model_dump(mode="json") for m in self.artifacts.list(state.session_id)]])
            self.recorder.span("preflight", state.step, started, status="ok")
            self.messages = pending = candidate
            if self.policy.entries and self.flags.enable_experience_bank:
                references_seen.update(a.get("reference") for a in visible_skills(candidate, self.registry.skills))
            excerpts = self.documents.new_bindings(candidate) if permits_excerpts(self.transport) else {}
            self.sessions.append(state.turn, state.step, "request", candidate, prefix_sha256=actual_prefix, excerpts=excerpts)
            self.documents.issued.update(excerpts)
            replaying = prefix is not None and state.step <= len(prefix)
            started = perf_counter()
            try:
                if replaying:
                    item = prefix[state.step - 1]
                    reply = strip_noise({"role": "assistant", **(item(candidate) if callable(item) else item)})
                else:
                    raw = (manager.budget.complete(self.transport, candidate, self.context.tools) if manager
                           else self.transport.complete(candidate, self.context.tools))
                    reply = strip_noise(raw)
                if not self.flags.enable_thinking:
                    reply.pop("reasoning_content", None)
            except InferenceError as exc:
                if str(exc) == "quota":
                    self.recorder.event.spans[-1].attributes = {"status": "blocked", "error_code": "quota"}
                elif not replaying:
                    self.recorder.span("llm_call", state.step, started, status="error",
                                       usage=getattr(self.transport, "last_usage", None), error_code=str(exc))
                if str(exc) == "privacy":
                    return self._blocked(prior, clean)
                rejections.append(str(exc))
                break
            if not replaying:
                self.recorder.span("llm_call", state.step, started, status="ok",
                                   usage=getattr(self.transport, "last_usage", None))
            if private_tool_arguments(reply):
                return self._blocked(prior, clean)
            try:
                self.transport.check_egress([reply])
            except InferenceError:
                return self._blocked(prior, clean)
            self.sessions.append(state.turn, state.step, "response", reply)
            calls = reply.get("tool_calls") or []
            if calls:
                if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
                    rejections.append("原生工具调用结构无效")
                    break
                ids = [c.get("id") for c in calls]
                if (not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids)
                        or not all(c.get("type") == "function" and isinstance(c.get("function"), dict)
                                   and isinstance(c["function"].get("name"), str)
                                   and isinstance(c["function"].get("arguments"), str) for c in calls)):
                    rejections.append("原生工具调用结构无效")
                    break
                if state.tool_calls + len(calls) > self.max_calls:
                    if state.tool_calls == 0 or state.step >= self.max_steps or frozen is not None or prefix is not None:
                        rejections.append("本轮工具调用预算不足")
                        break
                    # No call in this batch executes. Close every native call ID so the
                    # model can deliver from prior evidence without spending tool quota.
                    batch = [failure(c["function"]["name"], "tool_budget_exceeded", "tool_budget_exceeded")
                             for c in calls]
                    observations = self._observations(calls, batch, state)
                elif frozen is not None:
                    # The target is the decision itself. No result from its tools is available for grading.
                    break
                else:
                    batch, observations = self._batch(calls, breaker, scope, inferred=required is None)
                try:
                    observations = self._current_document_view(observations)
                    self.transport.check_egress(observations)
                except InferenceError:
                    return self._blocked(prior, clean)
                receipts.extend(batch)
                pending = [*candidate, reply, *observations]
                if prefix is not None and not replaying:
                    break
                continue
            started = perf_counter()
            content = reply.get("content") or ""
            if self.flags.enable_completion_gate:
                answer, rejection, partial, code = self.gate.evaluate(content, state, batch=event_batch, receipts=receipts)
            else:
                try:
                    answer = Delivery.parse(content).answer
                except ValueError:
                    answer = content
                rejection, code = "", None
                partial = any(r.status == "partial" for r in receipts)
            self.recorder.span("delivery_gate", state.step, started,
                status="disabled" if not self.flags.enable_completion_gate else "rejected" if rejection else "accepted",
                rejection_code=code)
            if not rejection and manager and self.flags.enable_completion_gate and prefix is None:
                delivery = Delivery.parse(content)
                try:
                    feedback = self._review(delivery, receipts, text)
                except (ValueError, OSError, InferenceError):
                    feedback = None
                    state.review_risk = "unverified"
                if feedback:
                    suffix = "\n" + render_status(state) if self.flags.enable_status_bar else ""
                    pending = [*candidate, reply, {"role": "user", "content": feedback + suffix}]
                    continue
                if state.active_review_round:
                    # A host decision or version may change while the reviewer
                    # is in flight. Only a fresh gate may render authoritative lines.
                    state.active_review_round = 0
                    answer, rejection, partial, code = self.gate.evaluate(
                        content, state, batch=event_batch, receipts=receipts)
                    if rejection:
                        state.review_risk = None
                if not rejection and state.review_risk:
                    partial = True
                    answer = render_host_delivery(state, self.artifacts, answer=delivery.answer, receipts=receipts)
            if not rejection:
                # The raw response is already in the audit log. This is the first encoding
                # of the accepted answer for a future request. Never edit previously sent bytes.
                if not self.flags.enable_completion_gate and event_batch:
                    from .guardrails import event_receipts
                    state.event_receipts = event_receipts(event_batch, [])
                    if state.event_receipts:
                        answer = "\n".join([*(e.text for e in state.event_receipts), answer])
                accepted = ({"role": "assistant", "content": answer}
                            if has_host_delivery(state, receipts) else reply)
                self.messages = [*candidate, accepted]
                status = "partial" if partial else "complete"
                break
            codes.append(code)
            rejections.append(rejection)
            suffix = "\n" + render_status(state) if self.flags.enable_status_bar else ""
            pending = [*candidate, reply, {"role": "user", "content":
                f"<delivery_check>{escape(rejection)}</delivery_check>" + suffix}]
            if prefix is not None and not replaying:
                break
        if status == "incomplete":
            missing = "、".join(state.missing_deliverables)
            reason = rejections[-1] if rejections else "单步决策已记录" if prefix is not None else "已达本轮步数上限"
            answer = f"本轮未完成交付。{reason}" + (f" 仍缺 {missing}。" if missing else "")
            answer = "\n".join([answer, *job_notices(state, receipts)])
            self.messages = [*pending, {"role": "assistant", "content": answer}]
        state.active_review_round = 0
        state.coordinator_peak_prompt_tokens = self.recorder.event.coordinator_peak_prompt_tokens
        state.subagent_telemetry = {role: {k: v for k, v in values.items() if k != "latency_ms"}
                                    for role, values in self.recorder.event.role_usage.items()}
        if manager and self.policy.entries and self.flags.enable_experience_bank:
            for request in child_requests(self.artifacts.path.parent, manager.thread, state.turn):
                references_seen.update(a.get("reference") for a in visible_skills(request, self.registry.skills))
        if "experience_entries.md" in references_seen:
            ids = tuple(dict.fromkeys((*state.activated_experience_ids, *(e.entry_id for e in self.policy.entries))))
            self.state = state = state.model_copy(update={"activated_experience_ids": ids})
        result = TurnResult(answer=answer, delivery_status=status, state=state,
                            receipts=receipts, gate_failures=rejections, gate_codes=codes)
        self.sessions.checkpoint(result, self.messages, batch=event_batch if status != "incomplete" else None)
        return result
