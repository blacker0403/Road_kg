"""Single-decision routing, offline planning and local parameter authorization."""
from inspect import signature
import json
import re

from pydantic import ValidationError

from . import planning_inputs as inputs
from .decision_loop_v1 import TOOLS as REVIEW_TOOLS, workflow
from .agentic_v5_3 import CAPABILITIES as REGIONAL_TOOLS
from .data_onboarding import GEOMETRY, L1_KEYS, RANK_FIELDS
from .decision_inputs import settings
from .import_fields import label as field_label
from .planning_inputs import (ARCHIVE, FACTS, LCCA, PREDICT, SCREEN, SEARCH, SMAA, SOLVE, VOI,
                                bind_call, call, offline_plan)
from .registry import parameter_model
from .engineering_state import Constraints
from .synthesis import discussion, guidance
from .capabilities_v5 import capability_facts, catalog_position, requested_topics
from .config_v5 import CONFIG, ROAD
from .llm_client_v5 import TOOL_GUIDANCE, compact_tool_contracts, scoped_tool_contracts
from .state_v5 import TurnDecisionV5
from .tracing_v5 import ROUTES
from .workspace_v5 import PLAN_TOKEN, project_scope, scope_inputs


def direct(route, answer):
    return TurnDecisionV5(action_kind="direct_reply", route_kind=route, direct_answer=answer)


def clarify(question):
    return TurnDecisionV5(action_kind="clarify", route_kind="clarify", clarify_question=question)


def standalone_config(message):
    if inputs.is_identity_question(message):
        return True
    text = "".join(message.split()).strip("。！？?!").removeprefix("请问")
    return bool(re.fullmatch(r"(?:你|助手|本工作台)?(?:现在|当前)(?:用的|使用的|的)?(?:对话|模型|运行)?"
                             r"(?:模型|配置|思考强度|模式)(?:是什么|是多少|是哪个)?", text))


def _mode_domain(text, memory):
    profiles = set(re.findall(r"[a-z0-9_-]+", text.lower())) & CONFIG["profiles"].keys()
    if not profiles and not any(w in text for w in ("模式", "配置", "思考强度")):
        return None
    if "方案" in text or "连片" in text:
        return "plan"
    if any(w in text for w in ("养护", "决策", "处治", "路面", "工法", "规范")):
        return "domain"
    if profiles or any(w in text for w in ("模型", "助手", "对话", "思考强度")):
        return "capabilities"
    if "换" in text or "切" in text:
        return "clarify"
    return memory.referents.last_mode_domain


def _leading_reference(text):
    trace = any(w in text for w in ("为什么", "为何", "原因", "追溯", "事实", "溯源"))
    position = any(w in text for w in ("首位", "第一", "首个", "最快", "排头", "榜首"))
    return position and trace


def _ranking_kind(text):
    forecast = any(w in text for w in ("衰减", "降幅", "预测", "退化", "最快"))
    decision = any(w in text.upper() for w in ("SMAA", "决策", "优先级", "养护排序"))
    if forecast != decision:
        return "forecast" if forecast else "decision"
    if not forecast and "排序" in text:
        return "decision"


def ranked_segment(session, turn):
    kind = _ranking_kind(turn.message)
    leaders = session.memory.referents.leaders
    state = session.query_state()
    candidates = {r.segment_id for k, r in leaders.items() if (kind is None or k == kind)
                  and r.as_of_year == state.as_of_year and (not state.route_ids or r.route_id in state.route_ids)
                  and (not turn.tool_rounds or r.turn_idx == turn.turn_idx)}
    if len(candidates) == 1:
        return candidates.pop()


def plan_only(text):
    return any(term in text for term in ("不执行", "不要执行", "只给计划", "只给步骤", "只讨论", "仅规划",
                                         "不要计算", "暂不计算", "不要运行", "先别执行", "不做试排"))


def prior_leader(session, turn):
    """A reference to an existing result must not replace its source ranking."""
    if (turn.tool_rounds or not _leading_reference(turn.message) or catalog_position(turn.message, session.memory) is not None
            or inputs.YEARS.search(turn.message) or plan_only(turn.message)
            or inputs.MONEY.search(turn.message) or "未来" in turn.message):
        return None
    # A new ranking has its own leader. Do not intercept a compound task as a follow-up.
    if "再" in turn.message.partition("先")[2] or "重新" in turn.message:
        return None
    sid = ranked_segment(session, turn)
    if not sid:
        if not session.memory.referents.leaders and _ranking_kind(turn.message):
            return None
        return clarify("你想追溯预测降幅首位，还是 SMAA 养护排序首位？")
    return TurnDecisionV5(action_kind="execute_tools", route_kind="trace", actions=[call(FACTS, segment_id=sid)])


def split_dependencies(decision, turn):
    """A ranking and an investigation of its leader cannot run in the same batch."""
    names = {a.tool for a in decision.actions}
    if FACTS not in names or not names & {ARCHIVE, PREDICT, SMAA}:
        return decision, None
    first = [a for a in decision.actions if a.tool != FACTS]
    later = [a for a in decision.actions if a.tool == FACTS]
    declared = (decision.needs_followup and len(first) == len(later) == 1
                and not {"segment_id", "segment_ids"}.intersection(later[0].params))
    if not (declared or _leading_reference(turn.message)):
        return decision, None
    turn.proposal_vs_actual_diff.append("dependency_deferred")
    return (decision.model_copy(update=dict(actions=first, needs_followup=True)),
            TurnDecisionV5(action_kind="execute_tools", route_kind="trace", actions=later))


def _plan_mode(state, text):
    previous = any(w in text for w in ("上一", "上版", "前一", "之前"))
    pid = state.previous_plan_id if previous else state.latest_plan_id
    if versions := PLAN_TOKEN.findall(text):
        if len(versions) != 1:
            return clarify("你要查看哪个方案版本的连片模式？")
        pid = versions[0].lower()
    plan = state.plan_registry.get(pid)
    if not plan:
        return clarify("当前会话没有对应的方案快照，你要查看哪一版已保存方案？")
    mode = plan.params["gap_mode"]
    description = "仅连接候选单元" if mode == "pure_candidates" else "允许连接过渡单元"
    label = "当前" if pid == state.latest_plan_id else "上一版" if pid == state.previous_plan_id else "指定"
    return direct("plan_mode", f"{label}方案 {pid} 采用 {mode}（{description}）。")


def _user_text(message):
    text = re.sub(r"(?<=\d)\s*[wW](?![a-zA-Z])", "万元", message)
    # In the parameter parser commas continue a list of restricted methods.
    # A percentage assignment starts a new clause, independently of the method list.
    return re.sub(r"[,，](?=[^，,。；;]+?\d\s*[%％])", "；", text)


def contextual_decision(session, turn, meta, registry, proposal=None):
    """Resolve local referents, never use a competing offline tool proposal to merge a model plan."""
    text = turn.message
    domain = _mode_domain(text, session.memory)
    focus = proposal.help_tool if proposal else None
    topics = requested_topics(text, session.memory, domain, proposal.capability_topics if proposal else (), focus)
    if proposal and proposal.actions and proposal.route_kind == "capabilities" and not topics:
        return clarify("你想了解工具的用途，还是要对具体项目执行分析？")
    if topics:
        turn.capability_topics = topics
        facts = capability_facts(session, turn, registry, meta, focus)
        if facts is None:
            return clarify("当前无法对应到可用工具。请核对名称或序号，也可以先查看当前项目的工具清单。")
        return direct("capabilities", facts)
    if domain == "clarify":
        return clarify("你希望更换对话模型的运行配置，还是调整养护方案的连片施工模式？")
    if domain == "plan" and not any(w in text for w in ("换", "改", "试排", "重排", "调整")):
        return _plan_mode(session.engineering_state, text)
    if domain == "domain" and "模式" in text and not inputs.MONEY.search(text):
        return TurnDecisionV5(action_kind="execute_tools", route_kind="domain", actions=[call(SEARCH, query=text)])


def offline_decision(session, meta, turn, manager, registry):
    state, text = session.query_state(), _user_text(turn.message)
    if not turn.tool_rounds:
        if decision := contextual_decision(session, turn, meta, registry):
            return decision
    if meta.data_source == "project_parquet":
        scope = project_scope(text, meta, manager)
        meta = scope_inputs(meta, manager, scope.get("route_ids", state.route_ids),
                                        scope.get("segment_ids", state.segment_ids))
    local = offline_plan(state, meta, turn.model_copy(update={"message": text}), manager)
    if local.actions:
        # The archived decay ranking already answers a forecast ranking request.
        if _ranking_kind(text) == "forecast" and any(a.tool in (ARCHIVE, PREDICT) for a in local.actions):
            local.actions = [a for a in local.actions if a.tool != SMAA]
        follow = (not turn.tool_rounds and _leading_reference(text)
                  and any(a.tool in (ARCHIVE, PREDICT, SMAA) for a in local.actions))
        route = "domain" if local.actions[0].tool == SEARCH else local.intent
        return TurnDecisionV5(action_kind="execute_tools", route_kind=route, actions=local.actions,
                              updates=local.updates, needs_followup=follow)
    if turn.tool_rounds:
        return direct("analysis", "根据已有回执汇总。")
    if local.intent == "delivery":
        return direct("delivery", "导出当前已核验方案。")
    if local.intent == "onboard":
        return direct("onboard", guidance(meta))
    if turn.diagnostics:
        return clarify(turn.diagnostics[-1])
    messages = [dict(role=role, content=getattr(pair, role)) for pair in session.memory.dialogue_window
                for role in ("user", "assistant")]
    return direct("discussion", discussion(state.model_copy(update={"messages": messages}), turn))


def preview_actions(decision, session, turn, meta, registry):
    """Never let a misrouted plan request become an invocation, including in offline mode."""
    _, tools = scoped_tool_contracts(registry, session, meta, turn)
    turn.proposal_vs_actual_diff.append("plan_guard")
    if any(a.tool not in tools for a in decision.actions):
        return clarify("拟议步骤包含当前项目不可用的工具，请确认要分析的项目及可用资料。")
    turn.planned_steps = len(decision.actions)
    return direct("discussion", "**拟用工具（本轮未执行）**\n" + "\n".join(
        f"{i}. {a.tool}　{TOOL_GUIDANCE[a.tool]}" for i, a in enumerate(decision.actions, 1)))


def guard_decision(proposal, session, turn, meta, registry):
    """Return the effective decision and any separate, locally grounded supplement."""
    if turn.tool_rounds:
        return proposal, None
    turn.proposed_route = proposal.route_kind if proposal.route_kind in ROUTES else "other"
    if proposal.workflow:
        _, tools = scoped_tool_contracts(registry, session, meta, turn)
        if any(step.tool not in tools for step in proposal.workflow):
            turn.proposal_vs_actual_diff.append("unavailable_tool")
            turn.issue("binding", "unavailable_tool", "拟议步骤包含当前项目不可用的工具。", "请核对项目和可用工具清单。")
            turn.direct_answer_outcome, turn.direct_answer_reason = "overridden", "clarification_required"
            return clarify("拟议步骤包含当前项目不可用的工具。请确认要分析的项目及可用资料。"), None
        turn.planned_steps = len(proposal.workflow)
        proposal.route_kind = "discussion"
        return proposal, None
    local = contextual_decision(session, turn, meta, registry, proposal)
    if local and local.action_kind != "execute_tools":
        if local.action_kind == proposal.action_kind == "clarify":
            return proposal, None
        if local.route_kind == "capabilities" and proposal.action_kind == "direct_reply":
            proposal.route_kind = "capabilities"
            return proposal, local.direct_answer
        reason = ("clarification_required" if local.action_kind == "clarify" else
                  "plan_guard" if local.route_kind == "plan_mode" else "capability_guard")
        if local != proposal:
            turn.proposal_vs_actual_diff.append(reason)
        if proposal.direct_answer:
            turn.direct_answer_outcome, turn.direct_answer_reason = "overridden", reason
        return local, None
    if proposal.route_kind not in ROUTES:
        proposal.route_kind = "analysis" if proposal.actions else "discussion"
    return proposal, None


def _clauses(text):
    return [s for s in re.split(r"[，。；;！!\n]|,(?!\d{3}(?:\D|$))", "".join(text.upper().split())) if s]


def _delivery_command(clause):
    if clause == "EXPORTREPORT":
        return True
    clause = clause.removeprefix("请").removeprefix("把")
    for verb in ("导出", "生成"):
        if clause.startswith(verb) or clause.endswith(verb):
            obj = clause.removeprefix(verb).removesuffix(verb)
            obj = obj.removeprefix("最新").removeprefix("当前").removeprefix("方案的")
            return all(part in {"报告", "年度报告", "年度建议报告", "年度养护报告", "年度养护建议报告",
                                "六张台账", "6张台账"} for part in re.split("[和及与、]", obj))
    return False


def delivery_requested(text, *, solved=False):
    for clause in _clauses(text):
        if _delivery_command(clause):
            return True
        prefix, conjunction, command = clause.partition("并")
        if conjunction and _delivery_command(command) and (
                solved or prefix.removeprefix("请").startswith(("查询", "查看", "核对", "检索"))):
            return True
    return False


def _portfolio_command(text, edits, active):
    """Accept affirmative portfolio or constraint-edit clauses; reject negated, interrogative, or meta phrasing."""
    operations = ("试排", "重排", "求解", "优化方案", "组合优化", "生成方案", "排方案", "重算", "重新优化", "重新试排")
    changes = ("改为", "改成", "调整至", "调整为", "调到", "调至", "降到", "降至", "上调", "下调", "削减", "追加", "增加", "减少", "换成", "改用")
    interrogative = ("?", "？", "是否", "能否", "能不能", "要不要", "可否", "可不可以", "吗", "么", "如果", "假设", "假如", "要是")
    meta_talk = ("解释", "含义", "意思", "概念", "区别", "原理", "什么叫", "怎么理解", "如何理解", "举例")
    negations = ("不要", "别", "勿", "不用", "无需", "不必", "暂不", "先不", "不可", "不得", "禁止", "取消", "停止", "不按", "不试排", "不重排", "不求解", "不重算", "不做", "不生成", "不再")
    solve = change = False
    for raw_clause in _clauses(text):
        # An explanation requested after the action does not negate the action.
        # Keep the question/conditional guard on the whole utterance.
        if any(tok in raw_clause for tok in interrogative):
            continue
        clause = raw_clause.replace("分别", "")
        if {"excluded_treatments", "allowed_treatments"} & edits.keys():
            # _changes has already resolved the restricted methods against the project catalog.
            clause = inputs.RESTRICTION.sub("", clause)
        action, conjunction, following = clause.partition("并")
        if conjunction and following.startswith(meta_talk):
            clause = action
        for keep in ("其他条件不变", "其余条件不变", "其他不变", "其余不变"):
            clause = clause.replace(keep, "")
        if not clause or any(tok in clause for tok in meta_talk):
            continue
        # A topic reference may name a previous operation. It cannot authorize
        # another run unless the clause itself contains an explicit change verb.
        reference = bool(active) and clause.startswith("回到")
        if reference and not any(word in clause for word in changes):
            continue
        op_hits = [clause.find(word) for word in operations if word in clause]
        ch_hits = [clause.find(word) for word in changes if word in clause]
        if op_hits:
            pos = min(op_hits)
            prefix = clause[:pos]
            if not any(neg in prefix for neg in negations) and not any(
                    clause.startswith(f"不{word}") or f"不{word}" in clause[:pos + len(word)] for word in operations):
                solve = True
        if ch_hits:
            pos = min(ch_hits)
            prefix = clause[:pos]
            if not any(neg in prefix for neg in negations):
                change = True
    return solve or bool(active and change and edits)


def _authorization(state, meta, text, decision, manager):
    """Parse explicit edits independently of the source of the action. No inferred budget writes."""
    text = _user_text(text).upper()
    scope = project_scope(text, meta, manager)
    versions = {pid.lower() for pid in PLAN_TOKEN.findall(text)}
    if not versions <= state.plan_registry.keys():
        raise ValueError("当前会话未登记所需方案版本。")
    solve = next((a for a in decision.actions if a.tool == SOLVE), None)
    edits = {}
    if solve:
        if versions and versions != {state.latest_plan_id}:
            raise ValueError("请明确要用于修改的活动方案。")
        edits = inputs._changes(text, state, meta)
        budget, testing = inputs._budgets(text, state.budget_yuan)
        if len(inputs.MONEY.findall(text)) > sum(v is not None for v in (budget, testing)):
            raise ValueError("请分别指定唯一的路面预算和补测预算。")
        if budget is not None:
            edits["budget_yuan"] = budget
        if testing is not None:
            edits["voi_budget_yuan"] = testing
        if not _portfolio_command(text, edits, state.latest_plan_id):
            raise ValueError("没有明确的试排或变更请求。")
    elif any(a.tool in (SMAA, LCCA, SCREEN) for a in decision.actions):
        edits = inputs._changes(text, state, meta)
    if any(a.tool in (ARCHIVE, PREDICT) for a in decision.actions) and (match := inputs.YEARS.search(text)):
        years = match[1].replace("两", "二")
        edits["horizon_years"] = int(years) if years.isdigit() else "一二三四五六七八九".index(years)+1
    elif any(a.tool == PREDICT for a in decision.actions) and any(w in text for w in ("次年", "明年", "下一年")):
        edits["horizon_years"] = 1
    authorized = scope | edits
    for key, value in decision.updates.items():
        if key not in Constraints.model_fields or value != authorized.get(key, getattr(state, key)):
            raise ValueError("未授权的条件变更。")
    return authorized


def _checked_params(action, registry, turn):
    model = parameter_model(registry.tools[action.tool])
    params = {k: v for k, v in action.params.items() if k != "project_id"}
    try:
        model.model_validate_json(json.dumps(params))
    except ValidationError as exc:
        fields = {e["loc"] for e in exc.errors()}
        if action.tool != ARCHIVE or not fields <= {("scenario",), ("aggregate_by",)}:
            raise
        for (key,) in fields:
            action.params[key] = params[key] = model.model_fields[key].default
        model.model_validate_json(json.dumps(params))
        turn.proposal_vs_actual_diff.append("forecast_parameters")


def _call_key(action, registry):
    bound = signature(registry.tools[action.tool]).bind(**action.params)
    bound.apply_defaults()
    return action.tool, bound.arguments


def _forecast_parameters(action, state, turn):
    if state.as_of_year != inputs.ORIGIN:
        raise ValueError("归档预测仅支持已封存的运营起点。")
    text = turn.message
    scenarios = {value for value, names in (
        ("low", ("低增长", "低交通")), ("medium", ("中增长", "中交通")),
        ("high", ("高增长", "高交通")), ("baseline", ("基准增长", "零增长")))
        if any(s in text for s in names) or re.search(rf"\b{value}\b", text, re.I | re.ASCII)}
    years = set()
    for clause in _clauses(text):
        dates = set(map(int, re.findall(r"(?<!\d)((?:19|20)\d\d)(?=年|[、和与至到](?:19|20)\d\d年)", clause)))
        # A treatment date belongs to the intervention, not to the archive comparison.
        if dates and inputs.resolve_treatment_alias(clause) and inputs.YEARS.search(text):
            continue
        years.update(dates)
    if any(year < inputs.ORIGIN for year in years):
        raise ValueError("归档情景不能覆盖运营起点之前的年份。")
    targets = years - {inputs.ORIGIN}
    if inputs.YEARS.search(text):
        targets.add(inputs.ORIGIN + state.horizon_years)
    fixed = {}
    # The comparison axes come from the question. Preserve the scalar contract
    # for older clients and remove incompatible defaults proposed by a model.
    for key, values in (("scenario", scenarios), ("target_year", targets)):
        plural = key + "s"
        if len(values) > 1:
            fixed[plural] = sorted(values)
            action.params.pop(key, None)
        else:
            if plural in action.params:
                raise ValueError("比较范围与问题中的情景或年份不一致。")
            if values:
                fixed[key] = next(iter(values))
    if not scenarios and len(targets) > 1:
        fixed["scenario"] = "medium"
    if not targets and action.params.get("target_year") is None:
        fixed["target_year"] = inputs.ORIGIN + state.horizon_years
    if any(k in action.params and action.params[k] != v for k, v in fixed.items()):
        turn.proposal_vs_actual_diff.append("forecast_parameters")
    action.params.update(fixed)


def solver_arguments(action, state, registry):
    """Canonical solver invocation shared by chat, forms and the frame cache."""
    _, expected = _call_key(bind_call(call(SOLVE), state, registry), registry)
    _, actual = _call_key(action, registry)
    for key in ("route_ids", "segment_ids"):
        if actual[key] is not None:
            actual[key] = sorted(set(actual[key]))
    if expected != actual:
        raise ValueError("求解范围或参数与已授权条件不一致。")
    return {k: v for k, v in expected.items() if k != "projects_root" and v is not None}


def bind_actions(decision, session, meta, turn, registry, gate, manager, *, deferred=False):
    """Validate the entire group before running any action, including one proposed in a later round."""
    for action in decision.actions:
        if action.tool in REGIONAL_TOOLS:
            raise ValueError("地区自主规划工具只能在已绑定的任务中使用。")
        if not callable(registry.tools.get(action.tool)):
            turn.issue("binding", "unavailable_tool", "工作台未加载此工具。", "请检查服务配置后重试。", tool=action.tool)
            raise ValueError("工具未加载。")
    if any(a.tool in REVIEW_TOOLS for a in decision.actions):
        if (not turn.review_goal or decision.updates or
                decision.actions != workflow.next_calls(turn.review_goal, meta, turn.receipts)):
            raise ValueError("自主决策需要已确认的目标和本轮上游回执。")
        for action in decision.actions:
            _checked_params(action, registry, turn)
            gate.validate(action.tool, action.params)
        return decision
    solving = any(a.tool == SOLVE for a in decision.actions)
    if solving and turn.tool_rounds:
        raise ValueError("求解必须在首次决策明确授权。")
    previous = session.query_state().model_copy()
    state = session.activate_portfolio(meta) if solving else session.query_state()
    if turn.tool_rounds and decision.updates:
        raise ValueError("依赖查询不能修改会话约束。")
    if any(a.tool != SEARCH for a in decision.actions):
        updates = _authorization(state, meta, turn.message, decision, manager)
        if turn.tool_rounds:
            updates = {k: v for k, v in updates.items() if k in {"as_of_year", "horizon_years", "route_ids", "segment_ids"}}
        if solving:
            invalidated = state.update_context(updates)
        else:
            state, invalidated = session.apply_query(updates)
        turn.invalidated.extend(k for k in invalidated if k not in turn.invalidated)
        session.invalidate_leaders(previous, state)
        if any(k.startswith(("weight", "custom_weight")) for k in updates):
            settings(meta, weight_regime=state.weight_regime, custom_weight_order=state.custom_weight_order,
                     weight_intervals=state.weight_intervals)
    actions = []
    seen = [_call_key(a, registry) for a in turn.tool_calls]
    for proposed in decision.actions:
        a = proposed.model_copy(deep=True)
        if a.tool == inputs.LIBRARY:
            if (state.segment_ids or state.as_of_year != max(meta.years, default=None)
                    or not inputs.library_request(turn.message) or inputs.regional_focus(turn.message, meta, manager)):
                raise ValueError("项目库仅支持最新检测年全项目或单条路线。")
            wanted = inputs.library_parameters(turn.message)
            if any(a.params.get(k) != wanted.get(k) for k in ("metric", "strategy", "investment_yuan", "library_years")):
                raise ValueError("本轮项目库参数与要求不一致。")
        if "as_of_year" in a.params and a.params["as_of_year"] != state.as_of_year:
            raise ValueError("工具起报年份与用户指定的截止年份不一致。")
        if meta.data_source == "project_parquet" and (a.params.get("assessment") or a.params.get("readiness") or a.tool == PREDICT):
            focus = inputs.regional_focus(turn.message, meta, manager)
            if any(a.params.get(k) is not None and a.params[k] != focus.get(k) for k in ("region", "direction_code")):
                raise ValueError("政区或方向与本轮指定范围不一致。")
            if a.tool == PREDICT and a.params.get("horizon_years", state.horizon_years) != state.horizon_years:
                raise ValueError("预测期限与用户指定的年限不一致。")
            a.params.update(focus)
        if a.tool == SOLVE:
            if turn.tool_rounds or any(c.tool == SOLVE for c in actions):
                raise ValueError("求解必须在首次决策明确授权。")
        if a.tool in (SOLVE, SCREEN, SMAA, VOI, LCCA) and state.as_of_year != max(meta.years, default=None):
            raise ValueError("筛查与决策只支持项目当前年。")
        if a.tool == FACTS and (deferred or _leading_reference(turn.message)):
            sid = ranked_segment(session, turn)
            if not sid:
                raise ValueError("请指定需要追溯的排序。")
            if a.params.get("segment_id") != sid:
                a.params["segment_id"] = sid
                turn.proposal_vs_actual_diff.append("referent_bound")
        if a.tool == ARCHIVE and state.project_id == ROAD:
            _forecast_parameters(a, state, turn)
        if a.tool == inputs.INSPECT and (versions := PLAN_TOKEN.findall(turn.message)):
            pid = versions[0].lower()
            if len(versions) != 1 or a.params.get("plan_id", pid) != pid:
                raise ValueError("台账与指定的方案版本不一致。")
            a.params["plan_id"] = pid
        if a.tool == inputs.COMPARE and (versions := PLAN_TOKEN.findall(turn.message)):
            if len(versions) > 2:
                raise ValueError("一次只能比较两个方案。")
            for key, version in zip(("plan_a", "plan_b"), versions):
                if a.params.get(key, version.lower()) != version.lower():
                    raise ValueError("方案对比与指定版本不一致。")
                a.params[key] = version.lower()
        # Let bind_call supply the canonical list when the model merely repeats a bound singleton.
        fields = signature(registry.tools[a.tool]).parameters
        for one in ("route_id", "segment_id"):
            many = one + "s"
            if (one in a.params and one in fields and many in fields and many not in a.params
                    and getattr(state, many) == [a.params[one]]):
                del a.params[one]
                turn.proposal_vs_actual_diff.append("scope_bound")
        bound = bind_call(a, state, registry)
        _checked_params(bound, registry, turn)
        gate.validate(bound.tool, bound.params)
        if a.tool == SOLVE:
            bound.params = solver_arguments(bound, state, registry)
        routes = [bound.params["route_id"]] if bound.params.get("route_id") else bound.params.get("route_ids")
        units = [bound.params["segment_id"]] if bound.params.get("segment_id") else bound.params.get("segment_ids")
        selected = scope_inputs(meta, manager, routes, units)
        if a.tool not in compact_tool_contracts(registry, selected):
            # Only after schema, authority and scope checks may a missing input
            # skip an independent read. An explicit solve has its own typed report.
            required = {SMAA: RANK_FIELDS, LCCA: GEOMETRY, VOI: L1_KEYS}
            if selected.data_source == "project_parquet" and a.tool in required:
                missing = sorted(set(required[a.tool]).intersection(selected.missing_fields))
                label = {SMAA: "SMAA 排序", LCCA: "LCCA 计价", VOI: "VoI 组包"}[a.tool]
                fields = "、".join(field_label(k) for k in missing) or "当年观测"
                message = f"{label}未执行，当前范围需补齐{fields}。"
                turn.issue("binding", "missing_inputs", message, "可先检查建库条件，核对原表缺项。", tool=a.tool)
                turn.diagnostics.append(message)
                turn.proposal_vs_actual_diff.append("incomplete_inputs")
                continue
            if a.tool != SOLVE or selected.data_source != "project_parquet":
                turn.issue("binding", "unavailable_tool", "所选项目不支持此工具。", "请核对可用工具或切换项目。", tool=a.tool)
                raise ValueError("工具不适用于当前分析范围。")
        if a.tool == VOI and selected.input_coverage.get("l1", selected.unit_count) < selected.unit_count:
            turn.diagnostics.append("VoI 仅对桩号、路面类型和公路等级齐全的单元组包，缺项单元保留 L1 初筛。")
        key = _call_key(bound, registry)
        if key in seen:
            turn.proposal_vs_actual_diff.append("duplicate_call")
            continue
        seen.append(key)
        actions.append(bound)
    return decision.model_copy(update={"actions": actions})
