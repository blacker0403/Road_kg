"""LangGraph turn loop. Only registered tools can compute, and only local code can publish."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from inspect import signature
import json
from pathlib import Path
from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context
from pydantic import ValidationError

from . import EMPTY, WORKSPACE, tracing
from .capability_gate import CapabilityGate
from .decision_inputs import settings, solver_cache
from .delivery import export_report
from .llm_client import DeepSeekClient, interactive_ledger_path
from .plan_ledgers import PendingPlan, _folder, pending_plan
from .planner import (ARCHIVE, LCCA, SCREEN, SEARCH, SMAA, SOLVE, STAGES, VOI,
                      bind_call, is_identity_question, offline_plan, wants_report)
from .registry import ToolRegistryV4, parameter_model
from .schemas import ProjectMetadata
from .session_state import (ConstraintsV4, PlanStep, ReplyV4, SessionStateV4, SessionStore, SolverCache, TurnV4,
                            session_lock, thread_config)
from .synthesis import render_answer
from .verifier import verify_answer
from .workspace_manager import WorkspaceManager


class GraphState(TypedDict, total=False):
    session: SessionStateV4
    turn: TurnV4
    step: PlanStep


@dataclass
class Request:
    meta: ProjectMetadata
    output_dir: Path
    started: float
    pending: PendingPlan
    forecast_repaired: bool = False
    draft_rejections: list[str] | None = None


class AgentV4:
    def __init__(self, *, db_dir=None, projects_root=None, mode="offline", ledger_path=None, client=None):
        self.store = SessionStore(db_dir)
        root = projects_root or (Path(db_dir)/"projects" if db_dir else WORKSPACE["projects_root"])
        self.manager = WorkspaceManager(root)
        self.registry = ToolRegistryV4(root)
        self.gate = CapabilityGate(root)
        self.client = client or DeepSeekClient(mode=mode, ledger_path=interactive_ledger_path(db_dir, ledger_path))
        self.tracer = tracing.open_tracer() if mode == "live" and db_dir is None and client is None else None
        self.reports = (Path(db_dir) if db_dir else WORKSPACE["results"]) / "reports"
        graph = StateGraph(GraphState, context_schema=Request)
        for name in ("load_context", "plan_turn", "execute_tools", "verify_and_synthesize", "persist_turn"):
            graph.add_node(name, tracing.trace_node(getattr(self, name)))
        graph.add_edge(START, "load_context")
        graph.add_edge("load_context", "plan_turn")
        graph.add_conditional_edges("plan_turn", lambda s: "execute_tools" if s["step"].actions else "verify_and_synthesize",
                                    ["execute_tools", "verify_and_synthesize"])
        graph.add_edge("execute_tools", "plan_turn")
        graph.add_edge("verify_and_synthesize", "persist_turn")
        graph.add_edge("persist_turn", END)
        self.graph = graph.compile(checkpointer=self.store.saver)

    def close(self):
        self.store.close()
        if self.tracer:
            self.tracer["ls_client"].close(timeout=5)

    def create_session(self, project_id=EMPTY, session_id=None):
        self.manager.get_project(project_id)
        return self.store.create_session(project_id, session_id)

    def list_sessions(self):
        return self.store.list_sessions()

    def get_session_history(self, session_id):
        return self.store.get_session_history(session_id)

    def get_session(self, session_id):
        return self.store.get_session(session_id)

    def export_report(self, session_id, output_dir):
        with session_lock(self.store.path, session_id):
            session = self.get_session(session_id)
            if session is None:
                raise ValueError("会话尚无可导出的方案。")
            return export_report(session, self.manager, output_dir)

    def chat(self, message, *, session_id=None, project_id=None, export_dir=None):
        if not message.strip():
            raise ValueError("请输入问题。")
        bound = self.store.project_id(session_id) if session_id else None
        project = project_id or bound or EMPTY
        meta = self.manager.get_project(project)
        sid = self.store.create_session(project, session_id)
        turn = TurnV4(session_id=sid, project_id=project, turn_idx=1, message=message)
        with session_lock(self.store.path, sid), tracing_context(enabled=False), closing(PendingPlan()) as pending:
            request = Request(meta, Path(export_dir or self.reports), perf_counter(), pending)
            with tracing.trace_turn(self.tracer, sid) as metrics:
                result = self.graph.invoke({"turn": turn}, thread_config(sid), context=request, durability="exit")
                turn = result["turn"]
                metrics.update(turn=turn.turn_idx, intent=turn.intent, llm_mode=turn.llm_mode,
                               llm_calls=len(turn.llm_usage), tool_rounds=turn.tool_rounds,
                               tool_calls=len(turn.tool_calls), receipts=len(turn.receipts),
                               diagnostics=len(turn.diagnostics), warnings=len(turn.verification.warnings),
                               verified=turn.verification.ok, forecast_repaired=request.forecast_repaired)
                if request.draft_rejections:
                    metrics["draft_rejections"] = request.draft_rejections
                if not turn.verification.ok:
                    metrics["outcome"] = "verification_failed"
        return turn

    def load_context(self, state: GraphState, runtime: Runtime[Request]):
        turn, meta = state["turn"], runtime.context.meta
        session = state.get("session")
        if session is None:
            session = SessionStateV4(project_id=meta.project_id, input_data_version=meta.data_version,
                                     session_id=turn.session_id, as_of_year=max(meta.years, default=None))
            session.update_context({})
        if (session.session_id, session.project_id, session.input_data_version) != (
                turn.session_id, meta.project_id, meta.data_version):
            raise ValueError("会话与项目版本不一致，请新建会话。")
        turn.turn_idx = len(session.messages)//2+1
        return dict(session=session, turn=turn, step=PlanStep())

    def _check_parameters(self, bound, forecast):
        model = parameter_model(self.registry.tools[bound.tool])
        params = {k: v for k, v in bound.params.items() if k != "project_id"}
        if bound.tool == ARCHIVE and forecast:
            params = forecast.params | params
        repaired = False
        try:
            model.model_validate_json(json.dumps(params))
        except ValidationError as exc:
            # Keep valid filters such as direction, threshold and top_k on a forecast repair.
            invalid = {error["loc"] for error in exc.errors()}
            if bound.tool != ARCHIVE or not forecast or not invalid <= {("scenario",), ("aggregate_by",)}:
                raise
            for (key,) in invalid:
                params[key] = forecast.params.get(key, model.model_fields[key].default)
            model.model_validate_json(json.dumps(params))
            repaired = True
        bound.params.update(params)
        return repaired

    def _bind(self, proposal, session, turn, request, local=None):
        meta = request.meta
        step = proposal.model_copy(deep=True)
        if step.intent in ("chat", "onboard", "delivery") or meta.project_id == EMPTY:
            step.updates = {}
            step.actions = [a for a in step.actions if a.tool == SEARCH]
        if turn.tool_rounds:
            step.updates = {}
        candidate, changes = session, turn.invalidated
        if not turn.tool_rounds:
            for a in step.actions:
                if a.tool == SOLVE:
                    for k, v in a.params.items():
                        if k in ConstraintsV4.model_fields:
                            step.updates.setdefault(k, v)
            if step.updates:
                candidate = session.model_copy()
                candidate.upstream_cache = session.upstream_cache.model_copy(
                    update={"receipts": session.upstream_cache.receipts.copy()})
                changes = candidate.update_context(step.updates)
                self.gate.validate(SCREEN, dict(project_id=meta.project_id, route_ids=candidate.route_ids or None,
                                                segment_ids=candidate.segment_ids or None))
                if {"weight_regime", "weight_intervals", "custom_weight_order"} & step.updates.keys():
                    settings(meta, weight_regime=candidate.weight_regime, custom_weight_order=candidate.custom_weight_order,
                             weight_intervals=candidate.weight_intervals)
        actions, repaired = [], False
        forecast = next((a for a in local.actions if a.tool == ARCHIVE), None) if local else None
        for action in step.actions:
            if action.tool == SOLVE and (step.intent != "portfolio" or any(
                    a.tool == SOLVE for a in [*turn.tool_calls, *actions])):
                continue
            if action.tool in (SOLVE, SCREEN, SMAA, VOI, LCCA) and candidate.as_of_year != max(meta.years, default=None):
                raise ValueError("筛查与决策只支持项目当前年，历史查询可使用工程事实或起报年预测。")
            bound = bind_call(action, candidate, self.registry)
            repaired |= self._check_parameters(bound, forecast)
            if local is not None:
                self.gate.validate(bound.tool, bound.params)
            if bound not in turn.tool_calls and bound not in actions:
                actions.append(bound)
        turn.invalidated = changes
        request.forecast_repaired |= repaired
        step.actions = actions
        return candidate, step

    def plan_turn(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, meta = state["session"], state["turn"], runtime.context.meta
        if is_identity_question(turn.message):
            turn.intent = "identity"
            return dict(step=PlanStep(), turn=turn)
        if turn.tool_rounds >= 4:
            return dict(step=PlanStep(), turn=turn)
        try:
            local = offline_plan(session, meta, turn, self.manager)
            required = local.intent == "delivery" or (
                turn.tool_rounds and (local.actions or runtime.context.forecast_repaired))
            proposed = local if required else self.client.plan_turn(session, meta, turn, self.registry, local)
            if local.intent == "chat" or turn.intent == "chat":
                searches = [a for a in proposed.actions if a.tool == SEARCH]
                proposed = PlanStep(intent="chat", actions=local.actions or searches)
            elif local.intent in ("onboard", "delivery", "compare"):
                proposed = local
            elif proposed is not local:
                if not turn.tool_rounds and local.intent == "analysis" and not local.actions:
                    # Free discussion may lead to an extra lookup, never a persistent change.
                    proposed = PlanStep(actions=[a for a in proposed.actions if a.tool != SOLVE])
                elif local.actions and (not proposed.actions or proposed.intent in ("chat", "onboard", "delivery")):
                    proposed = local
                else:
                    proposed.updates.update(local.updates)
                    if local.intent == "portfolio":
                        proposed.intent = "portfolio"
                    elif proposed.intent == "portfolio" and turn.intent != "portfolio":
                        proposed = local
            try:
                session, step = self._bind(proposed, session, turn, runtime.context, local if proposed is not local else None)
            except (ValueError, TypeError):
                if proposed is local:
                    raise
                turn.diagnostics.append("模型计划的参数未通过校验，已按本地规则处理。")
                session, step = self._bind(local, session, turn, runtime.context)
            if not turn.intent:
                turn.intent = "chat" if step.intent == "analysis" and not step.actions else step.intent
        except (ValueError, TypeError) as exc:
            turn.diagnostics.append(str(exc) if type(exc) is ValueError else "参数与所选范围不匹配，请核对输入。")
            step = PlanStep()
        return dict(session=session, turn=turn, step=step)

    def _run(self, action, session):
        started = perf_counter()
        name, params = action.tool, action.params
        stage = STAGES.get(name)
        cached = session.upstream_cache.receipts.get(stage)
        try:
            if cached and cached.tool_name == name:
                bound = signature(self.registry.tools[name]).bind(**params)
                bound.apply_defaults()
                bound.arguments.pop("projects_root", None)
                if cached.params == bound.arguments:
                    reuse = cached.model_copy(update=dict(
                        reused=True, cached_reuse=True, execution_mode="archived_query",
                        source_execution_mode=cached.execution_mode, elapsed_ms=(perf_counter()-started)*1000))
                    return reuse, [stage], None
            if name != SOLVE:
                return self.registry.execute(name, params), [], None
            cache = SolverCache(self.store, session)
            token = solver_cache.set(cache)
            try:
                return self.registry.execute(name, params), cache.reused, None
            finally:
                solver_cache.reset(token)
        except (ValueError, TypeError, RuntimeError) as exc:
            return None, [], f"{name} 未完成，{str(exc)[:240]}"

    def execute_tools(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, actions = state["session"], state["turn"], state["step"].actions
        pending = runtime.context.pending

        parent = tracing.current.get()

        def run(action):
            with tracing.span(action.tool, "tool", parent=parent) as metrics:
                receipt, reused, error = execute(action)
                if error:
                    metrics["outcome"] = "tool_failed"
                else:
                    metrics.update(execution_mode=receipt.execution_mode, cached=receipt.cached_reuse)
                return receipt, reused, error

        def execute(action):
            if action.tool != SOLVE:
                return self._run(action, session)
            token = pending_plan.set(pending)
            try:
                return self._run(action, session)
            finally:
                pending_plan.reset(token)

        turn.tool_rounds += 1
        if len(actions) == 1:
            results = [run(actions[0])]
        else:
            with ThreadPoolExecutor(max_workers=len(actions)) as pool:
                results = list(pool.map(run, actions))
        for action, (receipt, reused, error) in zip(actions, results, strict=True):
            turn.tool_calls.append(action)
            if error:
                turn.diagnostics.append(error)
                continue
            eid = f"E{len(turn.receipts)+1}"
            r = receipt.model_copy(update={"receipt_id": eid})
            turn.receipts.append(r)
            turn.execution_modes[eid] = r.execution_mode
            turn.reused.extend(k for k in reused if k not in turn.reused)
            if stage := STAGES.get(r.tool_name):
                if not r.reused and not r.params.get("overrides"):
                    session.upstream_cache.receipts[stage] = r
            if r.tool_name == SOLVE and (pid := r.result.get("plan_id")):
                _, plan = _folder(pending, session.project_id, pid)
                session.plan_registry[pid] = plan
                session.previous_plan_id, session.latest_plan_id = session.latest_plan_id, pid
                turn.plan_events.append(dict(plan_id=pid, previous_plan_id=session.previous_plan_id,
                                             invalidated=turn.invalidated, reused=reused))
        return dict(session=session, turn=turn)

    def verify_and_synthesize(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, req = state["session"], state["turn"], runtime.context
        if turn.intent == "identity":
            local = reply = ReplyV4(answer=self.client.identity())
        else:
            local = render_answer(session, req.meta, turn)
            reply = local if turn.intent == "delivery" else self.client.synthesize(session, req.meta, turn, local)
        if reply is not local and turn.receipts:
            reply.answer = local.answer + "\n\n**专业分析推断** " + reply.answer
            reply.claims.extend(local.claims)

        def verify(draft):
            return verify_answer(draft.answer, turn.receipts, draft.claims, active_plan_id=session.latest_plan_id,
                                 project_id=session.project_id, plan_registry=session.plan_registry,
                                 manager=req.pending if turn.plan_events else self.manager)

        check = verify(reply)
        if not check.ok and reply is not local:
            req.draft_rejections = tracing.rejection_codes(check.errors)
            turn.diagnostics.extend(check.errors)
            turn.llm_mode = "offline"
            reply, check = local, verify(local)
        if not check.ok:
            previous = self.store.get_session(turn.session_id)
            session = previous or self.load_context({"turn": turn}, runtime)["session"]
            turn.plan_events.clear()
            turn.answer = "本轮回执核验未通过，已保留原方案。请复核 " + "、".join(check.errors)
        else:
            if turn.plan_events:
                req.pending.publish()
            turn.answer, turn.claims = reply.answer, reply.claims
            if turn.intent == "delivery" or turn.plan_events and wants_report(turn.message):
                try:
                    turn.delivery = export_report(session, self.manager, req.output_dir)
                    status = f"已按 {session.project_id} 的 {session.latest_plan_id} 生成年度养护建议报告和六张台账。"
                except (ValueError, OSError) as exc:
                    status = str(exc)
                    turn.diagnostics.append(status)
                turn.answer = status if turn.intent == "delivery" else turn.answer + "\n\n" + status
        if req.forecast_repaired:
            check.warnings.append("已按本地规则校正预测参数，保留原查询范围。")
        turn.verification = check
        return dict(session=session, turn=turn)

    def persist_turn(self, state: GraphState, runtime: Runtime[Request]):
        session, turn = state["session"], state["turn"]
        answer = dict(role="assistant", content=turn.answer)
        if turn.intent == "chat" and turn.llm_mode == "live" and not turn.tool_calls and turn.verification.ok:
            answer["dialogue_model"] = self.client.settings["model"]
        session.messages.extend([dict(role="user", content=turn.message), answer])
        turn.latest_plan_id = session.latest_plan_id
        turn.latency_ms = (perf_counter()-runtime.context.started)*1000
        return dict(session=session, turn=turn, step=PlanStep())
