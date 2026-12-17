"""Route a regional objective, then bind later tools exclusively to observations from this turn."""
import re

from pydantic import ValidationError

from .. import planning_inputs as inputs
from ..library_allocation import STRATEGIES
from ..state_v5 import TurnDecisionV5
from . import AUDIT, REVIEW, TRACE
from .goal import Goal

PRIORITY = ("优先保障高速公路","优先保障高速","优先考虑高速公路","高速公路优先","高速优先","优先高速公路")
HOLD = ("不增加支出","不增加投资","不多花钱","原支出封顶","不超过原试排支出")
SAME = ("继续决策","重新决策","重新分析","重新诊断","按原目标复算","按上次目标复算","再算一次","重新试算")
CONFIRM = ("请执行","开始执行","按计划执行","执行","执行上面的计划","开始分析")


def _contains(text, words):
    return any(word in text for word in words)


def followup(text):
    from .feedback import focus
    if inputs.MONEY.search(text) or _contains(text, (*SAME,*HOLD,*PRIORITY,"自主决策","重新","改用","改为")):
        return None
    return focus(text)


def request_kind(session, text):
    text = text.strip(" 。？！!?")
    if session.proposed_review and text in CONFIRM:
        return "confirmed"
    explicit = _contains(text, ("自主决策","自主分析","自主优化","决策闭环","诊断目标缺口","诊断预算"))
    funding = (_contains(text, ("预算","资金")) and _contains(text, ("花不完","用不完","有结余","有剩余","花不出去","剩很多"))
               or "缺口" in text and _contains(text, ("为什么","为何","怎么补","如何缩小")) and "目标" in text)
    if ("agent" in text.lower() and _contains(text, ("意义","有什么用","做什么","做了什么","有什么区别","起什么作用"))
            or explicit and _contains(text, ("什么意思","是什么","有什么用","怎么用","原理","如何工作","能做什么"))):
        return "explain"
    if explicit or funding:
        return "new"
    if session.last_review and _contains(text, ("按原目标复算","按上次目标复算")):
        return "resume"
    if session.last_review and session.memory.active_topic in {"decision_review", "agentic_v5_3"}:
        change = _contains(text, ("改为","改成","换成","改用","换用","改到","降到","调到","试试","再用","换回"))
        axis = (inputs.MONEY.search(text) or inputs.requested_model(text) or _contains(text, (
            *inputs.LIBRARY_STRATEGIES.values(), *STRATEGIES.values(), "自动选模","项目预算","全网优先","PQI","MQI","年度","五年")))
        if _contains(text, (*SAME,*HOLD,*PRIORITY)) or change and axis:
            return "resume"


def resolve(session, meta, text, manager, kind):
    """Use named, project-bound settings only. Never infer missing prices or a new annual allocation."""
    if kind == "confirmed":
        return session.proposed_review
    previous = session.last_review if kind == "resume" else None
    text = text.upper()
    expressway = _contains(text,PRIORITY)
    hold = _contains(text,HOLD)
    scoped = text
    for term in (*PRIORITY,*HOLD):
        scoped = scoped.replace(term," ")
    scope = inputs.project_scope(scoped, meta, manager)
    state = session.query_state()
    routes = scope.get("route_ids", ([previous.route_id] if previous.route_id else []) if previous else state.route_ids)
    segments = scope.get("segment_ids", [] if previous else state.segment_ids)
    if (segments or len(routes) > 1 or inputs.regional_focus(scoped, meta, manager)
            or scope.get("as_of_year",max(meta.years)) != max(meta.years)):
        raise ValueError("请按最新检测年选择全项目或一条路线开展自主决策。")
    if routes and routes[0] not in meta.history_coverage.get("current_routes",meta.route_ids):
        raise ValueError("该路线在最新检测年没有记录，请选择当前年度的路线。")
    if inputs.RESTRICTION.search(scoped) or _contains(scoped, ("最小施工长度","最短施工长度","禁用工法")):
        raise ValueError("请先在项目参数中核对工法及连续施工条件。自主决策不会改写项目约束。")
    # A known route code immediately before 年度 (e.g. R01 年度) is not a duration.
    if routes and routes[0].isascii():
        scoped = re.sub(r"(?<![A-Z0-9_])" + re.escape(routes[0].upper()) + r"(?![A-Z0-9_])", " ", scoped)
    years = (5 if _contains(scoped, ("五年","5年","中期"))
             else 1 if _contains(scoped, ("年度","一年","1年","明年","下一年"))
             else previous.library_years if previous else 5)
    info = inputs.library_parameters(scoped + (" 五年" if years==5 else " 一年"))
    policy = meta.parameters.planning
    values = previous.model_dump() if previous else dict(metric=policy.metric, strategy=policy.strategy)
    if previous and years != previous.library_years or "项目预算" in text:
        values["investment_yuan"] = None
    if "自动选模" in text:
        values["decay_model"] = None
    if "按项目限额" in text or "允许增加支出" in text:
        values["hold_spending"] = False
    if hold:
        values["hold_spending"] = True
    if expressway:
        values.update(priority="expressway", strategy="quality")
    elif "全网优先" in text or info.get("strategy") and info["strategy"] != "quality":
        values["priority"] = "network"
    if values.get("priority") == "expressway" and info.get("strategy","quality") != "quality":
        raise ValueError("高速公路优先需要以达标为目标。其他偏好可以在下一轮单独比较。")
    return Goal.model_validate(values | info | dict(library_years=years,route_id=routes[0] if routes else None))


def next_calls(goal, meta, receipts):
    """Trace the first missing priced alternative and the largest unresolved survey group separately."""
    observed = {r.tool_name:r.result for r in receipts}
    if REVIEW in observed:
        if TRACE in observed:
            return []
        result = observed[REVIEW]
        actions, seen, kinds = [], set(), set()
        for need in result["decision_review"]["requests"]:
            sample = need["sample"]
            sid, year = sample["segment_id"], sample["comparison_year"]
            if not year or sid in seen or need["kind"] in kinds:
                continue
            if actions and need["kind"]=="survey" and not need["at_stake_km_year"]:
                continue
            actions.append(inputs.call(TRACE, project_id=meta.project_id, segment_id=sid,
                evaluation_year=year, library_years=goal.library_years,
                decay_model=result["decay_model"], metric=result["metric"], treatment_id=need.get("treatment_id")))
            seen.add(sid)
            kinds.add(need["kind"])
        return actions
    if AUDIT not in observed and len(meta.years) >= 3:
        return [inputs.call(AUDIT, project_id=meta.project_id, route_id=goal.route_id, decay_model=goal.decay_model)]
    args = goal.model_dump()
    if AUDIT in observed:
        args["decay_model"] = observed[AUDIT]["selected"]
    return [inputs.call(REVIEW, project_id=meta.project_id, **args)]


def plan(session, meta, turn, goal):
    session.proposed_review = turn.review_goal = goal
    turn.planned_steps = 2 + int(len(meta.years) >= 3)
    turn.review_plan = True
    return TurnDecisionV5(action_kind="direct_reply",route_kind="discussion",direct_answer=(
        "**自主决策计划（未执行）**\n" + goal.describe() +
        "\n先检查历年同口径实测，按回看表现或指定模型选取情景。"
        "\n在原项目约束下试排，分析资金与可用工法能解释的缺口，逐轮比较调整结果。"
        "\n新增采用的工法有可用恢复区间时，按下限核对效果并重新比选。"
        "\n有待核单元时追查原表和适用条款，再列出优先补项。确认后可回复“请执行”。"))


def propose(session, meta, turn, manager, decision):
    """A language model can propose a preference, never a new budget, scope or execution right."""
    if (decision.route_kind != "decision_review" or len(decision.actions) != 1
            or decision.actions[0].tool != REVIEW or decision.updates or decision.needs_followup):
        return None
    args = decision.actions[0].params
    bound = resolve(session, meta, turn.message, manager, "new")
    choices = {"strategy","priority","hold_spending"}
    if (any(k not in Goal.model_fields or v != getattr(bound,k) for k,v in args.items() if k not in choices)
            or bound.hold_spending and not args.get("hold_spending",True)
            or bound.priority=="expressway" and args.get("priority","expressway")!="expressway"):
        raise ValueError("模型建议与本轮任务范围不符。")
    goal = Goal.model_validate(bound.model_dump() | args)
    if any(word in turn.message for word in inputs.LIBRARY_STRATEGIES.values()) and goal.strategy != bound.strategy:
        raise ValueError("模型建议与指定目标不符。")
    return plan(session, meta, turn, goal)


def decide(session, meta, turn, manager, plan_only):
    if not turn.review_goal:
        kind = request_kind(session, turn.message)
        if not kind:
            return None
        if kind == "explain":
            return TurnDecisionV5(action_kind="direct_reply",route_kind="discussion",
                direct_answer="导入数据后，程序会计算路况和初始方案。给出目标后，Agent 会回看预测误差，"
                              "检查预算和工法分别限制了哪些目标，再尝试调整施工年份或工法。没有改善就保留原试排。"
                              "你能看到每次调整的支出与效果、待补证的原表单元，补录后还能按原目标复算。"
                              "例如发“全项目五年自主决策，不增加支出”。项目库由你确认保存。")
        try:
            goal = resolve(session, meta, turn.message, manager, kind)
        except ValidationError:
            return TurnDecisionV5(action_kind="clarify", route_kind="clarify",
                                  clarify_question="请核对分析目标和规划期，试算总额需为正数。")
        except ValueError as exc:
            return TurnDecisionV5(action_kind="clarify",route_kind="clarify",clarify_question=str(exc))
        turn.review_goal = goal
    if plan_only:
        return plan(session, meta, turn, turn.review_goal)
    actions = next_calls(turn.review_goal, meta, turn.receipts)
    if not actions:
        return TurnDecisionV5(action_kind="direct_reply",route_kind="decision_review",direct_answer="已完成本轮取证。")
    if actions[0].tool == TRACE:
        from .runtime import report
        report("正在分开核对计价缺项与调查需求，回查原表、病害及审核条款…")
    return TurnDecisionV5(action_kind="execute_tools", route_kind="decision_review", actions=actions,
                          needs_followup=actions[0].tool != TRACE)
