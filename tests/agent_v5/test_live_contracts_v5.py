"""Dev-only regressions for local evidence boundaries and operational telemetry."""
from contextlib import closing
from unittest.mock import Mock
from uuid import uuid4

from langsmith.types.run import Run
import pytest

from pavement_knowledge.agent_v5.planning_inputs import ARCHIVE, FACTS, PREDICT, SCREEN, SEARCH, SOLVE, VOI
from pavement_knowledge.agent_v5 import ROAD, tracing_v5
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.repair_v5 import fill_claims
from pavement_knowledge.agent_v5.state_v5 import DraftV5
from pavement_knowledge.agent_v5.verifier_v5 import verify_answer
from scripts.agent_v5 import inspect_langsmith_traces as inspector
from scripts.agent_v5.evaluation_support import prepare_project, published, scenarios


def proposal(*tools):
    return dict(action_kind="execute_tools", route_kind="analysis",
                actions=[dict(tool=name, params=params) for name, params in tools])


@pytest.mark.parametrize("follow", [False, True])
def test_form_then_live_budget_edit_verifies_staged_snapshot_once(tmp_path, mock_agent, follow):
    case = next(c for c in scenarios("dev") if c["scenario_id"] == "D01")
    identity, capabilities, edit = (t["message"] for t in case["turns"])
    change = proposal((SOLVE, {"budget_yuan": 4_000_000})) | {"needs_followup": follow}

    def next_response(card):
        if "tools" in card:
            # A second well-formed decision to solve again is forbidden by the tool gate.
            return change
        assert card["receipts"][0]["result"]["plan_id"] == "plan_v2"
        return {"answer": "按调整后的预算复核施工连续性 [E1]。"}

    model, calls = mock_agent(dict(action_kind="direct_reply", route_kind="capabilities", direct_answer="查看配置。"),
                              change, next_response)
    sid = model.create_session(ROAD)
    initial = model.solve_portfolio(ROAD, case["setup"]["plans"][0], session_id=sid)
    before = model.get_session(sid)
    assert before.latest_plan_id == "plan_v1" and published(model, before, initial)
    assert not model.chat(identity, session_id=sid).llm_usage
    model.chat(capabilities, session_id=sid)
    turn = model.chat(edit, session_id=sid)
    after = model.get_session(sid)
    assert turn.turn_idx == 3 and turn.verification.ok and not turn.draft_rejections
    assert [a["purpose"] for a in turn.llm_usage] == ["decide_turn", "synthesize"]
    assert len(calls) == model.client.ledger.calls == 3
    assert turn.proposal_vs_actual_diff == (["followup_blocked"] if follow else [])
    assert turn.evidence_status == "grounded" and turn.stop_reason == "sufficient_evidence"
    assert turn.invalidated == ["milp"] and turn.tool_rounds == len(turn.plan_events) == 1
    assert [a.tool for a in turn.tool_calls] == [SOLVE]
    assert after.constraints() == before.constraints() | {"budget_yuan": 4_000_000}
    assert after.previous_plan_id == "plan_v1" and after.latest_plan_id == turn.latest_plan_id == "plan_v2"
    assert after.plan_registry["plan_v1"] == before.plan_registry["plan_v1"]
    assert published(model, after, turn.receipts[0])
    with closing(AgentV5(db_dir=tmp_path)) as reopened:
        assert reopened.get_session(sid) == after
        assert published(reopened, after, turn.receipts[0])


def test_invalid_read_followup_cannot_reset_the_successful_round(mock_agent, tmp_path):
    prepare_project(tmp_path, "basin_short")
    first = proposal((FACTS, {})) | {"needs_followup": True}
    bad = proposal((SOLVE, {"budget_yuan": 50_000}))
    a, calls = mock_agent(first, bad, {"answer": "只依据已有的查询回执 [E1]。"})
    t = a.chat("查询单元 BS03 的历史工程事实。", project_id="basin_short")
    session = a.get_session(t.session_id)
    assert [q["outcome"] for q in t.llm_usage] == ["ok", "ok"]
    assert [q["purpose"] for q in t.llm_usage] == ["decide_turn", "decide_turn"]
    assert t.stop_reason == "invalid_parameters" and t.verification.ok
    assert len(calls) == 2 and [x.tool for x in t.tool_calls] == [FACTS] and t.execution_issues
    assert t.receipts[0].params["segment_id"] == "BS03" and session.segment_ids == ["BS03"]
    assert session.upstream_cache.receipts["facts"] == t.receipts[0]
    assert not session.plan_registry and not session.budget_yuan and not t.plan_events


def test_invalid_deferred_lookup_keeps_staged_registry_for_verification(mock_agent):
    decision = proposal((SOLVE, {"budget_yuan": 3_800_000}), (ARCHIVE, {}), (FACTS, {"limit": 0}))
    a, calls = mock_agent(decision, {"answer": "本次仅列出已有的试排与预测结果。"})
    sid = a.create_session(ROAD)
    setup = next(c for c in scenarios("dev") if c["scenario_id"] == "D01")["setup"]
    a.solve_portfolio(ROAD, setup["plans"][0], session_id=sid)
    t = a.chat("预算降到380万元重排，预测未来两年衰减并追溯首位单元的工程事实。", session_id=sid)
    state = a.get_session(sid)
    assert t.stop_reason == "invalid_parameters" and t.verification.ok and t.diagnostics
    assert [x.tool for x in t.tool_calls] == [SOLVE, ARCHIVE] and len(calls) == 1
    assert t.final_source == "partial_results" and t.execution_issues
    assert t.proposal_vs_actual_diff == ["dependency_deferred", "referent_bound", "invalid_parameters"]
    assert state.latest_plan_id == "plan_v2" and state.previous_plan_id == "plan_v1"
    assert "milp" in t.invalidated and published(a, state, t.receipts[0])


def test_round_tag_and_followup_flag_are_operational_only(mock_agent, monkeypatch, tmp_path):
    prepare_project(tmp_path, "basin_short")
    remote = Mock()
    monkeypatch.setattr(tracing_v5, "open_tracer", lambda: dict(ls_client=remote, project_name="mock"))
    a, _ = mock_agent(proposal((SOLVE, {"budget_yuan": 420_000})) | {"needs_followup": True},
                      {"answer": "请复核本轮试排 [E1]。"}, enable_tracing=True,
                      trace_tags=["agent-v5", "live-probe", "round-2b", "round-2private"])
    t = a.chat("按42万元试排。", project_id="basin_short")
    events = [e.kwargs for e in remote.update_run.call_args_list]
    root, = [e for e in events if e["parent_run_id"] is None]
    assert root["tags"] == ["agent-v5", "live-probe", "round-2b"]
    assert t.proposal_vs_actual_diff == root["outputs"]["proposal_vs_actual_diff"] == ["followup_blocked"]
    decision, = [e for e in events if e["run_type"] == "llm" and e["name"] == "decide_turn"]
    assert decision["outputs"]["needs_followup"] is True and decision["outputs"]["actions"] == 1
    run = Run(name=decision["name"], run_type="LLM", outputs=decision["outputs"])
    assert not inspector.privacy_issues(run) and inspector.summarize(run)["needs_followup"] is True
    assert t.message not in str(events) and "basin_short" not in str(events)


def test_staged_plan_still_rolls_back_on_bad_costs(mock_agent, tmp_path, monkeypatch):
    prepare_project(tmp_path, "ridge_short")
    change = proposal((SOLVE, {"budget_yuan": 320_000})) | {"needs_followup": True}
    agent, calls = mock_agent(change)
    sid = agent.create_session("ridge_short")
    agent.solve_portfolio("ridge_short", {"budget_yuan": 420_000}, session_id=sid)
    before = agent.get_session(sid)
    execute = agent.registry.execute

    def tamper(name, params):
        receipt = execute(name, params)
        receipt.result["spend_yuan"] += 1
        return receipt

    monkeypatch.setattr(agent.registry, "execute", tamper)
    t = agent.chat("请把预算调整至32万元重排。", session_id=sid)
    after = agent.get_session(sid)
    assert len(calls) == 1 and not t.verification.ok and not t.plan_events
    assert "budget_or_section_arithmetic" in t.draft_rejections
    assert after.plan_registry == before.plan_registry and after.constraints() == before.constraints()
    assert not (agent.manager.plans_dir("ridge_short")/"plan_v2").exists()


def test_inspector_preserves_ancestry_and_split_tokens_without_free_text():
    root, stage, child = [str(uuid4()) for _ in range(3)]
    base = dict(trace_id=root, status="SUCCESS", inputs={})
    parent = Run(**base, id=root, name="AgentV5.chat", run_type="CHAIN", outputs={"llm_calls": 1})
    node = Run(**base, id=stage, name="synthesize_and_verify", run_type="CHAIN", parent_run_ids=[root],
               dotted_order="a.b")
    llm = Run(**base, id=child, name="repair_claims", run_type="LLM", parent_run_ids=[root, stage],
              dotted_order="a.b.c", outputs={"outcome": "ok", "usage_metadata": {
                  "input_tokens": 17, "output_tokens": 5, "total_tokens": 22}})
    remote = Mock()
    remote.runs.query.side_effect = [[parent], [llm, node]]
    report = inspector.inspect_traces(remote, "stub", limit=1, check_privacy=True)
    assert report["privacy"] == {"ok": True, "issues": {}}
    trace, = report["traces"]
    assert [(s["parent_run_id"], s["depth"]) for s in trace["spans"]] == [(root, 1), (stage, 2)]
    for s in (trace["root"], trace["spans"][1]):
        assert (s["prompt_tokens"], s["completion_tokens"], s["total_tokens"]) == (17, 5, 22)
    unsafe = llm.model_copy(update=dict(name="unlisted-project", tags=["private-site"],
                                        outputs={"outcome": "unlisted-outcome", "intent": "private-site"}))
    assert inspector.privacy_issues(unsafe)
    result = str(inspector.summarize(unsafe))
    assert all(s not in result for s in ("private-site", "unlisted-project", "unlisted-outcome"))


@pytest.mark.parametrize(("bad", "issue"), [
    ("broken model JSON", "json_decode"),
    ({"action_kind": "execute_tools", "route_kind": "analysis", "actions": []}, "schema_validation"),
])
def test_invalid_response_trace_is_typed_and_nonrevealing(mock_agent, monkeypatch, bad, issue):
    remote = Mock()
    monkeypatch.setattr(tracing_v5, "open_tracer", lambda: dict(ls_client=remote, project_name="mock"))
    a, calls = mock_agent(bad, enable_tracing=True, trace_tags=["agent-v5", "live-probe", "live-probe", "round-7"])
    t = a.chat("介绍沥青混合料的基本组成。")
    assert len(calls) == 1 and t.llm_usage[0]["outcome"] == "invalid_response"
    events = [e.kwargs for e in remote.update_run.call_args_list]
    root, = [e for e in events if e["parent_run_id"] is None]
    llm, = [e for e in events if e["run_type"] == "llm"]
    assert root["tags"] == ["agent-v5", "live-probe", "round-7"]
    assert llm["outputs"]["outcome"] == llm["error"] == "invalid_response"
    assert llm["outputs"]["response_issue"] == issue
    assert t.message not in str(events) and "broken model JSON" not in str(events)


def test_prior_leader_followup_uses_existing_ranking_without_reranking(tmp_path, mock_agent):
    with closing(AgentV5(db_dir=tmp_path)) as local:
        first = local.chat("比较未来两年的衰减排名。", project_id=ROAD)
        sid = first.session_id
        leader = local.get_session(sid).memory.referents.last_leading_segment
        assert leader
    a, calls = mock_agent({"answer": "历史记录只能帮助核查原因 [E1]。"})
    follow = a.chat("追溯首位单元的工程事实。", session_id=sid)
    assert [x.tool for x in follow.tool_calls] == [FACTS]
    assert follow.receipts[0].params["segment_id"] == leader
    assert follow.verification.ok and [e["purpose"] for e in follow.llm_usage] == ["synthesize"]
    assert len(calls) == 1 and calls[0][1]["ranked_segment"] == leader
    assert {"tools", "dialogue_window", "engineering_state"}.isdisjoint(calls[0][1])


def test_multisource_availability_disclosure_remains_bound(mock_agent):
    decision = proposal((PREDICT, {"limit": 2}), (FACTS, {"limit": 2}))
    a, _ = mock_agent(decision, {"answer": "请结合预测和检测记录分别核查。"})
    t = a.chat("进行次年预测，同时查工程事实。", project_id=ROAD)
    forecast, facts = t.receipts
    assert forecast.uncertainty["structure_effective_time_unknown"] > 0
    assert t.verification.ok and "生效时间未知" in t.answer
    assert any(f"[{forecast.receipt_id}]" in line and "生效时间未知" in line for line in t.answer.splitlines())
    assert "unbound_quantity" in verify_answer(t.answer + "\n新增 999999 个单元。", [forecast, facts]).errors


def test_visible_scalar_paths_and_partial_data_capabilities(tmp_path, mock_agent):
    prepare_project(tmp_path, "ridge_pci")
    a, calls = mock_agent(proposal((SCREEN, {})), {"answer": "先保留备选并复核缺项 [E1]。"})
    t = a.chat("请对当前项目进行工法适用性初筛。", project_id="ridge_pci")
    decide, draft = (c for _, c in calls)
    assert {v["properties"]["action_kind"]["const"] for v in decide["schema"]["oneOf"]} == {
        "execute_tools", "direct_reply", "clarify"}
    assert SCREEN in decide["tools"] and VOI not in decide["tools"]
    assert set(decide["tool_guidance"]) <= set(decide["tools"])
    assert SCREEN in decide["tool_guidance"]
    card, = draft["receipts"]
    assert card["boundaries"]["level_2_pending"] and card["result"]["partial_l1"]
    assert "decisions.0.region" in card["claim_paths"]
    assert not any("raw" in p or "source" in p for p in card["claim_paths"])
    assert "L1" in t.answer and "VoI" in t.answer and t.verification.ok


def test_claim_cannot_read_an_unprojected_numeric_field(agent):
    r, = agent.chat("只查工程事实。", project_id=ROAD).receipts
    r = r.model_copy(update={"result": {"layer_counts": {"units": 3}, "private_count": 20}})
    draft = DraftV5(answer="记录共 {{0}}", claims=[
        {"receipt_id": r.receipt_id, "result_path": "layer_counts.units", "label": "数量"}])
    assert fill_claims(draft, [r]).claims[0].value == 3
    draft.claims[0].result_path = "private_count"
    with pytest.raises(ValueError, match="invalid_claim_binding"):
        fill_claims(draft, [r])


def test_a_scope_change_invalidates_the_old_ranked_reference(agent):
    first = agent.chat("预测广云未来三年衰减排名。", project_id=ROAD)
    sid = first.session_id
    assert agent.get_session(sid).memory.referents.last_leading_segment
    agent.chat("查询新博的工程事实。", session_id=sid)
    assert "forecast" not in agent.get_session(sid).upstream_cache.receipts
    ask = agent.chat("请追溯首位单元的历史原因。", session_id=sid)
    assert ask.route_kind == "clarify" and not ask.tool_calls


def test_pure_standards_use_local_anchors_without_metadata_only_draft(mock_agent):
    query = "查规范，微表处的抗滑适用条件是什么？"
    a, calls = mock_agent(proposal((SEARCH, {"query": query})))
    t = a.chat(query)
    assert t.evidence_status == "relevant_verified" and t.receipts[0].evidence_refs
    assert t.final_source == "local_direct" and len(calls) == 1 and t.verification.ok
    assert t.receipts[0].result["cards"][0]["standard"] in t.answer
    assert not verify_answer("《JTG 9999-2099》第8.2条规定了适用条件。").ok


def test_forecast_scope_is_canonical_and_explicit_options_survive(mock_agent):
    name = "G80_GUANGYUN"
    req = proposal((ARCHIVE, {"route_id": name, "aggregate_by": "route", "top_k": 4}))
    a, calls = mock_agent(req, {"answer": "情景预测仍需对照实测 [E1]。"})
    t = a.chat("预测广云未来两年衰减，按路线汇总并列出前四个单元。", project_id=ROAD)
    r, = t.receipts
    assert r.params["route_ids"] == [name] and r.params["route_id"] is None
    assert r.params["top_k"] == 4 and r.params["aggregate_by"] == "route"
    assert "scope_bound" in t.proposal_vs_actual_diff and t.verification.ok
    assert "direction" in calls[0][1]["tools"][ARCHIVE]["aggregate_by"]


def test_archive_lookup_uses_full_local_intervals_and_checked_provenance(mock_agent):
    a, calls = mock_agent(proposal((ARCHIVE, {"scenario": "low", "top_k": 3})))
    t = a.chat("查未来三年低增长情景的衰减情况。", project_id=ROAD)
    receipt, = t.receipts
    assert t.verification.ok and t.final_source == "local_direct" and len(calls) == 1
    assert receipt.result["envelope"] and "low" in t.answer and "删失敏感性" in t.answer
    assert receipt.result["rapid_decay"][0]["segment_id"] in t.answer
    assert {"annual.0.pci_standard_conformal_lo", "annual.0.pci_standard_conformal_hi"} <= {
        claim.result_path for claim in t.claims}
    assert all(c.receipt_id == receipt.receipt_id for c in t.claims)
    assert not verify_answer(t.answer + "\n[E1] 预计 PCI 999 分。", t.receipts, t.claims).ok
