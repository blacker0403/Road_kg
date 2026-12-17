"""A regional mandate is advisory, observable, and checkable without a remote model."""
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_v5.decision_loop_v1 import AUDIT, REVIEW, TRACE, audit, models, review as review_module
from pavement_knowledge.agent_v5.decision_loop_v1.diagnosis import exposure, supply
from pavement_knowledge.agent_v5.decision_loop_v1.exchange import Exchange, blocks
from pavement_knowledge.agent_v5.decision_loop_v1.goal import Goal
from pavement_knowledge.agent_v5.decision_loop_v1.review import Review, compare_passed, signature
from pavement_knowledge.agent_v5.library_allocation import Offer, PlanningTimeout, Program, Section, _impact, optimize, sections
from pavement_knowledge.agent_v5.library_store import Libraries
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.portfolio_v2.network import NetworkSearch
from pavement_knowledge.agent_v5.schemas import ProjectParameters
from pavement_knowledge.agent_v5.server_v5 import API, create_agent_v5_app
from pavement_knowledge.agent_v5.verifier_v5 import verify_answer
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager

from test_regional_library import MICRO, PLAN, PROJECT, ingest, panel, simple_paths, simple_rows, update

def model_window(mae, rmse):
    return dict(comparison=[dict(model="markov", mae=3., rmse=4.), dict(model=models.PERSISTENCE, mae=2., rmse=3.),
                            dict(model="piecewise", mae=mae, rmse=rmse)])


def test_change_model_requires_both_losses_on_both_windows_and_both_controls():
    good, tie, split = model_window(1.,2.), model_window(2.,2.8), model_window(1.9,3.1)
    assert models.choose([good,good], "markov")[0] == "piecewise"
    for windows in ([good], [good,tie], [split,good], [good,dict(comparison=[]) ]):
        assert models.choose(windows, "markov")[0] == "markov"
    assert models.choose([good,good],"markov","exponential")[0] == "exponential"
    assert models.choose([], "markov", "modified_s")[0] == "modified_s"


def test_route_backcheck_never_scores_a_neighbouring_route(tmp_path):
    frame = pd.concat([panel(3), panel(2).assign(路线编码="R02", 单元编号=lambda d: "B"+d.单元编号)])
    meta = ingest(tmp_path,frame)
    mgr = WorkspaceManager(tmp_path/"projects")
    all_routes, one = models.audit(mgr,meta), models.audit(mgr,meta,"R02")
    assert [w["target_year"] for w in one["windows"]] == [2024,2025]
    assert {c["count"] for w in one["windows"] for c in w["comparison"]} == {2}
    assert all_routes["latest_count"]==5 and one["latest_count"]==2


def program(paths, methods, *, total=100, caps=None, policy=None, offers=None, minimum=500):
    n = len(paths.scores)
    rows = simple_rows(n)
    for i, r in enumerate(rows):
        r.update(flow=10+i,heavy=2)
    catalog = {"treatments":{k:dict(name=k,min_length_m=minimum,setup_yuan=spec[1],life_years=[2,3])
                              for k,spec in methods.items()}}
    params = ProjectParameters(planning=policy or {})
    if offers is None:
        offers = [(i,0,k) for i in range(n) for k in methods]
    items = [Offer(i,t,k,methods[k][0],np.asarray(methods[k][2],dtype=float),"POS_L1",[],[]) for i,t,k in offers]
    opts = list(sections(items,rows,catalog,paths))
    impacts = [_impact(Section([o.offer],o.cents,o.gain,o.group),rows,catalog,params.planning,paths) for o in opts]
    p = Program(opts,paths,total,caps or [total]*len(paths.years),params.planning,impacts)
    return p,params,rows,catalog


def test_optimistic_bound_counts_a_unit_once_even_with_many_methods_and_windows():
    paths = simple_paths(2,2)
    paths.targets["A"]["target_mean"] = 81
    methods = dict(a=(10,1,[3.,2.]),b=(20,1,[4.,3.]),c=(30,1,[0.,3.]))
    p,*_ = program(paths,methods,offers=[(0,0,"a"),(0,0,"b"),(0,1,"c")])
    bound = supply(paths,p.options)
    assert bound["baseline_gap_km_year"] == 4 and bound["min_gap_km_year"] == 2
    assert bound["min_mean_gap_score_km_year"] == pytest.approx(5.)
    assert [r["potential_km"] for r in bound["groups"]] == [1.,1.]
    paths.targets["A"]["target_percent"] = None
    assert supply(paths,p.options)["unassessed"] == 2
    assert supply(paths,p.options)["min_gap_km_year"] is None
    unknown,*_ = program(paths,methods)
    assert unknown.limited and not unknown.credit and unknown.mean_floor


def test_above_target_mileage_can_grow_without_reducing_the_group_deficit():
    paths = simple_paths(2,1)
    paths.targets["A"]["target_percent"] = 50.
    p,*_ = program(paths,dict(a=(10,0,[3.])))
    ordinary, proposed = p.summarize([0]), p.summarize([0,1])
    assert ordinary["shortfall_km_year"] == proposed["shortfall_km_year"] == 0
    targets = list(paths.assessments(paths.scores[:,1:]+3.))
    assert compare_passed(paths,{0:p.options[0].offer},targets) == (1.,2.)
    assert targets[0]["original_passed_m"] == 1000 and targets[0]["passed_m"] == 2000
    assert np.all(paths.scores==78.)


def test_equal_totals_can_hide_mileage_shifting_between_groups():
    paths = simple_paths(2,1)
    paths.groups = np.array(["A","B"])
    paths.targets["B"] = paths.targets["A"] | dict(group="B")
    p,*_ = program(paths,dict(a=(10,0,[3.])))
    targets = list(paths.assessments(np.array([[78.],[81.]])))
    assert compare_passed(paths,{0:p.options[0].offer},targets) == (1.,1.)
    assert [(r["original_passed_m"],r["passed_m"]) for r in targets] == [(1000.,0.),(0.,1000.)]


@pytest.fixture
def effect_trial(monkeypatch):
    paths = simple_paths(2,1)
    paths.targets["A"]["target_mean"] = 90.
    p,params,rows,catalog = program(paths,dict(a=(13,0,[4.4]), b=(10,0,[19.8])))
    catalog["treatments"]["a"].update(recovery={"pci":.2})
    catalog["treatments"]["b"].update(recovery={"pci":.9}, recovery_ci=[.05,.95], recovery_source="合成观测")
    reference = deepcopy(catalog)
    for module in (audit,review_module):
        monkeypatch.setattr(module,"load_catalog",lambda: reference)
    offers = [o.offer for o in p.options]
    review = Review()
    review.original = {0:offers[0],1:offers[3]}
    review.base, review.final = p.summarize([0,3]),p.summarize([2,3])
    chosen = [Section(offers[2:],2000,np.array([2000.]),"A")]
    return review,chosen,paths,offers,rows,catalog,params,p.total,p.caps


def test_recovery_lower_bound_reprices_neither_plan_and_reselects_under_the_same_limits(effect_trial):
    review,_,paths,offers,_,catalog,_,_,_ = effect_trial
    original = deepcopy(catalog)
    result = review_module.recovery_test(*effect_trial)
    assert result["extra"] == 1 and result["source"] == "合成观测"
    assert result["fixed_original"]["score_km_year"] == pytest.approx(4.4+1.1)
    assert result["fixed_proposed"]["score_km_year"] == pytest.approx(2.2)
    assert result["fixed_gain"] == pytest.approx(-3.3)
    assert result["fixed_original"]["shortfall_km_year"] == 1
    assert result["fixed_proposed"]["shortfall_km_year"] == 2
    assert result["reselection"]["count"] == 0 and result["reselection"]["spend_yuan"] == 26
    review.hold_spending = True
    trial = review_module.recovery_test(*effect_trial)["reselection"]
    assert trial["count"] == 1 and trial["spend_yuan"] == review.base["spend_yuan"] == 23
    assert catalog == original and np.all(paths.scores==78.)
    assert [o.effect[0] for o in offers] == [4.4,4.4,19.8,19.8]


def test_recovery_interval_is_bound_to_the_specific_catalog_effect(effect_trial):
    review,_,_,offers,_,catalog,params,_,_ = effect_trial
    params.planning = ProjectParameters(planning={"effects":{"b":{"source":"地区试验","recovery":{"pci":.9}}}}).planning
    assert review_module.recovery_test(*effect_trial) is None
    params.planning = ProjectParameters().planning
    b = catalog["treatments"]["b"]
    b["recovery"]["pci"] = .8
    assert review_module.recovery_test(*effect_trial) is None
    b["recovery"]["pci"] = .9
    b.pop("recovery_ci")
    assert review_module.recovery_test(*effect_trial) is None
    b["recovery_ci"] = [.05,.95]
    review.original = {0:offers[2],1:offers[3]}
    assert review_module.recovery_test(*effect_trial) is None


def test_recovery_receipt_checks_reference_counts_funding_and_fixed_plans(effect_trial):
    review,_,_,_,_,_,params,total,caps = effect_trial
    receipt = SimpleNamespace(evidence_refs=["合成观测"])
    data = dict(base=review.base, final=review.final, hold_spending=False, budget_yuan=total,
                changes={"total":1}, recovery_test=review_module.recovery_test(*effect_trial))
    assert audit._recovery(receipt,params.planning,data,caps)
    for field,value in (("lower",.04),("configured",.91),("extra",2),("source","未核对"),("fixed_gain",.1)):
        altered = data | {"recovery_test":data["recovery_test"] | {field:value}}
        assert not audit._recovery(receipt,params.planning,altered,caps)
    assert not audit._recovery(receipt,params.planning,data | {"hold_spending":True},caps)
    assert not audit._recovery(receipt,params.planning,data,[24])


def test_recovery_timeout_keeps_fixed_effects_and_the_verified_main_plan(effect_trial,monkeypatch):
    def timeout(*args,**kwargs):
        raise PlanningTimeout()
    monkeypatch.setattr(review_module,"optimize",timeout)
    result = review_module.recovery_test(*effect_trial)
    assert result["reselection"] is None and "超时" in result["issue"]
    assert result["fixed_gain"] == pytest.approx(-3.3)
    assert effect_trial[0].final["spend_yuan"] == 20


def test_changed_unit_keeps_the_used_price_component_effect_and_sources():
    spec = dict(price_mid=25., price_hi=32., price_proxy="试验参考", life_years=[3,4], life_source="试验年限",
                recovery={"pci":.6}, recovery_source="试验效果")
    catalog = dict(treatments={"a":spec}, ancillary_per_m2={"cleaning":1.,"marking":2.},
                   pretreatments_per_m2={"repair":4.})
    raw = dict(id="a",estimate_yuan=32000.,unit_price_source="试验价目表",pretreatment=["repair"])
    sample = review_module.priced_example(raw,catalog,"mid")
    assert sample["unit_price"] == 25. and sample["life_years"] == 3 and sample["recovery_pci"] == .6
    assert (sample["unit_price"]+sample["ancillary"]+sample["preparation"])*1000 == sample["estimate_yuan"]
    assert (sample["unit_price_source"],sample["life_source"],sample["recovery_source"]) == ("试验价目表","试验年限","试验效果")
    assert "cost_basis" not in raw


def test_exchange_revisits_reserves_charges_setup_once_and_keeps_short_tail():
    paths = simple_paths(5,1)
    p,*_ = program(paths,dict(a=(20,10,[3.]), b=(10,5,[3.])),minimum=2000,total=55)
    p.network = NetworkSearch(p)
    assert list(blocks(p.options,[0,1,2,3,4])) == [[0,1],[2,3,4]]
    base = p.summarize([0,1])
    assert base["spend_yuan"] == 50
    ids,moves,_,added = Exchange(p,0.,0.,set()).sweep([0,1],base,spending_cap=50)
    assert added==2 and moves==2
    final = p.summarize(ids)
    assert final["funded_units"]==4 and final["spend_yuan"]==45 and final["sections"]==1
    assert final["shortfall_km_year"]==1
    assert [p.options[i].offer.method for i in ids] == ["b"]*4


def test_carbon_cap_and_year_limit_block_otherwise_profitable_switches():
    paths = simple_paths(1,2)
    methods = dict(a=(20,2,[.5,.5]), b=(10,1,[4.,4.]), c=(10,2,[0.,8.]))
    policy = dict(strategy="performance", carbon_cap_t=1, impacts={"a":dict(construction_kg_m2=1),
                  "b":dict(construction_kg_m2=2),"c":dict(construction_kg_m2=1)})
    p,*_ = program(paths,methods,caps=[30,11],offers=[(0,0,"a"),(0,0,"b"),(0,1,"c")],policy=policy)
    p.network = NetworkSearch(p)
    out = Exchange(p,0.,0.,set()).sweep([0],p.summarize([0]))
    assert out[0]==[0] and out[1]==0


def test_highway_priority_preserves_network_floor_and_checks_its_own_spending_limit():
    paths = simple_paths(2,1)
    paths.groups = np.array(["A","B"])
    paths.targets["B"] = paths.targets["A"] | dict(group="B",target_group="高速公路")
    p,*_ = program(paths,dict(a=(10,0,[3.]),b=(11,0,[3.])),offers=[(0,0,"a"),(1,0,"b")],total=11)
    for hold in (False,True):
        review = Review("expressway",hold)
        review.observe(paths,p.options)
        ids = review.refine(p,p.solve("credit"),1000,0.)
        assert ids==([0] if hold else [1])
        assert review.final["closed_km_year"] == 1
        assert review.final["priority_closed_km_year"] == int(not hold)
        assert review.final["spend_yuan"] == (10 if hold else 11)
    with pytest.raises(ValidationError):
        Goal(strategy="economy",metric="PQI",priority="expressway")


@pytest.mark.parametrize("strategy",["quality","performance","economy","low_carbon","net_benefit","service"])
def test_each_objective_has_a_funded_same_basis_control(strategy):
    paths = simple_paths(3,2)
    impacts = {k:dict(annual_user_saving_yuan_m2=1,disruption_yuan_m2=.1,construction_kg_m2=1) for k in ("a","b")}
    p,params,rows,cat = program(paths,{"a":(10,2,[3.,2.]),"b":(15,3,[4.,3.])},
                               policy=dict(strategy=strategy,impacts=impacts))
    review = Review()
    review.observe(paths,p.options)
    _,_,result = optimize(p.options,paths,p.total,p.caps,params,rows,cat,review=review)
    assert result["selected_available"] and review.base==review.final
    assert [s["action"] for s in review.steps] == ["baseline"]
    assert review.final["funded_units"]>0


def ask(agent,sid,text):
    t = agent.chat(text,session_id=sid,decision_mode="decision_loop_v1")
    assert t.verification.ok, (t.answer,t.verification.errors,t.execution_issues)
    assert not t.llm_usage
    return t


def result(turn):
    return next(r.result for r in turn.receipts if r.tool_name==REVIEW)


def test_mandate_drives_real_tool_rounds_without_using_pro_or_overwriting_an_annual_plan(tmp_path,mock_agent):
    meta = ingest(tmp_path)
    agent,requests = mock_agent()
    sid = agent.create_session("north")
    preview = ask(agent,sid,"只给计划，不执行，年度自主决策，预算40万元")
    assert not preview.receipts and "未执行" in preview.answer and "40 万元" in preview.answer
    first = ask(agent,sid,"请执行")
    assert first.execution_batches==[[AUDIT],[REVIEW]]
    assert result(first)["horizon"]==1 and result(first)["total_yuan"]==400_000
    second = ask(agent,sid,"换成五年，重新分析")
    d = result(second)
    assert d["horizon"]==5 and d["total_yuan"]==PLAN["total_yuan"]
    assert d["decision_review"]["diagnosis"]["code"]=="funding"
    assert d["decision_review"]["funding_test"]["identified"]
    assert d["decision_review"]["funding_test"]["exceeded_years"]
    assert d["years"][0]["spend_yuan"]==0
    third = ask(agent,sid,"改用负指数模型，不增加支出")
    assert result(third)["decay_model"]=="exponential" and third.review_goal.hold_spending
    fourth = ask(agent,sid,"预算改为20万元，重新分析")
    assert result(fourth)["total_yuan"]==200000 and result(fourth)["decay_model"]=="exponential"
    assert not fourth.plan_events and agent.get_session(sid).latest_plan_id is None
    assert agent.get_session(sid).constraints()["budget_yuan"]==meta.parameters.budget_yuan
    assert not Libraries(agent.manager).index("north") and not requests
    assert agent.manager.get_project("north").parameter_version == meta.parameter_version


def test_feedback_rechecks_original_unit_then_recalculates_after_reviewed_input(tmp_path,mock_agent):
    mgr = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path,panel().assign(技术等级="三级公路"))
    meta = update(mgr,meta,method_limits={MICRO:{"pci":0}})
    agent,requests = mock_agent()
    sid = agent.create_session("north")
    first = ask(agent,sid,"R01 五年自主决策，试算预算50万元")
    assert first.execution_batches==[[AUDIT],[REVIEW],[TRACE]]
    d = result(first)
    q = d["decision_review"]["requests"][0]
    assert q["kind"]=="parameters" and q["units"]==7
    trace = first.receipts[-1].result
    assert trace["source_locator"]==q["sample"]["source_locator"]
    assert trace["verified_rules"] and trace["methods"][0]["id"]==q["treatment_id"]
    assert not d["selected_available"] and d["pending_count"]==7
    spec = dict(price_yuan_m2=25,setup_yuan=100,min_length_m=200,life_years=5,
                recovery={k:.5 for k in ("pci","rqi","rdi","sri")},source="仅用于测试的合成参数")
    revised = update(mgr,meta,scenarios={q["treatment_id"]:spec})
    with pytest.raises(ValueError):
        Libraries(mgr).open_review("north",first.receipts[1])
    second = ask(agent,sid,"补录后，按上次目标复算")
    d = result(second)
    assert second.execution_batches==[[AUDIT],[REVIEW]] and d["parameter_version"]==revised.parameter_version
    assert d["route_id"]=="R01" and d["total_yuan"]==500_000
    assert d["comparison"]["paired_units"]==7 and d["scheduled_sections"]>0 and not requests

    pair = d["previous_review"]
    assert pair["turn"]==1 and pair["parameters_changed"]
    assert pair["prior"]["paired"]==0 and pair["current"]["paired"]==7
    comparison = ask(agent,sid,"补录前后有什么区别？")
    assert not comparison.tool_calls and "由 0 个变为 7 个" in comparison.answer


def test_explanations_reuse_only_verified_same_session_receipts(tmp_path,mock_agent,monkeypatch):
    meta = ingest(tmp_path)
    agent,requests = mock_agent()
    sid = agent.create_session("north")
    first = ask(agent,sid,"为什么全项目预算花不完？")
    assert result(first)["decision_review"]["funding_test"]["identified"]
    def no_calls(*_):
        pytest.fail("A history question must not start a new computation")
    monkeypatch.setattr(agent.registry,"execute",no_calls)
    for question,expected in (("为什么预算花不完？","对照支出超出年度上限"),
                              ("为什么选这个模型？","共同实测"),
                              ("达标里程增加了吗？","各组各年的达标里程均未变化"),
                              ("如果效果不及预期呢？","未对效果作额外假设"),
                              ("为什么停止调整？","没有采纳"),
                              ("先补什么？","年度限额"),
                              ("和上次比有什么变化？","没有同一范围")):
        reply = ask(agent,sid,question)
        assert not reply.tool_calls and reply.review_source_turn==1 and expected in reply.answer
        assert reply.receipts and all(r.cached_reuse and r.execution_mode=="archived_query" for r in reply.receipts)
    update(agent.manager,meta,discount_rate=.05)
    stale = ask(agent,sid,"为什么预算花不完？")
    assert not stale.receipts and "参数已更新" in stale.answer and not requests


def test_model_change_does_not_get_credit_as_a_decision_improvement(tmp_path,agent):
    ingest(tmp_path)
    sid = agent.create_session("north")
    ask(agent,sid,"自主决策，选用马尔可夫模型")
    assert "previous_review" not in result(ask(agent,sid,"改用负指数曲线"))
    d = result(ask(agent,sid,"改为40万元，重新分析"))
    assert d["previous_review"]["turn"] == 2
    assert not d["previous_review"]["parameters_changed"]
    reply = ask(agent,sid,"相比上次有哪些变化？")
    assert "试排支出从" in reply.answer and not reply.tool_calls
    other = agent.create_session("north")
    assert "previous_review" not in result(ask(agent,other,"自主决策，选用负指数曲线"))


@pytest.mark.parametrize("plan,issue",[
    ({}, "budget_not_set"), (PLAN | {"enforce_targets":True},"target_infeasible"),
    (PLAN | {"carbon_cap_t":1,"use_published_carbon":False},"missing_emissions"),
    (PLAN | {"strategy":"service"},"strategy_unavailable"),
    (PLAN | {"strategy":"net_benefit"},"strategy_unavailable")])
def test_no_unapproved_fallback_when_selected_objective_lacks_inputs(tmp_path,agent,plan,issue):
    ingest(tmp_path,parameters={"planning":plan})
    turn = ask(agent,agent.create_session("north"),"全项目五年自主决策")
    d = result(turn)
    assert d["issue"]==issue and d["decision_review"]["diagnosis"]["code"]==issue
    assert not d["decision_review"]["steps"] and not d["selected_available"]
    assert d["demand_count"]==7 and d["decision_review"]["final"] is None
    if issue=="strategy_unavailable":
        assert any(a["available"] for a in d["alternatives"])


def test_no_history_annual_comparison_is_static_and_never_hindcast(tmp_path,agent):
    ingest(tmp_path,panel(years=[2025]))
    sid = agent.create_session("north")
    t = ask(agent,sid,"全项目年度自主决策")
    assert t.execution_batches==[[REVIEW]] and result(t)["static_comparison"] and "静态比较" in t.answer
    q = ask(agent,sid,"为什么选这个模型？")
    assert "历史不足" in q.answer and not q.receipts
    trial = ask(agent,sid,"全项目五年自主决策")
    assert not result(trial)["selected_available"] and result(trial)["demand_count"]==7


def test_invalid_goal_and_historical_facts_do_not_silently_expand_to_a_network_request(tmp_path,mock_agent):
    ingest(tmp_path)
    agent,requests = mock_agent()
    sid = agent.create_session("north")
    for text in ("G999 自主决策","对 A1 单元自主决策","自主决策，预算0万元","自主决策，三年规划",
                 "自主决策，以2023年为起报年","五年自主决策，年度上限20万元","高速优先，低碳自主决策"):
        t = agent.chat(text,session_id=sid)
        assert not t.receipts and t.route_kind=="clarify" and "pydantic" not in t.answer.lower(), text
    assert not requests


def test_verified_advice_is_ephemeral_until_opened_then_saved_by_the_user(tmp_path):
    meta = ingest(tmp_path)
    goal = Goal(library_years=1,metric="PQI",strategy="quality",route_id="R01",investment_yuan=160_000)
    body = dict(message="自主决策",review_goal=goal.model_dump(),expected_version=meta.parameter_version,
                decision_mode="decision_loop_v1")
    with TestClient(create_agent_v5_app(db_dir=tmp_path,mode="offline",enable_tracing=False)) as client:
        def new():
            return API+"/sessions/"+client.post(API+"/sessions",json={"project_id":"north"}).json()["session_id"]
        url, other = new(),new()
        assert client.get(API+"/health").json()["decision_review"]
        assert client.post(url+"/chat",json=body|{"expected_version":"old"}).status_code==422
        assert client.post(url+"/chat",json=body|{"review_goal":goal.model_dump()|{"strategy":"typo"}}).status_code==422
        t = client.post(url+"/chat",json=body).raise_for_status().json()
        assert t["verification"]["ok"] and t["review_goal"]==goal.model_dump()
        assert not client.get(url+"/decision-status").json()["stage"]
        assert not client.get(PROJECT+"/libraries").json()["libraries"]
        assert client.post(other+"/reviews/1/preview",json={}).status_code==404
        focus = client.post(url+"/chat",json={"message":"本轮 Agent 做了什么？"}).raise_for_status().json()
        assert focus["review_focus"]=="actions" and not focus["tool_calls"]
        assert client.post(url+"/reviews/2/preview",json={}).status_code==404
        path = url+"/reviews/1/preview"
        page = client.post(path,json={}).raise_for_status().json()
        assert page["summary"]["total_yuan"]==160000 and page["summary"]["decision_review"]["final"]
        assert not client.get(PROJECT+"/libraries").json()["libraries"]
    # After a restart there is no in-process network cache. The original selections must reproduce exactly.
    with TestClient(create_agent_v5_app(db_dir=tmp_path,mode="offline",enable_tracing=False)) as client:
        reopened = client.post(path,json={}).raise_for_status().json()
        assert reopened["summary"]["selection_digest"]==page["summary"]["selection_digest"]
        assert reopened["rows"]==page["rows"]
        saved = client.post(PROJECT+"/libraries/"+reopened["summary"]["id"]+"/save",json={}).raise_for_status().json()
        assert saved["summary"]["id"].startswith("lib_")
        assert client.get(PROJECT+"/libraries/"+saved["summary"]["id"]).json()["rows"]==page["rows"]
        mgr = WorkspaceManager(tmp_path/"projects")
        update(mgr,meta,discount_rate=.05)
        assert client.post(path,json={}).status_code==422
        assert len(client.get(PROJECT+"/libraries").json()["libraries"])==1


def test_tampering_with_funding_forecast_or_digest_fails_verification(tmp_path,agent):
    ingest(tmp_path)
    t = ask(agent,agent.create_session("north"),"自主决策")
    for key in ("spent","annual","steps","model","bound","original_passed","original_cost"):
        clone = t.model_copy(deep=True)
        d = result(clone)
        r = d["decision_review"]
        if key=="spent":
            d["spend_yuan"] += .01
        elif key=="annual":
            d["years"][1]["spend_yuan"] += 1
        elif key=="original_passed":
            d["targets"][0]["original_passed_m"] += 1
        elif key=="original_cost":
            r["base"]["annual_spend_yuan"][0] += 1
        elif key=="steps":
            r["accepted"] += 1
        elif key=="model":
            clone.receipts[0].result["selected"] = "piecewise"
        else:
            r["envelope"]["min_gap_km_year"] += .5
        assert not verify_answer(t.answer,clone.receipts,t.claims).ok
    t.receipts[1].result["selection_digest"]="tampered"
    with pytest.raises(ValueError,match="复算结果"):
        Libraries(agent.manager).open_review("north",t.receipts[1])


def test_pro_can_translate_a_broad_preference_to_a_reviewable_mandate_only(tmp_path,mock_agent):
    ingest(tmp_path)
    proposed = dict(route_kind="decision_review",action_kind="execute_tools",
                    actions=[dict(tool=REVIEW,params=dict(strategy="performance",hold_spending=True))])
    agent,requests = mock_agent(proposed)
    sid = agent.create_session("north")
    t = agent.chat("请通盘考虑钱和路况，按原来花的钱尽量让路况变好，先拟定一套任务。",session_id=sid)
    assert t.verification.ok and t.review_plan and not t.receipts and t.proposed_route=="decision_review"
    assert "路况改善优先" in t.answer and t.review_goal.hold_spending
    assert len(requests)==1 and not requests[0][1].get("receipts")
    confirmed = ask(agent,sid,"按计划执行")
    assert result(confirmed)["strategy"]=="performance" and confirmed.execution_batches[0]==[AUDIT]
    assert len(requests)==1 and not agent.get_session(sid).proposed_review


@pytest.mark.parametrize("action",[
    dict(tool=REVIEW,params={"investment_yuan":9999999}),dict(tool=REVIEW,params={"route_id":"R01"}),
    dict(tool=REVIEW,params={"metric":"MQI"}),dict(tool=REVIEW,params={"hold_spending":"false"}),
    dict(tool=REVIEW,params={"strategy":"no_such_strategy"}),dict(tool=REVIEW,params={"approve":True}),
    dict(tool=TRACE,params={"segment_id":"A1","evaluation_year":2026}),dict(tool=AUDIT,params={"decay_model":"piecewise"})])
def test_pro_never_invents_a_budget_scope_or_investigation_target(tmp_path,mock_agent,action):
    ingest(tmp_path)
    agent,requests = mock_agent(dict(route_kind="decision_review",action_kind="execute_tools",actions=[action]))
    sid = agent.create_session("north")
    t = agent.chat("请综合考虑投资与路况，拟个处理思路。",session_id=sid)
    assert not t.tool_calls and not t.receipts and not t.review_goal and not agent.get_session(sid).proposed_review
    assert len(requests)==1


def test_exposure_caps_each_group_and_year_and_ignores_pre_demand_or_passing_lengths():
    paths = simple_paths(4,2)
    paths.groups = np.array(["A","A","B","B"])
    paths.targets["B"] = paths.targets["A"] | dict(group="B")
    paths.scores[0,2] = 80.
    rows = {i:dict(segment_id=str(i),status="待核",demand_year=2027 if i==2 else 2026) for i in range(4)}
    targets = [dict(year=year,group=g,gap_pp=pp,evaluated_m=2000.)
               for g,year,pp in [("A",2026,55.),("A",2027,95.),("B",2026,80.),("B",2027,30.)]]
    bound = exposure(paths,rows,targets)
    assert bound([rows[2]])==pytest.approx(.6)
    assert bound([rows[0],rows[1]])==pytest.approx(2.1)
    assert bound(rows.values())==pytest.approx(3.7)
    assert exposure(paths,rows,[])(rows.values()) is None


def test_price_and_survey_investigations_follow_distinct_observations_and_verify_each_locator(tmp_path,mock_agent):
    frame = panel(9).assign(技术等级="三级公路")
    frame.loc[frame.单元编号.isin(["A0","A1","A2","A3"]),["PCI","PQI"]] = [60,65]
    meta = ingest(tmp_path,frame)
    mgr = WorkspaceManager(tmp_path/"projects")
    update(mgr,meta,method_limits={MICRO:{"pci":0}})
    agent,requests = mock_agent()
    sid = agent.create_session("north")
    first = ask(agent,sid,"R01 五年自主决策")
    assert first.execution_batches==[[AUDIT],[REVIEW],[TRACE,TRACE]]
    tasks = result(first)["decision_review"]["requests"]
    tr = [rec for rec in first.receipts if rec.tool_name==TRACE]
    assert tasks[0]["kind"]=="parameters" and tasks[0]["units"]==5
    survey = next(x for x in tasks if x["kind"]=="survey")
    assert survey["at_stake_km_year"]>0 and survey["sample"]["segment_id"] in {r.result["segment_id"] for r in tr}
    assert len({r.result["segment_id"] for r in tr})==2
    assert sum(bool(r.result["treatment_id"]) for r in tr)==1
    survey_evidence = next(r.result for r in tr if not r.result["treatment_id"])
    assert survey_evidence["survey_options"] and not survey_evidence["methods"]
    assert all(x["stage"]!="预防养护" for x in survey_evidence["survey_options"])
    forgery = first.model_copy(deep=True)
    forgery.receipts[-1].result["survey_options"][0]["condition"] = "虚构调查条件"
    assert not verify_answer(forgery.answer,forgery.receipts,forgery.claims).ok
    reply = ask(agent,sid,"先补什么？")
    assert reply.review_focus=="requests" and "上界" in reply.answer and not reply.tool_calls
    assert any(claim.result_path.endswith(".at_stake_km_year") for claim in reply.claims)
    reply = ask(agent,sid,"本轮 Agent 做了什么？")
    assert reply.review_focus=="actions" and len(reply.receipts)==4 and not requests
    for i in (2,3):
        fake = first.model_copy(deep=True)
        fake.receipts[i].result["source_locator"] = "unapproved"
        assert not verify_answer(fake.answer,fake.receipts,fake.claims).ok


def test_agent_boundary_and_explicit_resume_after_an_intervening_question(tmp_path,agent):
    from pavement_knowledge.agent_v5.decision_loop_v1.workflow import followup
    ingest(tmp_path)
    sid = agent.create_session("north")
    answer = ask(agent,sid,"数据导入后算法已经算好了，Agent 的意义是什么？")
    assert "保留原试排" in answer.answer and not answer.receipts
    assert followup("为什么选这个工法？")=="changes"
    assert followup("为什么选择这个模型？")=="models"
    original = ask(agent,sid,"年度自主决策，试算总额50万元")
    ask(agent,sid,"评价当前项目的路况")
    again = ask(agent,sid,"按上次目标复算")
    assert again.review_goal==original.review_goal and result(again)["horizon"]==1


def test_advisory_experiment_timeout_keeps_the_original_feasible_program(monkeypatch):
    paths = simple_paths(1,1)
    paths.targets["A"]["target_group"] = "高速公路"
    p,*_ = program(paths,dict(a=(10,0,[3.])))
    review = Review("expressway")
    review.observe(paths,p.options)
    def timeout(*args,**kwargs):
        raise PlanningTimeout()
    monkeypatch.setattr(p,"solve",timeout)
    assert review.refine(p,[0],1000,0.)==[0]
    assert not review.steps[-1]["accepted"] and "时限" in review.steps[-1]["reason"]
    assert review.base==review.final


def test_temporary_spending_ceiling_is_distinct_from_an_exhausted_project_budget():
    from pavement_knowledge.agent_v5.decision_loop_v1.diagnosis import diagnose
    from pavement_knowledge.agent_v5.decision_loop_v1.review import _budget_test
    paths = simple_paths(1,1)
    paths.targets["A"]["target_mean"] = 82.
    p,*_ = program(paths,dict(a=(10,0,[2.]), b=(20,0,[4.])),total=100)
    current = p.summarize([0])
    probe = _budget_test(p,[0],current,set(),0.,hold_cap=10.)
    assert probe["identified"] and probe["exceeded_hold"]
    assert not probe["exceeded_total"] and not probe["exceeded_years"]
    assert not probe["gap_reduction_km_year"] and probe["mean_reduction_score_km_year"]==2.
    assert diagnose({}, {}, supply(paths,p.options), current, probe)["code"]=="spending_ceiling"
