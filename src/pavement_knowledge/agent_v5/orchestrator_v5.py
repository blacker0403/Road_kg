"""One bounded LangGraph decision loop. Only verified candidates can become active plans."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, nullcontext, suppress
from dataclasses import dataclass
from inspect import signature
from pathlib import Path
import re
from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context

from . import decision_inputs
from .agentic_v5_3 import LIMITS, feedback as mission_feedback, loop as agentic
from .agentic_v5_3.candidate_store import CandidateCache
from .agentic_v5_3.schemas import DecisionMode, Resume
from .decision_loop_v1 import AUDIT, REVIEW, TOOLS as REVIEW_TOOLS, feedback, workflow
from .plan_ledgers import PendingPlan, _folder, pending_plan
from .planning_inputs import (ARCHIVE, FACTS, INSPECT, PREDICT, SCREEN, SEARCH, SOLVE, STAGES, YEARS, _leading_unit,
                              bind_call, call, condition_request, readiness_request, library_request, LIBRARY, LCCA, SMAA)
from .schemas import ProjectMetadata
from .engineering_state import Reply, EngineeringState, SolverCache, Verification, session_lock, thread_config
from .synthesis import render_answer
from . import tracing_v5 as tracing
from .capabilities_v5 import supplement, supported_identifiers, verification_view
from .config_v5 import CONFIG, DB_ROOT, EMPTY, WORKSPACE
from .llm_client_v5 import (TOOL_GUIDANCE, DeepSeekClientV5, LLMBudgetExceeded, LLMError, PrivacyError, interactive_ledger_path,
                            UnavailableTool, local_message, memory_summary, scoped_tool_contracts)
from .evidence_selector import clause_body, select_evidence
from .portfolio_v2.lookup import findings as catalogue_findings, topic as catalogue_topic
from .planner_v5 import (bind_actions, clarify, delivery_requested, direct, guard_decision, offline_decision,
                         plan_only, preview_actions, prior_leader, solver_arguments, split_dependencies, standalone_config)
from .repair_v5 import repair_draft
from .state_v5 import DialogueTurn, RankedSegment, SessionStateV5, SessionStoreV5, TurnDecisionV5, TurnV5
from .verifier_v5 import verify_answer
from .workspace_v5 import PLAN_TOKEN, CapabilityGateV5, ToolRegistryV5, WorkspaceManagerV5, export_report


class GraphState(TypedDict, total=False):
    session: SessionStateV5
    turn: TurnV5
    decision: TurnDecisionV5 | None
    finalized: bool


@dataclass
class Request:
    meta: ProjectMetadata
    pending: PendingPlan
    completion: ExitStack
    output_dir: Path
    started: float
    use_model: bool
    original: SessionStateV5 | None = None
    model_direct: bool = False
    capability_supplement: str | None = None
    solve_failed: bool = False
    tool_failed: bool = False
    invalid_receipt: bool = False
    deferred: TurnDecisionV5 | None = None
    raise_on_budget: bool = False
    decision_mode: DecisionMode | None = None
    expected_version: str | None = None
    skip_hitl_if_confirmed: bool = LIMITS["skip_hitl_if_confirmed"]
    resume: Resume | None = None


def _model_issue(turn, error, stage):
    """Only expose controlled reasons. Exceptions can include credentials or private payloads."""
    outcome = turn.llm_usage[-1]["outcome"] if turn.llm_usage else None
    turn.stop_reason = "model_failed" if stage == "planning" else "synthesis_failed"
    if turn.repair_attempts:
        turn.repair_outcome = "failed"
    if isinstance(error, UnavailableTool):
        turn.stop_reason = "unavailable_tool"
        turn.issue(stage, "unavailable_tool", "模型提出了未注册的工具，已拦截该操作。",
                   "请核对可用工具。工作台只提供辅助决策，不执行审批、签发或派工。")
    elif isinstance(error, LLMBudgetExceeded):
        turn.issue(stage, "budget_exhausted", "对话调用额度已用完。", "请检查调用额度，或自行切换到离线模式。")
    elif isinstance(error, PrivacyError):
        turn.issue(stage, "privacy_blocked", "敏感内容未提交给模型。", "请去掉原文、文件路径和联系方式后重试。")
    else:
        reasons = {"timeout": "模型请求超时。", "length": "模型回复达到长度上限。",
                   "transport_error": "与模型服务的连接失败。", "invalid_response": "模型没有返回可执行的有效结果。"}
        if outcome in reasons:
            turn.issue(stage, outcome, reasons[outcome], "请稍后重试，或将任务拆成几个问题。")
        elif re.fullmatch(r"http_\d{3}", outcome or ""):
            turn.issue(stage, outcome, f"模型服务返回 HTTP {outcome[-3:]}。", "请检查服务状态和调用权限后重试。")
        else:
            turn.issue(stage, "model_unavailable", "模型服务不可用。", "请检查对话配置和服务连接后重试。")


def _tool_summary(receipt):
    result = receipt.result
    if receipt.tool_name == SEARCH:
        return f"规范检索结果 {result['evidence_status']}。"
    if receipt.tool_name == SOLVE and result.get("plan_id"):
        return f"{result['plan_id']} 预算{result['budget_yuan']}元。支出{result['spend_yuan']}元。"
    if rows := result.get("rapid_decay"):
        first = rows[0]
        return f"预测首位 {first['segment_id']}。至 {first['target_year']} 年下降 {first['drop_points']:.2f} 分。"
    if rows := result.get("rankings"):
        return f"排序首位 {rows[0]['segment_id']}。期望名次 {rows[0]['expected_rank']:.2f}。"
    return receipt.summary


def _remember(session, turn, workflow):
    memory = session.memory
    if not turn.review_plan:
        session.proposed_review = None
    if (turn.review_goal and turn.verification.ok
            and any(r.tool_name == REVIEW for r in turn.receipts)):
        session.last_review = turn.review_goal
    if turn.final_source == "execution_failed":
        # Do not replace the last successful scope, topic or referents with an unsuccessful proposal.
        memory.append(DialogueTurn(user=memory_summary(turn.message), assistant="该请求未完成，不能引用为已取得的结果。",
                                   source=turn.final_source, confidence="degraded", profile=turn.profile))
        session.turn_count = turn.turn_idx
        return
    refs = memory.referents
    topic = turn.route_kind
    domain = {"identity": "capabilities", "capabilities": "capabilities",
              "plan_mode": "plan", "portfolio": "plan", "domain": "domain"}.get(topic)
    refs.last_topic = memory.active_topic
    memory.active_topic = "capabilities" if topic == "identity" else topic
    refs.pending_clarification = turn.answer if topic == "clarify" else None
    if turn.help_tool or "tools" in turn.capability_topics:
        refs.last_help_tool = turn.help_tool
    if domain:
        refs.last_mode_domain = domain
    confidence = "unverified"
    if turn.execution_issues or turn.final_source in ("local_fallback", "model_partial") or not turn.verification.ok:
        confidence = "degraded"
    elif turn.evidence_status in {"grounded", "relevant_verified"}:
        confidence = "verified"
    elif domain in ("capabilities", "plan") and turn.final_source == "local_direct":
        confidence = "configured"
    summary = turn.answer
    if workflow and turn.planned_steps and len(summary) > 300:
        summary = "建议顺序（未执行） " + " → ".join(step.tool for step in workflow)
    if "tools" in turn.capability_topics and refs.last_catalog and len(summary) > 600:
        summary = "已按当前项目列出工具及用途，清单顺序见 referents.last_catalog。"
    if turn.receipts and turn.verification.ok:
        # Only derived summaries, never observations, source text or the full tool response.
        summary = " ".join(_tool_summary(r) for r in turn.receipts)
        if turn.execution_issues:
            summary = "仅部分完成，已核对的回执为 " + summary
    memory.append(DialogueTurn(user=memory_summary(turn.message), assistant=memory_summary(summary),
                               source=turn.final_source, confidence=confidence, profile=turn.profile))
    session.turn_count = turn.turn_idx


def _local_findings(session, turn, meta):
    supported, lines = [], []
    for r in turn.receipts:
        if r.tool_name != SEARCH:
            if r.tool_name == ARCHIVE and r.result.get("envelope") and not r.result.get("comparison"):
                lines.append(f"[{r.receipt_id}] 交通增长情景为 {r.params['scenario']}。"
                             "降幅按起点 PCI 与目标年预测值之差排序。情景包络表示删失敏感性，与次年共形区间含义不同。")
            # The legacy caveat contains counts from uncertainty, not from the numeric result.
            # Keep the full, quantified disclosure in the original receipt and bind its scope here.
            if r.uncertainty.get("causal_availability"):
                note = f"[{r.receipt_id}] 部分结构资料生效时间未知，按观测年份截断不能证明资料当时已可用。"
                if r.uncertainty.get("undated_thickness_used"):
                    note += "预测使用了未定年厚度。"
                note += "受影响的单元数见回执中的资料时点统计。"
                r = r.model_copy(update={"uncertainty": r.uncertainty | {"causal_availability": note}})
            supported.append(r)
        elif r.result.get("catalogue"):
            lines.extend(f"[{r.receipt_id}] {note}" for note in catalogue_findings(r.result))
        elif r.result["evidence_status"] == "relevant_verified":
            for card in r.result["cards"][:3]:
                text, number = card["text"].strip(), card.get("clause_number") or ""
                if len(text) <= 125 and "|" not in text and "<" not in text:
                    note = clause_body(card)
                elif "|" in text or "<" in text:
                    note = "请按本地原文锚点核对表中适用条件与范围。"
                else:
                    note = "条文较长，请通过本地原文锚点核对完整条件与范围。"
                lines.append(f"[{r.receipt_id}] 《{card['standard']}》{number} {note}")
        else:
            lines.append("本次未找到主题、适用范围和审核状态均相符的条文，缺乏直接规范依据。")
    base = Reply(answer=" ")
    if supported:
        local_turn = turn.model_copy(update={"receipts": supported, "intent": "analysis", "diagnostics": []})
        base = render_answer(session.query_state(), meta, local_turn)
        lines.insert(0, base.answer)
    traced = {r.params.get("segment_id") for r in supported if r.tool_name == FACTS and "layer_counts" in r.result}
    sources = {"forecast": "预测降幅", "decision": "SMAA 养护优先级"}
    kinds = [sources[k] for k, ref in session.memory.referents.leaders.items() if ref.segment_id in traced]
    if kinds:
        lines.append(f"该单元在{'和'.join(kinds)}排序中居首。修补痕迹与养护标注不足以证明因果关系。")
    if turn.diagnostics:
        lines.extend(turn.diagnostics)
    base.answer = "\n\n".join(lines) or "未获得可核验的工程回执，请核对项目资料与分析范围。"
    return base


class AgentV5:
    def __init__(self, *, db_dir=None, projects_root=None, mode="offline", profile=None, ledger_path=None,
                 client=None, enable_tracing=False, trace_tags=(), candidate_cache=None):
        root = projects_root or (Path(db_dir)/"projects" if db_dir else WORKSPACE["projects_root"])
        self.manager = WorkspaceManagerV5(root)
        self.registry = ToolRegistryV5(root, task="dialogue")
        self.planning_registry = ToolRegistryV5(root, task="agentic_v5_3")
        self.gate = CapabilityGateV5(root)
        self.candidates = candidate_cache if candidate_cache is not None else CandidateCache()
        self.client = client or DeepSeekClientV5(mode=mode, profile=profile,
                                                  ledger_path=interactive_ledger_path(db_dir, ledger_path))
        self.store = SessionStoreV5(db_dir)
        self.store.recover_publication(self.manager)
        self.reports = (WORKSPACE["results"] if self.store.path.is_relative_to(DB_ROOT)
                        else self.store.path.parent)/"reports"
        self.tracer, self.trace_tags = None, trace_tags
        if enable_tracing:
            with suppress(Exception):
                self.tracer = tracing.open_tracer()

        graph = StateGraph(GraphState, context_schema=Request)
        for name in ("load_context", "decide_turn", "execute_tools", "synthesize_and_verify", "direct_finalize",
                     "agentic_decision", "persist_turn"):
            graph.add_node(name, tracing.trace_node(getattr(self, name)))
        graph.add_edge(START, "load_context")
        graph.add_edge("load_context", "decide_turn")
        graph.add_conditional_edges("decide_turn", self._next_node, ["execute_tools", "direct_finalize",
                                                                      "synthesize_and_verify", "agentic_decision"])
        graph.add_conditional_edges("execute_tools", lambda s: "decide_turn" if s["decision"].needs_followup
                                    else "synthesize_and_verify", ["decide_turn", "synthesize_and_verify"])
        for name in ("direct_finalize", "synthesize_and_verify", "agentic_decision"):
            graph.add_edge(name, "persist_turn")
        graph.add_edge("persist_turn", END)
        self.graph = graph.compile(checkpointer=self.store.saver)

    @staticmethod
    def _next_node(state):
        turn = state["turn"]
        if turn.route_kind == "agentic_v5_3" and turn.review_goal and not turn.review_plan:
            return "agentic_decision"
        if state["decision"].actions:
            return "execute_tools"
        return "synthesize_and_verify" if state["turn"].tool_rounds or state["turn"].receipts else "direct_finalize"

    def close(self):
        self.store.close()
        if self.tracer:
            with suppress(Exception):
                self.tracer["ls_client"].close(timeout=5)

    def create_session(self, project_id=EMPTY, session_id=None):
        meta = self.manager.get_project(project_id)
        return self.store.create_session(project_id, session_id, meta.data_version)

    def get_session(self, session_id):
        return self.store.get_session(session_id)

    def list_sessions(self):
        return self.store.list_sessions()

    def get_session_history(self, session_id):
        return self.store.get_session_history(session_id)

    def session_snapshot(self, session_id):
        """Read a pinned session, including one with no conversation checkpoint yet."""
        binding = self.store.binding(session_id)
        if not binding:
            raise KeyError("会话不存在。")
        project, version = binding
        meta = self.manager.get_project(project)
        session = self.get_session(session_id)
        if version != meta.data_version or session and (
                session.project_id != project or session.input_data_version != version):
            raise ValueError("会话和项目版本不一致，请新建会话。")
        session = session or self._new_state(session_id, meta)
        session.sync_parameters(meta)
        return session

    @staticmethod
    def _new_state(sid, meta):
        engine = EngineeringState(session_id=sid, project_id=meta.project_id, input_data_version=meta.data_version,
                                as_of_year=max(meta.years, default=None))
        engine.update_context({})
        state = SessionStateV5(engineering_state=engine)
        state.sync_parameters(meta)
        return state

    def solve_portfolio(self, project_id, edits, *, session_id=None):
        """Apply an explicit form submission without adding a synthetic chat turn."""
        lock = session_lock(self.store.path, session_id) if session_id else nullcontext()
        with lock, tracing_context(enabled=False), closing(PendingPlan()) as pending, ExitStack() as completion:
            meta = self.manager.get_project(project_id)
            original = self.session_snapshot(session_id) if session_id else self._new_state("", meta)
            if original.project_id != project_id or original.input_data_version != meta.data_version:
                raise ValueError("会话与项目或数据版本不匹配。")
            session = original.model_copy(deep=True)
            engine = session.activate_portfolio(meta)
            turn = TurnV5(session_id=engine.session_id, project_id=project_id, turn_idx=session.turn_count,
                          message="", intent="portfolio", route_kind="portfolio")
            turn.invalidated = engine.update_context(edits)
            if engine.as_of_year != max(meta.years, default=None):
                raise ValueError("试排只支持项目当前年，请先切换起报年份。")
            session.invalidate_leaders(original.query_state(), engine)
            action = bind_call(call(SOLVE), engine, self.registry)
            receipt, reused = self._run(action, engine, pending)
            req = Request(meta, pending, completion, self.reports, perf_counter(), False, original=original)
            self._collect(session, turn, req, action, receipt, reused)
            self.synthesize_and_verify({"session": session, "turn": turn}, Runtime(context=req))
            if not turn.verification.ok or bool(pending.path) != bool(turn.plan_events):
                raise ValueError("试排回执未通过核验，原方案和约束保持不变。")
            if turn.plan_events:
                if session_id:
                    session.memory.referents.last_topic = session.memory.active_topic
                    session.memory.referents.last_mode_domain = "plan"
                    session.memory.referents.pending_clarification = None
                    session.memory.active_topic = "portfolio"
                    completion.enter_context(self.store.publish(self.manager, pending, session_id))
                    self.graph.update_state(thread_config(session_id), {"session": session, "finalized": True},
                                            as_node="persist_turn")
                else:
                    pending.publish()
            return receipt

    def export_report(self, session_id, output_dir):
        with session_lock(self.store.path, session_id):
            session = self.session_snapshot(session_id)
            return export_report(session.engineering_state, self.manager, output_dir)

    def resume_hitl(self, session_id, body: Resume, *, raise_on_budget=False):
        with session_lock(self.store.path, session_id):
            session = self.session_snapshot(session_id)
            meta = self.manager.get_project(session.project_id)
            cp = agentic.validate_resume(session, meta, body)
            if body.choice in ("adopt", "preview"):
                raise ValueError("请从候选预览入口打开项目库。")
            message = {"confirm_parameters": "保存参数后继续规划", "continue": "继续当前规划",
                       "hold_spending": "按原支出封顶再算一版", "exclude_treatment": "排除选定工法再算一版",
                       "solve_constrained_variant": "按指定约束再算一版"}[body.choice]
            if cp.kind == "confirm_parameters" and not (self.manager.project_dir(meta.project_id) / "parameters.json").is_file():
                raise ValueError("请先保存项目参数。")
            return self.chat(message, session_id=session_id, expected_version=body.expected_version,
                             raise_on_budget=raise_on_budget, resume=body)

    def chat(self, message, *, session_id=None, project_id=None, export_dir=None, raise_on_budget=False,
             review_goal=None, expected_version=None, decision_mode: DecisionMode | None = None,
             skip_hitl_if_confirmed=LIMITS["skip_hitl_if_confirmed"], resume=None):
        if not isinstance(message, str) or not message.strip():
            raise ValueError("请输入问题。")
        project = project_id or (self.store.project_id(session_id) if session_id else None) or EMPTY
        meta = self.manager.get_project(project)
        if expected_version is not None and expected_version != meta.parameter_version:
            raise ValueError("项目参数版本已更新，请刷新后核对。")
        if review_goal is not None:
            if meta.data_source != "project_parquet" or meta.parameter_version != expected_version:
                raise ValueError("当前项目或参数已更新，请重新打开自主决策。")
            if review_goal.route_id and review_goal.route_id not in meta.history_coverage.get("current_routes",meta.route_ids):
                raise ValueError("本次选择的路线在当前项目起报年没有记录。")
            if not (plan_only(message) or readiness_request(message)):
                message = review_goal.describe()
        sid = self.store.create_session(project, session_id, meta.data_version)
        turn = TurnV5(session_id=sid, project_id=project, turn_idx=1, message=message, profile=self.client.profile,
                      review_goal=review_goal)
        with session_lock(self.store.path, sid), tracing_context(enabled=False), closing(PendingPlan()) as pending:
            with tracing.trace_turn(self.tracer, sid, self.trace_tags) as metrics:
                with ExitStack() as completion:
                    req = Request(meta, pending, completion, Path(export_dir or self.reports),
                                  perf_counter(), self.client.mode == "live", raise_on_budget=raise_on_budget,
                                  decision_mode=decision_mode, expected_version=expected_version,
                                  skip_hitl_if_confirmed=skip_hitl_if_confirmed, resume=resume)
                    result = self.graph.invoke({"turn": turn, "finalized": False}, thread_config(sid),
                                               context=req, durability="exit")
                turn = result["turn"]
                if (turn.verification.ok and not turn.execution_issues and not req.solve_failed and not req.tool_failed
                        and (turn.route_kind == "delivery" or turn.plan_events)
                        and delivery_requested(turn.message, solved=bool(turn.plan_events))):
                    self._deliver(turn, req.output_dir)
                metrics.update(tracing.turn_metrics(turn))
        return turn

    def _deliver(self, turn, output_dir):
        """Publish only from a completed checkpoint, while still holding the session lock."""
        session = self.session_snapshot(turn.session_id)
        if (session.turn_count, session.latest_plan_id) != (turn.turn_idx, turn.latest_plan_id):
            raise ValueError("导出请求与已提交的会话不一致。")
        try:
            turn.delivery = export_report(session.engineering_state, self.manager, output_dir)
            status = f"已按 {session.latest_plan_id} 生成年度养护建议报告及六张台账。"
        except (ValueError, OSError):
            status = "当前没有可安全导出的完整方案，请核对版本与台账。"
            turn.stop_reason = "export_failed"
            turn.issue("delivery", "export_failed", status, "请先确认活动方案及其台账完整，再重新导出。")
        turn.answer = turn.answer + "\n" + status if turn.receipts else status
        if not turn.receipts:
            last = session.memory.dialogue_window[-1]
            if turn.direct_answer_outcome == "preserved" and turn.delivery:
                turn.direct_answer_outcome, turn.direct_answer_reason = "overridden", "delivery_result"
                turn.draft_status = turn.final_source = last.source = "local_direct"
            last.assistant = memory_summary(turn.answer)
        if turn.execution_issues:
            turn.incomplete(partial=bool(turn.receipts))
            last = session.memory.dialogue_window[-1]
            last.source, last.confidence = turn.final_source, "degraded"
        self.graph.update_state(thread_config(turn.session_id), dict(session=session, turn=turn, finalized=True),
                                as_node="persist_turn")

    def load_context(self, state: GraphState, runtime: Runtime[Request]):
        turn, req = state["turn"], runtime.context
        session = state.get("session")
        if session is None:
            session = self._new_state(turn.session_id, req.meta)
        if (session.session_id, session.project_id, session.input_data_version) != (
                turn.session_id, turn.project_id, req.meta.data_version):
            raise ValueError("会话和项目版本不一致，请新建会话。")
        session.sync_parameters(req.meta)
        req.original = session
        turn.turn_idx = session.turn_count + 1
        try:
            turn.message = local_message(turn.message, req.meta, self.manager)
        except PrivacyError:
            turn.message = "（原始资料仅在本地处理）"
            req.use_model = False
            turn.stop_reason = "privacy_blocked"
            turn.diagnostics.append("本轮未发送给外部模型，也未将原文加入对话记忆。")
        return dict(session=session.model_copy(deep=True), turn=turn, decision=None)

    def _decide(self, session, turn, req):
        if req.deferred:
            decision, req.deferred = req.deferred, None
            if not any(_leading_unit(r) for r in turn.receipts):
                turn.stop_reason = "missing_dependency"
                turn.issue("binding", "missing_dependency", "前一步未返回可追溯的首位单元，后续查询未执行。",
                           "请指定路线或单元后查询。", tool=FACTS)
                return direct("analysis", "未找到可追溯的排序单元。")
            return decision
        if turn.stop_reason == "privacy_blocked":
            if req.meta.data_source == "project_parquet":
                return clarify("已导入的检测表可以直接查询。请用简短问题，例如“评价当前项目的路况”。"
                               "报告、图片和长段原文可从“地区资料”添加。")
            return clarify("请用“导入地区数据”添加检测表。问题中无需粘贴原始数据、文件路径或联系方式。")
        if not turn.tool_rounds and standalone_config(turn.message):
            turn.capability_topics = turn.local_fact_topics = ["identity"]
            return direct("identity", self.client.identity_reply())
        if req.meta.data_source == "project_parquet" and (turn.review_goal or not turn.tool_rounds):
            if req.resume:
                turn.review_goal = session.v5_3_mission.goal
                return direct("agentic_v5_3", "按已核对的任务继续。")
            if not turn.tool_rounds and readiness_request(turn.message):
                req.use_model = False
                turn.review_goal = None
                return offline_decision(session, req.meta, turn, self.manager, self.registry)
            preview = plan_only(turn.message)
            if (not preview and not turn.review_goal and req.decision_mode != "decision_loop_v1"
                    and session.memory.active_topic == "agentic_v5_3" and session.v5_3_mission
                    and (topic := workflow.followup(turn.message))):
                req.use_model = False
                turn.review_goal, turn.review_focus = session.v5_3_mission.goal, topic
                return direct("agentic_v5_3", "回查当前任务的核验依据。")
            if (not turn.review_goal and session.last_review and session.memory.active_topic == "decision_review"
                    and (topic := workflow.followup(turn.message)) and (past := self.store.last_review(turn.session_id))):
                req.use_model = False
                if any(r.applicable_scope["parameter_version"] != req.meta.parameter_version for r in past.receipts):
                    return direct("decision_review", "项目参数已更新。请回复“按上次目标复算”，再比较补录前后的结果。")
                if topic == "models" and not any(r.tool_name == AUDIT for r in past.receipts):
                    return direct("decision_review", "可配对的历史不足，本轮沿用指定或项目默认模型，没有可独立回看的误差。")
                feedback.recall(turn, past, topic)
                return direct("decision_review", "已读取上次核验结果。")
            kind = workflow.request_kind(session, turn.message)
            legacy = req.decision_mode == "decision_loop_v1" or (
                not req.decision_mode and not session.v5_3_mission and kind == "resume")
            if not legacy and not turn.review_goal and not kind and agentic.planning_request(turn.message, preview):
                try:
                    turn.review_goal = workflow.resolve(session, req.meta, turn.message, self.manager, "new")
                except ValueError:
                    return clarify("请核对当前项目、规划期、目标或投资额。")
            decision = workflow.decide(session, req.meta, turn, self.manager, preview)
            if decision:
                if not legacy and not preview and turn.review_goal and decision.actions and not turn.tool_rounds:
                    return direct("agentic_v5_3", "已绑定地区规划任务。")
                req.use_model = False
                return decision
        if not turn.tool_rounds and req.meta.data_source == "project_parquet" and library_request(turn.message):
            req.use_model = False
            return offline_decision(session, req.meta, turn, self.manager, self.registry)
        if reference := prior_leader(session, turn):
            return reference
        if not turn.tool_rounds and catalogue_topic(turn.message):
            req.use_model = False
            return TurnDecisionV5(action_kind="execute_tools", route_kind="domain",
                                  actions=[call(SEARCH,query=turn.message)])
        if not turn.tool_rounds and req.meta.data_source == "project_parquet":
            # Full-scope statistics and project-only multi-year paths have an exact
            # local computation. Do not ask a chat model to guess a missing road.
            text = turn.message.upper()
            if condition_request(text) or YEARS.search(text):
                local = offline_decision(session, req.meta, turn, self.manager, self.registry)
                if (any(a.params.get("assessment") or a.tool == PREDICT for a in local.actions)
                        and all(a.tool in (FACTS, PREDICT, SCREEN) for a in local.actions)):
                    req.use_model = False
                    return local
        if req.use_model:
            try:
                proposal = self.client.decide_turn(session, req.meta, turn, self.registry)
                decision, req.capability_supplement = guard_decision(proposal, session, turn, req.meta, self.registry)
                if not turn.tool_rounds and req.meta.data_source == "project_parquet" and decision.actions:
                    suggested = workflow.propose(session, req.meta, turn, self.manager, decision)
                    if suggested:
                        req.use_model = False
                        return suggested
                req.model_direct = decision is proposal and not proposal.actions
                return decision
            except LLMError as exc:
                if req.raise_on_budget and isinstance(exc, LLMBudgetExceeded):
                    raise
                _model_issue(turn, exc, "planning")
                return clarify("本轮任务规划未完成。原因和重试建议见“证据与声明”。")
        return offline_decision(session, req.meta, turn, self.manager, self.registry)

    def decide_turn(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, req = state["session"], state["turn"], runtime.context
        previous = session.model_copy(deep=True) if turn.tool_rounds else req.original
        invalidated = turn.invalidated.copy()
        try:
            deferred = req.deferred is not None
            decision = self._decide(session, turn, req)
            if decision.actions and plan_only(turn.message):
                decision = preview_actions(decision, session, turn, req.meta, self.registry)
            if decision.actions:
                decision, req.deferred = split_dependencies(decision, turn)
                decision = bind_actions(decision, session, req.meta, turn, self.registry, self.gate, self.manager,
                                        deferred=deferred)
                if not decision.actions and "incomplete_inputs" in turn.proposal_vs_actual_diff:
                    session = previous.model_copy(deep=True)
                    turn.invalidated = invalidated
                    turn.stop_reason = "missing_inputs"
                    decision = clarify("".join(turn.diagnostics))
                elif not decision.actions:
                    turn.stop_reason = "duplicate_call"
                    turn.issue("binding", "duplicate_call", "后续步骤重复了本轮已执行的调用，已停止重复执行。",
                               "如需继续，请指定新的范围或查询目标。")
        except (ValueError, TypeError):
            # Roll back just this binding attempt, retaining earlier verified dependencies.
            session = previous if turn.tool_rounds else previous.model_copy(deep=True)
            turn.invalidated = invalidated
            unavailable = any(i.code == "unavailable_tool" for i in turn.execution_issues)
            turn.stop_reason = "unavailable_tool" if unavailable else "invalid_parameters"
            turn.proposal_vs_actual_diff.append(turn.stop_reason)
            if not unavailable:
                turn.issue("binding", "invalid_parameters", "工具参数与可用字段、项目范围或已确认的约束不符。",
                           "请核对路线、单元、年份或试排条件。")
            turn.diagnostics.append(turn.execution_issues[-1].message)
            decision = clarify("请核对当前项目的路线、单元或试排条件后再指定任务。")
        if not turn.tool_rounds:
            turn.intent = turn.route_kind = "clarify" if decision.action_kind == "clarify" else decision.route_kind
            if any(a.tool == SOLVE for a in decision.actions):
                turn.intent = turn.route_kind = "portfolio"
        return dict(session=session, turn=turn, decision=decision)

    def agentic_decision(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, req = state["session"], state["turn"], runtime.context
        try:
            if turn.review_focus:
                mission_feedback.recall(self, session, turn, req.meta)
            else:
                agentic.run(self, session, turn, req)
            return dict(session=session, turn=turn)
        except LLMError as exc:
            if req.raise_on_budget and isinstance(exc, LLMBudgetExceeded):
                raise
            _model_issue(turn, exc, "planning")
        except (ValueError, KeyError, TypeError, OSError, ArithmeticError, RuntimeError):
            if self.manager.get_project(turn.project_id).parameter_version != req.meta.parameter_version:
                raise ValueError("分析期间参数已更新，请按新版本重新规划。") from None
            turn.stop_reason = "verification_failed" if not turn.verification.ok else "invalid_parameters"
            turn.issue("verification", turn.stop_reason, "本步操作、数据版本或推荐依据未通过核对。",
                       "请核对任务范围、候选与回执后重新分析。")
        if turn.thinking_trace and turn.thinking_trace[-1].status == "running":
            step = turn.thinking_trace[-1]
            step.status = "failed"
            if len(step.tool_calls) > len(step.receipt_ids):
                step.record(None)
        turn.answer = "本轮规划未完成，已保留原项目与上轮候选。请查看证据与声明。"
        turn.incomplete(partial=bool(turn.receipts))
        turn.verification = Verification(ok=False, errors=[turn.stop_reason])
        return dict(session=req.original.model_copy(deep=True), turn=turn)

    def _run(self, action, engine, pending):
        name, params = action.tool, action.params
        stage = STAGES.get(name)
        cached = engine.upstream_cache.receipts.get(stage)
        fresh = (params.get("assessment") or params.get("readiness")
                 or name == PREDICT and params.get("horizon_years", 1) > 1)
        if cached and cached.tool_name == name and not fresh:
            bound = signature(self.registry.tools[name]).bind(**params)
            bound.apply_defaults()
            bound.arguments.pop("projects_root", None)
            if cached.params == bound.arguments:
                return cached.model_copy(update=dict(reused=True, cached_reuse=True, execution_mode="archived_query",
                                         source_execution_mode=cached.execution_mode, elapsed_ms=0.)), [stage]
        if name != SOLVE:
            return self.registry.execute(name, params), []
        params = solver_arguments(action, engine, self.registry)
        # Recompute stage keys from the exact call, independent of transient query
        # scope, forecast horizon and any cache created by an earlier implementation.
        inputs = EngineeringState(session_id=engine.session_id, project_id=engine.project_id,
                                input_data_version=engine.input_data_version, as_of_year=engine.as_of_year)
        inputs.update_context({k: v for k, v in params.items() if k != "project_id"})
        cache = SolverCache(self.store, inputs) if engine.session_id else None
        if cache:
            # Pre-fix frame keys did not prove which scope was actually solved.
            version = self.manager.get_project(engine.project_id).parameter_version
            cache.keys = {stage: "v5:bound:" + version + ":" + key for stage, key in cache.keys.items()}
        ptoken = pending_plan.set(pending)
        ctoken = decision_inputs.solver_cache.set(cache)
        try:
            return self.registry.execute(name, params), cache.reused if cache else []
        finally:
            decision_inputs.solver_cache.reset(ctoken)
            pending_plan.reset(ptoken)

    def _collect(self, session, turn, req, action, receipt, reused):
        engine = session.query_state()
        if receipt is None:
            req.tool_failed = True
            req.solve_failed |= action.tool == SOLVE
            turn.issue("execution", "tool_failed", "工具执行异常或未返回回执。", "请检查数据和范围后重试。", tool=action.tool)
            turn.stop_reason = "tool_failed"
            turn.proposal_vs_actual_diff.append("tool_failed")
            return
        eid = f"E{len(turn.receipts)+1}"
        r = receipt.model_copy(update={"receipt_id": eid})
        if r.tool_name == SEARCH and r.params.get("query") != turn.message and r.evidence_refs:
            # The model may refine a search but cannot substitute a different subject.
            selected = select_evidence(turn.message, r.result)
            r = r.model_copy(update=dict(result=selected, evidence_refs=selected["verified_anchors"],
                                         summary=f"符合原问题的条文共 {len(selected['cards'])} 条。"))
        turn.receipts.append(r)
        turn.execution_modes[eid] = r.execution_mode
        if (r.tool_name != action.tool or r.project_id != engine.project_id
                or any(r.params.get(k) != v for k, v in action.params.items())
                or r.applicable_scope.get("parameter_version", req.meta.parameter_version) != req.meta.parameter_version
                or r.tool_name != SEARCH and r.input_data_version != engine.input_data_version):
            req.invalid_receipt = True
            return
        turn.reused.extend(k for k in reused if k not in turn.reused)
        if (stage := STAGES.get(r.tool_name)) and not r.reused and not r.params.get("overrides"):
            engine.upstream_cache.receipts[stage] = r
        if r.tool_name == REVIEW and session.last_review and (past := self.store.last_review(turn.session_id)):
            if pair := feedback.previous_turn(past, r.result):
                r.result["previous_review"] = pair
                r.upstream_dependencies.append("verified_review:" + pair["source_digest"])
        refs = session.memory.referents
        if r.tool_name == LIBRARY and r.result.get("issue"):
            reason = r.result["solver_status"]
            if r.result.get("limitations"):
                reason += "。" + r.result["limitations"][0]
            turn.issue("execution", r.result["issue"], reason,
                       "请核对建库字段、项目预算、优化目标和工法参数。需求明细已保留。", tool=LIBRARY)
            turn.stop_reason = r.result["issue"]
        if r.tool_name in (SMAA, LCCA) and r.result.get("solver_status") in ("missing_inputs", "skipped_empty_pool"):
            turn.issue("execution", r.result["solver_status"],
                       "缺少计算所需字段。" if r.missing_fields else "当前范围没有符合筛查条件的候选单元，未执行排序。",
                       "请核对建库条件、范围和筛查阈值。", tool=r.tool_name)
            turn.stop_reason = r.result["solver_status"]
        if r.result.get("model_source") == "regional_history":
            turn.issue("execution", "missing_inputs", r.result["projection_note"],
                       "请补充可配对的年度检测记录，再进行多年预测。", tool=r.tool_name)
            turn.stop_reason = "missing_inputs"
        refs.last_tool = r.tool_name
        if r.tool_name != SEARCH:
            refs.last_route_ids = engine.route_ids
        for key, kind in (("rapid_decay", "forecast"), ("rankings", "decision")):
            if key not in r.result:
                continue
            if rows := r.result[key]:
                row = rows[0]
                sid = row["segment_id"]
                route = self.manager.segment_routes(engine.project_id)[sid]
                if (row.get("route_id", route) != route or engine.route_ids and route not in engine.route_ids
                        or engine.segment_ids and sid not in engine.segment_ids):
                    req.invalid_receipt = True
                    return
                refs.leaders[kind] = RankedSegment(segment_id=sid, route_id=route, receipt_id=eid,
                                                   tool_name=r.tool_name, turn_idx=turn.turn_idx,
                                                   as_of_year=engine.as_of_year)
            else:
                refs.leaders.pop(kind, None)
        refs.sync_leader()
        if r.tool_name == SOLVE:
            pid = r.result.get("plan_id")
            if not pid:
                req.solve_failed = True
                req.tool_failed |= bool(r.missing_fields)
                missing = r.result.get("solver_status") == "missing_inputs"
                turn.issue("execution", "missing_inputs" if missing else "solve_failed",
                           "缺少必要输入，尚未判断可行性。" if missing else "求解没有生成可用的新方案。",
                           "请核对回执中的缺项或调整预算和约束。", tool=SOLVE)
                return r
            if not req.pending.path or req.pending.path.name != pid:
                req.invalid_receipt = True
                return
            _, plan = _folder(req.pending, engine.project_id, pid)
            if plan.input_data_version != engine.input_data_version:
                req.invalid_receipt = True
                return
            engine.plan_registry[pid] = plan
            engine.previous_plan_id, engine.latest_plan_id = engine.latest_plan_id, pid
            turn.plan_events.append(dict(plan_id=pid, previous_plan_id=engine.previous_plan_id,
                                         invalidated=turn.invalidated, reused=reused))
        return r

    def execute_tools(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, decision, req = state["session"], state["turn"], state["decision"], runtime.context
        req.tool_failed = False
        parent = tracing.current.get()

        def execute(action):
            with tracing.span(action.tool, "tool", parent=parent) as metrics:
                try:
                    receipt, reused = self._run(action, session.query_state(), req.pending)
                    if receipt is None:
                        metrics["outcome"] = "tool_failed"
                        return None, []
                    metrics.update(execution_mode=receipt.execution_mode, cached=receipt.cached_reuse)
                    return receipt, reused
                except (ValueError, RuntimeError, TypeError, OSError, LookupError, ArithmeticError, AttributeError):
                    metrics["outcome"] = "tool_failed"
                    return None, []

        actions = decision.actions
        step = agentic.start_batch(turn, actions)
        turn.tool_rounds += 1
        turn.execution_batches.append([a.tool for a in actions])
        if len(actions) == 1:
            results = [execute(actions[0])]
        else:
            with ThreadPoolExecutor(max_workers=len(actions)) as pool:
                results = list(pool.map(execute, actions))
        for action, (receipt, reused) in zip(actions, results, strict=True):
            turn.tool_calls.append(action)
            try:
                bound = self._collect(session, turn, req, action, receipt, reused)
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                req.invalid_receipt = True
                bound = None
            step.record(bound)
        agentic.lightweight(turn)
        follow = decision.needs_followup and not (req.invalid_receipt or req.tool_failed or req.solve_failed)
        # A staged solve is private until verification and publication. No further planner
        # can consume it or authorize a second solve. Preserve already bound dependencies.
        if follow and turn.plan_events and req.deferred is None:
            turn.proposal_vs_actual_diff.append("followup_blocked")
            follow = False
        if follow and turn.tool_rounds >= CONFIG["max_tool_rounds"]:
            turn.stop_reason, follow = "max_tool_rounds", False
            turn.issue("planning", "max_tool_rounds", "已到本轮工具调用上限，后续步骤未执行。", "请分开询问剩余任务。")
        return dict(session=session, turn=turn, decision=decision.model_copy(update={"needs_followup": follow}))

    def direct_finalize(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, decision, req = state["session"], state["turn"], state["decision"], runtime.context
        answer = decision.direct_answer or decision.clarify_question
        if turn.execution_issues:
            turn.incomplete()
            turn.answer = answer
            turn.stop_reason = turn.stop_reason or turn.execution_issues[0].code
            turn.verification = Verification(ok=False, errors=[turn.stop_reason])
            return dict(turn=turn, session=req.original.model_copy(deep=True))
        if req.model_direct:
            turn.llm_mode, turn.draft_status, turn.final_source = "live", "accepted_raw", "model_raw"
            if decision.direct_answer:
                turn.direct_answer_outcome = "preserved"
        if turn.route_kind == "delivery" and not delivery_requested(turn.message):
            turn.route_kind = "clarify"
            answer = "你要导出哪个已核验的年度方案？"
            if req.model_direct:
                turn.direct_answer_outcome, turn.direct_answer_reason = "overridden", "delivery_guard"
                turn.draft_status, turn.final_source = "local_direct", "local_direct"
        # Reading an earlier snapshot's mode never makes it active for subsequent calculations.
        pid = session.latest_plan_id
        if turn.route_kind == "plan_mode" and not req.model_direct and (version := PLAN_TOKEN.search(answer)):
            pid = version[0]

        def verify_direct(text):
            view = verification_view(text, turn, session.memory, self.registry) if req.model_direct else text
            check = verify_answer(view, active_plan_id=pid, plan_registry=session.plan_registry,
                                  model_direct=req.model_direct)
            if req.model_direct and (turn.route_kind == "capabilities" or turn.planned_steps) and not supported_identifiers(
                    text, session, turn, self.registry, req.meta):
                return Verification(ok=False, errors=[*check.errors, "unsupported_capability"])
            return check

        if decision.workflow:
            # Tool identities and order were checked separately. Validate each user-facing
            # field before composing them, so one unsupported detail cannot erase the plan.
            def checked(text, default=""):
                result = verify_direct(text)
                if result.ok:
                    return text
                turn.draft_rejections = tracing.rejection_codes([*turn.draft_rejections, *result.errors])
                return default

            lines = [checked(answer), "**建议步骤（本轮未执行）**"]
            for i, step in enumerate(decision.workflow, 1):
                purpose = checked(step.purpose, TOOL_GUIDANCE[step.tool])
                lines.append(f"{i}. {purpose}（{step.tool}）")
            answer = "\n".join(lines).strip()
            if turn.draft_rejections:
                turn.repair_outcome, turn.draft_status, turn.final_source = "partial", "partial_degraded", "model_partial"
                turn.direct_answer_outcome, turn.direct_answer_reason = "partial", "verification_failed"
        check = verify_direct(answer)
        if (not check.ok and req.model_direct and CONFIG["max_repair_attempts"]
                and {"usage", "parameters"}.intersection(turn.capability_topics)
                and "unbound_quantity" in check.errors
                and set(check.errors) <= {"unbound_quantity", "unsupported_capability"}):
            turn.draft_rejections = tracing.rejection_codes(check.errors)
            _, tools = scoped_tool_contracts(self.registry, session, req.meta, turn)
            if turn.help_tool:
                tools = {turn.help_tool: tools[turn.help_tool]}
            try:
                turn.repair_attempts = 1
                revised = self.client.repair_direct(turn, tools)
                check = verify_direct(revised)
                if check.ok:
                    answer = revised
                    turn.repair_outcome, turn.draft_status, turn.final_source = "llm", "accepted_llm_repair", "model_repaired"
                    turn.direct_answer_outcome, turn.direct_answer_reason = "repaired", "verification_failed"
            except LLMError as exc:
                if req.raise_on_budget and isinstance(exc, LLMBudgetExceeded):
                    raise
                _model_issue(turn, exc, "verification")
        # Preserve independent discussion sentences only. Parameter help, plan
        # versions and citations keep their dedicated checks and repair paths.
        if (req.model_direct and decision.direct_answer and not decision.workflow and not turn.capability_topics
                and turn.route_kind in {"discussion", "writing", "chat"} and check.errors == ["unbound_quantity"]):
            parts = re.split(r"(?<=[。！？])\s*|\n+", answer)
            kept = [part for part in parts if part.strip() and verify_direct(part).ok]
            if kept:
                turn.draft_rejections = tracing.rejection_codes(check.errors)
                answer = "\n".join([*kept, "缺少工程回执的数值已略去。"])
                check = verify_direct(answer)
                turn.repair_outcome, turn.draft_status, turn.final_source = "partial", "partial_degraded", "model_partial"
                turn.direct_answer_outcome, turn.direct_answer_reason = "partial", "verification_failed"
        # Verify model prose independently. A trusted catalog cannot authorize an engineering number.
        if check.ok and req.capability_supplement:
            answer = supplement(answer, req.capability_supplement, turn, session.memory)
            if answer != decision.direct_answer and not turn.repair_attempts:
                turn.final_source = "model_augmented"
                turn.direct_answer_outcome, turn.direct_answer_reason = "supplemented", "runtime_facts"
            check = verify_answer(answer, active_plan_id=pid, plan_registry=session.plan_registry)
        if not check.ok:
            turn.draft_rejections = tracing.rejection_codes([*turn.draft_rejections, *check.errors])
            turn.stop_reason = "verification_failed"
            turn.issue("verification", "verification_failed", "回答包含无法核实的数值、引用或工具说明，已拦截。",
                       "请指定要核查的数据范围，或分开查询工具参数。")
            if req.model_direct and decision.direct_answer:
                turn.direct_answer_outcome, turn.direct_answer_reason = "rejected", "verification_failed"
            if turn.route_kind == "delivery":
                turn.route_kind = "clarify"
            if req.capability_supplement and verify_answer(req.capability_supplement).ok:
                # The explicitly requested registry information is an independent, verified result.
                answer = "模型说明未通过核验。以下仅列出本次查询已核对的配置或工具参数。\n" + req.capability_supplement
                check = verify_answer(answer)
                turn.incomplete(partial=True)
            else:
                answer = "本轮回答未通过核验。原因和下一步见“证据与声明”。"
                turn.incomplete()
                session = req.original.model_copy(deep=True)
        elif turn.final_source == "model_partial":
            turn.issue("verification", "partial_verification", "已移除不能核实的内容。", "请补充依据后单独核查缺失部分。")
        turn.answer, turn.verification = answer, check
        turn.stop_reason = turn.stop_reason or decision.action_kind
        return dict(turn=turn, session=session)

    def synthesize_and_verify(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, req = state["session"], state["turn"], runtime.context
        if not turn.receipts and not req.invalid_receipt:
            turn.stop_reason = turn.stop_reason or "tool_failed"
            turn.incomplete()
            turn.answer = "本轮工具执行未完成，没有可核验的结果。请查看“证据与声明”。"
            turn.verification = Verification(ok=False, errors=[turn.stop_reason])
            turn.invalidated.clear()
            turn.plan_events.clear()
            return dict(session=req.original.model_copy(deep=True), turn=turn)
        searches = [r.result.get("evidence_status") for r in turn.receipts if r.tool_name == SEARCH]
        turn.evidence_status = (searches[0] if searches else "grounded" if turn.receipts else "no_evidence")
        if searches and turn.evidence_status != "relevant_verified":
            turn.stop_reason = "insufficient_evidence"
            turn.proposal_vs_actual_diff.append("evidence_rejected")
        turn.stop_reason = turn.stop_reason or ("sufficient_evidence" if turn.receipts else "tool_failed")

        # A read-only ledger lookup may target one named, registered snapshot.
        # Checking that snapshot never changes the active plan for edits or exports.
        pid = session.latest_plan_id
        versions = PLAN_TOKEN.findall(turn.message)
        if len(versions) == 1 and turn.receipts:
            requested = versions[0].lower()
            if requested in session.plan_registry and all(
                    r.tool_name == INSPECT and r.params["plan_id"] == requested for r in turn.receipts):
                pid = requested

        def verify(answer, claims):
            return verify_answer(answer, turn.receipts, claims, active_plan_id=pid,
                                 project_id=session.project_id, input_data_version=session.input_data_version,
                                 plan_registry=session.plan_registry, manager=req.pending if turn.plan_events else self.manager)

        try:
            if req.invalid_receipt:
                raise ValueError("invalid_receipt")
            reply = _local_findings(session, turn, req.meta)
            check = verify(reply.answer, reply.claims)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            check = Verification(ok=False, errors=["invalid_receipt"])
        # The external projection omits clause text, forecast envelopes and interval bounds.
        # Render a standalone lookup from the complete local receipt. Keep cross-tool synthesis.
        archive_lookup = (len(turn.receipts) == 1 and turn.receipts[0].tool_name == ARCHIVE
                          and turn.receipts[0].result.get("envelope") and not turn.receipts[0].result.get("v3_2_preview"))
        project_analysis = any(r.params.get("assessment") or r.params.get("readiness") or r.tool_name in (LIBRARY,*REVIEW_TOOLS)
                               or r.result.get("model_source") in ("regional_markov", "regional_curves")
                               for r in turn.receipts)
        if (check.ok and req.use_model and not turn.execution_issues and not archive_lookup and not project_analysis
                and len(searches) < len(turn.receipts)
                and turn.evidence_status in {"grounded", "relevant_verified"}):
            try:
                draft = self.client.synthesize(session, req.meta, turn)
                result = repair_draft(turn, draft, reply, verify, self.client, raise_on_budget=req.raise_on_budget)
                if result:
                    reply, check = result
                    turn.llm_mode = "live"
                    if turn.final_source == "model_partial":
                        turn.issue("verification", "partial_verification", "已移除无法由回执支持的内容。", "请单独核查待补部分。")
                else:
                    turn.stop_reason = "verification_failed"
                    turn.issue("verification", "verification_failed", "模型的综合分析未通过回执核验，已拦截。",
                               "请查看本轮已核验的工具结果，或缩小问题范围再试。")
            except LLMError as exc:
                if req.raise_on_budget and isinstance(exc, LLMBudgetExceeded):
                    raise
                _model_issue(turn, exc, "synthesis")
            if turn.execution_issues and turn.final_source != "model_partial":
                # The receipts passed their independent checks. Do not replace a failed synthesis
                # with the deterministic rendering used to validate those receipts.
                reply = Reply(answer="工具已返回结果，但综合回答未完成。已核验的回执和原因见“证据与声明”。")
        if not check.ok:
            turn.answer = "本轮工程回执未通过核验，已保留原方案和约束。"
            turn.draft_rejections = tracing.rejection_codes([*turn.draft_rejections, *check.errors])
            turn.stop_reason = "verification_failed"
            turn.issue("verification", "invalid_receipt", "工具回执与项目、输入或计算结果未能相互核对。",
                       "请核对数据版本和工具回执后重新执行。")
            turn.incomplete()
        else:
            turn.answer, turn.claims = reply.answer, reply.claims
            if "incomplete_inputs" in turn.proposal_vs_actual_diff:
                turn.stop_reason = "partial_results"
                for note in turn.diagnostics:
                    if note not in turn.answer:
                        turn.answer += "\n" + note
            if req.solve_failed:
                turn.stop_reason = ("missing_inputs" if any(r.result.get("solver_status") == "missing_inputs"
                                                             for r in turn.receipts) else "solve_failed")
                turn.answer += "\n本轮未生成新方案，原方案和约束保持不变。"
            if turn.execution_issues and turn.final_source != "model_partial":
                turn.incomplete(partial=True)
                if turn.stop_reason == "sufficient_evidence":
                    turn.stop_reason = "partial_results"
        if not check.ok or req.solve_failed or not turn.receipts:
            session = req.original.model_copy(deep=True)
            turn.invalidated.clear()
            turn.plan_events.clear()
        turn.verification = check
        return dict(session=session, turn=turn)

    def persist_turn(self, state: GraphState, runtime: Runtime[Request]):
        session, turn, req = state["session"], state["turn"], runtime.context
        agentic.lightweight(turn)
        if turn.plan_events:
            req.completion.enter_context(self.store.publish(self.manager, req.pending, turn.session_id))
        _remember(session, turn, state["decision"].workflow)
        turn.latest_plan_id = session.latest_plan_id
        turn.latency_ms = (perf_counter()-req.started)*1000
        return dict(session=session, turn=turn, decision=None, finalized=True)
