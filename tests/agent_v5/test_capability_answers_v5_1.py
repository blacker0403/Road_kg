"""Capability questions describe the selected runtime and never execute an example."""
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pavement_knowledge.agent_v5.decision_loop_v1 import TOOLS as REVIEW_TOOLS
from pavement_knowledge.agent_v5.planning_inputs import ARCHIVE, FACTS, LCCA, SCREEN, SEARCH, SMAA, SOLVE, VOI
from pavement_knowledge.agent_v5 import EMPTY, ROAD, tracing_v5
from pavement_knowledge.agent_v5.llm_client_v5 import compact_tool_contracts
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from scripts.agent_v5.inspect_langsmith_traces import privacy_issues
from scripts.agent_v5.evaluation_support import prepare_project


def reply(text, **fields):
    return dict(action_kind="direct_reply", route_kind="capabilities", direct_answer=text, **fields)


def test_screenshot_profile_change_and_catalog_reference(mock_agent):
    intro = "我可以结合检测记录解释病害，并按你的约束比较养护方案。"
    standard, first_calls = mock_agent(reply(intro), profile="standard")
    first = standard.chat("你是什么模型，有什么功能？", project_id=ROAD)
    assert intro in first.answer and "deepseek-chat" in first.answer and "预测" in first.answer
    assert first.final_source == "model_augmented" and not first.tool_calls
    lead = "按你想解决的问题选工具即可。"
    pro, calls = mock_agent(reply(lead), reply("第 3 个工具可以先指定要筛查的路线，再看哪些条件还需要补测。"))
    tools = pro.chat("你能够调用的养护决策用工具tools有哪些？", session_id=first.session_id)
    assert lead in tools.answer and "当前配置为" not in tools.answer
    assert all(name in tools.answer for name in compact_tool_contracts(pro.registry, pro.manager.get_project(ROAD)))
    assert "preview_maintenance_library" not in tools.answer
    assert all(label in tools.answer for label in ("规范", "筛查", "补测", "预测", "排序", "费用", "试排", "台账"))
    assert tools.final_source == "model_augmented" and not tools.receipts
    follow = pro.chat("你刚才说的第三个工具怎么用？", session_id=first.session_id)
    assert SCREEN in follow.answer and "路线" in follow.answer and "补测" in follow.answer
    assert follow.direct_answer_outcome == "supplemented" and "先指定" in follow.answer
    assert SOLVE not in follow.answer and not follow.tool_calls
    assert calls[-1][1]["referents"]["last_catalog"][2] == SCREEN
    assert first_calls[0][1]["tools"].keys() == calls[0][1]["tools"].keys()
    assert len(first_calls) == 1 and len(calls) == 2


@pytest.mark.parametrize("project", [ROAD, EMPTY, "ridge_pci"])
def test_offline_answers_follow_available_tools_and_survive_restart(tmp_path, project):
    if project == "ridge_pci":
        prepare_project(tmp_path, project)
    with closing(AgentV5(db_dir=tmp_path)) as a:
        intro = a.chat("你是什么模型，有什么功能？", project_id=project)
        assert "离线" in intro.answer and "规范" in intro.answer
        t = a.chat("请列出当前项目可用的工具和各自的用途。", session_id=intro.session_id)
        available = compact_tool_contracts(a.registry, a.manager.get_project(project))
        assert set(name for name in a.registry.tools if name in t.answer) == set(available)
        assert not t.receipts and not t.llm_usage and not t.tool_calls
        if project == EMPTY:
            assert set(available) == {SEARCH} and "导入" in t.answer
        if project == "ridge_pci":
            assert not set(available).intersection({ARCHIVE, LCCA, SOLVE, SMAA, VOI})
    with closing(AgentV5(db_dir=tmp_path)) as a:
        follow = a.chat("第一个工具怎么使用？", session_id=t.session_id)
        assert SEARCH in follow.answer and FACTS not in follow.answer and not follow.tool_calls
        unknown = a.chat("第999个工具怎么用？", session_id=t.session_id)
        assert unknown.route_kind == "clarify" and not unknown.tool_calls


def test_business_explanation_is_not_replaced_by_a_configuration(mock_agent):
    text = "可以用检测数据预测次年路况，具体精度还要结合当地数据验证。"
    a, calls = mock_agent(reply(text))
    turn = a.chat("你能进行路面性能预测吗？", project_id=ROAD)
    assert turn.answer == text and turn.final_source == "model_raw"
    assert not turn.receipts and not turn.draft_rejections and len(calls) == 1


def test_catalog_never_bypasses_evidence_verification(mock_agent):
    a, _ = mock_agent(reply("本项目预算 999 万元，已批准施工 [E99]。"))
    t = a.chat("有哪些养护工具？", project_id=ROAD)
    assert t.draft_rejections and t.final_source == "partial_results" and t.execution_issues
    assert "999" not in t.answer and "E99" not in t.answer and SOLVE in t.answer
    assert not t.tool_calls and t.verification.ok


def test_structured_multi_topic_and_trace_privacy(mock_agent, monkeypatch):
    remote = Mock()
    monkeypatch.setattr(tracing_v5, "open_tracer", lambda: dict(ls_client=remote, project_name="mock"))
    a, calls = mock_agent(reply("我能协助拟定研究方案。", capability_topics=["identity", "tools"]),
                          enable_tracing=True)
    t = a.chat("介绍一下你自己和手头的专业手段。", project_id=ROAD)
    assert "deepseek-v4-pro" in t.answer and SOLVE in t.answer and "拟定研究方案" in t.answer
    assert set(calls[0][1]["tool_guidance"]) == set(compact_tool_contracts(a.registry, a.manager.get_project(ROAD)))
    assert "preview_maintenance_library" not in calls[0][1]["tool_guidance"]
    root, = [c.kwargs for c in remote.update_run.call_args_list if not c.kwargs["parent_run_id"]]
    out = root["outputs"]
    assert out["proposed_route"] == out["route_kind"] == "capabilities"
    assert out["direct_answer_outcome"] == "supplemented"
    assert out["capability_topics"] == ["identity", "tools"]
    assert not privacy_issues(SimpleNamespace(**root), [t.message, t.answer, t.session_id])
    assert privacy_issues(SimpleNamespace(outputs={"capability_topics": ["private-text"]}))


def test_offline_capability_question_does_not_edit_or_recalculate_plan(tmp_path, agent):
    prepare_project(tmp_path, "basin_short")
    sid = agent.create_session("basin_short")
    agent.solve_portfolio("basin_short", {"budget_yuan": 420000}, session_id=sid)
    before = agent.get_session(sid)
    t = agent.chat("你能调用哪些养护决策工具？", session_id=sid)
    assert SOLVE in t.answer and not t.tool_calls
    after = agent.get_session(sid)
    assert before.constraints() == after.constraints() and before.plan_registry == after.plan_registry
    edit = agent.chat("预算改为38万元，其他条件不变，重新试排。", session_id=sid)
    assert edit.verification.ok and edit.latest_plan_id != before.latest_plan_id
    assert agent.get_session(sid).budget_yuan == 380000


@pytest.mark.parametrize("question,route,answer", [
    ("你跟普通 DeepSeek 在养护研究上有什么区别？", "capabilities",
     "这里可以连接本地养护资料和分析工具，并核对工程回执。"),
    ("不计算，只讨论如何设计路面养护方案的评价实验。", "discussion",
     "先固定对照方案和评价指标，再由独立人员盲评。"),
    ("SMAA 和 LCCA 在方法上各解决什么问题？", "discussion",
     "前者评估权重不确定时排序的稳定性，后者比较全寿命周期费用。"),
    ("把上面的研究思路改写成论文中的一段话。", "writing",
     "本研究以路面检测记录为基础，考察养护方案对不同权重的敏感性。"),
])
def test_open_explanations_are_preserved(mock_agent, question, route, answer):
    a, calls = mock_agent(reply(answer) | dict(route_kind=route))
    t = a.chat(question, project_id=ROAD)
    assert len(calls) == 1 and t.answer == answer and not t.tool_calls
    assert t.direct_answer_outcome == "preserved" and t.direct_answer_reason == "none"
    assert t.proposed_route == t.route_kind == route
    assert a.get_session(t.session_id).memory.dialogue_window[-1].confidence == "unverified"


def test_empty_workspace_and_unrequested_execution(mock_agent):
    a, calls = mock_agent(reply("可以共同设计研究思路。", capability_topics=["overview"]),
                          dict(action_kind="execute_tools", route_kind="domain",
                               actions=[dict(tool=SEARCH, params={"query": "养护工具"})]))
    t = a.chat("没导入项目，我还能做什么？", project_id=EMPTY)
    assert all(w in t.answer for w in ("研究思路", "导入", "规范"))
    assert "按预算试排" not in t.answer and not t.tool_calls
    tools = a.chat("这里能用哪些工具？", session_id=t.session_id)
    assert tools.proposed_route == "domain" and tools.route_kind == "capabilities"
    assert tools.proposal_vs_actual_diff == ["capability_guard"] and not tools.tool_calls
    assert SEARCH in tools.answer and SOLVE not in tools.answer and len(calls) == 2


def test_reference_and_authorized_execution_do_not_conflict(mock_agent):
    a, _ = mock_agent(reply("可按任务类型选择。"), reply("先指定目标年份和分析范围。"),
                      dict(action_kind="execute_tools", route_kind="facts", actions=[dict(tool=FACTS)]),
                      dict(answer="可按检测时间对照记录 [E1]。"))
    tools = a.chat("列出可以调用的工具。", project_id=ROAD)
    follow = a.chat("那第十一个呢？", session_id=tools.session_id)
    assert list(a.registry.tools)[10] in follow.answer and not follow.tool_calls
    execute = a.chat("请用工具查询广云有哪些养护记录。", session_id=tools.session_id)
    assert [r.tool_name for r in execute.receipts] == [FACTS] and execute.verification.ok


def test_wrong_identifiers_and_scope_are_not_advertised(mock_agent):
    a, _ = mock_agent(reply("这里可以调用 approve_and_dispatch。"),
                      reply(f"可用 {SOLVE} 做试排。"), reply("当前使用 deepseek-chat。"))
    for bad in ("approve_and_dispatch", SOLVE, "deepseek-chat"):
        t = a.chat("你是什么模型，有哪些工具？", project_id=EMPTY)
        assert bad not in t.answer and SEARCH in t.answer and "deepseek-v4-pro" in t.answer
        assert t.direct_answer_outcome == "rejected" and t.direct_answer_reason == "verification_failed"
        assert "unsupported_capability" in t.draft_rejections and not t.tool_calls


def test_unresolved_ordinal_and_plan_guard_report_overrides(mock_agent):
    a, _ = mock_agent(reply("请提供路线。"), reply("应按当前方案复核。"))
    for question in ("第三个工具怎么用？", "上一版方案用了什么模式？"):
        t = a.chat(question, project_id=ROAD)
        assert t.direct_answer_outcome == "overridden" and t.direct_answer_reason == "clarification_required"
        assert t.route_kind == "clarify" and not t.tool_calls


def test_topics_are_closed_and_only_for_direct_replies():
    from pydantic import ValidationError
    from pavement_knowledge.agent_v5.state_v5 import TurnDecisionV5

    with pytest.raises(ValidationError):
        TurnDecisionV5(**reply("请指定分析范围。", capability_topics=["private-text"]))
    with pytest.raises(ValidationError):
        TurnDecisionV5(action_kind="execute_tools", route_kind="analysis", actions=[dict(tool=FACTS)],
                       capability_topics=["tools"])


def test_complete_model_catalog_is_not_duplicated_or_reordered(mock_agent):
    from pavement_knowledge.agent_v5.llm_client_v5 import TOOL_GUIDANCE

    order = [k for k in reversed(TOOL_GUIDANCE) if k not in ("preview_maintenance_library", *REVIEW_TOOLS)]
    text = "\n".join(f"{i}. {k} {TOOL_GUIDANCE[k]}" for i, k in enumerate(order, 1))
    a, _ = mock_agent(reply(text), reply("要提供两个已保存的版本。"))
    t = a.chat("有哪些可调用的工具？", project_id=ROAD)
    assert t.answer == text and t.final_source == "model_raw"
    follow = a.chat("第一个怎么用？", session_id=t.session_id)
    assert order[0] in follow.answer and order[-1] not in follow.answer


def test_named_tool_help_and_ordinal_are_bound_to_visible_tools(agent):
    t = agent.chat(f"如何使用 {SCREEN}？", project_id=ROAD)
    assert SCREEN in t.answer and "筛查" in t.answer and not t.tool_calls
    missing = agent.chat(f"如何使用 {SOLVE}？", project_id=EMPTY)
    assert missing.route_kind == "clarify" and SOLVE not in missing.answer and not missing.tool_calls


def test_correct_catalog_count_does_not_authorize_an_engineering_quantity(mock_agent):
    from pavement_knowledge.agent_v5.llm_client_v5 import TOOL_GUIDANCE

    count = f"当前有 {len(TOOL_GUIDANCE.keys() - {'preview_maintenance_library', *REVIEW_TOOLS})} 个工具，建议先查检测记录。"
    a, _ = mock_agent(reply(count), reply(count+"预算 123 万元。"))
    first = a.chat("有多少个工具？", project_id=ROAD)
    assert first.direct_answer_outcome == "supplemented" and count in first.answer
    second = a.chat("有哪些工具？", session_id=first.session_id)
    assert second.direct_answer_outcome == "rejected" and "123" not in second.answer and SOLVE in second.answer


def test_report_status_is_traced_as_local_replacement(tmp_path, mock_agent):
    prepare_project(tmp_path, "basin_short")
    a, _ = mock_agent(reply("将按当前版本导出。") | {"route_kind": "delivery"})
    sid = a.create_session("basin_short")
    a.solve_portfolio("basin_short", {"budget_yuan": 420000}, session_id=sid)
    t = a.chat("导出报告", session_id=sid)
    assert t.delivery["plan_id"] == "plan_v1" and "将按当前版本导出" not in t.answer
    assert t.direct_answer_outcome == "overridden" and t.direct_answer_reason == "delivery_result"
    assert a.get_session(sid).memory.dialogue_window[-1].source == t.final_source == "local_direct"
    assert a.get_session_history(sid)[-1] == t


def test_catalog_uses_selected_route_and_rechecks_old_ordinals(tmp_path, mock_agent):
    import pandas as pd
    from pavement_knowledge.agent_v5.data_onboarding import propose_schema_mapping
    from pavement_knowledge.agent_v5.workspace_v5 import confirm_and_ingest

    prepare_project(tmp_path, "basin_short")
    full = pd.read_csv(tmp_path/"basin_short.csv").assign(route_id="R1")
    subset = full.assign(route_id="R2", segment_id=lambda df: "P"+df.segment_id, direction_code=None)
    source = tmp_path/"routes.csv"
    pd.concat([full, subset], ignore_index=True).to_csv(source, index=False)
    confirm_and_ingest("routes", source, propose_schema_mapping(source).mapping, projects_root=tmp_path/"projects")
    a, calls = mock_agent(reply("可按目标选择。"), reply("可计算费用。"), reply("可先按已有资料筛查。"))
    first = a.chat("R1 可用哪些工具？", project_id="routes")
    visible = list(calls[0][1]["tools"])
    assert LCCA in visible and LCCA in first.answer
    missing = a.chat(f"改看 R2，第{visible.index(LCCA)+1}个工具怎么用？", session_id=first.session_id)
    assert missing.route_kind == "clarify" and not missing.tool_calls and LCCA not in calls[1][1]["tools"]
    last = a.chat("R2 可用哪些工具？", session_id=first.session_id)
    assert set(n for n in a.registry.tools if n in last.answer) == set(calls[2][1]["tools"])
    assert VOI in last.answer and LCCA not in last.answer and not a.get_session(first.session_id).route_ids


def test_valid_tool_name_cannot_replace_a_different_catalog_reference(mock_agent):
    a, _ = mock_agent(reply("可以从检索开始。"), reply(f"第三个工具是 {SOLVE}。"))
    first = a.chat("有哪些工具？", project_id=ROAD)
    follow = a.chat("第三个工具怎么用？", session_id=first.session_id)
    assert follow.direct_answer_outcome == "rejected" and "unsupported_capability" in follow.draft_rejections
    assert SCREEN in follow.answer and SOLVE not in follow.answer and not follow.tool_calls
