"""Native multi-call ReAct, with host-owned state transitions and delivery checks."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from html import escape
import json
from time import perf_counter

import langsmith

from .artifact_store import ArtifactStore
from .context_manager import ContextBudgetError, ContextManager, strip_noise
from .feature_flags import FeatureFlags
from .guardrails import CircuitBreaker, CompletionGate, Delivery, continue_forecast, failure, horizon_in, requested
from .observability import LangSmithTraceSink, LocalTraceSink, TraceEmitter, TurnRecorder
from .schemas import SPATIAL, ScopeBinding, SessionState, TurnResult, canonical, split_host_cards
from .session_store import SessionStore
from .status_bar import refresh, render_status
from .tools import ToolRegistry
from .transport import InferenceError, IntranetQwenTransport, ModelTransport, OfflineMockTransport, wire_bytes


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("重复键")
    return result


class AgentV6Runtime:
    def __init__(self, adapter, state_dir, transport: ModelTransport, *, session_id="test",
                 max_steps=8, max_tool_calls_per_turn=12, token_budget=65536,
                 flags: FeatureFlags | None = None, emitter: TraceEmitter | None = None):
        if min(max_steps, max_tool_calls_per_turn) <= 0:
            raise ValueError("预算必须为正")
        adapter.check_output(state_dir)
        self.transport = transport
        self.artifacts = ArtifactStore(state_dir)
        self.flags = flags or FeatureFlags(enable_thinking=getattr(transport, "thinking", True),
                                         enable_parallel_tool_calls=getattr(transport, "parallel_tool_calls", True))
        self.registry = ToolRegistry(adapter, self.artifacts, session_id, flags=self.flags)
        self.gate = CompletionGate(self.artifacts, validate_knowledge=self.registry.validate_knowledge)
        self.context = ContextManager(token_budget=token_budget, skills=self.registry.skills, flags=self.flags)
        offline = isinstance(transport, OfflineMockTransport)
        binding = self.registry.binding | {"backend": adapter.backend, "offline": offline}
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
        self.state = latest.state if latest else SessionState(session_id=session_id, **self.registry.binding)
        self.max_steps, self.max_calls = max_steps, max_tool_calls_per_turn

    def replay(self):
        return self.sessions.replay()

    def _refresh(self):
        refresh(self.state, [a for a in self.artifacts.list(self.state.session_id)
                             if a.created_turn not in self.interrupted])

    def _batch(self, calls, breaker, bound_scope):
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
        writes = any(c["function"]["name"] == "propose_project_memory" for c in calls)
        if self.flags.enable_parallel_tool_calls and len(calls) > 1 and not writes:
            with ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
                results = list(pool.map(one, enumerate(calls)))
        else:
            results = list(map(one, enumerate(calls)))
        state.tool_calls += len(calls)
        companions = []
        for receipt in results:
            if not receipt.ok:
                continue
            if receipt.tool_name == "load_skill":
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
                if kind == "measured_query" and bound_scope is None and "measured_query" not in state.required:
                    active = state.active_scope
                    if (active.all_segments and not actual.all_segments) or any(
                            getattr(active, k) is None and getattr(actual, k) is not None
                            for k in (*SPATIAL, "year", "as_of_year")):
                        continue
                if kind in {"forecast", "plan"}:
                    state.active_scopes[kind] = actual
                    if state.requested_horizon is None and len({"plan", "forecast"}.intersection(state.required)) == 1:
                        state.requested_horizon = meta.key_metrics.get("requested_horizon", meta.key_metrics["horizon_years"])
                if state.active_scope.digest != meta.scope_digest:
                    state.active_scope = actual
        # The required tool can establish the origin later in the same parallel batch.
        for kind, actual in companions:
            if actual.commission() == state.active_scope.commission():
                state.active_scopes[kind] = actual
        self._refresh()
        pairs = [(call["id"], r) for call, r in zip(calls, results, strict=True)]
        observations = self.context.observations(pairs, state, private=getattr(self.transport, "private", True))
        return results, observations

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

    def run_turn(self, text, *, scope=None, required=None, requested_horizon=None):
        return self._invoke(text, scope=scope, required=required, requested_horizon=requested_horizon)

    def step_prefix(self, text, *, prefix=(), scope=None, required=None, requested_horizon=None,
                    freeze=False, frozen=None):
        """Stop before sampling to seal the prefix, or sample one action in an isolated fork."""
        return self._invoke(text, prefix=tuple(prefix), scope=scope, required=required,
                            requested_horizon=requested_horizon, freeze=freeze, frozen=frozen)

    def _invoke(self, text, **kwargs):
        with langsmith.tracing_context(enabled=False, parent=False):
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
                if self.recorder and not kwargs.get("freeze"):
                    self.last_telemetry = self.recorder.finish(result)
                    self.emitter.emit(self.last_telemetry, offline=isinstance(self.transport, OfflineMockTransport),
                                      allow_langsmith=self.flags.enable_langsmith)
                    try:
                        self.local_trace.emit(self.last_telemetry)
                    except Exception:
                        self.last_telemetry.warnings.append("local_trace_unavailable")

    def _run_turn(self, text, *, scope, required, requested_horizon, prefix=None, freeze=False, frozen=None):
        prior = self.state
        clean = self.messages
        if frozen is not None:
            messages, saved, manifest = json.loads(frozen)
            state = SessionState.model_validate(saved)
            if (prior.turn or state.session_id != prior.session_id or
                    any(getattr(state, k) != v for k, v in self.registry.binding.items()) or
                    manifest != [m.model_dump(mode="json") for m in self.gate.artifacts.list(state.session_id)]):
                raise ValueError("决策快照绑定不符")
            # This fork logs one decision. The replayed observations never consume its quota.
            self.state = state = state.model_copy(update={"turn": 1})
            pending = [self.context.system, *messages[1:]]
            if not (self.flags.enable_project_memory and self.flags.enable_memory_summary_card):
                handoff, memory, body = split_host_cards(pending[1]["content"])
                if memory:
                    head = "<handoff>" + canonical(handoff) + "</handoff>\n" if handoff else ""
                    pending[1] = dict(pending[1], content=head + body)
            if not self.flags.enable_status_bar:
                pending = [dict(m, content=m["content"].partition("\n<agent_status>")[0])
                           if m["role"] in {"tool", "user"} else m for m in pending]
        else:
            needs = requested(text) if required is None else required
            if scope is None and any(word in text for word in ("全部路段", "所有路段", "全路段")):
                scope = {"all_segments": True}
                if (not needs and required is None and continue_forecast(text)
                        and any(r.artifact_kind == "forecast" for r in prior.artifact_ledger)):
                    needs = ["forecast"]
                    requested_horizon = requested_horizon or horizon_in(text) or prior.scope_for("forecast").horizon_years
            if requested_horizon is None and set(needs).intersection({"forecast", "plan"}):
                requested_horizon = horizon_in(text)
            active = prior.active_scope.merge(scope, inherited_from_turn=None if scope else prior.turn or None)
            self.state = state = SessionState(session_id=prior.session_id, **self.registry.binding,
                turn=max(prior.turn, max(self.interrupted, default=0)) + 1, active_scope=active,
                active_scopes=prior.active_scopes, loaded_skills=prior.loaded_skills,
                required=needs, requested_horizon=requested_horizon,
                max_steps=self.max_steps, max_tool_calls_per_turn=self.max_calls)
            self._refresh()
            memory_card = ""
            if state.turn == 1 and self.flags.enable_project_memory and self.flags.enable_memory_summary_card:
                memory_card = self.registry.memory.state().render_l0_card(
                    scope=active.summary(), as_of_year=active.as_of_year or active.year)
            pending = [*clean, self.context.user(text, state, memory_card=memory_card)]
        self.recorder = TurnRecorder(state, self.registry.adapter.backend, self.context.prompt_snapshot)
        if isinstance(self.transport, IntranetQwenTransport):
            self.transport.turn_index = state.turn
        receipts, rejections, codes = [], [], []
        breaker = CircuitBreaker()
        answer = ""
        status = "incomplete"
        for state.step in range(1, self.max_steps + 1):
            started = perf_counter()
            try:
                candidate = pending if frozen is not None else self.context.compact(pending, state)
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
            self.sessions.append(state.turn, state.step, "request", candidate, prefix_sha256=actual_prefix)
            replaying = prefix is not None and state.step <= len(prefix)
            started = perf_counter()
            try:
                if replaying:
                    item = prefix[state.step - 1]
                    reply = strip_noise({"role": "assistant", **(item(candidate) if callable(item) else item)})
                else:
                    reply = strip_noise(self.transport.complete(candidate, self.context.tools))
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
                    rejections.append("本轮工具调用预算不足")
                    break
                if frozen is not None:
                    # The target is the decision itself. No result from its tools is available for grading.
                    break
                batch, observations = self._batch(calls, breaker, scope)
                try:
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
                answer, rejection, partial, code = self.gate.evaluate(content, state)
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
            if not rejection:
                self.messages = [*candidate, reply]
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
            self.messages = [*pending, {"role": "assistant", "content": answer}]
        result = TurnResult(answer=answer, delivery_status=status, state=state,
                            receipts=receipts, gate_failures=rejections, gate_codes=codes)
        self.sessions.checkpoint(result, self.messages)
        return result
