"""Independent checks of references, forecast timing, decision units and shared economic constraints."""
import csv
from io import StringIO

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import EMPTY, ROAD
from pavement_knowledge.agent_v5.data_onboarding import field_presence
from pavement_knowledge.agent_v5.library_allocation import Offer, optimize, sections
from pavement_knowledge.agent_v5.library_store import Libraries, Preview, export
from pavement_knowledge.agent_v5.portfolio_v2.choices import traffic
from pavement_knowledge.agent_v5.portfolio_v2.decay import NAMES, curve
from pavement_knowledge.agent_v5.portfolio_v2.distress import statistics
from pavement_knowledge.agent_v5.portfolio_v2.knowledge import countermeasure_book, graph_catalog
from pavement_knowledge.agent_v5.portfolio_v2.preview import benefit, compare
from pavement_knowledge.agent_v5.portfolio_v2.units import decision_groups, overlaps
from pavement_knowledge.agent_v5.quality_targets import observed_rates, target
from pavement_knowledge.agent_v5.regional_forecast import hindcast, regional_projection
from pavement_knowledge.agent_v5.regional_library import build
from pavement_knowledge.agent_v5.schemas import LibraryPolicy, ProjectParameters
from pavement_knowledge.agent_v5.server_v5 import API, create_agent_v5_app
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from test_regional_library import HOT, MICRO, PROJECT, ingest, panel, simple_paths, simple_rows, update


def test_graph_paths_price_review_and_distinct_service_life_sources(tmp_path):
    book = countermeasure_book(ingest(tmp_path))
    micro = book["methods"][MICRO]
    assert micro["scenario"]["life_years"] == [2,3] and micro["scenario"]["reference_life_years"] == [4,5]
    assert micro["scenario"]["price_hi"] == 35 and "超级微表" in micro["scenario"]["price_proxy"]
    assert "5.5.2-1" in micro["standard_life"]["source"]
    assert all(r["clause_id"] and r["rule_id"] and r["locator"] for r in micro["rules"])
    assert micro["guidance"]["fit"]["三级公路"] == "可用"
    table = next(r for r in micro["rules"] if r["clause"]=="表5.2.5")
    assert "微表处" in table["excerpt"] and table["limits"][0]["value"]==90
    assert table["limits"][0]["indicators"]==["PCI","RQI","RDI"]
    assert "车辙填充" in micro["guidance"]["notes"][0]
    hot = book["methods"][HOT]
    assert [x["years"] for x in hot["design_ranges"]] == [[2,3],[2,4]]
    assert hot["scenario"]["life_years"] == [2,2] and "共同下限" in hot["scenario"]["life_source"]
    thin = book["methods"]["TRT_THIN_OVERLAY"]
    assert thin["design_ranges"][0]["years"] == [4,6] and thin["standard_life"]["years"] == [3,5]
    fog = book["methods"]["TRT_CAP_FOG_SEAL"]
    assert fog["active"] and not fog["scenario"]
    assert any(r["status"] == "pending_review" for r in fog["references"])
    assert book["design_lives"]["functional"]["二级公路"] == "4~6"
    assert any(len(r["methods"]) >= 2 and r["table"]=="B-3" for r in book["conditions"])
    assert any(x["methods"] and x["causes"] for x in book["distresses"].values())


def test_measured_symptoms_locations_and_distinct_units():
    df = pd.DataFrame(dict(pavement_type=["asphalt","asphalt","cement"], source_locator=["r1","r2","r3"],
        cracking_or_broken_slab_m2=[1.1,0,4], longitudinal_crack_m=[2,None,3], patch_area_m2=[12,14,2]))
    rows = {x["name"]: x for x in statistics(df)}
    assert rows["龟裂"]["quantity"] == 1.1 and rows["破碎板"]["quantity"] == 4
    assert rows["龟裂"]["measured"] == 2 and rows["龟裂"]["units"] == 1
    cracks = statistics(df,key="asphalt.longitudinal_crack_m")[0]
    assert cracks["unit"] == "m" and cracks["missing"] == 1 and cracks["locations"][0]["source_locator"]=="r1"
    assert statistics(df,key=cracks["key"],offset=1)[0]["locations"] == []
    assert not any("修补" in name for name in rows)


def test_high_grade_direction_lane_conflicts_and_raw_100m_intervals():
    frame = pd.DataFrame(simple_rows(6)).assign(highway_grade="expressway",start_m=0,end_m=100,
        lane_code=["1","1","2","1",None,"1"],direction_code=["下行","上行","上行","UP","下行","双向"])
    present = field_presence(frame)
    assert not present.direction_code.iloc[-1]
    assert overlaps(frame.iloc[:3],present.iloc[:3]) == set()
    assert overlaps(frame.iloc[:5],present.iloc[:5]) == {0,1,3,4}
    assert overlaps(frame,present) == set(range(len(frame)))
    first = frame.iloc[:3]
    names, rules = decision_groups(first,LibraryPolicy(),np.array([78.,91.,94.]),np.full(3,100.))
    assert len(set(names)) == 3 and rules[names[0]]["target_mean"]==90 and rules[names[1]]["target_mean"]==91
    values = observed_rates(first.assign(pqi_t=91))
    assert values["PQI"]["excellent"]["passed_m"]==300
    assert observed_rates(frame.assign(pqi_t=91))["PQI"]["excellent"]["evaluated_m"]==0


def test_mqi_route_means_and_distance_rates_are_different_estimands():
    df = pd.DataFrame(dict(route_id=["G1","G1","G2"],segment_length_m=[100,900,2000],mqi_t=[80,100,75]))
    d = observed_rates(df,mqi_same_unit=True)["MQI"]["excellent"]
    assert d["mean"] == pytest.approx((90+75*2)/3)
    assert d["percent"] == pytest.approx(30.)


@pytest.mark.parametrize("grade",["高速公路","一级公路","二级公路"])
def test_undivided_input_keeps_observations_without_counting_both_carriageways(tmp_path,grade):
    f = panel().assign(技术等级=grade,PCI=88).drop(columns=["车道","方向","单元编号"])
    meta = ingest(tmp_path,f)
    h,rows = build(WorkspaceManager(tmp_path/"projects"),meta)
    assert len(rows)==7 and all(r["origin_pci"]==88 for r in rows)
    if grade=="二级公路":
        assert h["comparison"]["paired_units"]==7
        assert all(r["evaluated_m"]==7000 for r in h["assessments"])
    else:
        assert h["support"]["direction_review_units"]==7
        assert all(r["coverage_percent"]==0 and r["percent"] is None for r in h["assessments"])
        assert h["counts"]=={"待核":7}


def test_mandatory_floor_current_level_and_applicable_appendix_a():
    policy = LibraryPolicy(planning_region="east",cutoff=70,target_percent=69)
    args = dict(grade="class_2",road_class="national",current=89,current_mean=86)
    t = target("一、二级公路",policy,**args)
    assert (t["minimum_percent"],t["appendix_percent"],t["target_percent"],t["target_mean"])==(80,88,89,86)
    assert t["cutoff"]==80 and t["floor_adjusted"]
    policy = LibraryPolicy(planning_region="east",maintain_current=False,planning_requirements=[
        dict(metric="PQI",source="合成规划",target_percent=86,mean=82,grade="class_2",road_class="national"),
        dict(metric="PQI",source="其他管养类别",target_percent=96,road_class="provincial")])
    t = target("一、二级公路",policy,**args)
    assert t["target_percent"]==86 and t["target_mean"]==82 and t["below_current"] and not t["appendix_used"]
    assert [v["source"] for v in t["requirements"]]==["合成规划"]
    rural = target("三、四级公路",LibraryPolicy(metric="MQI"),grade="class_4",road_class="rural")
    assert rural["target_percent"] == 80 and rural["appendix_percent"] is None


def test_curve_families_boundary_crossings_and_direct_equations():
    h = np.array([0.,1.,2.])
    assert curve("exponential",90,h,dict(a1=.1)) == pytest.approx(90*np.exp(-h*.1))
    assert curve("modified_s",85,h,dict(a1=.2)) == pytest.approx(30+70/(1+(15/55)*np.exp(.2*h)))
    assert curve("piecewise",91,h,dict(rates=[2.,4.,1.,.5])) == pytest.approx([91,88,84])
    assert curve("piecewise",90,h,dict(rates=[2.,0.,1.,.5])) == pytest.approx([90,90,90])
    assert curve("modified_s",12,h,dict(a1=.2)) == pytest.approx([12]*3)


@pytest.mark.parametrize("model",NAMES)
def test_future_labels_do_not_change_curve_or_component_fits(tmp_path,model):
    frame = panel(9)
    frame["PCI"] -= 2*(frame.检测年份-2021)
    frame["RQI"] -= frame.检测年份-2021
    m = WorkspaceManager(tmp_path/"projects")
    a = ingest(tmp_path,frame)
    frame.loc[frame.检测年份.eq(2025),["PCI","RQI"]] = 20
    b = ingest(tmp_path,frame,"other")
    left, right = [regional_projection(m,meta,2024,decay_model=model) for meta in (a,b)]
    assert left["envelope"] == right["envelope"] and left["history_support"]==right["history_support"]
    assert len(left["envelope"]) == 5 and left["knowledge_kind"] == "model_prediction"
    assert left["history_support"]["component_fits"]
    if model!="markov":
        assert left["envelope"][0]["risk_stabilized_ipcw"] is None
        assert left["history_support"]["interpolated_pairs"]==0
    back = hindcast(m,a,2025,model)
    assert back["rows"][0]["rmse"] >= 0 and back["rows"][0]["r2"] is None
    assert back["rows"][0]["predicted"] == pytest.approx(hindcast(m,b,2025,model)["rows"][0]["predicted"])


def test_hindcast_uses_common_units_and_holds_back_undated_traffic(tmp_path):
    f = panel().assign(重车交通量=120)
    f["PCI"] -= (f.检测年份-2021)
    meta = ingest(tmp_path,f)
    m = WorkspaceManager(tmp_path/"projects")
    assert not regional_projection(m,meta,2025)["history_support"]["traffic_scenarios"]
    back = hindcast(m,meta,2025,"exponential",compare_models=True)
    common = {r["model"]:r for r in back["comparison"]}
    assert set(common)==set(NAMES)|{"pci_standard_t"} and not back["missing_models"]
    assert {r["count"] for r in common.values()}=={7}
    assert common["pci_standard_t"]["mae"]==common["exponential"]["unchanged_mae"]==1
    assert common["exponential"]["rmse"]==pytest.approx(back["rows"][0]["rmse"])


def test_area_benefit_starts_at_jump_and_preserves_missing_components():
    p = simple_paths(1)
    p.components = {"pci":np.full((1,6),80.),"rqi":np.full((1,6),np.nan)}
    spec = dict(recovery=dict(pci=.5,rqi=.5),life_years=[2,3])
    result = benefit(p,2,spec,dict(pci=.6,rqi=.4))
    assert result["component_paths"]["pci"] == [80,80,90,85,80]
    assert result["benefits"]["pci"]["area"] == 400
    assert result["benefits"]["pci"]["added"] == 10
    assert result["benefits"]["pci"]["standardized"] == .025 and result["pbi_benefit"] is None
    assert benefit(p,4,spec,dict(pci=1.))["pbi_benefit"]==0


def test_technical_families_and_immutable_forecasts_match_funded_work(tmp_path):
    m = WorkspaceManager(tmp_path/"projects")
    frame = panel()
    frame["纵缝(m)"] = 15
    meta = ingest(tmp_path,frame)
    store = Libraries(m)
    draft = store.preview(meta.project_id,Preview(expected_version=meta.parameter_version,decay_model="exponential"))
    saved = store.save(meta.project_id,draft["summary"]["id"])["summary"]
    assert not store.previews
    after = Libraries(m)
    page = after.page("north",saved["id"],status="拟安排")
    row = page["rows"][0]
    families = {o["family"] for o in row["options"]}
    assert len(families)==row["comparable_count"]>=2 and len(row["options"])>len(families)
    assert row["investigation_ids"] and row["distress_quantities"][0]["quantity"]==15
    assert {o["year"] for o in row["options"]}=={row["year"]}
    view = compare(m,meta,row["segment_id"],year=row["year"],decay_model="exponential")
    pick = next(x for x in view["methods"] if x["id"]==row["method_id"])
    assert view["family_count"]==len(families)
    assert pick["pci_path"]==row["pci_plan_path"] and pick["score_path"]==row["plan_path"]
    assert pick["estimate_yuan"]==row["estimate_yuan"] and pick["pbi_benefit"] is not None
    assert pick["estimate_yuan"]==pytest.approx(sum(pick["unit_costs"].values())*view["area_m2"])
    assert pick["pci_path"][:row["year"]-2026]==view["pci_path"][:row["year"]-2026]
    update(m,meta,decay_model="piecewise")
    summary, df = after.read("north",saved["id"])
    assert summary["decay_model"]=="exponential"
    records = list(csv.DictReader(StringIO(export(summary,df).decode("utf-8-sig"))))
    assert records[0]["衰减模型"]=="负指数曲线" and "纵向裂缝 15 m" in records[0]["病害数量及单位"]
    assert all(r["工法单价出处"] and r["采用年限出处"] and r["恢复比例出处"] for r in records if r["拟安排金额（元）"])
    assert sum(float(r["拟安排金额（元）"] or 0) for r in records) == saved["spend_yuan"]


def test_single_family_requires_different_technical_option_not_more_products(tmp_path):
    frame = panel().assign(技术等级="三级公路")
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path,frame)
    # Restrict the micro-surfacing method while leaving several overlay products in the catalogue.
    meta = update(m,meta,method_limits={MICRO:{"pci":0}})
    d,rows = build(m,meta)
    assert not d["scheduled_sections"] and all(r["comparable_count"]==1 and len(r["options"])>1 for r in rows)
    assert all(r["allocated_yuan"] is None for r in rows)
    tid = "TRT_SEAL_OVERLAY"
    gap = next(x for x in d["comparison"]["supplement_priority"] if x["id"]==tid)
    assert gap["units"] == len(rows) and all(r["estimate_yuan"] for r in rows)
    scenario = dict(price_yuan_m2=25,setup_yuan=100,min_length_m=200,life_years=5,
                    recovery={k:.5 for k in ("pci","rqi","rdi","sri")},source="合成情景，仅供测试")
    revised = update(m,meta,scenarios={tid:scenario})
    d, rows = build(m,revised)
    assert d["scheduled_sections"] and d["comparison"]["paired_units"]==len(rows)
    assert all(r["comparable_count"]==2 and tid in {o["id"] for o in r["options"]} for r in rows)


def test_project_quote_and_observed_recovery_preserve_other_standard_values(tmp_path):
    from pavement_knowledge.agent_v5.project_parameters import ParameterChange, save_parameters
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path)
    original = graph_catalog(meta)[MICRO]["scenario"]
    effect = dict(source="合成效果表", life_years=3, recovery={"pci":.5})
    quote = dict(source="合成价格表",price_lo=30,price_mid=32,price_hi=34,setup_yuan=500)
    settings = meta.parameters.model_dump()
    settings["rates"] = {MICRO:quote}
    settings["planning"]["effects"] = {MICRO:effect}
    revised = save_parameters(m,meta,ParameterChange(expected_version=meta.parameter_version,parameters=settings))
    actual = graph_catalog(revised)[MICRO]["scenario"]
    assert actual["price_source"]==quote["source"] and actual["price_hi"]==34
    assert actual["standard_life"]["years"]==[2,3] and actual["life_years"]==[3,3]
    assert actual["life_source"]==effect["source"] and "合成效果表" in actual["recovery_source"]
    assert actual["recovery"]==original["recovery"] | {"pci":.5}
    view = compare(m,revised,"A0")
    pick = next(t for t in view["methods"] if t["id"]==MICRO)
    assert pick["unit_costs"]["price"]==34
    assert pick["pci_path"][0]==pytest.approx((view["pci_path"][0]+100)/2)
    assert pick["pci_path"][3]==view["pci_path"][3]
    reverted = update(m,revised,effects={})
    restored = graph_catalog(reverted)[MICRO]["scenario"]
    assert restored["recovery"]==original["recovery"] and restored["life_years"]==[2,3]
    assert restored["price_hi"]==34
    with pytest.raises(ValueError,match="已计价工法"):
        update(m,reverted,effects={"TRT_SEAL_OVERLAY":effect})


def test_supplement_cannot_create_a_new_rule_or_enable_excluded_work(tmp_path):
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path)
    spec = dict(price_yuan_m2=25,setup_yuan=100,min_length_m=200,life_years=3,
                recovery={k:.5 for k in ("pci","rqi","rdi","sri")},source="仅测试的项目假设")
    with pytest.raises(ValueError,match="审核规则"):
        update(m,meta,scenarios={"TRT_UNREVIEWED":spec})
    tid = "TRT_SLURRY_SEAL"
    adjusted = update(m,meta,scenarios={tid:spec})
    assert graph_catalog(adjusted)[tid]["scenario"]["price_hi"]==25
    assert not graph_catalog(meta)[tid]["scenario"]
    high = panel().assign(技术等级="高速公路",PCI=87)
    h = ingest(tmp_path,high,"high")
    h = update(m,h,scenarios={tid:spec})
    view = compare(m,h,"A0")
    excluded = next(x for x in view["methods"] if x["id"]==tid)
    assert excluded["state"]=="已排除" and "estimate_yuan" not in excluded
    assert all(tid not in {o["id"] for o in row["options"]} for row in build(m,h)[1])


@pytest.mark.parametrize("n",[1,1201])
def test_quality_improves_mean_without_rate_deficit_and_respects_caps(n):
    p,rows = simple_paths(n,1),simple_rows(n)
    p.targets["A"].update(target_percent=0,target_mean=79)
    cat = {"treatments":{"a":dict(name="a",min_length_m=500,setup_yuan=1,life_years=[2,3])}}
    offers = [Offer(i,0,"a",10,np.array([.5]),"POS_L1",[],[]) for i in range(n)]
    pool = list(sections(offers,rows,cat,p))
    params = ProjectParameters(planning=dict(impacts={"a":dict(construction_kg_m2=2)},carbon_cap_t=2))
    chosen,_,result = optimize(pool,p,11,[11],params,rows,cat)
    assert len(chosen)==1 and result["alternatives"][0]["mean_gap_score_km_year"]==pytest.approx(n-.5)
    assert result["alternatives"][0]["carbon_t"]==2
    assert not next(x for x in result["alternatives"] if x["strategy"]=="net_benefit")["available"]
    strict = ProjectParameters(planning=dict(enforce_targets=True))
    assert not optimize(pool,p,11,[11],strict,rows,cat)[2]["selected_available"]


def test_traffic_exposure_requires_a_dated_flow_and_consistent_heavy_subset(tmp_path):
    row = dict(natural_traffic_veh_per_day=200,heavy_vehicle_veh_per_day=10)
    assert traffic(row,2025)==(None,None) and traffic(row|dict(traffic_year=2026),2025)==(None,None)
    assert traffic(row|dict(traffic_year=2025,heavy_vehicle_veh_per_day=210),2025)==(None,None)
    f = panel()
    f["交通年份"],f["日均交通量"],f["重车交通量"]=f.检测年份,200,10
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path,f)
    d,rows = build(m,meta,strategy="service")
    s = next(v for v in d["alternatives"] if v["strategy"]=="service")
    assert s["available"] and s["service"]>0 and s["service"]==pytest.approx(s["score_km_year"]*365*200)
    assert s["heavy_service"]==pytest.approx(s["service"]/20)
    assert sum(x["service"] for x in rows if x["allocated_yuan"])==pytest.approx(s["service"])


def test_workbench_endpoints_and_chat_use_requested_model_without_mutations(tmp_path,mock_agent):
    frame = panel()
    frame["坑槽(m2)"] = .5
    meta = ingest(tmp_path,frame)
    with TestClient(create_agent_v5_app(db_dir=tmp_path,mode="offline",enable_tracing=False)) as client:
        for project in (ROAD, EMPTY,"north"):
            b = client.get(f"{API}/projects/{project}/countermeasures").raise_for_status().json()
            assert b["methods"][HOT]["active"] and b["project_id"] == project
        result = client.get(PROJECT+"/distress?key=asphalt.pothole_area_m2&as_of_year=2025&limit=2").json()
        assert result["distresses"][0]["units"]==7 and len(result["distresses"][0]["locations"])==2
        path = PROJECT+"/interventions?segment_id=A0&year=2027&decay_model="
        assert client.get(path+"invalid").status_code==422
        trial = client.get(path+"piecewise").raise_for_status().json()
        assert trial["decay_model"]=="piecewise" and trial["family_count"]>=2
        assert not client.get(PROJECT+"/libraries").json()["libraries"]
    agent, requests = mock_agent()
    sid = agent.create_session("north")
    for prompt,kind in (("用修正 S 曲线预测全项目未来五年 PCI","modified_s"),
                        ("用负指数模型预览全项目五年养护项目库","exponential")):
        turn = agent.chat(prompt,session_id=sid)
        assert turn.receipts[0].params["decay_model"]==kind and turn.receipts[0].result["decay_model"]==kind
        assert turn.verification.ok
    assert agent.manager.get_project("north").parameter_version==meta.parameter_version and not requests


def test_catalogue_conversation_uses_reviewed_evidence_and_local_parameters(tmp_path,mock_agent):
    from pavement_knowledge.agent_v5.verifier_v5 import verify_answer
    meta = ingest(tmp_path)
    agent, requests = mock_agent()
    sid = agent.create_session("north")
    questions = [
        ("微表处的适用范围、单价和使用年限是从哪里来的？",["35 元/㎡","超级微表","2～3 年","表5.5.2-1","养护措施费用.docx","表5.2.5建议值","PCI、RQI、RDI≥90"]),
        ("水泥路面表面刻槽的适用条件",["抗滑性能不良","表B-2"]),
        ("就地热再生适用范围和价格",["50～90","复拌再生","加铺再生","共同下限"]),
        ("含砂雾封层价格",["24 元/㎡","尚待审核","尚无完整试算参数"]),
        ("OGFC-10价格",["OGFC-10","没有可采用的单价"]),
        ("沥青路面龟裂有哪些养护对策？",["轻","结构强度","表4.4.3","表5.6.2"]),
        ("各类养护措施价格从哪里来的？",["工法条目","审核规则","5.4.4","5.1.3"])]
    for q,parts in questions:
        turn = agent.chat(q,session_id=sid)
        assert turn.verification.ok and all(part in turn.answer for part in parts),turn.answer
        receipt, = turn.receipts
        assert receipt.applicable_scope["parameter_version"] == meta.parameter_version
        assert all(c["anchor_verified"] and c["review_status"]=="approved" for c in receipt.result["cards"])
        assert not verify_answer("[E1] 试算单价 123456 元/㎡。",turn.receipts).ok
    assert not requests


def test_missing_pqi_recomputed_only_from_all_standard_components_and_never_published_as_measured(tmp_path):
    from pavement_knowledge.agent_v5.quality_targets import pqi_origin,standard_weights
    weights = standard_weights()
    assert weights["asphalt"]["class_2"]=={"pci":.6,"rqi":.4}
    raw = pd.DataFrame(dict(pci_standard_t=[80]*5, rqi_t=[90]*5, rdi_t=[70]*5,pbi_t=[60]*5,
                            sri_t=[80,None,None,80,None],pwi_t=[90,90,None,90,None],pqi_t=[None,None,None,81,None]))
    profiles = [weights["asphalt"]["expressway"]]*4+[weights["cement"]["class_4"]]
    values,source = pqi_origin(raw,profiles)
    assert values[0] == pytest.approx(79.5) and source[0].endswith("SRI")
    assert values[1] == pytest.approx(80.5) and source[1].endswith("PWI")
    assert np.isnan(values[2]) and values[3]==81 and values[4]==84
    assert raw.pqi_t.notna().sum()==1
    project = ingest(tmp_path,panel().drop(columns=["PQI"]))
    m = WorkspaceManager(tmp_path/"projects")
    h,rows = build(m,project)
    assert h["support"]["derived_pqi_units"] == 7 and not h["observed"]["PQI"]["good"]["evaluated_units"]
    assert all(x["start_score"]==pytest.approx(91.6) and "重算" in x["pqi_source"] for x in rows)
    assert "pqi_t" not in m.units("north")


def test_annex_b_keeps_alternatives_with_their_own_condition_and_rejects_known_conflicts(tmp_path):
    from pavement_knowledge.agent_v5.portfolio_v2.distress import investigation_ids
    args = "asphalt","class_1","修复养护复核",("纵向裂缝",)
    assert investigation_ids(*args,True,False)==("B-3.4",)
    assert investigation_ids(*args,False,False)==("B-3.5","B-3.6")
    assert len(investigation_ids(*args))==6
    for category in ("未触发", "安全专项复核", "指标待核"):
        assert not investigation_ids("asphalt","class_1",category,())
    assert investigation_ids("cement","class_2","修复养护复核",("坑洞",))==("B-4.7",)
    f = panel().assign(PCI=58,基层是否完好="是",结构强度是否足够="否")
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path,f)
    h,rows = build(m,meta)
    assert all(r["investigation_ids"]==["B-3.4"] and r["comparable_count"]==0 for r in rows)
    assert len(next(x for x in h["investigation_options"] if x["id"]=="B-3.4")["methods"])==2
    assert compare(m,meta,"A0")["investigation_ids"]==["B-3.4"]


def test_explicit_load_class_and_preparation_context_do_not_turn_traffic_counts_into_load(tmp_path):
    f = panel().assign(交通荷载等级="极重",日均交通量=200,交通年份=2024)
    f["坑槽(m2)"] = .3
    f["交通年份"] = f.检测年份
    m = WorkspaceManager(tmp_path/"projects")
    meta = ingest(tmp_path,f)
    v = compare(m,meta,"A0")
    checks = {x["id"]:x for x in v["methods"]}
    assert checks["TRT_SLURRY_SEAL"]["state"]=="交通荷载不适用"
    assert checks[MICRO]["context"]["load_fit"]=="适用"
    assert checks[MICRO]["context"]["required_preparation"]==["坑槽"]
    assert checks[HOT]["context"]["required_preparation"]==[]
    assert v["budget_candidate"]
    f.loc[f.单元编号.eq("A0"),"结构类别"]="桥梁"
    special = ingest(tmp_path,f,"other")
    v = compare(m,special,"A0")
    assert not v["budget_candidate"] and any("专项" in s for s in v["pending"])
