"""Review evidence at its real spatial and temporal grain."""
import json
from copy import deepcopy

from pavement_knowledge.agent_v5.orchestration_v5_5.decision_review import review_decision


def sample(i=0, year=2030, **extra):
    return {"行号":f"段{i}-{year}","年份":year,"路线":"G9","方向":"上行","车道":"A",
            "起点m":i*100,"终点m":i*100+100,"长度m":100,"路面":"水泥路面","构造物":"路基",
            "PCI":80+i,"RQI":85+i,"PQI":87+i,**extra}


def run(q,rows,*later):
    old=deepcopy(rows)
    r=review_decision(q,rows,followups=later)
    assert rows==old
    assert r["applicable"] and r["rows"]
    assert "段0-" not in json.dumps(r["evidence"],ensure_ascii=False)
    json.dumps(r,allow_nan=False)
    return r


def test_pareto_order_and_individual_winners_are_not_an_imputed_weight():
    data=[sample(0,PCI=45,RQI=90,PQI=81),sample(1,PCI=55,RQI=75,PQI=71),sample(2,PCI=58,RQI=89,PQI=80)]
    r=run("比较先修PCI最差还是RQI最低或按PQI排，分批安排，给分期或暂缓建议和成本。",data)
    assert [v["初筛批次"] for v in r["rows"]]==[1,1,2]
    assert "首批" in r["summary"] and "报价" in r["summary"]
    assert r["rows"][0]["组内最低项"]=="PCI"
    assert set(r["rows"][1]["组内最低项"].split("、"))=={"RQI","PQI"}
    assert "暂缓" in r["rows"][2]["分期意见"] and not r["complete"]


def test_ineligible_rows_and_different_units_are_not_merged():
    data=[sample(0),sample(1,车道="C"),sample(2,RQI=None),sample(3,PCI口径="重测"),sample(4,PCI单位="比例")]
    r=run("请对各段结构修复和功能恢复给出优先级排序。",data)
    assert all(x["初筛批次"] is None for x in r["rows"])
    assert "弯沉" in r["summary"] and "结构" in r["summary"]
    assert all(x["结构证据"]=="待补同桩结构检测" for x in r["rows"])


def test_screening_threshold_is_not_a_measure_or_assumed_years_of_life():
    data=[sample(0,PCI=39.99),sample(1,PCI=40),sample(2,PCI=None)]
    r=run("比较补强和铣刨的等效服务年限和适用方案。",data,"按PCI不低于40和低于40两组处理。")
    assert [g["委托分组"] for g in r["rows"]]==["PCI<40","PCI≥40","PCI待核"]
    assert all("水泥" in g["复核项目"] for g in r["rows"])
    assert "寿命" in r["summary"] and "待核" in r["summary"]


def test_aggregation_inputs_not_confused_with_ranking_and_missing_fields():
    data=[sample(0,PBI=None,RDI="-"),sample(1,PBI=None,RDI=None)]
    r=run("请核查缺测指标对养护等级判定的影响和补测需要。",data,
          "养护等级主要由PCI决定，RQI和PQI作为辅助修正，RDI和PBI不参与等级判定。")
    assert all(g["主判依据"]=="PCI有值" and "RDI" in g["不参与本次判级"] for g in r["rows"])
    assert "不阻断" in r["summary"] and "相邻" in r["summary"]
    assert not r["complete"]


def test_each_metric_has_its_own_timeline_and_no_cross_lane_or_adjacent_substitution():
    data=[sample(0,2028,PCI=92),sample(0,2029,PCI=90),sample(0,2030,PCI=87),
          sample(1,2028,PCI=93),sample(1,2030,PCI=70),sample(1,2029,车道="B",PCI=83)]
    r=run("按PCI和PQI衰减趋势判断下一年度是否列入预防性养护计划，给出优先级清单。",data)
    last={x["行号"]:x for x in r["rows"]}
    assert last["段0-2030"]["PCI年变化分"]==-3
    assert last["段0-2030"]["PCI连续下降期数"]==2
    assert last["段1-2030"]["PCI年变化分"] is None
    assert "列入" in last["段0-2030"]["时机意见"] and "候选" in last["段0-2030"]["时机意见"]
    assert "弯沉" in r["summary"]


def test_raw_discrepancy_and_missing_grade_are_flagged_without_setting_a_grade():
    r=run("逐段复核PCI等级与弯沉实测有无矛盾，给出调整意见。",[sample(0,PCI=100),sample(1,PCI=92,原表PCI等级="良")])
    assert "无原等级" in r["rows"][0]["等级复核"]
    assert r["rows"][1]["原表PCI等级"]=="良"
    assert "无法判断" in r["rows"][0]["结构对照"] and "调级" in r["summary"]


def test_within_row_component_ranking_does_not_reconstruct_the_composite():
    r=run("请给各分项对综合评级的影响排序，按劣化程度排出拉低PQI的分项。",
          [sample(0,PQI=60,PCI=83,PBI=97,RQI=82,RDI=None)])
    assert r["rows"][0]["分项低值顺序"]=="RQI < PCI < PBI"
    assert "权重" in r["summary"] and "贡献" in r["summary"] and not r["complete"]


def test_scope_thermal_causes_and_recorded_zeros_are_not_fabricated():
    r=run("核查病害成因，区分超载与养护不足的贡献。",
          [sample(0,2028,PCI=98),sample(0,2029,PCI=98)],
          "假设货车比例上升约12个百分点，同期未增加预防性养护投入。")
    assert "12个百分点" in r["summary"] and "轴载" in r["summary"] and "贡献率" in r["summary"]
    assert "未增加" in r["summary"]


def test_no_planning_side_effect_on_direct_table_tasks():
    for q in ["求PCI和PQI均值。","请按起点升序列示原表。","按年度和方向统计平均PCI。"]:
        assert not review_decision(q,[sample()])["applicable"]


def test_attribute_conflict_cannot_split_a_duplicate_into_two_comparable_samples():
    rows=[sample(0,2028,路面="沥青",PCI=80),sample(0,2029,路面="沥青",PCI=70),
          sample(0,2029,路面="水泥",PCI=60),sample(1,2029,路面="沥青",PCI=90)]
    r=run("根据PCI趋势给出分期优先级排序和养护时机。",rows)
    assert all(x["PCI年变化分"] is None and x["初筛批次"] is None for x in r["rows"])
    assert "同年" in r["summary"] and "重复" in r["summary"]
    assert all("优先调查" not in x["时机意见"] for x in r["rows"])


def test_same_station_with_changed_surface_does_not_create_a_change_score():
    r=run("针对各段比较养护时机。",[sample(0,2028,路面="沥青"),sample(0,2029,路面="水泥")])
    assert r["rows"][-1]["PCI年变化分"] is None


def test_grade_impact_distinguishes_missing_inspection_from_late_entry():
    r=run("请核查缺测指标对当年等级判定的影响和补测需要。按PCI和RQI逐项列出。",[
          sample(PCI=0,RQI="-"),sample(1,PCI="未检测"),sample(2)])
    a,b,c = r["rows"]
    assert "RQI" in a["当年评定影响"] and "PCI" not in a["当年评定影响"]
    assert "PCI" in b["当年评定影响"] and "缺项" in b["当年评定影响"]
    assert "无缺项" in c["当年评定影响"] and "未检" in r["summary"] and "追录" in r["summary"]
