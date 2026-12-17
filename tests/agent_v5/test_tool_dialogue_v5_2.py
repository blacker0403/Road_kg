"""Dialog about a tool is distinct from executing it, even after a follow-up."""
from contextlib import closing

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_v5.decision_loop_v1 import TOOLS as REVIEW_TOOLS
from pavement_knowledge.agent_v5.planning_inputs import FACTS, SEARCH, SMAA, SOLVE
from pavement_knowledge.agent_v5.registry import parameter_model
from pavement_knowledge.agent_v5 import EMPTY, ROAD, tracing_v5
from pavement_knowledge.agent_v5.llm_client_v5 import TOOL_GUIDANCE
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.state_v5 import TurnDecisionV5
from scripts.agent_v5.evaluation_support import prepare_project

QUESTION = ("1. search_domain_knowledge　说明病害、工法或规范主题，检索条文及适用范围。\n"
            "这个工具接受的详细参数是什么？")
PLAN = "请规划如何先确定养护优先顺序、再追溯排序首位单元的检测依据。只给分析步骤和各步理由，暂不执行。"
EXECUTE = "请执行。先做本项目的 SMAA 养护优先级排序，再追溯排序第一的单元，核查它的工程事实和检测依据。"
RANK_AND_TRACE = dict(action_kind="execute_tools", route_kind="analysis",
                      actions=[dict(tool=SMAA), dict(tool=FACTS)])


def direct(text, topics=("usage",), **kw):
    return dict(action_kind="direct_reply", route_kind="capabilities", direct_answer=text,
                capability_topics=list(topics), **kw)


def test_parameter_dialogue_uses_contract_and_preserves_accurate_numbers(mock_agent):
    answer = "先用 query 写明病害和工法。top_k=5 控制候选数量，char_budget=6000 控制证据篇幅。"
    a, calls = mock_agent(direct(answer))
    t = a.chat(QUESTION, project_id=ROAD)
    assert answer in t.answer and "必填" in t.answer and "正整数" in t.answer
    assert not t.draft_rejections and not t.tool_calls and not t.repair_attempts
    assert t.final_source == "model_augmented" and len(calls) == 1
    assert t.help_tool == SEARCH and "parameters" in t.local_fact_topics
    assert "projects_root" not in t.answer and "project_id" not in t.answer
    assert set(calls[0][1]["tools"][SEARCH]) == {"query", "top_k", "char_budget"}


def test_catalog_to_implicit_focus_survives_restart(tmp_path, mock_agent):
    a, calls = mock_agent(direct("按用途选择工具。", ["tools", "usage"]),
                          direct("可以先明确要查的病害和工法。", ["usage"]))
    t = a.chat("你能调用哪些养护工具？", project_id=ROAD)
    follow = a.chat("详细给我介绍第一个工具", session_id=t.session_id)
    assert SEARCH in follow.answer and "char_budget" in follow.answer and not follow.tool_calls
    assert a.get_session(t.session_id).memory.referents.last_help_tool == SEARCH
    with closing(AgentV5(db_dir=tmp_path)) as offline:
        details = offline.chat("这个工具接受哪些参数？", session_id=t.session_id)
    assert SEARCH in details.answer and SOLVE not in details.answer and "6000" in details.answer
    assert not details.llm_usage and not details.tool_calls
    assert len(calls) == 2


def test_all_tool_parameters_come_from_the_public_schema(agent, tmp_path):
    prepare_project(tmp_path, "ridge_no_fwd")
    for tool, fn in agent.registry.tools.items():
        project = "ridge_no_fwd" if tool in ("preview_maintenance_library", *REVIEW_TOOLS) else ROAD
        t = agent.chat(f"{tool} 的参数和默认值是什么？", project_id=project)
        assert not t.tool_calls and t.help_tool == tool and t.verification.ok
        spec = parameter_model(fn).model_json_schema()
        assert all(key in t.answer for key in spec["properties"])
        assert all(str(field["default"]) in t.answer for field in spec["properties"].values()
                   if field.get("default") is not None)
        assert "projects_root" not in t.answer and "project_id" not in t.answer


def test_help_repair_is_bounded_and_cannot_execute_or_disclose_state(mock_agent):
    draft = "top_k=6000，char_budget=5。"
    fixed = "关键词越具体，越容易找到与该工法直接相关的证据。"
    a, calls = mock_agent(direct(draft, ["parameters"], help_tool=SEARCH), {"answer": fixed})
    t = a.chat(QUESTION, project_id=ROAD)
    assert fixed in t.answer and draft not in t.answer and not t.tool_calls
    assert t.final_source == "model_repaired" and t.repair_outcome == "llm"
    assert t.direct_answer_outcome == "repaired" and t.repair_attempts == 1 and t.draft_rejections
    assert [u["purpose"] for u in t.llm_usage] == ["decide_turn", "repair_direct"]
    assert set(calls[1][1]["tools"]) == {SEARCH}
    assert not {"engineering_state", "dialogue_window", "receipts"}.intersection(calls[1][1])
    assert not tracing_v5.turn_metrics(t)["verified"]


def test_help_failure_never_licenses_a_project_quantity(mock_agent):
    a, calls = mock_agent(direct("top_k=5。本项目预算 6000 元。"), {"answer": "本路段 PCI 为 5。"})
    t = a.chat(QUESTION, project_id=ROAD)
    assert len(calls) == 2 and t.repair_attempts == 1 and not t.tool_calls
    assert t.final_source == "partial_results" and "unbound_quantity" in t.draft_rejections and t.execution_issues
    assert "6000 元" not in t.answer and "PCI" not in t.answer
    assert all(word in t.answer for word in ("query", "必填", "top_k", "char_budget", "6000"))


def test_hidden_tools_and_parameter_queries_do_not_execute(mock_agent):
    action = dict(action_kind="execute_tools", route_kind="domain",
                  actions=[dict(tool=SEARCH, params={"query": "工法"})])
    a, _ = mock_agent(action, direct("可以直接试排。", ["parameters"], help_tool=SOLVE))
    t = a.chat(QUESTION, project_id=EMPTY)
    assert "char_budget" in t.answer and not t.tool_calls and not t.receipts
    unavailable = a.chat(f"{SOLVE} 的参数有哪些？", session_id=t.session_id)
    assert unavailable.route_kind == "clarify" and not unavailable.tool_calls and "budget_yuan" not in unavailable.answer


def test_model_can_plan_without_authorizing_execution(mock_agent):
    steps = [dict(tool=SMAA, purpose="先按养护优先级排序"),
             dict(tool=FACTS, purpose="按单元编号追溯历年检测记录")]
    a, calls = mock_agent(direct("先确定范围，再核对首位单元。", ["usage"], workflow=steps))
    sid = a.create_session(ROAD)
    before = a.session_snapshot(sid)
    t = a.chat(PLAN, session_id=sid)
    assert len(calls) == 1 and not t.receipts and not t.tool_calls
    assert t.answer.index(SMAA) < t.answer.index(FACTS) and "未执行" in t.answer
    assert all(step["purpose"] in t.answer for step in steps)
    assert t.final_source == "model_raw" and a.get_session(sid).constraints() == before.constraints()
    assert tracing_v5.turn_metrics(t)["planned_steps"] == 2
    assert not any(step["purpose"] in str(tracing_v5.turn_metrics(t)) for step in steps)


def test_new_ranking_and_trace_use_this_turn_leader_even_after_prior_ranking(tmp_path, mock_agent):
    prepare_project(tmp_path, "basin_short")
    a, calls = mock_agent(RANK_AND_TRACE, {"answer": "先排序 [E1]，再核对检测依据 [E2]。"},
                          RANK_AND_TRACE, {"answer": "结合最新排序 [E1] 与检测记录 [E2] 复核。"})
    sid = a.create_session("basin_short")
    for _ in range(2):
        t = a.chat(EXECUTE, session_id=sid)
        assert t.execution_batches == [[SMAA], [FACTS]]
        rank, trace = t.receipts
        assert trace.params["segment_id"] == rank.result["rankings"][0]["segment_id"]
        assert t.verification.ok and t.final_source == "model_repaired"
        assert t.repair_outcome == "deterministic" and t.draft_rejections == ["ood_warning_missing"]
        assert "HIGH_UNSEEN_ROUTE_MODE" in t.answer
    assert len(calls) == 4


def test_explicit_plan_only_blocks_misrouted_actions_and_offline_tools(mock_agent, agent):
    a, calls = mock_agent(RANK_AND_TRACE)
    for runtime in (a, agent):
        t = runtime.chat("请做 SMAA 优先级排序，只给计划，暂不执行。", project_id=ROAD)
        assert not t.receipts and not t.execution_batches and not t.tool_calls
    assert len(calls) == 1


def test_complete_catalog_deduplicates_mixed_topics_and_keeps_display_order(mock_agent):
    order = [k for k in reversed(TOOL_GUIDANCE) if k not in ("preview_maintenance_library", *REVIEW_TOOLS)]
    answer = "建议按目标选择。\n" + "、".join(order)
    a, _ = mock_agent(direct(answer, ["tools", "overview", "usage", "identity"]))
    t = a.chat("你是什么模型，有哪些工具？", project_id=ROAD)
    assert t.answer.count(SEARCH) == 1 and "deepseek-v4-pro" in t.answer
    assert a.get_session(t.session_id).memory.referents.last_catalog == order


def test_planning_never_grants_an_unavailable_operation(mock_agent):
    bad = direct("接下来再授权。", [], workflow=[dict(tool=SOLVE, purpose="生成连片方案")])
    a, _ = mock_agent(bad)
    t = a.chat("请给分析步骤，先不执行。", project_id=EMPTY)
    assert SOLVE not in t.answer and not t.tool_calls and not t.receipts
    with pytest.raises(ValidationError):
        TurnDecisionV5(**(bad | dict(action_kind="execute_tools", direct_answer=None, actions=[{"tool": SEARCH}])))


@pytest.mark.parametrize("bad_intro", [True, False])
def test_unverified_plan_detail_cannot_erase_the_proposed_workflow(mock_agent, bad_intro):
    bad = "按 invented_score 得出的 PCI 是 99。"
    intro = "先确定核查对象，避免混用其他路段的资料。"
    steps = [dict(tool=SMAA, purpose="用权重不确定性比较优先级" if bad_intro else bad),
             dict(tool=FACTS, purpose="核对首位单元的检测记录和年份")]
    a, calls = mock_agent(direct(bad if bad_intro else intro, [], workflow=steps) | {"route_kind": "plan_mode"})
    t = a.chat(PLAN, project_id=ROAD)
    assert t.final_source == "model_partial" and t.direct_answer_outcome == "partial"
    assert t.answer.index(SMAA) < t.answer.index(FACTS) and "未执行" in t.answer
    assert steps[1]["purpose"] in t.answer and bad not in t.answer
    assert (steps[0]["purpose"] if bad_intro else intro) in t.answer
    assert set(t.draft_rejections) == {"unbound_quantity", "unsupported_capability"}
    assert t.verification.ok and t.planned_steps == 2 and len(calls) == 1 and not t.tool_calls


def test_default_in_prose_is_bound_to_its_field_only(mock_agent):
    good = "用 `top_k` 默认值为 5 做初选，char_budget 默认为 6000。"
    a, calls = mock_agent(direct(good), direct("char_budget=6000 元。"), {"answer": "它控制可选入的证据篇幅。"})
    t = a.chat(QUESTION, project_id=ROAD)
    assert good in t.answer and not t.draft_rejections
    again = a.chat(QUESTION, session_id=t.session_id)
    assert "6000 元" not in again.answer and again.repair_attempts == 1
    assert len(calls) == 3


def test_model_declared_dependency_survives_a_short_execution_followup(tmp_path, mock_agent):
    prepare_project(tmp_path, "basin_short")
    steps = [dict(tool=SMAA, purpose="确定优先级最高的单元"), dict(tool=FACTS, purpose="按单元核对历史检测")]
    a, calls = mock_agent(direct("先确定核查对象。" * 40, [], workflow=steps),
                          RANK_AND_TRACE | {"needs_followup": True}, {"answer": "实际排序见 [E1]，检测记录见 [E2]。"})
    plan = a.chat(PLAN, project_id="basin_short")
    t = a.chat("按刚才的计划执行。", session_id=plan.session_id)
    assert len(calls) == 3 and not plan.tool_calls and t.execution_batches == [[SMAA], [FACTS]]
    assert SMAA in calls[1][1]["dialogue_window"][-1]["assistant"]
    assert t.receipts[1].params["segment_id"] == t.receipts[0].result["rankings"][0]["segment_id"]
    assert t.verification.ok and not t.plan_events


def test_comparison_uses_both_contracts_and_rechecks_scope(agent):
    question = f"{SEARCH} 和 {SMAA} 的参数有什么不同？"
    t = agent.chat(question, project_id=ROAD)
    assert "char_budget" in t.answer and "weight_regime" in t.answer and not t.tool_calls
    empty = agent.chat(question, project_id=EMPTY)
    assert empty.route_kind == "clarify" and SMAA not in empty.answer


def test_clock_is_a_separate_runtime_fact_after_an_unrelated_catalog(mock_agent):
    a, calls = mock_agent(direct("可按任务选择。", ["tools"]), direct("以下是北京时间。", ["clock"]))
    first = a.chat("有哪些工具？", project_id=ROAD)
    t = a.chat("北京时间？", session_id=first.session_id)
    assert "当前北京时间为" in t.answer and t.local_fact_topics == ["clock"] and SEARCH not in t.answer
    assert not t.tool_calls and len(calls) == 2
