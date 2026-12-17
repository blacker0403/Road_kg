"""Synthetic annual and medium-term plans with exact cash-flow and outcome checks."""
import csv
from hashlib import sha256
from io import StringIO
from itertools import product

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v5.library_allocation import (
    Offer, Section, _impact, allowances, optimize, sections,
)
from pavement_knowledge.agent_v5.library_scenarios import Scenario
from pavement_knowledge.agent_v5.library_store import Libraries, csv_cell
from pavement_knowledge.agent_v5.planning_inputs import FACTS, LIBRARY, library_request
from pavement_knowledge.agent_v5.project_parameters import ParameterChange, pricing_geometry, save_parameters
from pavement_knowledge.agent_v5.quality_targets import (
    GROUP, PUBLISHED_CARBON, defaults, observed_rates, rate, target, thresholds,
)
from pavement_knowledge.agent_v5.regional_forecast import regional_projection
from pavement_knowledge.agent_v5.regional_library import _triage, build
from pavement_knowledge.agent_v5.schemas import LibraryPolicy, ProjectParameters
from pavement_knowledge.agent_v5.server_v5 import API, create_agent_v5_app
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager

MICRO = "TRT_MICRO_SURFACING"
HOT = "TRT_HOT_IN_PLACE_RECYCLING"
PLAN = dict(total_yuan=650_000, annual_yuan=[0,180_000,180_000,180_000,180_000],
            mqi_same_unit=True, retention_percent=50)
PROJECT = API + "/projects/north"


def panel(n=7, years=range(2021,2026)):
    return pd.DataFrame([dict(路线编码="R01", 单元编号=f"A{i}", 方向="下行", 车道="行车道",
                              起点桩号=i*1000, 终点桩号=(i+1)*1000, 技术等级="二级公路",
                              路面类型="沥青", 结构类别="路基", 检测年份=y, PCI=92,
                              RQI=91, RDI=89, SRI=90, PBI=92, PQI=79, MQI=78)
                         for i in range(n) for y in years])


def ingest(root, df=None, name="north", *, purpose="portfolio", parameters=None):
    file = root/(name+".csv")
    (panel() if df is None else df).to_csv(file,index=False)
    params = parameters or dict(budget_yuan=1_100_000,planning=PLAN)
    return confirm_and_ingest(name,file,propose_schema_mapping(file),projects_root=root/"projects",
                              purpose=purpose,parameters=params)


def update(manager,meta,**plan):
    data = meta.parameters.model_dump()
    return save_parameters(manager,meta,ParameterChange(expected_version=meta.parameter_version,
                           parameters=data | {"planning": data["planning"] | plan}))


def selected(s):
    return next(x for x in s["alternatives"] if x["strategy"] == s["strategy"])


def test_discounted_impact_manual_calculation_and_sources():
    paths = simple_paths(2)
    member = Offer(0,1,MICRO,30,np.array([0.,6.,4.,2.,0.]),"POS_L1",[],[])
    segment = Section([member],5000,np.zeros(5),"A")
    rows = [{"area_m2":200.}]
    cat = {"treatments":{MICRO:{"life_years":[3,5]}}}
    plan = LibraryPolicy(discount_rate=.1)
    x = _impact(segment,rows,cat,plan,paths)
    assert x["pv_yuan"] == pytest.approx(50/1.1**2)
    assert x["score_km_year"] == 12 and x["carbon_t"] == pytest.approx(1.746121*.2)
    assert "240277" in x["carbon_source"] and x["net_benefit_yuan"] is None
    assert PUBLISHED_CARBON[HOT] == 2.107777
    plan = LibraryPolicy(discount_rate=.1, impacts={MICRO:dict(annual_user_saving_yuan_m2=2,
                         disruption_yuan_m2=.25,construction_kg_m2=4,source="核对表")})
    x = _impact(segment,rows,cat,plan,paths)
    saving = 200*(2*sum(1/1.1**y for y in (2,3,4))-.25/1.1**2)
    assert x["net_benefit_yuan"] == pytest.approx(saving-50/1.1**2)
    assert x["carbon_source"] == x["user_source"] == "核对表" and x["carbon_t"] == .8
    plan = LibraryPolicy(use_published_carbon=False, impacts={MICRO:{"annual_user_saving_yuan_m2":0}})
    missing = _impact(segment,rows,cat,plan,paths)
    assert missing["net_benefit_yuan"] is None and missing["carbon_t"] is None


def test_length_grading_and_custom_target_are_separate_from_repair_thresholds():
    frame = pd.DataFrame(dict(pqi_t=[79,80,90,np.nan],mqi_t=[90,80,70,90],
                              segment_length_m=[10,20,40,10],start_m=0,end_m=5))
    x = observed_rates(frame)
    assert x["PQI"]["good"]["passed_m"] == 60 and x["PQI"]["good"]["evaluated_m"] == 70
    assert x["PQI"]["excellent"]["passed_m"] == 40
    assert x["PQI"]["good"]["coverage_percent"] == 87.5
    assert not x["MQI"]["confirmed"] and observed_rates(frame,mqi_same_unit=True)["MQI"]["good"]["passed_m"] == 40
    assert rate(np.array([np.nan]),np.array([100]),80)["percent"] is None
    for grade,pqi,mqi,cutoff in [("expressway",88,90,90),("class_2",80,85,80),("class_4",75,80,80)]:
        for metric,goal in zip(("PQI","MQI"),(pqi,mqi)):
            row = target(GROUP[grade],LibraryPolicy(metric=metric))
            assert (row["cutoff"],row["target_percent"]) == (cutoff,goal)
    row = target("高速公路",LibraryPolicy(cutoff=80))
    assert row["target_percent"] == row["standard_target"] == 88 and row["floor_adjusted"]
    assert target("高速公路",LibraryPolicy(cutoff=80,target_percent=72))["cutoff"] == 90
    assert target("高速公路",LibraryPolicy(cutoff=80,target_percent=72))["target_percent"] == 88
    assert all(any(key in locator for locator in defaults()["references"]) for key in ("5110","5210","5310","5421","5142-01"))
    rows = thresholds(LibraryPolicy())[("asphalt","class_2")]
    case = dict(pci=83,rqi=90,pavement_type="asphalt")
    assert _triage(case,rows,{"pci":75})[0] == "养护调查"
    chosen = LibraryPolicy(preventive={"asphalt.class_2.1":{"pci":[82]}})
    assert _triage(case,thresholds(chosen)[("asphalt","class_2")],{"pci":75})[0] == "预防养护"
    assert _triage(case | {"pci":74},rows,{"pci":75})[0] == "修复养护复核"
    assert _triage(case | {"pci":75},rows,{"pci":75})[0] != "修复养护复核"
    assert thresholds(LibraryPolicy())[("asphalt","class_2")] == rows
    with pytest.raises(ValueError):
        thresholds(LibraryPolicy(preventive={"asphalt.class_2.1":{"pci":[89,80]}}))
    with pytest.raises(ValidationError):
        LibraryPolicy(repair={"pci":80})


def simple_paths(n, horizon=5):
    years = list(range(2026,2026+horizon))
    scores = np.full((n,horizon+1),78.)
    rule = dict(group="A",target_percent=100.,cutoff=80.,standard_target=80.,standard_cutoff=80.)
    return Scenario(years, {"pci":scores.copy()},{"pci":np.ones(n)},scores,np.full(n,1000.),
                    np.array(["A"]*n),{"A":rule},{},1.,scores.copy())


def simple_rows(n):
    return [dict(route_id="R01",direction_code="D",lane_code="1",highway_grade="class_2",
                 pavement_type="asphalt",structure_category="subgrade",start_m=i*1000,
                 end_m=i*1000+1000,area_m2=1000.) for i in range(n)]


def test_intervention_effect_is_not_applied_early_or_after_service_life():
    paths = simple_paths(1)
    paths.components["pci"][0] = [93,90,86,78,72,67]
    spec = {"recovery":{"pci":.5},"life_years":[2,5]}
    assert paths.effect(0,1,spec).tolist() == [0.,7.,3.5,0.,0.]
    paths.multiplier = .7
    assert paths.effect(0,1,spec) == pytest.approx([0,4.9,2.45,0,0])
    paths.scores[0,0] = 0
    assert not paths.effect(0,1,spec).any()


def test_small_multiobjective_program_matches_independent_exhaustive_enumeration():
    paths = simple_paths(3,2)
    rows = simple_rows(3)
    costs = {"a":(30,6,3,1.),"b":(50,10,5,.2)}
    catalog = {"treatments":{k:dict(name=k,min_length_m=500,life_years=[2,3],setup_yuan=x[1])
                             for k,x in costs.items()}}
    factors = {k:dict(construction_kg_m2=x[3],annual_user_saving_yuan_m2=.04,disruption_yuan_m2=.002)
               for k,x in costs.items()}
    params = ProjectParameters(planning=dict(discount_rate=.1,retention_percent=60,impacts=factors))
    options = [(t,k) for t in range(2) for k in costs]
    offers = [Offer(i,t,k,costs[k][0],np.array([0.,costs[k][2]]) if t else
                    np.array([costs[k][2],costs[k][2]*.7]),"POS_L1",[],[])
              for i in range(3) for t,k in options]
    pool = list(sections(offers,rows,catalog,paths))
    _,_,result = optimize(pool,paths,140,[100,80],params,rows,catalog)
    feasible = []
    for actions in product([None,*options],repeat=3):
        spent = [0.,0.]
        effect = count = carbon = saving = 0.
        for i,action in enumerate(actions):
            if action is None:
                continue
            t,k = action
            cost,setup,gain,factor = costs[k]
            spent[t] += cost + (setup if i == 0 or actions[i-1] != action else 0.)
            effect += gain*(1.7 if t==0 else 1)
            count += 2-t
            carbon += factor
            saving += sum(40/(1.1**(y+1)) for y in range(t,2))-2/(1.1**(t+1))
        if sum(spent)>140 or spent[0]>100 or spent[1]>80:
            continue
        pv = spent[0]/1.1 + spent[1]/1.21
        feasible.append((count,effect,pv,carbon,saving-pv))
    top = max(x[0] for x in feasible)
    stage2 = [x for x in feasible if x[0]>=top*.6]
    best = max(x[1] for x in stage2)
    restricted = [x for x in stage2 if x[1]>=best*.6]
    by_key = {r["strategy"]:r for r in result["alternatives"]}
    assert by_key["quality"]["closed_km_year"] == top
    assert by_key["quality"]["pv_yuan"] == pytest.approx(min(x[2] for x in feasible if x[0] == top))
    assert by_key["performance"]["score_km_year"] == pytest.approx(best)
    assert by_key["economy"]["pv_yuan"] == pytest.approx(min(x[2] for x in restricted))
    assert by_key["low_carbon"]["carbon_t"] == pytest.approx(min(x[3] for x in restricted))
    assert by_key["net_benefit"]["net_benefit_yuan"] == pytest.approx(max(x[4] for x in restricted))
    assert all(s["available"] for s in by_key.values())


def test_continuity_start_fee_and_short_tail_are_decided_jointly():
    # 4 consecutive units, minimum 2, budget for exactly 3. The best run is 2–4.
    rows, paths = simple_rows(4), simple_paths(4,1)
    catalog = {"treatments":{"a":dict(name="A",min_length_m=2000,setup_yuan=5,life_years=[1,2])}}
    offers = [Offer(i,0,"a",10,np.array([3.+i]),"POS_L1",[],[]) for i in range(4)]
    params = ProjectParameters(budget_yuan=35,planning={"strategy":"performance"})
    pool = list(sections(offers,rows,catalog,paths))
    chosen,_,result = optimize(pool,paths,35,[35],params,rows,catalog)
    assert len(chosen) == 1 and [x.index for x in chosen[0].members] == [1,2,3]
    assert chosen[0].cents == 3500 and selected(result)["sections"] == 1
    assert selected(result)["carbon_t"] is None and selected(result)["net_benefit_yuan"] is None
    rows[2]["lane_code"] = "2"
    pool = list(sections(offers,rows,catalog,paths))
    chosen,_,_ = optimize(pool,paths,35,[35],params,rows,catalog)
    assert len(chosen) == 1 and [x.index for x in chosen[0].members] == [0,1]


def test_caps_and_pending_scenarios_are_not_funded_by_accident(tmp_path):
    assert allowances(ProjectParameters(planning={"annual_yuan":[0,10,None,None,None]}),5) == (None,[0,10,0,0,0])
    assert allowances(ProjectParameters(planning={"annual_yuan":[0,10,None,None,None],"total_yuan":18}),5) == (18,[0,10,18,18,18])
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path)
    header,rows = build(m,meta)
    assert header["years"][0]["spend_yuan"] == 0
    assert {r["year"] for r in rows if r["status"]=="拟安排"} == {2027,2028,2029,2030}
    assert len({r["segment_id"] for r in rows}) == len(rows)
    assert all(y["spend_yuan"]<=y["cap_yuan"] for y in header["years"])
    assert 0 < header["spend_yuan"]<=650_000 and header["scheduled_sections"] == 4
    assert header["years"][-1]["open_reserve"] == 3
    assert sum(r["allocated_yuan"] or 0 for r in rows) == header["spend_yuan"]
    assert sum(r.get("pv_yuan",0) for r in rows) == pytest.approx(selected(header)["pv_yuan"])
    expected = regional_projection(m,meta,2025,segment_ids=["A0"])["envelope"]
    assert next(r for r in rows if r["segment_id"]=="A0")["pci_path"] == [y["pci_stabilized_ipcw"] for y in expected]
    for r in rows:
        if r["status"] == "拟安排":
            t = r["year"]-2026
            assert r["baseline_path"][:t] == r["plan_path"][:t]
            assert r["baseline_path"][t] < r["plan_path"][t]
    annual,_ = build(m,meta,1)
    assert annual["total_yuan"] == 1_100_000 and annual["horizon"] == 1
    strict,_ = build(m,update(m,meta,enforce_targets=True))
    assert strict["infeasible"] and not strict["selected_available"] and not strict["scheduled_sections"]


def test_completed_prerequisites_do_not_hide_missing_factors_or_substitute_a_solution(tmp_path):
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path)
    header,rows = build(m,meta,strategy="net_benefit")
    assert not selected(header)["available"] and header["issue"] == "strategy_unavailable"
    assert not header["scheduled_sections"] and all(r["allocated_yuan"] is None for r in rows)
    assert any(x["available"] and x["funded_units"] for x in header["alternatives"])
    meta = update(m,meta,use_published_carbon=False,carbon_cap_t=1)
    header,_ = build(m,meta)
    assert header["issue"] == "missing_emissions"
    meta = update(m,meta,carbon_cap_t=0,impacts={MICRO:{"construction_kg_m2":1}})
    header,_ = build(m,meta)
    assert not header["spend_yuan"]
    meta = update(m,meta,carbon_cap_t=9,impacts={MICRO:{"construction_kg_m2":2,"source":"示例表"}},
                  retention_percent=20)
    header,rows = build(m,meta,strategy="performance")
    assert selected(header)["carbon_t"] == pytest.approx(7.5)
    assert [r["carbon_source"] for r in rows if r["status"]=="拟安排"] == ["示例表"]


def test_unknown_metric_and_uncovered_units_cannot_pass_a_hard_target(tmp_path):
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path,parameters={"planning":{"metric":"MQI","enforce_targets":True,"total_yuan":100_000}})
    header,rows = build(m,meta)
    assert header["infeasible"] and not header["support"]["score_units"] and "MQI" in header["notes"][0]
    assert not header["scheduled_sections"] and all(r["status"]=="待核" for r in rows)
    meta = update(m,meta,mqi_same_unit=True,enforce_targets=False)
    assert build(m,meta)[0]["support"]["score_units"] == 7
    df = panel(years=[2025])
    one = ingest(tmp_path,df,"one")
    assert build(m,one,1)[0]["support"]["static_comparison"]
    h,records = build(m,one)
    assert not h["support"]["projected_units"] and h["support"]["score_units"] == 0
    assert not h["scheduled_sections"] and records[0]["need_path"] == [None]*5


def test_overlapping_units_bridges_and_safety_stay_outside_budget(tmp_path):
    df = panel(years=[2025])
    df.loc[1,"起点桩号"] = 500
    df.loc[2,"结构类别"] = "桥梁"
    df.loc[3,"SRI"] = 70
    df.loc[3,"技术等级"] = "一级公路"
    df.loc[4,"PCI"] = 60
    meta = ingest(tmp_path,df)
    s,rows = build(WorkspaceManager(tmp_path/"projects"),meta,1)
    assert s["counts"]["待核"] >= 5
    data = {r["segment_id"]:r for r in rows}
    for k,part in zip(("A0","A1","A2","A3","A4"),("重叠","重叠","特殊结构","安全","修复")):
        assert data[k]["allocated_yuan"] is None and any(part in x for x in data[k]["pending"])


def test_project_parameters_geometry_stale_version_and_immutable_copies(tmp_path):
    df = pd.DataFrame(dict(start_m=[0]*3,end_m=[100]*3,width_m=[4,5,None],area_m2=[200,None,None]))
    result = pricing_geometry(df,3.75)
    assert result.area_m2.tolist() == [200.,500.,375.]
    assert result.area_source.tolist()[1:] == ["实测宽度 × 桩号长度", "项目宽度 × 桩号长度"]
    assert result.area_estimated.tolist() == [False,False,True] and pd.isna(pricing_geometry(df,None).area_m2.iloc[2])
    meta = ingest(tmp_path)
    ingest(tmp_path,name="other")
    files = list((tmp_path/"projects/north").glob("*.parquet"))
    before = [sha256(f.read_bytes()).hexdigest() for f in files]
    with TestClient(create_agent_v5_app(db_dir=tmp_path,mode="offline",enable_tracing=False)) as client:
        get = lambda path: client.get(PROJECT+path).raise_for_status().json()
        settings = get("/parameters")
        assert settings["parameters"]["width_m"] == 3.75
        v = {"expected_version": meta.parameter_version}
        preview = client.post(PROJECT+"/libraries/preview", json=v).raise_for_status().json()
        key = preview["summary"]["id"]
        assert not get("/libraries")["libraries"] and key.startswith("draft_")
        assert client.get(API+"/projects/other/libraries/"+key).status_code == 404
        saved = client.post(PROJECT+"/libraries/"+key+"/save",json={}).raise_for_status().json()
        lib = saved["summary"]["id"]
        assert client.post(PROJECT+"/libraries/"+key+"/save",json={}).status_code == 404
        assert client.get(API+"/projects/other/libraries/"+lib).status_code == 404
        assert get("/libraries/"+lib+"?year=2026")["count"] == 7
        assert get("/libraries/"+lib+"?year=2026&status=拟安排")["count"] == 0
        reserve = get("/libraries/"+lib+"?year=2026&status=储备")
        assert reserve["count"] == 7 and sum(bool(r.get("scheduled_year")) for r in reserve["rows"]) == 4
        assert get("/libraries/"+lib+"?year=2027&status=拟安排")["count"] == 1
        assert get("/libraries/"+lib+"?status=拟安排")["count"] == 4
        assert get("/libraries/"+lib+"?year=2030&limit=1")["count"] == 4
        assert get("/libraries/"+lib+"?status=储备")["count"] == 3
        csvdata = client.get(PROJECT+"/libraries/"+lib+"/download").raise_for_status().content
        records = list(csv.DictReader(StringIO(csvdata.decode("utf-8-sig"))))
        assert sum(float(r["拟安排金额（元）"] or 0) for r in records) == saved["summary"]["spend_yuan"]
        assert len(records) == 7 and "2030 PCI 基线" in records[0]
        second = client.post(PROJECT+"/libraries/preview",json=v).json()["summary"]["id"]
        changed = dict(parameters=settings["parameters"] | dict(width_m=4,budget_yuan=500_000), **v)
        updated = client.post(PROJECT+"/parameters",json=changed).raise_for_status().json()
        assert updated["parameter_version"] != v["expected_version"]
        assert client.post(PROJECT+"/parameters",json=changed).status_code == 422
        assert client.post(PROJECT+"/libraries/"+second+"/save",json={}).status_code == 422
        assert client.post(PROJECT+"/libraries/preview",json=v).status_code == 422
        assert get("/libraries/"+lib)["summary"]["parameters"]["width_m"] == 3.75
        assert get("/parameters")["parameters"]["width_m"] == 4
        assert client.get(API+"/projects/other/parameters").json()["parameters"]["width_m"] == 3.75
        assert [sha256(f.read_bytes()).hexdigest() for f in files] == before
        assert client.post(PROJECT+"/parameters",json={"expected_version":updated["parameter_version"],
                           "parameters":{"rates":{"unknown":{}}}}).status_code == 422
    assert csv_cell("  =2+3") == "'  =2+3" and csv_cell(["+危险"]) == "'+危险"


def test_portfolio_requires_latest_ranking_fields_only(tmp_path):
    frame = panel(n=2,years=[2024,2025])
    frame.loc[frame.检测年份.eq(2024),["结构类别","车道"]] = None
    meta = ingest(tmp_path,frame)
    assert meta.input_coverage["pricing"] == meta.estimated_area_count == 2
    frame.loc[1,"车道"] = "未提供"
    frame.loc[3,"结构类别"] = None
    partial = ingest(tmp_path,frame,"partial")
    assert partial.input_coverage == {"l1":2,"ranking":2,"pricing":0}
    no_width = ingest(tmp_path,panel(),"no_width",parameters={"width_m":None})
    assert no_width.input_coverage["ranking"] == 7 and no_width.input_coverage["pricing"] == 0
    frame.loc[1,"方向"] = None
    undivided = ingest(tmp_path,frame,"undivided")
    assert undivided.input_coverage["ranking"] == 2
    frame.loc[frame.单元编号.eq("A0"),"技术等级"] = "一级公路"
    assert ingest(tmp_path,frame,"divided").input_coverage["ranking"] == 1
    ok = ingest(tmp_path,frame,"assessment",purpose="assessment")
    assert ok.input_coverage["pricing"] == 0


@pytest.mark.parametrize("horizon", [1, 5])
def test_segment_library_orders_pending_needs_and_estimates_qualified_windows(tmp_path,horizon):
    df = panel(n=3).drop(columns=["车道","结构类别","单元编号"])
    df.loc[df.起点桩号.gt(0), "PCI"] = 65
    meta = ingest(tmp_path,df)
    manager = WorkspaceManager(tmp_path/"projects")
    summary, rows = build(manager,meta,horizon)
    assert summary["counts"] == {"待核":2,"拟安排":1} and summary["spend_yuan"] > 0
    assert summary["comparison"]["estimated_funded"] == 1 and rows[-1]["comparable_count"] >= 2
    assert [r["priority_rank"] for r in rows] == [1,1,3]
    assert [r["pci"] for r in rows] == [65,65,92]
    assert all(r["lane_code"] is None and r["structure_category"] is None for r in rows)
    assert all("结构类别" in r["pending"] and "检测车道" not in r["pending"] for r in rows)
    assert all(r["estimate_yuan"] is r["allocated_yuan"] is r["section"] is None for r in rows[:2])
    strict = update(manager,meta,allow_network_estimates=False)
    summary, rows = build(manager,strict,horizon)
    assert summary["counts"] == {"待核":3} and summary["spend_yuan"] == summary["scheduled_sections"] == 0
    assert all(r["estimate_yuan"] is r["allocated_yuan"] is r["section"] is None for r in rows)


def test_library_preview_preserves_annual_versioned_trial():
    assert not library_request("按中价试排明年的养护项目库")
    assert library_request("预览年度项目库")
    assert library_request("试排低碳年度养护项目库")
    assert library_request("试排未来五年的项目库")
    assert library_request("生成年度养护项目库")


def test_pro_routes_new_question_to_distinct_tool_parameters_and_keeps_preview_local(tmp_path,mock_agent):
    meta = ingest(tmp_path)
    agent,requests = mock_agent()
    sid = agent.create_session("north")
    q1 = agent.chat("评价一下全项目 2025 年的路况怎么样。",session_id=sid)
    q2 = agent.chat("检测一下数据是否齐全，能否进行后续的项目库生成",session_id=sid)
    assert q1.answer != q2.answer and q1.receipts[0].params["assessment"] and "实测路况" in q1.answer
    assert q2.receipts[0].tool_name == FACTS and q2.receipts[0].params["readiness"] and "建库条件" in q2.answer
    assert not q2.receipts[0].reused and "indicators" not in q2.receipts[0].result
    q3 = agent.chat("请帮我规划全项目未来五年的养护项目，预算50万元",session_id=sid,
                    decision_mode="decision_loop_v1")
    assert q3.verification.ok and q3.receipts[0].tool_name == LIBRARY
    assert "每万元" in q3.answer and "现值" in q3.answer and "未计算净收益" in q3.answer
    assert q3.receipts[0].result["total_yuan"] == 500_000
    assert agent.manager.get_project("north").parameters == meta.parameters
    assert not Libraries(agent.manager).index("north")
    bad = agent.chat("全项目每年预算20万元，生成五年养护项目库",session_id=sid)
    assert not bad.receipts and "逐年" in bad.answer
    incomplete = agent.chat("预览全项目未来五年养护项目库，净收益优先",session_id=sid)
    assert incomplete.execution_issues[0].code == "strategy_unavailable"
    assert incomplete.final_source == "partial_results" and incomplete.verification.ok
    assert not requests
