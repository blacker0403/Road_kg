"""V5.3 acceptance on local synthetic imports and HTTP transports. Never use the live workbench."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from html.parser import HTMLParser
import json
from threading import Event
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
import pytest

from pavement_knowledge.agent_v5 import ROAD, llm_client_v5
from pavement_knowledge.agent_v5.agentic_v5_3 import CAPABILITIES, MAX_CANDIDATES, MAX_STEPS
from pavement_knowledge.agent_v5.agentic_v5_3.candidate_store import CandidateStore
from pavement_knowledge.agent_v5.agentic_v5_3.schemas import AgentStepDecision, PlanningMission, Resume
from pavement_knowledge.agent_v5.agentic_v5_3.skills import catalogue, load_skill
from pavement_knowledge.agent_v5.agentic_v5_3.verifier import WARNING, sensitive, verify_recommendation
from pavement_knowledge.agent_v5.capability_gate import CapabilityViolationError
from pavement_knowledge.agent_v5.decision_loop_v1 import REVIEW
from pavement_knowledge.agent_v5.decision_loop_v1.goal import Goal
from pavement_knowledge.agent_v5.library_store import Libraries
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.project_parameters import version
from pavement_knowledge.agent_v5.receipt_audit import resolve_path
from pavement_knowledge.agent_v5.registry import ToolRegistryV5, parameter_model
from pavement_knowledge.agent_v5.server_v5 import API, create_agent_v5_app
from pavement_knowledge.agent_v5.state_v5 import SessionStateV5, TurnV5
from test_regional_library import MICRO, PLAN, PROJECT, ingest, panel, update

QUESTION = "全项目五年自主决策"
READ = "read_project_parameters"
BASE = "generate_baseline_program"
EXCHANGE = "optimize_program_exchange"
VARIANT = "solve_constrained_variant"
COMPARE = "compare_candidate_plans"
GAP = "compute_gap_lower_bound"
PROBE = "run_sensitivity_probe"
TRACE = "trace_unit_samples"


def call(tool, **params):
    return dict(tool=tool, params=params)


def batch(*calls):
    return dict(action="call_tools", tool_calls=[call(c) if isinstance(c, str) else c for c in calls])


def submit(cid="C1", *evidence):
    return dict(action="submit_recommendation", recommended_candidate_id=cid, reason_receipt_ids=list(evidence))


def mission(meta, sid="isolated", **settings):
    return PlanningMission(session_id=sid, project_id=meta.project_id, data_version=meta.data_version,
                           parameter_version=meta.parameter_version, confirmed=True,
                           goal=Goal(metric="PQI", strategy="quality", **settings))


def verified(turn):
    assert turn.verification.ok and not turn.execution_issues, (turn.stop_reason, turn.answer, turn.execution_issues)
    assert 0 < len(turn.thinking_trace) <= MAX_STEPS == 8
    assert [s.step for s in turn.thinking_trace] == list(range(1, len(turn.thinking_trace)+1))
    assert [i for s in turn.thinking_trace for i in s.receipt_ids] == [r.receipt_id for r in turn.receipts]
    assert turn.thinking_trace[-1].hitl == turn.hitl_checkpoint.hitl_id == turn.stop_reason
    assert turn.thinking_trace[-1].status == "paused"
    assert len(turn.candidate_summaries) <= MAX_CANDIDATES == 4
    assert not turn.plan_events and not turn.latest_plan_id
    assert turn.receipts[0].tool_name == READ
    return turn


def sensitive_case(tmp_path):
    # Known reference interval, an explicitly synthetic price and no loss in the other three components.
    return ingest(tmp_path, panel(3).assign(PCI=88, RQI=100, RDI=100, SRI=100, PBI=100),
                  parameters=dict(budget_yuan=60_000, planning=dict(total_yuan=60_000, strategy="performance"),
                                  rates={MICRO: dict(price_lo=1, price_mid=1, price_hi=1, setup_yuan=0,
                                                     source="仅测试的合成报价") }))


def test_skill_allowlist_and_task_registries(agent):
    assert set(catalogue()) == {"data_triage", "model_selection", "budget_bottleneck",
        "marginal_and_sensitivity", "policy_priority_tradeoff", "recommendation_synthesis"}
    assert set().union(*(set(s.required_tools) for s in catalogue().values())) == set(CAPABILITIES)
    assert all(s.version == "5.3" and s.decision_heuristics and s.mandatory_disclosures for s in catalogue().values())
    with pytest.raises(ValueError):
        load_skill("../agent_v5")
    assert len(CAPABILITIES) == 14 and set(agent.planning_registry.tools) == set(CAPABILITIES)
    assert not agent.registry.tools.keys() & CAPABILITIES.keys()
    assert set(ToolRegistryV5().tools) == set(agent.registry.tools) | set(CAPABILITIES)
    for name, fn in agent.planning_registry.tools.items():
        assert fn.__wrapped__.__name__ == name
        assert not {"project_id", "projects_root", "write_back", "save"} & parameter_model(fn).model_fields.keys()
    for registry, name in [(agent.registry, READ), (agent.planning_registry, REVIEW), (agent.planning_registry, READ)]:
        with pytest.raises(CapabilityViolationError):
            registry.execute(name, dict(project_id=ROAD))
    with pytest.raises(ValidationError):
        AgentStepDecision.model_validate(batch("adapt_maintenance_program"))
    with pytest.raises(ValidationError):
        AgentStepDecision.model_validate(submit() | {"skill_id": "data_triage"})
    with pytest.raises(ValidationError):
        AgentStepDecision.model_validate(batch(*([BASE]*5)))


def test_atomic_tools_real_engine_and_no_implicit_experiments(tmp_path, agent, monkeypatch):
    from pavement_knowledge.agent_v5.agentic_v5_3 import tools
    from pavement_knowledge.agent_v5.decision_loop_v1 import review
    frame = panel(8)
    frame.loc[frame.单元编号.isin(["A4", "A5", "A6", "A7"]), "技术等级"] = "一级公路"
    meta = ingest(tmp_path, frame)
    store = CandidateStore(mission(meta))
    used = set()

    def run(name, **params):
        r = agent.planning_registry.execute(name, dict(project_id="north", **params))
        used.add(name)
        assert r.applicable_scope["parameter_version"] == meta.parameter_version
        assert r.is_counterfactual == (name in (GAP, PROBE)) == (r.execution_mode == "counterfactual")
        return r.result

    with store.activate():
        params = run(READ)
        assert params["parameter_version"] == meta.parameter_version and not params["human_saved"]
        assert params["parameters"]["budget_yuan"] == PLAN["total_yuan"]
        assert "target_percent" in params["defaults"] and "voi_budget_yuan" in params["missing"]
        assert "budget_yuan" in params["confirmed"]
        assert run("audit_data_readiness")["levels"]["L1"] == 8
        assert run("profile_network_condition")["as_of_year"] == 2025
        assert run("benchmark_decay_models")["latest_count"] == 8
        baseline = run("project_no_maintenance_baseline")
        assert baseline["knowledge_kind"] == "model_prediction" and len(baseline["assessments"]) >= 10
        evidence = run("query_normative_evidence", query="微表处", top_k=2)
        assert evidence["anchor_count"] and all(r["anchor_verified"] and r["source_locator"] for r in evidence["anchors"])
        assert not run("plan_investigation_voi")["budget_confirmed"]
        assert len(store) == 0

        def forbidden(*args, **kwargs):
            pytest.fail("Unexpected implicit exchange, budget test or sensitivity experiment")

        with monkeypatch.context() as guard:
            for mod in (tools, review):
                for name in ("recovery_test", "_budget_test"):
                    guard.setattr(mod, name, forbidden)
            with monkeypatch.context() as no_exchange:
                no_exchange.setattr(review.Exchange, "sweep", forbidden)
                c1 = run(BASE)
            original = deepcopy(store.get("C1").preview)
            c2 = run(EXCHANGE, base_candidate_id="C1")
            assert c2["base_candidate_id"] == c1["candidate_id"] == "C1"
            c3 = run(VARIANT, base_candidate_id="C2", excluded_treatments=["HET_P"],
                     priority="expressway", hold_spending_of="C1", investment_yuan=300_000.)
        assert c3["spend_yuan"] <= min(c1["spend_yuan"], 300_000)
        assert c3["priority"] == "expressway" and c3["excluded_treatments"] == ["TRT_HET_P"]
        assert "TRT_HET_P" not in c3["treatment_counts"]
        compared = run(COMPARE, candidate_ids=["C1","C2","C3"])
        assert len(compared["comparisons"]) == 2
        changes = compared["comparisons"][-1]
        annual = changes["annual_passed_mileage_delta"]
        assert {(x["group"],x["year"]) for x in annual} == {(x["group"],x["year"]) for x in original[0]["assessments"]}
        assert len(annual) == len(original[0]["assessments"])
        assert sum(x["passed_m_delta"] or 0 for x in annual)/1000 == pytest.approx(changes["passed_delta_km_year"])
        assert changes["spend_delta_yuan"] == pytest.approx(c3["spend_yuan"]-c1["spend_yuan"])
        assert sum(x["units"] for x in changes["treatment_switches"]) == changes["changed_units"]
        assert changes["changed_units"] > 0
        before = store.summaries()
        gap = run(GAP, candidate_id="C1", include_budget_counterfactual=True)
        assert gap["is_counterfactual"] and gap["budget_counterfactual"] and gap["min_gap_km_year"] >= 0
        probe = run(PROBE, candidate_id="C1", treatment_id="not_in_this_selection")
        assert probe["is_counterfactual"] and not probe["available"] and probe["gain_drop_fraction"] is None
        trace = run(TRACE, candidate_id="C3", focus="changed_unit", sample_count=3)
        assert 0 < trace["sample_count"] <= 3
        assert all(x["before"] != x["after"] and x["source_locator"] for x in trace["samples"])
        assert before == store.summaries() and original == store.get("C1").preview
        assert used == CAPABILITIES.keys()
        for data in (gap, probe, {"execution_mode":"counterfactual"}):
            with pytest.raises(ValueError, match="反事实"):
                store.put(data, [])
        with pytest.raises(ValueError, match="反事实"):
            store.put(*original, is_counterfactual=True)
        with pytest.raises(ValueError, match="反事实"):
            Libraries(agent.manager)._stage("north", gap, [])
        for args in (dict(candidate_ids=["C1"]), dict(candidate_ids=["C1", "C1"]),
                     dict(candidate_ids=["C1","C2","C3","C4","C5"])):
            with pytest.raises(ValueError):
                run(COMPARE, **args)
        with pytest.raises(ValueError):
            run(TRACE, candidate_id="C1", focus="missing_price", sample_count=4)
        with pytest.raises(ValueError):
            run(VARIANT, base_candidate_id="C1")
        assert run(VARIANT, base_candidate_id="C1", investment_yuan=50_000.)["candidate_id"] == "C4"
        with pytest.raises(ValueError, match="上限"):
            run(VARIANT, base_candidate_id="C1", priority="network")
    with pytest.raises(ValueError, match="绑定"):
        run(BASE)
    assert agent.manager.get_project("north") == meta and not Libraries(agent.manager).index("north")


def test_partial_data_is_retained_and_samples_are_local(tmp_path, agent):
    frame = panel(9).assign(技术等级="三级公路")
    frame.loc[frame.单元编号.isin(["A0","A1","A2","A3"]),["PCI","PQI"]] = [60,65]
    meta = update(agent.manager, ingest(tmp_path, frame), method_limits={MICRO: {"pci": 0}})
    turn = verified(agent.chat(QUESTION, project_id="north"))
    card, = turn.candidate_summaries
    assert not card.selected_available and card.demand_count == card.pending_count == 9
    assert card.spend_yuan == 0 and turn.recommendation.next_actions
    trials = {r.result["focus"]:r.result for r in turn.receipts if r.tool_name == TRACE}
    assert set(trials) == {"missing_price", "survey_gap"}
    for trial in trials.values():
        sample, = trial["samples"]
        assert sample["source_locator"] and "original_distress" in sample and "recorded_distress" in sample
        assert "methods" in sample and "verified_rules" in sample
    gap = next(r for r in turn.receipts if r.tool_name == GAP)
    assert gap.result["missing_price"][0]["units"] == 5 and gap.result["survey_gap"]
    session = agent.session_snapshot(turn.session_id)
    assert "source_locator" not in session.model_dump_json() and meta.parameter_version == session.parameter_version
    store = agent.candidates.open(session, agent.manager)
    assert len(store.get("C1").preview[1]) == 9


def test_one_year_pci_only_no_fake_price_or_effect(tmp_path, agent):
    frame = panel(years=[2025]).drop(columns=["车道", "结构类别", "RQI", "RDI", "PBI", "SRI", "PQI", "MQI"])
    meta = ingest(tmp_path, frame)
    turn = verified(agent.chat(QUESTION, project_id="north", expected_version=meta.parameter_version))
    assert turn.recommendation and turn.candidate_summaries[0].demand_count == 7
    assert turn.candidate_summaries[0].spend_yuan == 0
    assert not any(r.tool_name in (PROBE,EXCHANGE) for r in turn.receipts)
    audit = next(r for r in turn.receipts if r.tool_name == "benchmark_decay_models")
    assert not audit.result["windows"] and audit.result["latest_count"] == 0


@pytest.mark.parametrize("gain, fixed, drop, flagged", [
    (2., 1., .5, False),
    (2., .999, .5005, True),
    (0., 0., None, False),
])
def test_sensitivity_threshold_requires_more_than_half_of_a_positive_gain(gain, fixed, drop, flagged):
    # Keep the comparison plan nonzero so a level cannot be mistaken for an increment.
    result = dict(available=True, treatment_id=MICRO, original_gain=gain, fixed_gain=fixed,
                  fixed_original={"score_km_year": 8.}, fixed_proposed={"score_km_year": 8. + fixed},
                  fixed_gain_drop=gain - fixed, gain_drop_fraction=drop, reselection=None, reselection_count=None)
    probe = SimpleNamespace(tool_name=PROBE, result=result)
    assert sensitive([probe]) == ([MICRO] if flagged else [])


def test_high_sensitivity_requires_warning_and_human_exclusion_reuses_pool(tmp_path, agent):
    meta = sensitive_case(tmp_path)
    turn = verified(agent.chat("年度自主决策", project_id="north", expected_version=meta.parameter_version))
    probe, = [r for r in turn.receipts if r.tool_name == PROBE]
    d = probe.result
    assert probe.is_counterfactual and d["treatment_id"] == MICRO and d["assumption"] == "recovery_lower"
    assert d["available"] and d["lower"] < d["configured"]
    assert d["gain_drop_fraction"] == pytest.approx((d["original_gain"]-d["fixed_gain"])/d["original_gain"])
    assert d["gain_drop_fraction"] > .5 and d["reselection_count"] == d["reselection"]["count"]
    assert d["fixed_gain"] == pytest.approx(d["fixed_proposed"]["score_km_year"]-d["fixed_original"]["score_km_year"])
    assert turn.recommendation.high_sensitivity == [MICRO] and WARNING in turn.answer
    claims = [c for reason in turn.recommendation.reasons for c in reason.claims if c.receipt_id == probe.receipt_id]
    assert claims and all(c.is_counterfactual for c in claims)
    state = agent.session_snapshot(turn.session_id)
    store = agent.candidates.open(state, agent.manager)
    assert len(store) == 2 and all(not c.is_counterfactual for c in store.summaries())
    erased = turn.recommendation.model_copy(update={"warnings":[]})
    assert "high_sensitivity_warning" in verify_recommendation(erased, turn.receipts, store, meta).errors
    understated = deepcopy(turn.receipts)
    next(r for r in understated if r.tool_name == PROBE).result["gain_drop_fraction"] = .49
    assert not verify_recommendation(turn.recommendation, understated, store, meta).ok
    extra = verified(agent.resume_hitl(turn.session_id, Resume(expected_version=meta.parameter_version,
                          choice="exclude_treatment", checkpoint_id=turn.hitl_checkpoint.checkpoint_id)))
    assert extra.candidate_summaries[:2] == turn.candidate_summaries
    c3 = extra.candidate_summaries[-1]
    assert c3.candidate_id == "C3" and c3.excluded_treatments == [MICRO] and MICRO not in c3.treatment_counts
    assert extra.receipts[1].tool_name == VARIANT and not any(r.tool_name == BASE for r in extra.receipts)
    assert not Libraries(agent.manager).index("north") and agent.manager.get_project("north") == meta


@pytest.mark.parametrize("override", [False, True], ids=["missing_interval", "local_effect_not_published_interval"])
def test_missing_recovery_interval_never_fabricates_effect(tmp_path, agent, monkeypatch, override):
    from pavement_knowledge.agent_v5.agentic_v5_3 import tools
    from pavement_knowledge.agent_v5.decision_loop_v1 import review
    meta = sensitive_case(tmp_path)
    if override:
        meta = update(agent.manager, meta, effects={MICRO: dict(source="独立合成试验", recovery={"pci": .365})})
    else:
        reference = deepcopy(tools.load_catalog())
        reference["treatments"][MICRO].pop("recovery_ci")
        for module in (review, tools):
            monkeypatch.setattr(module, "load_catalog", lambda: reference)
    turn = verified(agent.chat("年度自主决策", project_id="north", expected_version=meta.parameter_version))
    assert MICRO in turn.candidate_summaries[0].treatment_counts
    assert not turn.candidate_summaries[0].probe_treatments
    assert not any(r.tool_name == PROBE for r in turn.receipts)
    assert not turn.recommendation.high_sensitivity and WARNING not in turn.answer
    store = agent.candidates.open(agent.session_snapshot(turn.session_id), agent.manager)
    with store.activate():
        probe = agent.planning_registry.execute(PROBE, dict(project_id="north", candidate_id="C1", treatment_id=MICRO))
    assert probe.is_counterfactual and not probe.result["available"]
    assert all(probe.result[k] is None for k in ("fixed_gain","gain_drop_fraction","reselection_count"))
    assert not sensitive([probe]) and "未假设效果" in probe.summary
    assert not {"lower", "configured", "original_gain", "fixed_proposed", "reselection"} & probe.result.keys()
    for field, value in (("gain_drop_fraction", .75), ("fixed_gain", 0.), ("reselection_count", 0)):
        fabricated = probe.model_copy(update={"result": probe.result | {field: value}})
        with pytest.raises(ValueError, match="不可用"):
            sensitive([fabricated])
    assert store.summaries() == turn.candidate_summaries


def test_offline_reproducible_and_verifier_rejects_corruption(tmp_path, agent):
    meta = ingest(tmp_path)
    first, second = [verified(agent.chat("请帮我规划全项目未来五年的养护项目，预算50万元",
                       project_id="north", expected_version=meta.parameter_version)) for _ in range(2)]
    assert first.route_kind == "agentic_v5_3" and first.stop_reason == "HITL-3"
    assert first.session_id != second.session_id and not first.llm_usage and not second.llm_usage
    assert first.thinking_trace == second.thinking_trace and first.recommendation == second.recommendation
    assert first.candidate_summaries == second.candidate_summaries
    assert all(c.spend_yuan <= 500_000 for c in first.candidate_summaries)
    assert first.review_goal.investment_yuan == 500_000 and not first.review_goal.hold_spending
    assert {s.action for s in first.thinking_trace} == {"load_skill","call_tools","submit_recommendation"}
    assert first.receipts[-1].tool_name == GAP
    state = agent.session_snapshot(first.session_id)
    store = agent.candidates.open(state, agent.manager)
    package = first.recommendation
    assert verify_recommendation(package, first.receipts, store, meta).ok
    swapped = package.model_copy(deep=True)
    swapped.reasons[0].claims = swapped.rejected_alternatives[0].reason.claims
    assert "reason_binding" in verify_recommendation(swapped, first.receipts, store, meta).errors
    altered = package.model_copy(deep=True)
    altered.reasons[0].summary = "该试排不需要任何支出。"
    assert "reason_binding" in verify_recommendation(altered, first.receipts, store, meta).errors
    assert any(c.result_path == "budget_counterfactual.gap_reduction_km_year" and c.is_counterfactual for c in first.claims)
    for c in first.claims:
        receipt = next(r for r in first.receipts if r.receipt_id == c.receipt_id)
        assert c.value == resolve_path(receipt.result, c.result_path)
        assert c.is_counterfactual == receipt.is_counterfactual
    for k, bad in (("receipt_id","E123"), ("result_path","spend_yuan"), ("unit","公里"),
                   ("value",99999), ("execution_mode","counterfactual"), ("is_counterfactual",True)):
        changed = package.model_copy(deep=True)
        setattr(changed.reasons[0].claims[0], k, bad)
        assert not verify_recommendation(changed, first.receipts, store, meta).ok
    for k, bad in (("recommended_candidate_id","C99"), ("parameter_version","changed")):
        assert not verify_recommendation(package.model_copy(update={k:bad}),first.receipts,store,meta).ok
    assert not verify_recommendation(package, first.receipts[:-1], store, meta).ok
    changed = deepcopy(first.receipts)
    next(r for r in changed if r.tool_name == BASE).result["spend_yuan"] += 1
    assert not verify_recommendation(package, changed, store, meta).ok
    new_meta = update(agent.manager, meta, target_percent=88)
    assert not verify_recommendation(package, first.receipts, store, new_meta).ok
    assert not Libraries(agent.manager).index("north")


@pytest.mark.parametrize("profile", ["pro","standard"])
def test_live_react_only_transmits_typed_summaries(tmp_path, mock_agent, profile):
    frame = panel()
    frame["路线编码"] = "PRIVATE_ROUTE"
    meta = ingest(tmp_path, frame, name="private_project")
    def choose(card):
        assert len(card["candidates"]) == 2
        assert card["observations"][-1]["tool"] == COMPARE
        assert card["observations"][-1]["facts"]["changes"]
        return submit(card["candidates"][-1]["candidate_id"], card["observations"][-1]["receipt_id"])
    a, calls = mock_agent(dict(action="load_skill", skill_id="model_selection"),
        batch("audit_data_readiness","benchmark_decay_models",call("query_normative_evidence",query="微表处")),
        batch("project_no_maintenance_baseline",BASE), batch(call(EXCHANGE, base_candidate_id="C1")),
        batch(call(COMPARE,candidate_ids=["C1","C2"])), choose, profile=profile)
    goal = Goal(route_id="PRIVATE_ROUTE", strategy="quality", metric="PQI")
    turn = verified(a.chat("五年自主决策", project_id=meta.project_id, review_goal=goal,
                           expected_version=meta.parameter_version))
    assert turn.llm_mode == "live" and turn.profile == profile and len(calls) == len(turn.llm_usage) == 6
    assert all(x["purpose"] == "decide_v5_3_step" and x["outcome"] == "ok" for x in turn.llm_usage)
    assert turn.recommendation.recommended_candidate_id == "C2"
    assert [card["remaining_steps"] for _,card in calls] == [7,6,5,4,3,2]
    assert not calls[0][1]["active_skills"] and calls[1][1]["active_skills"] == ["model_selection"]
    assert calls[1][1]["skills"]["model_selection"]["decision_heuristics"]
    assert all(set(card["tools"]) == set(CAPABILITIES) and card["single_route"] for _,card in calls)
    visible = json.dumps(calls,ensure_ascii=False)
    for private in ("PRIVATE_ROUTE","private_project",str(tmp_path), "原始记录测试", "source_locator",
                    "source_file","raw_clause","raw_values_json","source_row","PRIVATE-REASONING","sk-test-secret"):
        assert private not in visible
    assert "PRIVATE-REASONING" not in turn.model_dump_json()
    local = next(r for r in turn.receipts if r.tool_name == "query_normative_evidence")
    assert local.result["anchor_count"] and all(x["source_locator"] not in visible for x in local.result["anchors"])
    assert "anchors" not in llm_client_v5._planning_observation(local)["facts"]
    for bad in ({"rows":[{}]}, {"other":{"source_locator":"x"}}, {"value":"/private/tmp/example.csv"}):
        with pytest.raises(llm_client_v5.PrivacyError):
            llm_client_v5._compact(bad)
    assert a.manager.get_project(meta.project_id) == meta and not Libraries(a.manager).index(meta.project_id)


def test_live_hitl2_pauses_before_more_calls_and_resume_binds_new_receipts(tmp_path, mock_agent):
    meta = ingest(tmp_path)
    a, calls = mock_agent(batch(BASE), dict(action="request_human_checkpoint",checkpoint_kind="mid_course_branch"),
                          batch(call(COMPARE,candidate_ids=["C1","C2"])), submit("C2","E3"))
    first = verified(a.chat(QUESTION, project_id="north",expected_version=meta.parameter_version))
    assert first.stop_reason == "HITL-2" and len(calls) == 2 and not first.recommendation
    assert first.candidate_summaries[0].candidate_id == "C1"
    cp = first.hitl_checkpoint
    with pytest.raises(ValueError):
        a.resume_hitl(first.session_id, Resume(expected_version=meta.parameter_version, choice="adopt"))
    second = verified(a.resume_hitl(first.session_id,Resume(expected_version=meta.parameter_version,
                  checkpoint_id=cp.checkpoint_id,choice="hold_spending")))
    assert second.stop_reason == "HITL-3" and len(calls) == 4
    assert [r.tool_name for r in second.receipts] == [READ,VARIANT,COMPARE]
    assert second.candidate_summaries[0] == first.candidate_summaries[0]
    assert second.candidate_summaries[1].hold_spending_of == "C1"
    assert second.candidate_summaries[1].spend_yuan <= first.candidate_summaries[0].spend_yuan
    assert second.recommendation.rejected_alternatives[0].reason.claims[0].receipt_id == "E3"
    assert not Libraries(a.manager).index("north")


def test_live_step_bound_and_no_automatic_offline_fallback(tmp_path, mock_agent):
    meta = ingest(tmp_path)
    a, calls = mock_agent(*[dict(action="load_skill", skill_id="data_triage") for _ in range(7)])
    t = a.chat(QUESTION,project_id="north",expected_version=meta.parameter_version)
    assert len(calls) == 7 and len(t.thinking_trace) == 8 and t.stop_reason == "max_steps"
    assert t.execution_issues and not t.recommendation and not t.hitl_checkpoint
    assert [r.tool_name for r in t.receipts] == [READ] and not Libraries(a.manager).index("north")


@pytest.mark.parametrize("bad", [batch(call("profile_network_condition",route_id="R01")),
        batch(call(BASE,save=True)), batch(call(BASE,project_id="north")), batch(call(BASE,projects_root=".")),
        batch(call(VARIANT,base_candidate_id="C1",investment_yuan=9_999_999.)), submit("C3"),
        batch("solve_sectional_portfolio"), httpx.Response(503)])
def test_live_invalid_scope_operation_or_transport_cannot_publish(tmp_path, mock_agent, bad):
    meta = ingest(tmp_path)
    a, calls = mock_agent(batch(BASE),bad)
    turn = a.chat(QUESTION,project_id="north",expected_version=meta.parameter_version)
    assert len(calls) == 2 and not turn.verification.ok and turn.execution_issues
    assert not turn.recommendation and not turn.plan_events
    assert not a.session_snapshot(turn.session_id).v5_3_candidates
    assert a.manager.get_project("north") == meta and not Libraries(a.manager).index("north")


def test_live_unconfirmed_or_private_question_never_calls_model(tmp_path,mock_agent):
    meta = ingest(tmp_path)
    a, calls = mock_agent()
    paused = verified(a.chat(QUESTION,project_id="north"))
    assert paused.stop_reason == "HITL-1" and not calls and not paused.llm_usage
    assert not (a.manager.project_dir("north")/"parameters.json").exists()
    private = a.chat("请读取 /Users/private/secret.xlsx 做自主决策",project_id="north",
                     expected_version=meta.parameter_version)
    assert private.stop_reason == "privacy_blocked" and not calls and not private.receipts
    assert "secret.xlsx" not in private.model_dump_json()


def session_url(client, project="north"):
    response = client.post(API+"/sessions",json={"project_id":project}).raise_for_status().json()
    return API+"/sessions/"+response["session_id"]


def offline_app(path):
    return create_agent_v5_app(db_dir=path,mode="offline",enable_tracing=False)


def test_hitl1_save_and_resume_then_human_preview_only(tmp_path):
    meta = ingest(tmp_path)
    with TestClient(offline_app(tmp_path)) as client:
        url, other = session_url(client), session_url(client)
        assert client.get(url+"/decision-status").json() == dict(stage="", steps=[], active_skills=[], hitl=None, candidates=[])
        start = client.post(url+"/chat",json={"message":QUESTION}).raise_for_status().json()
        cp = start["hitl_checkpoint"]
        assert cp["hitl_id"] == "HITL-1" and cp["kind"] == "confirm_parameters"
        assert [r["tool_name"] for r in start["receipts"]] == [READ]
        assert not start["candidate_summaries"] and not start["recommendation"]
        assert client.get(url).json()["hitl"] == cp
        assert client.get(url+"/decision-status").json()["steps"] == start["thinking_trace"]
        request = dict(choice="confirm_parameters",checkpoint_id=cp["checkpoint_id"],expected_version=meta.parameter_version)
        assert client.post(url+"/hitl/resume",json=request).status_code == 422
        assert client.post(other+"/hitl/resume",json=request).status_code == 422
        assert client.post(url+"/hitl/resume",json=request|{"parameters":{}}).status_code == 422
        # Explicitly saving unchanged defaults is a new human confirmation.
        saved = client.post(PROJECT+"/parameters",json=dict(parameters=meta.parameters.model_dump(),
                            expected_version=meta.parameter_version)).raise_for_status().json()
        assert saved["parameter_version"] != meta.parameter_version and saved["parameters"] == meta.parameters.model_dump()
        assert client.post(url+"/hitl/resume",json=request).status_code == 422
        request["expected_version"] = saved["parameter_version"]
        assert client.post(url+"/hitl/resume",json=request|{"checkpoint_id":"stale"}).status_code == 422
        result = client.post(url+"/hitl/resume",json=request).raise_for_status().json()
        assert result["turn_idx"] == 2 and result["verification"]["ok"] and result["stop_reason"] == "HITL-3"
        assert result["receipts"][0]["tool_name"] == READ
        assert result["receipts"][0]["result"]["parameter_version"] == saved["parameter_version"]
        assert result["recommendation"]["parameter_version"] == saved["parameter_version"]
        assert client.post(url+"/hitl/resume",json=request).status_code == 422
        closed = client.get(url+"/decision-status").raise_for_status().json()
        assert closed["stage"] == "HITL-3" and closed["hitl"] == result["hitl_checkpoint"]
        assert closed["active_skills"] and closed["candidates"] == result["candidate_summaries"]
        assert not client.get(PROJECT+"/libraries").json()["libraries"]
        candidate = result["candidate_summaries"][0]
        args = dict(expected_version=saved["parameter_version"],selection_digest=candidate["selection_digest"])
        path = url+"/candidates/C1/preview"
        assert client.post(other+"/candidates/C1/preview",json=args).status_code == 404
        assert client.post(url+"/candidates/C99/preview",json=args).status_code == 404
        assert client.post(path,json=args|{"selection_digest":"stale"}).status_code == 422
        page = client.post(path,json=args).raise_for_status().json()
        assert page["summary"]["candidate_id"] == "C1" and page["summary"]["id"].startswith("draft_")
        export = client.get(PROJECT+"/libraries/"+page["summary"]["id"]+"/download").raise_for_status()
        assert "text/csv" in export.headers["content-type"] and len(export.content.decode("utf-8-sig").splitlines()) >= 8
        approval = dict(expected_version=saved["parameter_version"],checkpoint_id=closed["hitl"]["checkpoint_id"])
        opened = client.post(url+"/hitl/resume",json=approval|dict(choice="adopt",candidate_id="C2")).raise_for_status().json()
        assert opened["summary"]["candidate_id"] == "C2" and not client.get(PROJECT+"/libraries").json()["libraries"]
        assert client.post(url+"/reviews/2/preview",json={}).raise_for_status().json()["summary"]["candidate_id"] == (
            result["recommendation"]["recommended_candidate_id"])
        variant = client.post(url+"/hitl/resume",json=approval|dict(choice="solve_constrained_variant",
                              excluded_treatments=["HET_P"])).raise_for_status().json()
        assert [c["candidate_id"] for c in variant["candidate_summaries"]] == ["C1","C2","C3"]
        assert variant["candidate_summaries"][2]["excluded_treatments"] == ["TRT_HET_P"]
        assert not client.get(PROJECT+"/libraries").json()["libraries"]
        third = client.post(url+"/candidates/C3/preview",json={}).raise_for_status().json()
    with TestClient(offline_app(tmp_path)) as client:
        restored = client.post(url+"/candidates/C3/preview").raise_for_status().json()
        assert restored["rows"] == third["rows"] and restored["summary"]["selection_digest"] == third["summary"]["selection_digest"]
        assert client.post(path,json=args).raise_for_status().json()["rows"] == page["rows"]
        draft = restored["summary"]["id"]
        saved_page = client.post(PROJECT+"/libraries/"+draft+"/save",json={}).raise_for_status().json()
        assert saved_page["summary"]["id"].startswith("lib_") and len(client.get(PROJECT+"/libraries").json()["libraries"]) == 1
        revised = client.post(PROJECT+"/parameters",json=dict(expected_version=saved["parameter_version"],
                              parameters=saved["parameters"]|dict(width_m=3.65))).raise_for_status().json()
        assert client.post(path,json=args).status_code == 422
        assert client.post(path,json={}).status_code == 422
        for v in (saved["parameter_version"],revised["parameter_version"]):
            assert client.post(url+"/hitl/resume",json=dict(choice="hold_spending",expected_version=v)).status_code == 422
        assert len(client.get(url).json()["turns"]) == 3


def test_progress_during_run_is_session_scoped(tmp_path,monkeypatch):
    meta = ingest(tmp_path)
    arrived, release = Event(), Event()
    with TestClient(offline_app(tmp_path)) as client, ThreadPoolExecutor(max_workers=1) as workers:
        url, other = session_url(client),session_url(client)
        registry = client.app.state.agent.planning_registry
        original = registry.execute
        def blocking(name,params):
            if name == EXCHANGE:
                arrived.set()
                assert release.wait(15)
            return original(name,params)
        monkeypatch.setattr(registry,"execute",blocking)
        running = workers.submit(client.post,url+"/chat",json=dict(message=QUESTION,expected_version=meta.parameter_version))
        try:
            assert arrived.wait(15)
            progress = client.get(url+"/decision-status").raise_for_status().json()
            assert progress["stage"] and progress["steps"][-1]["status"] == "running"
            assert progress["steps"][-1]["tool_calls"][0]["tool"] == EXCHANGE
            assert progress["candidates"][0]["candidate_id"] == "C1" and progress["active_skills"]
            assert progress["hitl"] is None and not client.get(other+"/decision-status").json()["steps"]
        finally:
            release.set()
        t = running.result(timeout=15).raise_for_status().json()
        assert t["hitl_checkpoint"]["hitl_id"] == "HITL-3"


def test_unsaved_budget_needs_confirmation_and_repeat_save_rejects_stale_token(tmp_path,agent):
    meta = ingest(tmp_path,parameters={"planning":{"mqi_same_unit":True}})
    initial = verified(agent.chat(QUESTION,project_id="north",expected_version=meta.parameter_version))
    assert initial.stop_reason == "HITL-1" and "budget_yuan" in initial.hitl_checkpoint.missing
    updated = update(agent.manager,meta,total_yuan=400_000,target_percent=85)
    with pytest.raises(ValueError):
        update(agent.manager,meta,total_yuan=500_000)
    resumed = verified(agent.resume_hitl(initial.session_id,Resume(expected_version=updated.parameter_version)))
    assert resumed.receipts[0].result["parameters"]["budget_yuan"] == 400_000
    assert resumed.stop_reason == "HITL-3"
    forced = verified(agent.chat(QUESTION,project_id="north",expected_version=updated.parameter_version,
                                 skip_hitl_if_confirmed=False))
    assert forced.stop_reason == "HITL-1"
    assert agent.manager.get_project("north") == updated


def test_backward_compatibility_old_turn_state_parameters_and_workflow(tmp_path):
    meta = ingest(tmp_path)
    old = tmp_path/"projects"/"north"/"parameters.json"
    old.write_text(meta.parameters.model_dump_json())
    assert version(meta,meta.parameters) == meta.parameter_version
    with closing(AgentV5(db_dir=tmp_path)) as a:
        before = a.chat(QUESTION,project_id="north",decision_mode="decision_loop_v1")
        assert before.verification.ok and before.route_kind == "decision_review" and not before.hitl_checkpoint
        assert any(r.tool_name == REVIEW for r in before.receipts)
        raw = before.model_dump(mode="json",exclude={"thinking_trace","hitl_checkpoint","recommendation","candidate_summaries"})
        old_turn = TurnV5.model_validate_json(json.dumps(raw))
        assert not old_turn.thinking_trace and not old_turn.recommendation and not old_turn.hitl_checkpoint
        raw_state = a.session_snapshot(before.session_id).model_dump(mode="json",exclude={"v5_3_mission","v5_3_candidates"})
        old_state = SessionStateV5.model_validate_json(json.dumps(raw_state))
        assert old_state.v5_3_mission is None and not old_state.v5_3_candidates
        assert old_state.parameter_version == meta.parameter_version and not old_turn.candidate_summaries
    with closing(AgentV5(db_dir=tmp_path)) as a:
        continued = a.chat("按上次目标复算",session_id=before.session_id)
        assert continued.route_kind == "decision_review" and not continued.hitl_checkpoint
        for project, question in (("north","评价全项目2025年路况"), (ROAD,"查询广云的工程事实"),
                                  ("north","查规范，微表处对车辙有哪些适用条件？"),
                                  ("north","预览全项目未来五年养护规划项目库")):
            simple = a.chat(question,project_id=project)
            assert simple.verification.ok and simple.receipts and not simple.hitl_checkpoint
            assert 1 <= len(simple.thinking_trace) <= 2 and not simple.recommendation
            assert not any(r.tool_name in CAPABILITIES for r in simple.receipts)
        plan = a.chat("只给计划，不执行，年度自主决策", project_id="north")
        assert plan.review_plan and not plan.receipts and not plan.hitl_checkpoint


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
    def handle_starttag(self,tag,attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        assert tag != "style" and not any(k == "style" or k.startswith("on") for k in attrs)
        if tag == "script":
            assert attrs["src"].startswith("./") and attrs["type"] == "module"


def test_workbench_csp_and_new_endpoints(tmp_path):
    with TestClient(offline_app(tmp_path)) as client:
        health = client.get(API+"/health").raise_for_status().json()
        assert health["agent_version"] == "5.3"
        assert all(health[k] for k in ("agentic_v5_3","regional_workbench","planning_workbench","decision_review"))
        page = client.get("/").raise_for_status()
        policy = page.headers["content-security-policy"]
        assert "script-src 'self'" in policy and "style-src 'self'" in policy and "unsafe-" not in policy
        markup = Markup()
        markup.feed(page.text)
        assert len(set(markup.ids)) == len(markup.ids)
        assert {"sidebar","dialogue","science","thinking-pane","thinking-toggle","thinking-steps"} <= set(markup.ids)
        scripts = [client.get("/agent_v5/"+name+".js").raise_for_status().text for name in
                   ("app","thinking_panel_ui","planning_ui","decision_review_ui","project_ui","countermeasures_ui")]
        assert all("innerHTML" not in s and ".style." not in s and "insertAdjacentHTML" not in s for s in scripts)
        assert all(token in scripts[0] for token in ("thinking_panel_ui.js","/hitl/resume","/decision-status"))
        assert all(token in scripts[1] for token in ("查看主推项目库","查看备选","排除高敏工法再试一版","补录参数","/candidates/"))
        assert client.post(API+"/sessions/unknown/hitl/resume",json={}).status_code == 422
        assert client.get(API+"/sessions/unknown/decision-status").status_code == 404


def test_same_step_forecast_uses_selected_model_not_prior_default(tmp_path, mock_agent, monkeypatch):
    from pavement_knowledge.agent_v5.agentic_v5_3 import tools
    meta = ingest(tmp_path)
    audit = tools.audit

    def select(*args):
        return audit(*args) | dict(selected="exponential", model_name="负指数", reason="合成回看选择。")

    monkeypatch.setattr(tools,"audit",select)
    a, calls = mock_agent(batch("benchmark_decay_models","project_no_maintenance_baseline",BASE),submit())
    t = verified(a.chat(QUESTION+"，为什么预算花不完？",project_id="north",expected_version=meta.parameter_version))
    assert t.receipts[2].params["decay_model"] == t.candidate_summaries[0].decay_model == "exponential"
    assert calls[0][1]["focus"] == "funding"
    assert calls[1][1]["observations"][1]["facts"]["selected_model"] == "exponential"
    assert calls[1][1]["observations"][-1]["facts"]["candidate_id"] == "C1"
    assert calls[1][1]["tools"][TRACE]["focus"] == {
        "choices":["changed_unit","missing_price","survey_gap"],"required":True}
    assert "investment_yuan" not in calls[1][1]["tools"][VARIANT]


def test_inflight_parameter_drift_rolls_back_to_the_prior_mission(tmp_path,agent,monkeypatch):
    meta = ingest(tmp_path)
    prior = verified(agent.chat(QUESTION,project_id="north",expected_version=meta.parameter_version))
    registry = agent.planning_registry
    execute = registry.execute
    def drift(name,args):
        result = execute(name,args)
        if name == BASE:
            update(agent.manager,meta,target_percent=88)
        return result
    monkeypatch.setattr(registry,"execute",drift)
    with pytest.raises(ValueError, match="参数已更新"):
        agent.chat(QUESTION,session_id=prior.session_id,expected_version=meta.parameter_version)
    state = agent.get_session(prior.session_id)
    assert state.v5_3_mission.checkpoint == prior.hitl_checkpoint and state.v5_3_candidates == prior.candidate_summaries
    assert not Libraries(agent.manager).index("north")


def test_expressway_trial_respects_original_spend_before_exchange(tmp_path, agent, monkeypatch):
    from test_decision_loop import program, simple_paths
    from pavement_knowledge.agent_v5.agentic_v5_3 import tools

    meta = ingest(tmp_path)
    paths = simple_paths(2, 1)
    paths.groups[1] = "B"
    paths.targets["B"] = paths.targets["A"] | dict(group="B", target_group="高速公路")
    p, *_ = program(paths, dict(a=(10, 0, [3.]), b=(11, 0, [3.])), offers=[(0, 0, "a"), (1, 0, "b")], total=11)
    solve = tools.optimize
    spending = []

    def inspect_trial(*args, review, **kwargs):
        # Exercise the real priority solve with a known costlier expressway alternative.
        ids = review.refine(p, p.solve("credit"), 1000, 0.)
        spending.append(p.summarize(ids)["spend_yuan"])
        return solve(*args, review=review, **kwargs)

    monkeypatch.setattr(tools, "optimize", inspect_trial)
    for hold in (False, True):
        pool = CandidateStore(mission(meta, priority="expressway", hold_spending=hold))
        with pool.activate():
            agent.planning_registry.execute(BASE, dict(project_id="north"))
    assert spending == [11., 10.]


def test_unpriced_variant_has_no_financial_or_performance_deltas_and_honours_exclusions(tmp_path, agent):
    meta = ingest(tmp_path)
    original = verified(agent.chat(QUESTION, project_id="north", expected_version=meta.parameter_version))
    assert original.candidate_summaries[0].spend_yuan > 0
    pool = agent.candidates.open(agent.session_snapshot(original.session_id), agent.manager)
    # Eliminate the eligible families, leaving the demand register intact.
    excluded = [key for key, item in pool.get("C1").preview[0]["method_evidence"].items()
                if item.get("scenario")]
    variant = verified(agent.resume_hitl(original.session_id, Resume(expected_version=meta.parameter_version,
                       choice="solve_constrained_variant", candidate_id="C1", excluded_treatments=excluded)))
    card = variant.candidate_summaries[-1]
    assert card.demand_count > 0 and not card.selected_available
    pool = agent.candidates.open(agent.session_snapshot(original.session_id), agent.manager)
    with pool.activate():
        for ids in (["C1", "C3"], ["C3", "C1"]):
            result = agent.planning_registry.execute(COMPARE, dict(project_id="north", candidate_ids=ids)).result
            change, = result["comparisons"]
            assert all(c["demand_count"] > 0 for c in result["candidates"])
            assert all(change[key] is None for key in ("spend_delta_yuan", "passed_delta_km_year", "efficiency_delta",
                       "score_delta_km_year", "changed_group_years", "carbon_delta_t", "net_benefit_delta_yuan",
                       "service_delta", "changed_units"))
            assert all(row["passed_m_delta"] is None for row in change["annual_passed_mileage_delta"])
        trace = agent.planning_registry.execute(TRACE, dict(project_id="north", candidate_id="C3",
            base_candidate_id="C1", focus="changed_unit", sample_count=3)).result
        assert trace["sample_count"] > 0
        for sample in trace["samples"]:
            assert sample["before"][0] in excluded and sample["after"] is None
            assert not set(excluded).intersection(m["id"] for m in sample["methods"])
            assert sample["verified_rules"] == len({rule["source"] for m in sample["methods"] for rule in m["rules"]})
            assert sample["source_locator"]
    assert "无法比较支出" in variant.answer


@pytest.mark.parametrize("strategy,field,delta,unit", [
    ("low_carbon", "carbon_t", "carbon_delta_t", "吨 CO₂e"),
    ("net_benefit", "net_benefit_yuan", "net_benefit_delta_yuan", "元"),
    ("service", "service", "service_delta", "分·车公里"),
])
def test_objective_metrics_survive_comparison_verified_claims_and_model_projection(
        tmp_path, mock_agent, strategy, field, delta, unit):
    from pavement_knowledge.decision_v3 import load_catalog

    frame = panel().assign(日均交通量=800, 交通量年份=lambda d: d.检测年份)
    impacts = {k: dict(annual_user_saving_yuan_m2=30, disruption_yuan_m2=.1, construction_kg_m2=1., source="合成")
               for k in load_catalog()["treatments"]}
    meta = ingest(tmp_path, frame, parameters=dict(budget_yuan=1_100_000, planning=PLAN | dict(impacts=impacts)))
    a, calls = mock_agent(batch(BASE), batch(call(VARIANT, base_candidate_id="C1", excluded_treatments=["HET_P"])),
                         batch(call(COMPARE, candidate_ids=["C1", "C2"])), submit("C1"))
    t = verified(a.chat(QUESTION, project_id="north", expected_version=meta.parameter_version,
                        review_goal=Goal(strategy=strategy, metric="PQI")))
    pool = a.candidates.open(a.session_snapshot(t.session_id), a.manager)
    projected = calls[-1][1]
    for candidate, visible in zip(t.candidate_summaries, projected["candidates"], strict=True):
        summary = pool.get(candidate.candidate_id).preview[0]
        actual = next(x for x in summary["alternatives"] if x["strategy"] == strategy)
        assert actual["available"] and actual[field] is not None
        assert getattr(candidate, field) == visible[field] == actual[field]
        assert candidate.metric_units[field] == visible["metric_units"][field] == unit
    comparison = t.receipts[-1]
    diff = comparison.result["comparisons"][0][delta]
    assert diff == pytest.approx(comparison.result["candidates"][1][field]-comparison.result["candidates"][0][field])
    assert projected["observations"][1]["facts"][field] == getattr(t.candidate_summaries[0], field)
    assert projected["observations"][-1]["facts"]["changes"][0][delta] == diff
    assert any(c.result_path == field and c.unit == unit for c in t.claims)
    assert any(c.result_path.endswith("."+delta) and c.unit == unit for c in t.claims)
    tampered = deepcopy(t.receipts)
    tampered[-1].result["comparisons"][0][delta] += 1
    assert not verify_recommendation(t.recommendation, tampered, pool, meta).ok
    with pool.activate():
        with pytest.raises(ValueError, match="达标"):
            a.planning_registry.execute(GAP, dict(project_id="north", candidate_id="C1", include_budget_counterfactual=True))
        bound = a.planning_registry.execute(GAP, dict(project_id="north", candidate_id="C1"))
        assert bound.is_counterfactual and bound.result["budget_counterfactual"] is None


@pytest.mark.parametrize("message,structured,readiness", [
    ("做五年养护规划前，数据还缺哪些字段？", False, True),
    ("自主决策前先检查数据是否齐全", True, True),
    ("全项目五年养护规划，暂不计算", False, False),
    ("给出年度养护规划，不要计算", False, False),
    ("只给计划，暂不计算", True, False),
])
def test_readiness_and_plan_only_precede_execution(tmp_path, mock_agent, message, structured, readiness):
    from pavement_knowledge.agent_v5.planning_inputs import FACTS

    meta = ingest(tmp_path)
    a, calls = mock_agent()
    goal = Goal(metric="PQI", strategy="quality", library_years=1, route_id="R01") if structured else None
    turn = a.chat(message, project_id="north", review_goal=goal, expected_version=meta.parameter_version)
    assert turn.verification.ok and not turn.execution_issues and not calls
    assert not turn.hitl_checkpoint and not turn.candidate_summaries and not turn.recommendation
    state = a.session_snapshot(turn.session_id)
    assert not state.v5_3_mission and not state.v5_3_candidates
    if readiness:
        r, = turn.receipts
        assert r.tool_name == FACTS and r.params["readiness"] and r.result["readiness"]
        assert not turn.review_plan
    else:
        assert not turn.receipts and not turn.tool_calls and turn.review_plan and "未执行" in turn.answer
        assert state.proposed_review == turn.review_goal
        if goal:
            assert turn.review_goal == goal


BRANCH = dict(action="request_human_checkpoint", checkpoint_kind="mid_course_branch")


def test_offline_continue_rechecks_one_unpriced_candidate_without_new_trial(tmp_path, mock_agent):
    frame = panel(years=[2025]).drop(columns=["车道", "结构类别", "RQI", "RDI", "PBI", "SRI", "PQI", "MQI"])
    meta = ingest(tmp_path, frame)
    live, calls = mock_agent(batch(BASE), BRANCH)
    first = verified(live.chat(QUESTION, project_id="north", expected_version=meta.parameter_version))
    assert first.stop_reason == "HITL-2" and not first.candidate_summaries[0].selected_available
    with TestClient(offline_app(tmp_path)) as client:
        url = API+"/sessions/"+first.session_id
        result = client.post(url+"/hitl/resume", json=dict(expected_version=meta.parameter_version, mode="offline",
                             checkpoint_id=first.hitl_checkpoint.checkpoint_id)).raise_for_status().json()
        assert result["profile"] == "offline" and not result["llm_usage"] and len(calls) == 2
        assert result["stop_reason"] == "HITL-3" and result["verification"]["ok"] and not result["execution_issues"]
        assert result["candidate_summaries"] == [first.candidate_summaries[0].model_dump()]
        assert not {BASE, VARIANT, EXCHANGE} & {r["tool_name"] for r in result["receipts"]}
        review, = [r for r in result["receipts"] if r["tool_name"] == COMPARE]
        assert review["result"]["candidates"] == result["candidate_summaries"] and not review["result"]["comparisons"]
        package = result["recommendation"]
        claim, = package["reasons"][0]["claims"]
        assert claim["receipt_id"] == review["receipt_id"] and claim["result_path"] == "candidates.0.demand_count"
        assert claim["value"] == 7 and package["next_actions"] and "需求" in result["answer"]


@pytest.mark.parametrize("manual", [True, False], ids=["human_variant", "model_variant_after_continue"])
def test_branch_projection_separates_human_and_model_constraints(tmp_path, mock_agent, manual):
    meta = ingest(tmp_path, panel().assign(路线编码="PRIVATE_ROUTE"), name="private_project")
    constraints = dict(priority="expressway", hold_spending_of="C1", excluded_treatments=["HET_P"])
    model = [] if manual else [batch(call(VARIANT, base_candidate_id="C1", **constraints))]
    a, calls = mock_agent(batch(BASE), BRANCH, *model, batch(call(COMPARE, candidate_ids=["C1","C2"])), submit("C2"))
    goal = Goal(route_id="PRIVATE_ROUTE", metric="PQI", strategy="quality")
    t = verified(a.chat(QUESTION, project_id=meta.project_id, expected_version=meta.parameter_version, review_goal=goal))
    choice = dict(choice=VARIANT, investment_yuan=300_000., **constraints) if manual else dict(choice="continue")
    follow = verified(a.resume_hitl(t.session_id, Resume(expected_version=meta.parameter_version, candidate_id="C1",
                       checkpoint_id=t.hitl_checkpoint.checkpoint_id, **choice)))
    assert follow.recommendation.recommended_candidate_id == "C2"
    seen = calls[-1][1]
    expected = constraints | dict(excluded_treatments=["TRT_HET_P"], base_candidate_id="C1")
    if manual:
        expected["investment_yuan"] = 300_000.
    for card in (seen["observations"][1]["facts"], seen["observations"][-1]["facts"]["candidates"][-1],
                 seen["candidates"][-1]):
        assert expected.items() <= card.items()
    for _, card in calls[2:]:
        assert card["human_branch"] == dict(choice=choice["choice"], candidate_id="C1", **(expected if manual else {}))
    visible = json.dumps(calls, ensure_ascii=False)
    assert not any(k in visible for k in (t.hitl_checkpoint.checkpoint_id, meta.parameter_version, "PRIVATE_ROUTE",
                                           "private_project", "source_locator", str(tmp_path)))


@pytest.mark.parametrize("failed_index", [0, 1])
def test_parallel_trace_keeps_failed_call_slot(tmp_path, mock_agent, monkeypatch, failed_index):
    from pavement_knowledge.agent_v5.planning_inputs import FACTS, SCREEN
    from scripts.agent_v5.evaluation_support import prepare_project

    prepare_project(tmp_path, "basin_short")
    names = [FACTS, SCREEN]
    a, _ = mock_agent(dict(action_kind="execute_tools", route_kind="analysis", actions=[call(n) for n in names]))
    run = a._run
    def interrupt(action, *args):
        if action.tool == names[failed_index]:
            raise RuntimeError("synthetic failure")
        return run(action, *args)
    monkeypatch.setattr(a, "_run", interrupt)
    turn = a.chat("查询工程事实并执行工法筛查", project_id="basin_short")
    step, = turn.thinking_trace
    receipt, = turn.receipts
    assert [c.tool for c in step.tool_calls] == names and step.status == "failed"
    assert receipt.tool_name == names[1-failed_index]
    assert step.receipt_ids[failed_index] is None and "未返回" in step.receipt_summaries[failed_index]
    assert step.receipt_ids[1-failed_index] == receipt.receipt_id == "E1"
    assert step.receipt_summaries[1-failed_index] == receipt.summary
    assert a.store.latest_turn(turn.session_id).thinking_trace == turn.thinking_trace


def scripted_runtime(monkeypatch, *decisions):
    monkeypatch.setattr(llm_client_v5, "load_llm_settings", lambda *_: {})
    choices = iter(decisions)
    profiles = []
    def decide(client, *args, **kwargs):
        profiles.append(client.profile)
        return AgentStepDecision.model_validate(next(choices))
    monkeypatch.setattr(llm_client_v5.DeepSeekClientV5, "decide_v5_3_step", decide)
    return profiles


@pytest.mark.parametrize("original,other", [("offline","pro"), ("standard","pro"), ("pro","offline")])
def test_resume_uses_origin_profile_across_unrelated_chat_and_restart(tmp_path, monkeypatch, original, other):
    meta = ingest(tmp_path)
    profiles = scripted_runtime(monkeypatch, batch(BASE), submit())
    with TestClient(offline_app(tmp_path)) as client:
        url = session_url(client)
        start = client.post(url+"/chat", json=dict(message=QUESTION, profile=original)).raise_for_status().json()
        assert start["hitl"]["hitl_id"] == "HITL-1" and start["llm_mode"] == "offline"
        after = client.post(url+"/chat", json=dict(message="你是什么模型？", profile=other)).raise_for_status().json()
        assert after["profile"] == other and after["hitl"] == start["hitl"] and not profiles
        saved = client.post(PROJECT+"/parameters", json=dict(expected_version=meta.parameter_version,
                            parameters=meta.parameters.model_dump())).raise_for_status().json()
    with TestClient(offline_app(tmp_path)) as client:
        args = dict(expected_version=saved["parameter_version"], checkpoint_id=start["hitl"]["checkpoint_id"])
        if original == "offline":
            for extra in (dict(mode="live"), dict(profile="standard")):
                assert client.post(url+"/hitl/resume", json=args | extra).status_code == 422
        elif original == "standard":
            assert client.post(url+"/hitl/resume", json=args | dict(profile="pro")).status_code == 422
        result = client.post(url+"/hitl/resume", json=args).raise_for_status().json()
        assert result["profile"] == original and result["stop_reason"] == "HITL-3"
        assert profiles == ([] if original == "offline" else [original, original])


def test_status_is_unavailable_while_project_in_trash(tmp_path):
    from test_project_management import change

    meta = ingest(tmp_path)
    with TestClient(offline_app(tmp_path)) as client:
        url = session_url(client)
        client.post(url+"/chat", json=dict(message=QUESTION, expected_version=meta.parameter_version)).raise_for_status()
        before = client.get(url+"/decision-status").raise_for_status().json()
        assert before["candidates"] and before["hitl"]
        deleted = change(client, meta.model_dump(), "delete").raise_for_status().json()
        response = client.get(url+"/decision-status")
        assert response.status_code == 404 and "candidates" not in response.json()
        change(client, deleted, "restore", deleted["display_name"]).raise_for_status()
        assert client.get(url+"/decision-status").raise_for_status().json() == before


def test_committed_mission_and_workbench_sync_distinguish_rollback_from_step_limit(tmp_path, monkeypatch):
    from test_tracing_server_cli_v5 import _workbench_js

    meta = ingest(tmp_path)
    load = dict(action="load_skill", skill_id="data_triage")
    scripted_runtime(monkeypatch, batch(BASE), submit("C4"), batch(BASE), *[load]*6)
    with TestClient(offline_app(tmp_path)) as client:
        url = session_url(client)
        active = client.post(url+"/chat", json=dict(message=QUESTION, expected_version=meta.parameter_version)
                             ).raise_for_status().json()
        assert active["hitl"] == active["hitl_checkpoint"] and active["candidates"] == active["candidate_summaries"]
        request = dict(message="年度自主决策", profile="pro", expected_version=meta.parameter_version)
        rollback = client.post(url+"/chat", json=request).raise_for_status().json()
        assert rollback["execution_issues"] and not rollback["verification"]["ok"] and not rollback["hitl_checkpoint"]
        assert rollback["hitl"] == active["hitl"] and rollback["candidates"] == active["candidates"]
        partial = client.post(url+"/chat", json=request).raise_for_status().json()
        assert partial["stop_reason"] == "max_steps" and partial["execution_issues"] and partial["hitl"] is None
        committed = client.get(url).raise_for_status().json()
        assert committed["hitl"] is None and committed["candidates"] == partial["candidates"] == partial["candidate_summaries"]
        assert len(partial["candidates"]) == 1 and partial["candidates"][0]["horizon"] == 1
        assert client.post(url+"/candidates/C1/preview", json={}).raise_for_status().json()["summary"]["horizon"] == 1
        assert client.post(url+"/candidates/C2/preview", json={}).status_code == 404
    saved = [{k: t[k] for k in ("execution_issues","hitl","candidates","route_kind","review_goal","hitl_checkpoint")}
             for t in (active, rollback, partial)]
    result = _workbench_js("const [active, rollback, partial]=" + json.dumps(saved) + ";\n" + """
const draft={summary:{id:"draft_1",...active.candidates[0]}};
let labels;
globalThis.Node=class {append(text){this.text=text;}};
globalThis.document={createElement:()=>new Node(),createTextNode:text=>text,
    getElementById:()=>({replaceChildren:(...nodes)=>{labels=nodes.map(n=>n.text);}})};
const s=state={libraryPage:draft,turns:[active,rollback],meta:{parameters:{planning:{total_yuan:650000},budget_yuan:1100000}}};
syncMission(s,active);
syncMission(s,rollback);
constraints();
const restored=s.hitl?.checkpoint_id===active.hitl.checkpoint_id && s.libraryPage===draft && labels.includes("五年");
s.turns.push(partial);
syncMission(s,partial);
constraints();
const cleared=s.hitl===null && s.libraryPage===null && s.candidates.length===1 && labels.includes("年度");
const normal={summary:{id:"lib_saved",...active.candidates[0]}};
s.libraryPage=normal;
syncMission(s,partial);
const keep=s.libraryPage===normal;
s.libraryPage={summary:{...partial.candidates[0],parameter_version:"old"}};
syncMission(s,partial);
console.log(JSON.stringify([restored,cleared,keep,s.libraryPage===null]));
""")
    assert result == [True]*4


def test_followups_reuse_only_active_scope_version_and_verified_original_receipts(tmp_path, agent, mock_agent, monkeypatch):
    from pavement_knowledge.agent_v5.agentic_v5_3 import tools

    frame = panel()
    frame.loc[frame.单元编号.isin(["A4","A5","A6"]), "路线编码"] = "R02"
    meta = ingest(tmp_path, frame)
    original = verified(agent.chat("R01 年度自主决策，试算预算40万元", project_id="north",
                                   expected_version=meta.parameter_version))
    sid = original.session_id
    assert original.review_goal.route_id == "R01" and original.review_goal.library_years == 1
    before = agent.session_snapshot(sid)
    other = verified(agent.chat("R02 五年自主决策", project_id="north", expected_version=meta.parameter_version))
    assert other.session_id != sid and other.review_goal.route_id == "R02"
    live, calls = mock_agent()
    def forbidden(*args, **kwargs):
        pytest.fail("A follow-up must not execute tools or rebuild a plan")
    for a in (agent, live):
        monkeypatch.setattr(a.planning_registry, "execute", forbidden)
        monkeypatch.setattr(a.registry, "execute", forbidden)
    monkeypatch.setattr(tools, "restore", forbidden)
    monkeypatch.setattr(tools, "optimize", forbidden)
    # The first question uses the cached pool. A separate runtime must also work with a cold cache.
    for a, query, tool in [(agent, "为什么预算花不完？", GAP), (live, "为什么选这个模型？", "benchmark_decay_models"),
                           (live, "达标里程增加了吗？", COMPARE), (live, "为什么预算花不完？", GAP)]:
        answer = a.chat(query, session_id=sid)
        assert answer.route_kind == "agentic_v5_3" and answer.verification.ok and not answer.execution_issues
        assert answer.review_goal == original.review_goal and answer.review_source_turn == original.turn_idx
        assert answer.candidate_summaries == original.candidate_summaries
        assert not answer.tool_calls and not answer.llm_usage and not answer.hitl_checkpoint and not answer.recommendation
        r, = answer.receipts
        prior = next(x for x in original.receipts if x.tool_name == tool)
        assert r.tool_name == tool and r.result == prior.result and r.receipt_id == prior.receipt_id
        assert r.execution_mode == "archived_query" and r.source_execution_mode == prior.execution_mode
        assert r.cached_reuse and r.reused and r.is_counterfactual == prior.is_counterfactual
        assert answer.claims and all(c.receipt_id == r.receipt_id and c.execution_mode == "archived_query" and
            c.value == resolve_path(r.result, c.result_path) and c.is_counterfactual == r.is_counterfactual for c in answer.claims)
        assert answer.thinking_trace[0].receipt_ids == [r.receipt_id] and f"[{r.receipt_id}]" in answer.answer
        if tool == "benchmark_decay_models":
            assert "共同实测" in answer.answer and r.result["route_id"] == "R01" and r.result["latest_count"] == 4
        state = a.session_snapshot(sid)
        assert state.v5_3_mission == before.v5_3_mission and state.v5_3_candidates == before.v5_3_candidates
    missing = live.chat("如果效果不及预期呢？", session_id=sid)
    assert not missing.receipts and not missing.tool_calls and "没有对应" in missing.answer
    different = live.chat("R02 为什么预算花不完？", session_id=sid)
    assert not different.receipts and not different.tool_calls and "范围与当前规划不同" in different.answer
    update(agent.manager, meta, discount_rate=.05)
    stale = live.chat("为什么预算花不完？", session_id=sid)
    assert "参数已更新" in stale.answer and not stale.receipts and not stale.tool_calls and not calls
    assert not stale.hitl_checkpoint and not stale.candidate_summaries and not stale.review_source_turn


def test_followup_after_variant_may_read_same_mission_model_but_not_previous_mission(tmp_path, agent, mock_agent):
    meta = ingest(tmp_path)
    first = verified(agent.chat(QUESTION, project_id="north", expected_version=meta.parameter_version))
    sid = first.session_id
    variant = verified(agent.resume_hitl(sid, Resume(expected_version=meta.parameter_version,
                       choice="solve_constrained_variant", excluded_treatments=["HET_P"])))
    answer = agent.chat("为什么选这个模型？", session_id=sid)
    assert answer.review_source_turn == first.turn_idx and answer.candidate_summaries == variant.candidate_summaries
    assert not answer.tool_calls and answer.receipts[0].tool_name == "benchmark_decay_models"
    funding = agent.chat("为什么预算花不完？", session_id=sid)
    assert funding.review_source_turn == variant.turn_idx and funding.receipts[0].result["candidate_id"] == "C3"
    prior = agent.session_snapshot(sid).v5_3_mission
    live, calls = mock_agent(batch(BASE), submit())
    replacement = verified(live.chat(QUESTION, session_id=sid, expected_version=meta.parameter_version))
    assert replacement.review_goal == first.review_goal
    assert live.session_snapshot(sid).v5_3_mission.mission_id != prior.mission_id
    for text in ("为什么选这个模型？", "为什么预算花不完？"):
        unanswered = live.chat(text, session_id=sid)
        assert not unanswered.receipts and not unanswered.review_source_turn and not unanswered.tool_calls
        assert "没有对应" in unanswered.answer and len(calls) == 2
    assert live.session_snapshot(sid).v5_3_mission.checkpoint == replacement.hitl_checkpoint


def test_mission_receipts_reject_mismatched_session_project_version_and_checkpoint(tmp_path, agent, monkeypatch):
    meta = ingest(tmp_path)
    t = verified(agent.chat(QUESTION, project_id="north", expected_version=meta.parameter_version))
    state = agent.session_snapshot(t.session_id)
    m = state.v5_3_mission
    index = agent.store.saver.list
    item, = list(index({"configurable":{"thread_id":t.session_id}}))
    for field, bad in (("session_id","unknown"), ("project_id","unrelated"), ("data_version","future"),
                       ("parameter_version","stale"), ("mission_id","old")):
        assert not list(agent.store.mission_turns(m.model_copy(update={field:bad})))
    for corrupt in ("receipt", "checkpoint", "verification", "session"):
        damaged = deepcopy(item)
        values = damaged.checkpoint["channel_values"]
        if corrupt == "receipt":
            values["turn"].receipts[-1].applicable_scope["parameter_version"] = "stale"
        elif corrupt == "checkpoint":
            values["turn"].hitl_checkpoint.checkpoint_id = "another"
        elif corrupt == "session":
            values["turn"].session_id = "other"
        else:
            values["turn"].verification.ok = False
        with monkeypatch.context() as patch:
            patch.setattr(agent.store.saver, "list", lambda *_: iter([damaged]))
            assert not list(agent.store.mission_turns(m))


def test_v52_multibatch_trace_retains_exact_calls_when_coalesced(tmp_path, agent):
    meta = ingest(tmp_path, panel().assign(技术等级="三级公路"))
    update(agent.manager, meta, method_limits={MICRO: {"pci": 0}})
    turn = agent.chat(QUESTION, project_id="north", decision_mode="decision_loop_v1")
    assert turn.verification.ok and len(turn.execution_batches) == 3 and len(turn.thinking_trace) == 2
    by_id = {r.receipt_id: r for r in turn.receipts}
    for step in turn.thinking_trace:
        for action, eid, summary in zip(step.tool_calls, step.receipt_ids, step.receipt_summaries, strict=True):
            bound = by_id[eid]
            assert bound.tool_name == action.tool and bound.summary == summary
            assert action.params.items() <= bound.params.items()
    assert [a for step in turn.thinking_trace for a in step.tool_calls] == turn.tool_calls


def test_rolled_back_regional_tool_failure_has_explicit_slot(tmp_path, mock_agent):
    meta = ingest(tmp_path)
    a, _ = mock_agent(batch(BASE, call(EXCHANGE, base_candidate_id="C7")))
    turn = a.chat(QUESTION, project_id="north", expected_version=meta.parameter_version)
    step = turn.thinking_trace[-1]
    assert step.status == "failed" and [c.tool for c in step.tool_calls] == [BASE, EXCHANGE]
    assert step.receipt_ids == ["E2", None] and "未返回" in step.receipt_summaries[-1]
    assert not turn.verification.ok and not a.session_snapshot(turn.session_id).v5_3_candidates


def test_pre_review_v53_candidate_restore_preserves_original_selection(tmp_path, agent):
    meta = ingest(tmp_path)
    turn = verified(agent.chat(QUESTION, project_id="north", expected_version=meta.parameter_version))
    legacy = agent.session_snapshot(turn.session_id).model_dump(mode="json")
    for card in legacy["v5_3_candidates"]:
        for field in ("metric_units", "carbon_t", "service", "net_benefit_yuan"):
            card.pop(field)
    snapshot = SessionStateV5.model_validate(legacy)
    with closing(AgentV5(db_dir=tmp_path)) as restarted:
        store = restarted.candidates.open(snapshot, restarted.manager)
        assert store.summaries() == turn.candidate_summaries
        with store.activate():
            for args in ({}, dict(candidate_id="C1", candidate_ids=["C1","C2"])):
                with pytest.raises(ValueError):
                    restarted.planning_registry.execute(COMPARE, dict(project_id="north", **args))
            review = restarted.planning_registry.execute(COMPARE, dict(project_id="north", candidate_id="C1"))
            assert review.result["candidates"] == [turn.candidate_summaries[0].model_dump()]
            assert not review.result["comparisons"]
