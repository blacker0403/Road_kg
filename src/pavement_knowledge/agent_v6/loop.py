"""Native multi-call ReAct, with host-owned state transitions and delivery checks."""
from concurrent.futures import ThreadPoolExecutor
from html import escape
import json

from .artifact_store import ArtifactStore
from .context_manager import ContextBudgetError, ContextManager, strip_noise
from .guardrails import CircuitBreaker, CompletionGate, continue_forecast, failure, horizon_in, requested
from .schemas import SPATIAL, ScopeBinding, SessionState, TurnResult, canonical
from .session_store import SessionStore
from .status_bar import refresh, render_status
from .tools import ToolRegistry
from .transport import InferenceError, IntranetQwenTransport, ModelTransport, OfflineMockTransport


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("重复键")
    return result


class AgentV6Runtime:
    def __init__(self, adapter, state_dir, transport: ModelTransport, *, session_id="test",
                 max_steps=8, max_tool_calls_per_turn=12, token_budget=65536):
        if min(max_steps, max_tool_calls_per_turn) <= 0:
            raise ValueError("预算必须为正")
        adapter.check_output(state_dir)
        self.transport = transport
        self.artifacts = ArtifactStore(state_dir)
        self.registry = ToolRegistry(adapter, self.artifacts, session_id)
        self.gate = CompletionGate(self.artifacts)
        self.context = ContextManager(token_budget=token_budget, skills=self.registry.skills)
        binding = self.registry.binding | {"backend": adapter.backend, "offline": isinstance(transport, OfflineMockTransport)}
        self.sessions = SessionStore(state_dir, session_id, binding, self.context.prefix_bytes)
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

        def one(item):
            index, call = item
            fn = call["function"]
            name = fn["name"]
            try:
                args = json.loads(fn["arguments"], object_pairs_hook=_unique)
                canonical(args)
            except (TypeError, ValueError, RecursionError):
                return breaker.run(name, str(fn.get("arguments")), lambda: failure(
                    name, "invalid_json", "工具参数必须为无重复键的有限 JSON 对象", retryable=True))
            kind = {"generate_maintenance_plan": "plan", "run_performance_forecast": "forecast"}.get(name)
            return breaker.run(name, args, lambda: self.registry.call(
                name, args, scope=state.scope_for(kind), turn=state.turn, position=state.tool_calls + index))

        with ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
            results = list(pool.map(one, enumerate(calls)))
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
        observations = self.context.observations(pairs, state, private=not isinstance(self.transport, OfflineMockTransport))
        return results, observations

    def _blocked(self, prior, clean, code="privacy"):
        # Keep a turn number for audit and resume, without retaining even a fragment
        # of the rejected candidate, its scope, receipts or exception text.
        self.messages = clean
        self.state = state = prior.model_copy(update=dict(turn=self.state.turn, step=self.state.step,
            tool_calls=self.state.tool_calls, required=[], requested_horizon=None, missing_deliverables=[]))
        reason = "外送检查未通过" if code == "privacy" else "当前轮次超过上下文预算"
        result = TurnResult(answer=f"本轮未完成交付。{reason}。", delivery_status="incomplete",
                            state=state, gate_failures=[code])
        self.sessions.checkpoint(result, clean)
        return result

    def run_turn(self, text, *, scope=None, required=None, requested_horizon=None):
        prior = self.state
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
        clean = self.messages
        pending = [*clean, self.context.user(text, state)]
        if isinstance(self.transport, IntranetQwenTransport):
            self.transport.turn_index = state.turn
        receipts, rejections = [], []
        breaker = CircuitBreaker()
        answer = ""
        status = "incomplete"
        for state.step in range(1, self.max_steps + 1):
            try:
                candidate = self.context.compact(pending, state)
                self.transport.check_egress(candidate)
            except ContextBudgetError:
                return self._blocked(prior, clean, "context_budget")
            except InferenceError:
                return self._blocked(prior, clean)
            self.messages = pending = candidate
            self.sessions.append(state.turn, state.step, "request", candidate)
            try:
                reply = strip_noise(self.transport.complete(candidate, self.context.tools))
            except InferenceError as exc:
                if str(exc) == "privacy":
                    return self._blocked(prior, clean)
                rejections.append(str(exc))
                break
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
                batch, observations = self._batch(calls, breaker, scope)
                try:
                    self.transport.check_egress(observations)
                except InferenceError:
                    return self._blocked(prior, clean)
                receipts.extend(batch)
                pending = [*candidate, reply, *observations]
                continue
            answer, rejection, partial = self.gate.check(reply.get("content") or "", state)
            if not rejection:
                self.messages = [*candidate, reply]
                status = "partial" if partial else "complete"
                break
            rejections.append(rejection)
            pending = [*candidate, reply, {"role": "user", "content":
                f"<delivery_check>{escape(rejection)}</delivery_check>\n{render_status(state)}"}]
        if status == "incomplete":
            missing = "、".join(state.missing_deliverables)
            reason = rejections[-1] if rejections else "已达本轮步数上限"
            answer = f"本轮未完成交付。{reason}" + (f" 仍缺 {missing}。" if missing else "")
            self.messages = [*pending, {"role": "assistant", "content": answer}]
        result = TurnResult(answer=answer, delivery_status=status, state=state,
                            receipts=receipts, gate_failures=rejections)
        self.sessions.checkpoint(result, self.messages)
        return result
