"""Conversation regressions, including actual model-visible request cards and solver state."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import subprocess
import sys

from langgraph.checkpoint.sqlite import SqliteSaver
import pytest

from pavement_knowledge.agent_v5.plan_ledgers import PendingPlan
from pavement_knowledge.agent_v5.decision_loop_v1 import TOOLS as REVIEW_TOOLS
from pavement_knowledge.agent_v5.planning_inputs import ARCHIVE, COMPARE, FACTS, SCREEN, SEARCH, SOLVE
from pavement_knowledge.agent_v5.registry import parameter_model
from pavement_knowledge.agent_v5 import CONFIG, EMPTY, ROAD
from pavement_knowledge.agent_v5.llm_client_v5 import compact_tool_contracts
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.state_v5 import TurnDecisionV5
from scripts.agent_v5.evaluation_support import prepare_project, published, scenarios

PROJECT = "basin_short"


def tools(name, follow=False, **params):
    return dict(action_kind="execute_tools", route_kind="portfolio" if name == SOLVE else "analysis",
                actions=[dict(tool=name, params=params)], needs_followup=follow)


def test_plan_identity_followup_and_budget_only_restart(tmp_path, mock_agent):
    case = scenarios("dev")[0]
    with closing(AgentV5(db_dir=tmp_path)) as offline:
        initial = offline.chat("广云预算500万元试排，禁用就地热再生，安全预算上限40%。", project_id=ROAD)
        sid = initial.session_id
        before = offline.get_session(sid)
        assert published(offline, before, initial.receipts[0])
        for key, value in case["setup"]["plans"][0].items():
            assert getattr(before, key) == value

    def inspect_context(card):
        assert card["dialogue_window"][-1]["assistant"] == identity.answer
        assert card["dialogue_window"][-2]["assistant"] and card["active_topic"] == "capabilities"
        assert card["referents"]["last_mode_domain"] == "capabilities"
        assert card["engineering_state"]["latest_plan_id"] == before.latest_plan_id
        assert set(card["runtime_capabilities"]["profiles"]) == set(CONFIG["profiles"])
        return dict(action_kind="direct_reply", route_kind="capabilities", direct_answer="请查看当前模型配置。")

    live, calls = mock_agent(inspect_context, tools(SOLVE, budget_yuan=4_000_000),
                             {"answer": "预算变化后仍需核对连续施工条件。[E1]"})
    identity, follow, resume = (t["message"] for t in case["turns"])
    identity = live.chat(identity, session_id=sid)
    assert not calls and not identity.tool_calls and identity.profile == "pro"
    assert "deepseek-v4-pro" in identity.answer and "high" in identity.answer
    follow = live.chat(follow, session_id=sid)
    assert len(calls) == 1 and not follow.tool_calls
    assert all(x in follow.answer for x in ("deepseek-chat", "标准", "离线", "high"))
    assert live.get_session(sid).constraints() == before.constraints()
    assert live.get_session(sid).plan_registry == before.plan_registry
    result = live.chat(resume, session_id=sid)
    state = live.get_session(sid)
    assert published(live, state, result.receipts[0]) and result.invalidated == ["milp"]
    assert [c.tool for c in result.tool_calls] == [SOLVE]
    assert state.constraints() == before.constraints() | {"budget_yuan": 4_000_000}
    assert state.previous_plan_id == before.latest_plan_id
    assert len(calls) == live.client.ledger.calls == 3
    assert {"smaa", "lcca", "forecast", "facts"} <= set(result.reused)


def test_four_mode_referents_and_clarification(tmp_path):
    prepare_project(tmp_path, PROJECT)
    with closing(AgentV5(db_dir=tmp_path)) as agent:
        sid = agent.create_session(PROJECT)
        first = agent.chat("42万元纯候选试排", session_id=sid)
        second = agent.chat("38万元允许连接重排", session_id=sid)
        assert first.latest_plan_id != second.latest_plan_id
    with closing(AgentV5(db_dir=tmp_path)) as agent:
        initial = agent.get_session(sid)
        for question, pid in (("上一版方案用了什么模式", initial.previous_plan_id),
                              ("当前方案采用何种模式？", initial.latest_plan_id)):
            t = agent.chat(question, session_id=sid)
            assert pid in t.answer and initial.plan_registry[pid].params["gap_mode"] in t.answer
            assert not t.tool_calls and t.verification.ok
        agent.chat("你现在用的是什么模型？", session_id=sid)
        t = agent.chat("把它换成另一种模式", session_id=sid)
        assert t.answer.count("？") == 1 and "方案" in t.answer and "对话" in t.answer and not t.tool_calls
        assert agent.get_session(sid).memory.referents.pending_clarification
        capabilities = agent.chat("除了 Pro 还有什么模式", session_id=sid)
        assert not capabilities.tool_calls and "deepseek-chat" in capabilities.answer
        discussion = agent.chat("养护决策有哪些模式", session_id=sid)
        assert [a.tool for a in discussion.tool_calls] == [SEARCH]
        assert discussion.evidence_status == "relevant_verified"
        after = agent.get_session(sid)
        assert after.constraints() == initial.constraints() and after.plan_registry == initial.plan_registry
        assert after.memory.referents.last_mode_domain == "domain"


def test_general_and_clarify_single_request(mock_agent):
    agent, calls = mock_agent(
        dict(action_kind="direct_reply", route_kind="discussion", direct_answer="先对照横断面和芯样。"),
        dict(action_kind="direct_reply", route_kind="writing", direct_answer="建议核实车辙深度并记录层间状况。"),
        dict(action_kind="clarify", route_kind="clarify", clarify_question="你指对话配置还是养护方案？"),
        profile="standard")
    sid = agent.create_session()
    for i, question in enumerate(("车辙成因如何判别？", "把上文改成技术说明", "把它换成另一种模式"), 1):
        t = agent.chat(question, session_id=sid)
        assert len(calls) == i and len(t.llm_usage) == 1 and not t.tool_calls
        assert t.final_source == "model_raw" and t.evidence_status == "not_applicable"
        body, card = calls[-1]
        assert body["model"] == "deepseek-chat" and "thinking" not in body and "reasoning_effort" not in body
        assert set(card["tools"]) == {SEARCH}
    assert calls[1][1]["dialogue_window"][-1]["assistant"] == "先对照横断面和芯样。"
    assert agent.get_session(sid).memory.referents.pending_clarification == t.answer


def test_compact_contracts_and_single_tool_no_replan(mock_agent):
    agent, calls = mock_agent(tools(FACTS, route_id="G80_GUANGYUN"), {"answer": "结合检测年份复核。[E1]"})
    schemas = {n: parameter_model(f).model_json_schema() for n, f in agent.registry.tools.items()}
    compact = compact_tool_contracts(agent.registry, agent.manager.get_project(ROAD))

    def size(data):
        return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())

    assert set(compact) == set(schemas) - {"preview_maintenance_library", *REVIEW_TOOLS}
    assert size(compact) < size(schemas) * .4
    assert "Scenario-Full" not in str(compact[ARCHIVE]) and "medium" in str(compact[ARCHIVE])
    for name in compact:
        assert set(compact[name]) == set(schemas[name]["properties"])
    t = agent.chat("只查广云的工程事实。", project_id=ROAD)
    assert calls[0][1]["tools"] == compact and "tools" not in calls[1][1]
    assert calls[0][0]["thinking"] == {"type": "enabled"} and calls[0][0]["reasoning_effort"] == "high"
    assert [u["purpose"] for u in t.llm_usage] == ["decide_turn", "synthesize"]
    assert t.tool_rounds == 1 and t.verification.ok and "复核" in t.answer
    assert t.draft_status == "accepted_raw" and t.final_source == "model_raw"
    assert all(t.stage_latencies_ms.get(k, 0) > 0 for k in (
        "load_context", "decide_turn", "execute_tools", "synthesize_and_verify", "persist_turn"))
    assert "PRIVATE-REASONING" not in t.model_dump_json()


def test_leading_unit_survives_restart_and_single_turn_dependencies(tmp_path):
    with closing(AgentV5(db_dir=tmp_path)) as agent:
        first = agent.chat("未来五年衰减最快的路段有哪些？", project_id=ROAD)
        sid = first.session_id
        forecast, = first.receipts
        row = forecast.result["rapid_decay"][0]
        assert row["target_year"] == 2030 and row["drop_points"] > 0
        assert row["segment_id"] in first.answer
        assert agent.get_session(sid).memory.referents.last_leading_segment == row["segment_id"]
    with closing(AgentV5(db_dir=tmp_path)) as agent:
        t = agent.chat("第一段为什么", session_id=sid)
        facts, = t.receipts
        assert facts.tool_name == FACTS and facts.params["segment_id"] == row["segment_id"]
        assert facts.result["units"][0]["segment_id"] == row["segment_id"]
        assert "预测" in t.answer and "因果" in t.answer and t.verification.ok
        combined = agent.chat("先预测广云未来三年衰减，再追溯衰减最快单元的六层工程事实", project_id=ROAD)
        assert combined.tool_rounds == 2 and [a.tool for a in combined.tool_calls] == [ARCHIVE, FACTS]
        assert combined.receipts[0].result["rapid_decay"][0]["segment_id"] == combined.receipts[1].params["segment_id"]


def test_live_dependency_uses_receipt_and_duplicate_stops(mock_agent):
    def followup(card):
        first = card["receipts"][0]["result"]["rapid_decay"][0]["segment_id"]
        return tools(FACTS, True, segment_id=first)

    agent, calls = mock_agent(tools(ARCHIVE, True, target_year=2030), followup, followup,
                             {"answer": "预测降幅与历史记录需要分开解释。[E1]"})
    t = agent.chat("预测五年衰减并说明首位单元的工程事实", project_id=ROAD)
    assert len(calls) == 3 and t.tool_rounds == 2 and t.stop_reason == "duplicate_call"
    assert t.final_source == "partial_results" and t.execution_issues[0].code == "duplicate_call"
    assert t.receipts[0].result["rapid_decay"][0]["segment_id"] == t.receipts[1].params["segment_id"]


@pytest.mark.parametrize("case", scenarios("dev")[6:12], ids=lambda c: c["group"])
def test_six_single_tools_match_direct_calls(agent, tmp_path, case):
    project = case["project_id"]
    if project != ROAD:
        prepare_project(tmp_path, project)
    spec, = case["turns"]
    tool, = spec["expect"]["tools"]
    t = agent.chat(spec["message"], project_id=project)
    assert t.verification.ok and t.tool_rounds == 1 and not t.llm_usage
    assert [a.tool for a in t.tool_calls] == [tool]
    direct = agent.registry.execute(tool, dict(project_id=project, **spec["expect"]["params"]))
    assert t.receipts[0].params == direct.params and t.receipts[0].result == direct.result
    assert t.receipts[0].execution_mode == direct.execution_mode
    assert agent.get_session(t.session_id).budget_yuan is None


def test_failed_solve_and_rejected_receipt_rollback_atomic(agent, tmp_path, monkeypatch):
    prepare_project(tmp_path, PROJECT)
    ok = agent.chat("42万元试排", project_id=PROJECT)
    sid = ok.session_id
    before = agent.get_session(sid)
    root = agent.manager.plans_dir(PROJECT)
    execute = agent.registry.execute

    def fault(name, params):
        if name == SOLVE:
            raise RuntimeError("private tool exception")
        return execute(name, params)

    def tamper(name, params):
        r = execute(name, params)
        if name == SOLVE:
            assert not (root/"plan_v2").exists()
            r.result["spend_yuan"] += 1
        return r

    for fn, message in ((fault, "改为30万元纯候选重排"), (execute, "改成100元试排"),
                        (tamper, "改为32万元重排并生成年度报告")):
        monkeypatch.setattr(agent.registry, "execute", fn)
        t = agent.chat(message, session_id=sid)
        assert not t.plan_events and not t.delivery and t.latest_plan_id == before.latest_plan_id
        if fn is fault:
            assert t.stop_reason == "tool_failed" and not t.verification.ok
            assert [a.tool for a in t.tool_calls] == [SOLVE] and not t.receipts
        else:
            assert not t.verification.ok if fn is tamper else t.stop_reason == "solve_failed"
        after = agent.get_session(sid)
        assert after.constraints() == before.constraints() and after.plan_registry == before.plan_registry
        assert after.upstream_cache == before.upstream_cache and not t.invalidated
        assert sorted(p.name for p in root.iterdir()) == [before.latest_plan_id]
        assert after.memory.dialogue_window[-1].source == t.final_source
    monkeypatch.setattr(agent.registry, "execute", execute)
    retry = agent.chat("改为32万元重排", session_id=sid)
    assert retry.latest_plan_id == "plan_v2"
    diff = agent.chat("比较这两版方案", session_id=sid)
    assert diff.receipts[0].tool_name == COMPARE and diff.verification.ok
    export = agent.chat("导出报告", session_id=sid)
    assert export.delivery["plan_id"] == retry.latest_plan_id and len(export.delivery["ledgers"]) == 6


@pytest.mark.parametrize("failure", ["publish", "checkpoint"])
def test_failed_publication_is_atomic_across_restart(tmp_path, monkeypatch, failure):
    prepare_project(tmp_path, PROJECT)
    with closing(AgentV5(db_dir=tmp_path)) as agent:
        first = agent.chat("42万元纯候选试排", project_id=PROJECT)
        sid = first.session_id
        before = agent.get_session(sid)
        root = agent.manager.plans_dir(PROJECT)
        snapshot = (root / first.latest_plan_id / "snapshot.json").read_bytes()

        def fail(*args, **kwargs):
            assert (root / "plan_v2").exists() == (failure == "checkpoint")
            raise OSError(f"simulated {failure} failure")

        with monkeypatch.context() as patch:
            if failure == "publish":
                patch.setattr(PendingPlan, "publish", fail)
            else:
                patch.setattr(SqliteSaver, "put", fail)
            with pytest.raises(OSError, match=f"simulated {failure} failure"):
                agent.chat("改为30万元允许连接重排", session_id=sid)
        assert agent.get_session(sid) == before
        assert agent.get_session_history(sid) == [first]
        assert list(root.iterdir()) == [root / first.latest_plan_id]
        assert (root / first.latest_plan_id / "snapshot.json").read_bytes() == snapshot

    with closing(AgentV5(db_dir=tmp_path)) as restarted:
        assert restarted.get_session(sid) == before
        assert restarted.get_session_history(sid) == [first]
        assert "pure_candidates" in restarted.chat("当前方案采用什么模式？", session_id=sid).answer
        retry = restarted.chat("改为30万元允许连接重排", session_id=sid)
        assert retry.turn_idx == 3 and retry.latest_plan_id == "plan_v2"
        assert published(restarted, restarted.get_session(sid), retry.receipts[0])


@pytest.mark.parametrize("when", ["before_commit", "after_commit"])
def test_process_exit_during_publication_recovers_only_uncommitted_plan(tmp_path, when):
    prepare_project(tmp_path, PROJECT)
    with closing(AgentV5(db_dir=tmp_path)) as agent:
        sid = agent.chat("42万元试排", project_id=PROJECT).session_id
        root = agent.manager.plans_dir(PROJECT)
    # A real process exit bypasses both the graph's and the publication's finally blocks.
    child = """
import os, sys
from langgraph.checkpoint.sqlite import SqliteSaver
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5

agent = AgentV5(db_dir=sys.argv[1], mode="offline")
put = SqliteSaver.put
def interrupt(*args, **kwargs):
    if sys.argv[3] == "after_commit":
        put(*args, **kwargs)
    os._exit(73)
SqliteSaver.put = interrupt
agent.chat("改为30万元重排", session_id=sys.argv[2])
"""
    process = subprocess.run([sys.executable, "-B", "-c", child, str(tmp_path), sid, when], timeout=60)
    assert process.returncode == 73 and (root / "plan_v2").is_dir()
    committed = when == "after_commit"
    with closing(AgentV5(db_dir=tmp_path)) as restarted:
        state = restarted.get_session(sid)
        assert state.budget_yuan == (300000 if committed else 420000)
        assert state.latest_plan_id == ("plan_v2" if committed else "plan_v1")
        assert {p.name for p in root.iterdir()} == set(state.plan_registry)
        history = restarted.get_session_history(sid)
        assert len(history) == state.turn_count == (2 if committed else 1)
        assert published(restarted, state, history[-1].receipts[0])
        assert not restarted.store.conn.execute("SELECT 1 FROM publishing").fetchone()


def test_rolling_memory_and_concurrency(agent):
    sid = agent.create_session(EMPTY)
    n = CONFIG["dialogue_window_turns"] + 2
    with ThreadPoolExecutor(4) as pool:
        turns = list(pool.map(lambda i: agent.chat(f"讨论车辙机理 {i}", session_id=sid), range(n)))
    assert sorted(t.turn_idx for t in turns) == list(range(1, n+1))
    history = agent.get_session_history(sid)
    assert isinstance(agent.store.saver, SqliteSaver) and len(history) == n
    assert agent.store.path.name == "checkpoints_v5.sqlite3"
    assert agent.store.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    window = agent.get_session(sid).memory.dialogue_window
    assert len(window) == n - 2 and [x.user for x in window] == [t.message for t in history[-len(window):]]
    assert all(x.profile == "offline" and x.source and x.confidence for x in window)


@pytest.mark.parametrize("bad", [
    {"action_kind": "direct_reply", "direct_answer": "好", "updates": {"budget_yuan": 1}},
    {"action_kind": "clarify", "clarify_question": "确认吗？", "actions": [{"tool": SCREEN}]},
    {"action_kind": "execute_tools", "actions": [{"tool": "dispatch"}]},
    {"action_kind": "execute_tools", "actions": []},
])
def test_incompatible_decisions_fail_closed(bad):
    with pytest.raises(ValueError):
        TurnDecisionV5(route_kind="analysis", **bad)


def test_current_config_and_profile_names_are_scoped(mock_agent):
    a, requests = mock_agent(dict(action_kind="direct_reply", route_kind="discussion", direct_answer="可以解释数据列。"))
    for prompt in ("当前模型是什么？", "你当前的思考强度是多少？", "当前配置是什么？"):
        t = a.chat(prompt)
        assert not requests and "deepseek-v4-pro" in t.answer and "high" in t.answer
    result = a.chat("如何理解 PCI_standard_t 这个指标？")
    assert result.route_kind == "discussion" and result.answer == "可以解释数据列。"


def test_max_rounds_and_cache_guard(mock_agent):
    a, requests = mock_agent(*(tools(FACTS, True, limit=i) for i in (1, 2, 3)),
                             {"answer": "先核对各批抽样范围。"})
    t = a.chat("分批查询广云工程事实", project_id=ROAD)
    assert t.tool_rounds == CONFIG["max_tool_rounds"] == 3 and len(requests) == 3
    assert t.execution_issues[0].code == "max_tool_rounds"
    assert t.stop_reason == "max_tool_rounds" and t.verification.ok


def test_reused_receipts_are_bound_to_original_mode(agent, tmp_path):
    prepare_project(tmp_path, PROJECT)
    sid = agent.create_session(PROJECT)
    original = agent.chat("只做 SMAA 排序", session_id=sid)
    repeated = agent.chat("只做 SMAA 排序", session_id=sid)
    r, = repeated.receipts
    assert r.cached_reuse and r.execution_mode == "archived_query" and repeated.verification.ok
    assert r.source_execution_mode == original.receipts[0].execution_mode
    assert all(c.execution_mode == "archived_query" for c in repeated.claims)


def test_guard_does_not_publish_unrequested_edits(mock_agent, tmp_path):
    prepare_project(tmp_path, PROJECT)
    decision = tools(SOLVE, budget_yuan=420000)
    a, requests = mock_agent(decision, decision)
    for message in ("只说明预算42万元的含义，不要计算", "写一段42万元预算说明"):
        t = a.chat(message, project_id=PROJECT)
        assert not t.tool_calls and not t.plan_events and not a.get_session(t.session_id).budget_yuan
    assert len(requests) == 2


def test_live_dependent_calls_in_same_proposal_use_fresh_leader(mock_agent):
    proposal = tools(ARCHIVE, target_year=2030)
    proposal["actions"].append(dict(tool=FACTS))
    a, requests = mock_agent(proposal, {"answer": "以实际首位单元核对历史资料 [E2]。"})
    t = a.chat("预测未来五年衰减，追溯首位单元工程事实", project_id=ROAD)
    assert t.tool_rounds == 2 and len(requests) == 2 and t.verification.ok
    assert t.receipts[1].params["segment_id"] == t.receipts[0].result["rapid_decay"][0]["segment_id"]


def test_different_sessions_have_disjoint_dialogue_and_scope(agent):
    inputs = ["广云", "新博"]
    with ThreadPoolExecutor(2) as pool:
        turns = list(pool.map(lambda name: agent.chat(f"查{name}的工程事实", project_id=ROAD), inputs))
    for name, t in zip(inputs, turns, strict=True):
        state = agent.get_session(t.session_id)
        assert state.turn_count == 1 and name in state.memory.dialogue_window[0].user
        assert state.memory.referents.last_route_ids == [t.receipts[0].params["route_id"]]
    assert turns[0].receipts[0].params["route_id"] != turns[1].receipts[0].params["route_id"]


@pytest.mark.parametrize("question", [
    "不要按 42 万元试排。", "请查询工程事实，不要按30万元重排。",
    "是否按42万元试排？", "请解释按42万元试排的含义。", "42万元", "按42万元、38万元重排。",
])
def test_portfolio_requires_an_affirmative_command_even_with_a_model_proposal(mock_agent, tmp_path, question):
    prepare_project(tmp_path, PROJECT)
    a, calls = mock_agent(tools(SOLVE))
    sid = a.create_session(PROJECT)
    a.solve_portfolio(PROJECT, {"budget_yuan": 380000}, session_id=sid)
    before = a.get_session(sid)
    turn = a.chat(question, session_id=sid)
    assert turn.route_kind == "clarify" and not turn.tool_calls and not turn.plan_events
    assert a.get_session(sid).engineering_state == before.engineering_state
    assert len(calls) == 1 and not (a.manager.plans_dir(PROJECT)/"plan_v2").exists()


def test_denied_portfolio_is_blocked_offline(agent):
    for text in ("不要按 500 万元试排。", "请查询广云工程事实，不要按300万元重排。"):
        turn = agent.chat(text, project_id=ROAD)
        assert SOLVE not in {a.tool for a in turn.tool_calls}
        assert not turn.latest_plan_id and not turn.plan_events


@pytest.mark.parametrize("name, params", [
    (FACTS, {"as_of_year": 2025}), (FACTS, {"as_of_year": None}),
    ("predict_pavement_performance", {"as_of_year": 2025}), (ARCHIVE, {"target_year": 2026}),
])
def test_model_cannot_escape_historical_cutoff(mock_agent, name, params):
    a, calls = mock_agent(tools(name, **params))
    t = a.chat("截至2024年，查广云工程事实和预测。", project_id=ROAD)
    assert not t.tool_calls and not t.receipts and t.stop_reason == "invalid_parameters"
    assert len(calls) == 1 and a.get_session(t.session_id).as_of_year == 2025


def test_historical_cutoff_survives_dependency_round(mock_agent):
    a, calls = mock_agent(tools(FACTS, True), tools(ARCHIVE), {"answer": "按历史检测记录核查 [E1]。"})
    t = a.chat("截至2024年，查广云工程事实和预测。", project_id=ROAD)
    assert [x.tool for x in t.tool_calls] == [FACTS] and t.receipts[0].params["as_of_year"] == 2024
    assert t.stop_reason == "invalid_parameters" and len(calls) == 2 and t.execution_issues
    assert a.get_session(t.session_id).as_of_year == 2024


@pytest.mark.parametrize("params", [{"route_ids": ["BS-17"]}, {"segment_ids": ["BS01"]}])
def test_model_cannot_narrow_an_authorized_network_solve(mock_agent, tmp_path, params):
    prepare_project(tmp_path, PROJECT)
    a, calls = mock_agent(tools(SOLVE, **params))
    t = a.chat("全网按42万元试排。", project_id=PROJECT)
    assert not t.tool_calls and not t.plan_events and t.stop_reason == "invalid_parameters"
    assert len(calls) == 1 and not a.store.conn.execute("SELECT 1 FROM stage_frames").fetchone()


def test_solver_keys_follow_normalized_form_scope(agent, tmp_path):
    prepare_project(tmp_path, PROJECT)
    sid = agent.create_session(PROJECT)
    keys = []
    for segments in (["BS01", "BS00", "BS01", "BS02", "BS03"], [], ["BS00", "BS01", "BS02", "BS03"]):
        r = agent.solve_portfolio(PROJECT, {"budget_yuan": 420000, "segment_ids": segments}, session_id=sid)
        assert r.params["segment_ids"] == (sorted(set(segments)) or None)
        keys.append(dict(agent.store.conn.execute("SELECT stage,context_key FROM stage_frames WHERE session_id=?", (sid,))))
    assert keys[0] == keys[2] and keys[0].keys() == keys[1].keys() and "forecast" in keys[0]
    assert all(keys[0][stage] != keys[1][stage] for stage in keys[0])


@pytest.mark.parametrize("origin", [2024, None])
def test_form_checks_effective_year_before_caching_or_publishing(agent, tmp_path, origin):
    prepare_project(tmp_path, PROJECT)
    sid = agent.create_session(PROJECT)
    with pytest.raises(ValueError, match="当前年"):
        agent.solve_portfolio(PROJECT, {"budget_yuan": 420000, "as_of_year": origin}, session_id=sid)
    assert not agent.store.conn.execute("SELECT 1 FROM stage_frames").fetchone()
    assert not agent.session_snapshot(sid).plan_registry


def test_read_only_scope_does_not_change_active_plan_or_budget_edit(agent):
    first = agent.chat("广云预算500万元试排，禁用就地热再生，安全预算上限40%。", project_id=ROAD)
    sid = first.session_id
    before = agent.get_session(sid)
    query = agent.chat("只查新博的工程事实", session_id=sid)
    assert query.receipts[0].params["route_id"] != before.route_ids[0]
    assert agent.get_session(sid).constraints() == before.constraints()
    again = agent.chat("再查一次工程事实", session_id=sid)
    assert again.receipts[0].params["route_id"] == query.receipts[0].params["route_id"]
    changed = agent.chat("回到刚才的方案，只把预算降到400万，其他条件不变", session_id=sid)
    assert changed.plan_events and changed.verification.ok
    assert changed.receipts[0].params == first.receipts[0].params | {"budget_yuan": 4000000}
    assert agent.get_session(sid).constraints() == before.constraints() | {"budget_yuan": 4000000}
    assert {"smaa", "lcca", "forecast"} <= set(changed.reused)


def test_prior_operation_is_a_reference_only_and_a_separate_edit_can_authorize_a_solve(agent, tmp_path):
    prepare_project(tmp_path, PROJECT)
    sid = agent.create_session(PROJECT)
    agent.solve_portfolio(PROJECT, {"budget_yuan": 440000, "cost_basis": "mid"}, session_id=sid)
    reference = agent.chat("回到上次的试排。", session_id=sid)
    assert reference.route_kind == "clarify" and not reference.plan_events and not reference.tool_calls
    edit = agent.chat("回到上次的试排，预算减少6万元。", session_id=sid)
    assert edit.plan_events and edit.verification.ok and edit.latest_plan_id == "plan_v2"
    assert edit.receipts[0].params["budget_yuan"] == 380000 and edit.receipts[0].params["cost_basis"] == "mid"
    ambiguous = agent.chat("回到 plan_v1 的方案，预算减少6万元。", session_id=sid)
    assert not ambiguous.plan_events and not ambiguous.tool_calls and ambiguous.latest_plan_id == "plan_v2"


def test_explicit_plan_ids_bind_to_registry_not_routes(agent, tmp_path):
    prepare_project(tmp_path, PROJECT)
    sid = agent.create_session(PROJECT)
    for budget in (420000, 380000):
        agent.solve_portfolio(PROJECT, {"budget_yuan": budget}, session_id=sid)
    diff = agent.chat("比较 plan_v1 和 plan_v2 这两个方案", session_id=sid)
    assert diff.verification.ok and diff.receipts[0].params["plan_a"] == "plan_v1"
    assert diff.receipts[0].params["plan_b"] == "plan_v2"
    read = agent.chat("查看 plan_v1 的台账06", session_id=sid)
    assert read.verification.ok and read.receipts[0].params["plan_id"] == "plan_v1"
    assert "420,000.00" in read.answer and read.latest_plan_id == "plan_v2" and not read.plan_events
    assert not agent.chat("比较 plan_v2 与 plan_v99", session_id=sid).tool_calls
    assert not agent.chat("比较 plan_v1 和 plan_v2，路线 R404", session_id=sid).tool_calls


@pytest.mark.parametrize("text,scenario,target", [
    ("高增长情景下未来五年衰减", "high", 2030), ("低增长预测至2028年", "low", 2028),
    ("未来两年中增长预测", "medium", 2027),
])
def test_explicit_traffic_scenario_and_target_override_model_defaults(mock_agent, text, scenario, target):
    a, calls = mock_agent(tools(ARCHIVE, scenario="Scenario-Full", target_year=2026))
    t = a.chat(text, project_id=ROAD)
    receipt, = t.receipts
    assert receipt.params["scenario"] == scenario and receipt.params["target_year"] == target
    assert {(r["scenario"], r["target_year"]) for r in receipt.result["envelope"]} == {(scenario, target)}
    assert t.verification.ok and len(calls) == 1


def test_two_leaders_are_independent_and_ambiguous_trace_clarifies(agent):
    sid = agent.create_session(ROAD)
    forecast = agent.chat("预测未来五年衰减", session_id=sid).receipts[0]
    ranking = agent.chat("只做 SMAA 排序", session_id=sid).receipts[0]
    decay = forecast.result["rapid_decay"][0]["segment_id"]
    priority = ranking.result["rankings"][0]["segment_id"]
    assert decay != priority
    ambiguous = agent.chat("追溯首位单元的工程事实", session_id=sid)
    assert ambiguous.route_kind == "clarify" and not ambiguous.tool_calls
    for question, expected in (("刚才衰减最快的单元为什么排第一？", decay),
                               ("追溯刚才 SMAA 排序首位的工程事实", priority)):
        traced = agent.chat(question, session_id=sid)
        assert [a.tool for a in traced.tool_calls] == [FACTS]
        assert traced.receipts[0].params["segment_id"] == expected
        assert traced.verification.ok


def test_export_waits_for_checkpoint_and_retry_uses_committed_plan(agent, tmp_path, monkeypatch):
    prepare_project(tmp_path, PROJECT)
    sid = agent.create_session(PROJECT)
    agent.solve_portfolio(PROJECT, {"budget_yuan": 420000}, session_id=sid)
    before = agent.get_session(sid)
    dest = tmp_path/"deliveries"

    def fail(*args, **kwargs):
        assert not dest.exists()
        raise OSError("checkpoint write failed")

    with monkeypatch.context() as patch:
        patch.setattr(SqliteSaver, "put", fail)
        with pytest.raises(OSError, match="checkpoint write failed"):
            agent.chat("改为35万元重排并生成年度报告", session_id=sid, export_dir=dest)
    assert agent.get_session(sid) == before and not dest.exists()
    retry = agent.chat("改为30万元重排并生成年度报告", session_id=sid, export_dir=dest)
    assert retry.delivery["plan_id"] == retry.latest_plan_id == "plan_v2"
    assert len(retry.delivery["ledgers"]) == 6 and agent.get_session_history(sid) == [retry]
    assert "300,000.00" in (dest/PROJECT/"plan_v2"/"annual_report.md").read_text()


@pytest.mark.parametrize("question", ["只查工程事实。", "查工程事实，不要导出报告。", "说明年度报告的用途。",
                                      "不要查询并导出报告。", "是否查询并导出报告？"])
def test_model_delivery_label_is_not_export_authorization(mock_agent, tmp_path, question):
    prepare_project(tmp_path, PROJECT)
    a, _ = mock_agent(tools(FACTS) | {"route_kind": "delivery"}, {"answer": "依据本轮记录 [E1]。"})
    sid = a.create_session(PROJECT)
    a.solve_portfolio(PROJECT, {"budget_yuan": 420000}, session_id=sid)
    turn = a.chat(question, session_id=sid)
    assert turn.verification.ok and turn.receipts and not turn.delivery and not a.reports.exists()
    assert "已按" not in turn.answer


def test_failed_verification_cannot_export_an_existing_plan(mock_agent, tmp_path, monkeypatch):
    prepare_project(tmp_path, PROJECT)
    a, _ = mock_agent(tools(FACTS) | {"route_kind": "delivery"})
    sid = a.create_session(PROJECT)
    a.solve_portfolio(PROJECT, {"budget_yuan": 420000}, session_id=sid)
    execute = a.registry.execute

    def tampered(name, params):
        return execute(name, params).model_copy(update={"input_data_version": "unbound"})

    monkeypatch.setattr(a.registry, "execute", tampered)
    turn = a.chat("查询工程事实并导出报告。", session_id=sid)
    assert not turn.verification.ok and not turn.delivery and not a.reports.exists()


def test_verified_explicit_delivery_can_export_after_read_only_tools(mock_agent, tmp_path):
    prepare_project(tmp_path, PROJECT)
    a, _ = mock_agent(tools(FACTS) | {"route_kind": "delivery"}, {"answer": "以检测记录为准 [E1]。"})
    sid = a.create_session(PROJECT)
    a.solve_portfolio(PROJECT, {"budget_yuan": 420000}, session_id=sid)
    t = a.chat("查询工程事实并导出报告。", session_id=sid)
    assert t.verification.ok and t.delivery["plan_id"] == "plan_v1" and not t.plan_events
    assert "[E1]" in t.answer and "plan_v1" in t.answer
    assert a.get_session_history(sid) == [t]


def test_search_first_does_not_bypass_cutoff_on_later_forecast(mock_agent):
    q = "截至2024年，检索微表处条文并查询工程事实和预测"
    a, _ = mock_agent(tools(SEARCH, True, query=q), tools(ARCHIVE, target_year=2030))
    t = a.chat(q, project_id=ROAD)
    assert [r.tool_name for r in t.receipts] == [SEARCH]
    assert t.stop_reason == "invalid_parameters" and t.verification.ok
    assert a.get_session(t.session_id).as_of_year == 2025 and not t.invalidated


def test_reverse_ranking_order_keeps_both_sources_after_restart(agent, tmp_path):
    sid = agent.create_session(ROAD)
    a = agent.chat("只做 SMAA 排序", session_id=sid)
    b = agent.chat("未来三年哪个路段预测衰减最快？", session_id=sid)
    with closing(AgentV5(db_dir=tmp_path)) as reopened:
        refs = reopened.get_session(sid).memory.referents
        assert set(refs.leaders) == {"decision", "forecast"} and refs.last_leading_segment is None
        for kind, turn, key in (("decision", a, "rankings"), ("forecast", b, "rapid_decay")):
            ref, receipt = refs.leaders[kind], turn.receipts[0]
            assert (ref.receipt_id, ref.turn_idx, ref.tool_name) == (receipt.receipt_id, turn.turn_idx, receipt.tool_name)
            assert ref.segment_id == receipt.result[key][0]["segment_id"]
            assert ref.route_id == reopened.manager.segment_routes(ROAD)[ref.segment_id]
        for q, kind in (("解释一下优先级第一的原因", "decision"), ("预测榜首为何降幅大？", "forecast")):
            t = reopened.chat(q, session_id=sid)
            assert t.verification.ok and t.receipts[0].params["segment_id"] == refs.leaders[kind].segment_id


def test_read_only_history_uses_separate_cache_from_an_active_portfolio(agent, tmp_path):
    prepare_project(tmp_path, "basin_no_fwd")
    sid = agent.create_session("basin_no_fwd")
    agent.solve_portfolio("basin_no_fwd", {"budget_yuan": 420000, "cost_basis": "mid"}, session_id=sid)
    active = agent.get_session(sid).engineering_state
    read = agent.chat("截至2025年只查单元 BS01 的工程事实", session_id=sid)
    session = agent.get_session(sid)
    assert session.engineering_state == active
    assert session.query_state().as_of_year == 2025 and read.receipts[0].params["as_of_year"] == 2025
    assert max(row["as_of_year"] for row in read.receipts[0].result["historical_metrics"]) == 2025
    repeated = agent.chat("再查工程事实", session_id=sid)
    assert repeated.receipts[0].cached_reuse and repeated.receipts[0].params["segment_id"] == "BS01"
    r = agent.solve_portfolio("basin_no_fwd", {"budget_yuan": 380000}, session_id=sid)
    assert r.params == active.plan_registry[active.latest_plan_id].params | {"budget_yuan": 380000}
    assert agent.get_session(sid).query_context is None


def test_ui_quick_portfolio_and_multiturn_budget_edit_offline(agent):
    sid_quick = agent.create_session(ROAD)
    quick = agent.chat("请按 500 万元预算试排连片投资组合。", session_id=sid_quick)
    assert SOLVE in {a.tool for a in quick.tool_calls}
    assert quick.verification.ok and quick.latest_plan_id == "plan_v1"
    assert quick.receipts[0].params["budget_yuan"] == 5000000.0

    sid_multi = agent.create_session(ROAD)
    t1 = agent.chat("你是什么模型？", session_id=sid_multi)
    assert not t1.tool_calls and not t1.latest_plan_id
    t2 = agent.chat("请按 500 万元预算对广云高速试排连片养护组合", session_id=sid_multi)
    assert t2.verification.ok and t2.latest_plan_id and t2.latest_plan_id.startswith("plan_v")
    assert t2.receipts[0].params["route_ids"] == ["G80_GUANGYUN"]
    assert t2.receipts[0].params["budget_yuan"] == 5000000.0
    t3 = agent.chat("把预算降到 400 万，其他条件不变", session_id=sid_multi)
    assert t3.verification.ok and t3.latest_plan_id and t3.latest_plan_id != t2.latest_plan_id
    assert t3.receipts[0].params["route_ids"] == ["G80_GUANGYUN"]
    assert t3.receipts[0].params["budget_yuan"] == 4000000.0
