"""Bounded, observable planning. The same executor handles live and deterministic decisions."""
from inspect import signature

from ..decision_loop_v1.feedback import focus as question_focus
from ..decision_loop_v1.runtime import active
from ..engineering_state import ToolCall
from ..planning_inputs import library_request
from ..registry import parameter_model
from . import CAPABILITIES, CANDIDATE_TOOLS, MAX_CANDIDATES, MAX_STEPS
from .candidate_store import CandidateStore
from .schemas import AgentStepDecision, CHECKPOINTS, HitlCheckpoint, PlanningMission, StepTrace
from .skills import load_skill
from .verifier import sensitive, synthesize, verify_recommendation

PURPOSES = {
    "read_project_parameters": "核对已保存的预算、目标和参数版本",
    "audit_data_readiness": "区分可初筛与可计价单元",
    "profile_network_condition": "统计起报年实测路况",
    "benchmark_decay_models": "用同口径实测回看衰减模型",
    "project_no_maintenance_baseline": "推演无新增养护情景",
    "query_normative_evidence": "核验相关条文原文位置",
    "plan_investigation_voi": "按补测预算比较信息价值",
    "generate_baseline_program": "按项目约束生成基准试排",
    "optimize_program_exchange": "复核局部换工法或施工年的收益",
    "solve_constrained_variant": "按指定限制另算一个候选",
    "compare_candidate_plans": "逐组逐年比较达标里程、支出与效率",
    "compute_gap_lower_bound": "区分资金限制、计价缺项和调查需求",
    "run_sensitivity_probe": "按工法恢复下限检验改善量",
    "trace_unit_samples": "回查原始单元、病害和审核条款",
}
PROMPTS = {
    "confirm_parameters": "请核对规划期预算、目标和宽度，保存后继续。",
    "mid_course_branch": "请选择下一步。可以沿用现有条件，也可以单独试算一个约束。",
    "final_approval": "请查看候选项目库，核实后可在预览页另存。",
}


def planning_request(text):
    """Keep explicit library previews and short observation queries on the original fast path."""
    if any(k in text for k in ("预览", "项目库", "怎么", "如何", "能否", "方法", "原理", "介绍", "不要")):
        return False
    return (library_request(text) or any(k in text for k in ("地区规划", "区域规划", "养护规划", "全网规划",
                                                          "五年规划", "年度规划", "自主规划", "养护决策方案")))


def _call(name, **params):
    return ToolCall(tool=name, params=params)


def _batch(*calls):
    return AgentStepDecision(action="call_tools", tool_calls=list(calls))


def _publish(turn, store=None):
    if run := active.get():
        run.steps = [s.model_copy(deep=True) for s in turn.thinking_trace]
        run.stage = run.steps[-1].thought_summary if run.steps else ""
        run.hitl = turn.hitl_checkpoint
        if store is not None:
            run.active_skills = store.mission.active_skills.copy()
            run.candidates = store.summaries()


def lightweight(turn, actions=()):
    """Expose at most two actual tool batches. Never include generated model reasoning."""
    if turn.route_kind == "agentic_v5_3":
        return
    if actions:
        completed = turn.thinking_trace[:1]
        step = StepTrace(step=len(completed)+1, action="call_tools", status="running",
                         thought_summary="正在查询本地工程工具", tool_calls=actions)
        turn.thinking_trace = [*completed, step]
    elif turn.receipts or turn.tool_calls:
        calls = turn.tool_calls or [_call(r.tool_name, **r.params) for r in turn.receipts]
        split = len(turn.execution_batches[0]) if len(turn.execution_batches) > 1 else len(calls)
        steps = []
        for group in (calls[:split], calls[split:]):
            if not group:
                continue
            receipts = turn.receipts[len(steps) * split:len(steps) * split + len(group)]
            failed = len(receipts) != len(group) or not turn.verification.ok
            steps.append(StepTrace(step=len(steps)+1, action="call_tools", status="failed" if failed else "completed",
                thought_summary="已读取本地工具回执" if not failed else "工具执行或回执核验未完成",
                tool_calls=group, receipt_ids=[r.receipt_id for r in receipts],
                receipt_summaries=[r.summary for r in receipts]))
        turn.thinking_trace = steps
    _publish(turn)


def validate_resume(session, meta, body):
    m = session.v5_3_mission
    if not m or m.session_id != session.session_id or m.project_id != meta.project_id or not m.checkpoint:
        raise ValueError("当前会话没有等待处理的确认。")
    cp = m.checkpoint
    if (body.checkpoint_id is not None and cp.checkpoint_id != body.checkpoint_id
            or m.data_version != meta.data_version or body.expected_version != meta.parameter_version
            or cp.parameter_version != m.parameter_version):
        raise ValueError("确认已过期或项目参数已更新，请刷新后核对。")
    if body.choice not in cp.choices:
        raise ValueError("当前确认阶段不支持此操作。")
    if cp.kind == "confirm_parameters":
        if meta.parameter_version == cp.parameter_version or body.variant() or body.candidate_id:
            raise ValueError("请先在项目参数中保存本次确认，再按新版本继续。")
    elif meta.parameter_version != cp.parameter_version:
        raise ValueError("参数已变更，不能沿用旧候选，请重新规划。")
    if body.choice in {"continue", "adopt", "preview"} and body.variant():
        raise ValueError("当前操作不能同时修改试算条件。")
    ids = {c.candidate_id for c in session.v5_3_candidates}
    if any(k and k not in ids for k in (body.candidate_id, body.hold_spending_of)):
        raise KeyError("当前会话没有该候选。")
    if body.choice == "solve_constrained_variant" and not body.variant():
        raise ValueError("请明确本轮试算条件。")
    if body.choice == "exclude_treatment" and not (body.excluded_treatments or m.high_sensitivity):
        raise ValueError("本轮没有已识别的高敏工法，请指定待排除工法。")
    if body.choice in {"solve_constrained_variant", "hold_spending", "exclude_treatment"} and len(ids) >= MAX_CANDIDATES:
        raise ValueError("候选数量已达上限，请新建任务。")
    return cp


def _pause(turn, store, kind, *, candidate_id=None, missing=()):
    m = store.mission
    choices = {"confirm_parameters": ["confirm_parameters", "continue"],
               "mid_course_branch": ["continue"], "final_approval": ["adopt", "preview"]}[kind]
    if len(store) and len(store) < MAX_CANDIDATES:
        choices.extend(["hold_spending", "solve_constrained_variant", "exclude_treatment"])
    cp = HitlCheckpoint(kind=kind, hitl_id=CHECKPOINTS[kind], parameter_version=m.parameter_version,
                        prompt=PROMPTS[kind], choices=choices, turn_idx=turn.turn_idx, missing=list(missing),
                        candidate_id=candidate_id)
    step = turn.thinking_trace[-1]
    step.status, step.hitl = "paused", cp.hitl_id
    m.checkpoint = turn.hitl_checkpoint = cp
    turn.stop_reason = cp.hitl_id
    if not turn.recommendation:
        turn.answer = cp.prompt


def _primary(store):
    """The shared engine accepts an exchange only on a strict objective improvement."""
    cards = store.summaries()
    if not cards:
        return None
    last = cards[-1]
    if last.kind == "exchange":
        base = store.get(last.base_candidate_id).card
        if (last.spend_yuan, last.pv_yuan, last.mean_gap_score_km_year, last.shortfall_km_year,
                last.score_km_year, last.treatment_counts) == (
                base.spend_yuan, base.pv_yuan, base.mean_gap_score_km_year, base.shortfall_km_year,
                base.score_km_year, base.treatment_counts):
            return base
    return last


def _offline(turn, store, branch):
    m = store.mission
    observed = {r.tool_name: r.result for r in turn.receipts}
    if len(turn.thinking_trace) == MAX_STEPS-1 and len(store):
        return AgentStepDecision(action="submit_recommendation", recommended_candidate_id=_primary(store).candidate_id)
    if not m.active_skills:
        skill = ("policy_priority_tradeoff" if m.goal.hold_spending or m.goal.priority == "expressway"
                 else "budget_bottleneck" if m.focus == "funding"
                 else "marginal_and_sensitivity" if m.focus == "recovery"
                 else "model_selection" if m.focus == "models"
                 else "data_triage")
        return AgentStepDecision(action="load_skill", skill_id=skill)
    if not len(store):
        if "benchmark_decay_models" not in observed:
            return _batch(_call("audit_data_readiness"), _call("profile_network_condition"), _call("benchmark_decay_models"))
        return _batch(_call("project_no_maintenance_baseline"), _call("generate_baseline_program"))
    first = store.get("C1").card
    if branch in (None,"continue") and len(store) == 1 and first.selected_available:
        return _batch(_call("optimize_program_exchange", base_candidate_id=first.candidate_id))
    card = _primary(store)
    cid = card.candidate_id
    if "compute_gap_lower_bound" not in observed:
        compare = [_call("compare_candidate_plans", candidate_ids=list(store.entries))] if len(store) > 1 else []
        return _batch(*compare, _call("compute_gap_lower_bound", candidate_id=cid,
                                     include_budget_counterfactual=m.goal.strategy == "quality"))
    gap = observed["compute_gap_lower_bound"]
    calls = []
    if card.probe_treatments and "run_sensitivity_probe" not in observed and not branch:
        prior = store.get(card.base_candidate_id).card if card.base_candidate_id else None
        methods = [k for k in card.probe_treatments if not prior or
                   card.treatment_counts[k] > prior.treatment_counts.get(k, 0)]
        if methods:
            tid = max(methods, key=lambda k: card.treatment_counts[k] - (prior.treatment_counts.get(k, 0) if prior else 0))
            calls.append(_call("run_sensitivity_probe", candidate_id=cid, treatment_id=tid,
                               base_candidate_id=prior.candidate_id if prior else None))
    if "trace_unit_samples" not in observed:
        for focus in ("missing_price", "survey_gap"):
            if gap[focus]:
                calls.append(_call("trace_unit_samples", candidate_id=cid, focus=focus))
        if card.kind == "exchange" and len(calls) < 4:
            calls.append(_call("trace_unit_samples", candidate_id=cid, focus="changed_unit"))
    if calls:
        return _batch(*calls)
    return AgentStepDecision(action="submit_recommendation", recommended_candidate_id=cid)


def _bind(action, registry, store, meta, *, manual=False):
    name = action.tool
    fn = registry.tools[name]
    args = action.params.copy()
    goal = store.mission.goal
    pinned = dict(route_id=goal.route_id, library_years=goal.library_years, metric=goal.metric,
                  as_of_year=max(meta.years), voi_budget_yuan=meta.parameters.voi_budget_yuan,
                  decay_model=goal.decay_model if name == "benchmark_decay_models" else
                  store.mission.selected_model or goal.decay_model)
    for key, value in pinned.items():
        if key in signature(fn).parameters:
            if key in args and args[key] != value:
                raise ValueError("模型不能更改已绑定的范围或规划参数。")
            args[key] = value
    parameter_model(fn).model_validate(args)
    if name in CANDIDATE_TOOLS and (not store.mission.confirmed or len(store) >= MAX_CANDIDATES):
        raise ValueError("任务未确认或已达到候选数上限。")
    if name == "solve_constrained_variant" and not manual and args.get("investment_yuan") is not None:
        raise ValueError("试算投资额必须由人明确指定。")
    if name == "benchmark_decay_models" and len(store):
        raise ValueError("候选产生后不能切换预测口径。")
    return _call(name, project_id=meta.project_id, **args)


def _execute(decision, turn, store, agent, meta, *, manual=False):
    m = store.mission
    step = StepTrace(step=len(turn.thinking_trace)+1, action=decision.action, status="running",
                     thought_summary="核对本轮任务", skill_id=m.active_skills[-1] if m.active_skills else None)
    turn.thinking_trace.append(step)
    if step.skill_id:
        step.skill_name = load_skill(step.skill_id).name
    if decision.action == "load_skill":
        card = load_skill(decision.skill_id)
        step.skill_id, step.skill_name = card.skill_id, card.name
        step.thought_summary = "载入" + card.name + "的判断依据"
        if card.skill_id not in m.active_skills:
            m.active_skills.append(card.skill_id)
    elif decision.action == "request_human_checkpoint":
        kind = decision.checkpoint_kind
        if kind == "confirm_parameters" and len(store):
            raise ValueError("已有候选，请先结束本轮，再按新参数规划。")
        step.thought_summary = PROMPTS[kind]
        missing = turn.receipts[0].result["missing"] if kind == "confirm_parameters" else []
        _pause(turn, store, kind, missing=missing, candidate_id=_primary(store).candidate_id if len(store) else None)
    elif decision.action == "call_tools":
        step.thought_summary = "，".join(PURPOSES[a.tool] for a in decision.tool_calls)
        turn.tool_rounds += 1
        turn.execution_batches.append([])
        for proposal in decision.tool_calls:
            # Bind only after the preceding receipt, including same-step model selection.
            action = _bind(proposal, agent.planning_registry, store, meta, manual=manual)
            step.tool_calls.append(action)
            _publish(turn, store)
            turn.tool_calls.append(action)
            turn.execution_batches[-1].append(action.tool)
            receipt = agent.planning_registry.execute(action.tool, action.params)
            if (receipt.tool_name != action.tool or receipt.project_id != meta.project_id
                    or receipt.input_data_version != m.data_version or receipt.is_counterfactual != (
                        CAPABILITIES[action.tool][1] == "counterfactual")
                    or receipt.applicable_scope.get("parameter_version") != m.parameter_version
                    or any(receipt.params.get(k) != v for k, v in action.params.items())):
                raise ValueError("工具回执与本轮任务不匹配。")
            eid = f"E{len(turn.receipts)+1}"
            receipt = receipt.model_copy(update={"receipt_id": eid})
            turn.receipts.append(receipt)
            step.receipt_ids.append(eid)
            step.receipt_summaries.append(receipt.summary)
            turn.execution_modes[eid] = receipt.execution_mode
            if action.tool == "benchmark_decay_models":
                m.selected_model = receipt.result["selected"]
            if action.tool == "run_sensitivity_probe":
                m.high_sensitivity = sorted(set(m.high_sensitivity) | set(sensitive([receipt])))
    else:
        step.thought_summary = "核对推荐依据、候选归属和参数版本"
        _publish(turn, store)
        package = synthesize(decision, store, turn.receipts)
        turn.verification = verify_recommendation(package, turn.receipts, store, agent.manager.get_project(meta.project_id))
        if not turn.verification.ok:
            raise ValueError("推荐未通过本轮证据核验。")
        turn.recommendation = package
        turn.claims = [c for reason in [*package.reasons, *(a.reason for a in package.rejected_alternatives)]
                       for c in reason.claims]
        cid = package.recommended_candidate_id
        label = "建议先核对需求清单" if not store.get(cid).card.selected_available else "主推方案"
        turn.answer = f"{label} {cid}。\n" + "\n".join(
            f"{i}. {reason.summary} [{reason.claims[0].receipt_id}]" for i, reason in enumerate(package.reasons, 1))
        turn.answer += "\n" + "\n".join([*package.warnings, *package.disclosures])
        _pause(turn, store, "final_approval", candidate_id=cid)
    if step.status == "running":
        step.status = "completed"
    _publish(turn, store)


def run(agent, session, turn, req):
    """One invocation has at most eight decisions including the mandatory local version read."""
    meta, resume = req.meta, req.resume
    branch = None
    if resume:
        cp = validate_resume(session, meta, resume)
        m = session.v5_3_mission
        if cp.kind == "confirm_parameters":
            m.parameter_version = meta.parameter_version
            m.selected_model = None
            store = CandidateStore(m)
        else:
            branch = resume.choice
            store = agent.candidates.open(session, agent.manager)
        m.checkpoint = None
    else:
        m = PlanningMission(session_id=turn.session_id, project_id=meta.project_id, data_version=meta.data_version,
                            parameter_version=meta.parameter_version, goal=turn.review_goal,
                            skip_hitl_if_confirmed=req.skip_hitl_if_confirmed, focus=question_focus(turn.message))
        store = CandidateStore(m)
    with store.activate():
        _execute(_batch(_call("read_project_parameters")), turn, store, agent, meta)
        params = turn.receipts[0].result
        if resume and not branch and not params["human_saved"]:
            raise ValueError("需要先由人保存项目参数。")
        budget = params["budget_available"] or m.goal.investment_yuan is not None
        m.confirmed = bool(budget and (resume or m.skip_hitl_if_confirmed and (
            req.expected_version == meta.parameter_version or params["key_parameters_confirmed"])))
        if not m.confirmed:
            _execute(AgentStepDecision(action="request_human_checkpoint", checkpoint_kind="confirm_parameters"),
                     turn, store, agent, meta)
        elif branch and branch != "continue":
            args = resume.variant()
            base = resume.candidate_id or cp.candidate_id
            if branch == "exclude_treatment":
                args.setdefault("excluded_treatments", m.high_sensitivity)
            if branch == "hold_spending":
                args["hold_spending_of"] = resume.hold_spending_of or base
            _execute(_batch(_call("solve_constrained_variant", base_candidate_id=base, **args)),
                     turn, store, agent, meta, manual=True)
        while not turn.hitl_checkpoint and len(turn.thinking_trace) < MAX_STEPS:
            if req.use_model:
                turn.llm_mode = "live"
                decision = agent.client.decide_v5_3_step(m, turn, agent.planning_registry, store.summaries())
            else:
                decision = _offline(turn, store, branch)
            _execute(decision, turn, store, agent, meta)
        store.check(agent.manager.get_project(meta.project_id))
    if not turn.hitl_checkpoint:
        turn.stop_reason = "max_steps"
        turn.issue("planning", "max_steps", "已达到本轮决策步数上限。", "可调整任务范围后重新分析。")
        turn.answer = "本轮未在步数上限内提交建议，已保留可核查的候选。"
        turn.incomplete(partial=True)
    turn.candidate_summaries = store.summaries()
    turn.evidence_status = "grounded"
    session.v5_3_mission, session.v5_3_candidates = m, turn.candidate_summaries
    session.last_review = m.goal
    agent.candidates.remember(store)
