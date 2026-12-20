"""Cohort ranks are for inspection, never a cross-year or construction ranking."""
from copy import deepcopy
import json

from pavement_knowledge.agent_v5.orchestration_v5_5.screening import screen_needs


def obs(n, pci, rqi, **extra):
    item={"年份":2024,"管理段":"湖区","路线":"G733","方向":"上行","车道":"A","路面":"沥青","技术等级":"一级",
          "起点m":n*100,"终点m":n*100+100,"行号":f"行{n}","PCI":pci,"RQI":rqi}
    item.update(extra)
    return item


def check(rows,question="请按PCI和RQI识别各段短板，说明养护紧迫程度与优先级。",followups=()):
    return screen_needs(question,rows,followups=followups,instructions="")


def test_screening_preserves_ties_and_does_not_collapse_different_priorities():
    rows=[obs(1,90,70),obs(2,80,91),obs(3,80,84),obs(4,95,None)]
    orig=deepcopy(rows)
    r=check(rows)
    assert r["applicable"] and len(r["rows"])==4 and not r["complete"]
    assert [v["PCI低值位次"]for v in r["rows"]]==[3,1,1,4]
    assert [v["RQI低值位次"]for v in r["rows"]]==[1,3,2,None]
    assert r["rows"][3]["RQI有效数"]==3
    assert r["rows"][0]["先核指标"]=="RQI"
    assert "分项" in r["summary"] and "综合" in r["summary"]
    assert "G733" not in json.dumps(r["evidence"]) and rows==orig


def test_no_cross_cohort_comparison_or_null_as_zero():
    rows=[obs(1,0,91),obs(2,None,80),obs(3,40,40,方向="下行"),obs(4,59,89,车道="B"),
          obs(5,42,81,管理段="河区"),obs(6,33,75,路面="水泥"),obs(7,71,88,年份=2025)]
    r=check(rows)
    assert len(r["rows"])==len(rows)
    assert r["rows"][0]["PCI"]==0 and r["rows"][0]["PCI低值位次"] is None
    assert r["rows"][1]["RQI低值位次"]==1
    assert all(z["RQI低值位次"] is None for z in r["rows"][2:])


def test_structure_change_mechanism_not_inferred_from_scalar_scores():
    records=[obs(0,93,95,年份=2023),obs(0,89,94)]
    r=check(records,"检查结构承载能力是否快速下降，按紧迫程度比较基层补强和薄面层修复。")
    assert r["applicable"] and not r["complete"]
    assert "弯沉" in r["summary"] and all(x["结构核验"]=="缺结构检测依据" for x in r["rows"])
    assert r["rows"][1]["PCI年均变化"]==-4 and "维修" not in r["rows"][1]["结构核验"]
    r=check([obs(1,89,94,PSSI=82)],"判断承载力下降幅度。")
    assert "单期" in r["rows"][0]["结构核验"]


def test_duplicate_unit_year_and_incompatible_definitions():
    rows=[obs(0,88,95,年份=2022),obs(0,80,91,年份=2022),obs(0,75,75),
          obs(0,76,84,PCI口径="另一版",年份=2025)]
    r=check(rows)
    assert all(z.get("PCI年均变化") is None for z in r["rows"])
    assert all(z.get("PCI低值位次") is None for z in r["rows"])
    assert any("不唯一" in x for x in r["warnings"])


def test_no_misuse_of_ordinal_request_or_contractual_limit():
    assert not check([obs(1,70,85)],"仅将RQI降序排列，输出优先处置清单。")["applicable"]
    r=check([obs(1,70,80),obs(2,82,89)],"预算约束内按PCI初筛优先覆盖区段，估计资金释放。")
    assert "单价" in r["summary"] and "预算" in r["summary"] and not r["complete"]
    assert not any(k.endswith("费用") for z in r["rows"] for k in z)


def test_anti_skid_condition_cannot_relabel_bridge_as_tunnel():
    r=check([obs(1,90,95,构造物="桥梁")],"评估隧道洞口抗滑处置是否降级。",["摆值低于下限。"])
    assert "桥梁" in r["summary"] and "隧道" in r["summary"] and not r["complete"]
    assert r["rows"][0]["构造物"]=="桥梁"


def test_uniform_data_cannot_be_declared_a_priority_outlier():
    r=check([obs(1,96,95),obs(2,96,95)])
    assert all(z["先核指标"]=="无相对低项"for z in r["rows"])


def test_raw_units_and_large_group():
    rows=[obs(n,80+n%9,70+n%13) for n in range(3000)]
    r=check(rows)
    assert len(r["rows"])==3000 and r["rows"][0]["PCI有效数"]==3000
    assert len(r["summary"])<950 and len(json.dumps(r["evidence"]))<1200


def test_latest_surface_scenario_keeps_structural_work_separate():
    rows=[obs(0,91,89,年份=2023),obs(0,83,91)]
    question="薄面层修复与基层补强如何取舍？列出性能短板。"
    a=check(rows,question,["按薄面层修复口径处理，优先解决表层问题。"])
    assert a["rows"][-1]["用户情景"]=="薄面层修复"
    assert "PCI" in a["rows"][-1]["较前期下降项"] and "结构" in a["summary"]
    assert "薄面层修复" in a["summary"] and not a["complete"]
    b=check(rows,question,["按薄面层修复口径处理。","改按基层补强口径。"])
    assert b["rows"][-1]["用户情景"]=="基层补强" and "基层补强" in b["summary"]
    assert "用户情景" not in check(rows,question)["rows"][-1]


def test_user_skid_report_remains_a_separate_source():
    a=check([obs(1,95,96,构造物="桥梁")],"洞口抗滑处置能否降级？原表是桥梁。",
            ["实测摆值已低于适用下限，但构造深度仍合格。"])
    assert "用户补充" in a["summary"] and "摆值" in a["summary"] and "构造深度" in a["summary"]
    assert "不能抵消" in a["summary"] and "未与隧道" in a["summary"]
    assert "摆值" not in a["rows"][0]
    b=check([obs(1,95,96)],"抗滑处置能否降级？",["尚不确定摆值是否低于下限，构造深度未核。"])
    assert "用户补充" not in b["summary"]


def test_distress_and_comfort_have_distinct_screening_implications():
    rows=[obs(1,71,99),obs(2,80,90),obs(3,86,93)]
    d=check(rows,"复核规模与资金释放。",["不能因为平整度高就推迟，需核实结构承载。"])
    assert "PCI" in d["rows"][0]["交叉复核"] and "RQI" in d["rows"][0]["交叉复核"]
    assert "结构核验" in d["rows"][0] and "推迟" in d["summary"]
    assert "行1" in d["summary"] and "71" in d["summary"] and "99" in d["summary"]
    assert d["evidence"]["discordant"]>=1
    assert not check([obs(1,71,None),obs(2,91,75)])["evidence"]["discordant"]


def test_relative_heavy_traffic_scenario_does_not_assign_unknown_direction():
    rows=[obs(1,80,90),obs(1,95,95,方向="下行")]
    a=check(rows,"比较重载车辆比例假设调整后的养护频次。",["只针对重载方向整体上调12%，其他方向不动。"])
    assert "1.12" in a["summary"] and "重载方向" in a["summary"] and "未标明" in a["summary"]
    assert all("交通量" not in row for row in a["rows"])
    assert "1.12" not in check(rows,"重载交通导致的养护频次调整。",["上调12个百分点。"])["summary"]


def test_one_more_segment_is_not_a_numeric_budget():
    a=check([obs(1,76,92)],"在资金约束下分配桩号。",["提高预算到能多做一段预防养护。"])
    assert "新增" in a["summary"] and "净工程量" in a["summary"] and "重排" in a["summary"]


def test_resurvey_priorities_distinguish_missing_scores_and_user_assumptions():
    a=check([obs(1,83,90,RDI=None,PBI=78),obs(2,87,96,RDI=77,PBI=None)],
            "要决定投入补测资源。假设补测需4个工作日、费用约2.3万元，不补测则推迟一个养护周期。")
    assert "车辙" in a["rows"][0]["延后判断"] and "跳车" in a["rows"][1]["延后判断"]
    assert "PCI" in a["rows"][1]["可先核查"] and "PBI" not in a["rows"][1]["可先核查"]
    assert "4个工作日" in a["summary"] and "2.3万元" in a["summary"] and "假设" in a["summary"]


def test_structure_ceiling_is_a_choice_not_a_fact():
    rows=[obs(1,74,81),obs(2,81,78)]
    q="比较结构层承载力和表面功能合并升级与分立的周期及资金节奏。"
    a=check(rows,q,["以结构层需求单独决定养护层级上限，功能需求不拉高层级。"])
    assert "结构层单独" in a["summary"] and "独立周期" in a["summary"] and "前期资金" in a["summary"]
    assert "结构层单独" not in check(rows,q,["能否由结构层单独决定？"])["summary"]


def test_ordinal_skyline_layers_ties_and_no_comparison_across_missing_scales():
    rows=[obs(1,70,89,PQI=65),obs(2,81,90,PQI=81),obs(3,77,94,PQI=85),
          obs(4,77,94,PQI=85),obs(5,87,70,PQI=91),obs(6,90,93,PQI=None)]
    q="按PCI、PQI给出路段优先处置排序，比较各方案覆盖和剩余需求。"
    a=check(rows,q)
    assert [r["联核批次"] for r in a["rows"]]==[1,2,2,2,3,None]
    assert "PCI" in a["summary"] and "PQI" in a["summary"]
    assert "覆盖行数" in a["summary"] and "行1" in a["summary"]
    assert all(r.get("联核批次") is None for r in check([rows[0],dict(rows[1],PCI口径="其他")],q)["rows"])


def test_no_false_conflict_from_different_sets_or_units():
    q="请对PCI和RQI排序矛盾建立多指标综合判定规则，列例外。"
    raw=[obs(1,70,95),obs(2,75,None),obs(3,None,90)]
    s=check(raw,q)
    assert s["evidence"]["discordant"]==0
    assert all(x["联核批次"] is None for x in s["rows"])
    rows=[obs(1,80,74),obs(2,71,89),obs(3,86,95),obs(4,65,70,PCI单位="毫米")]
    a=check(rows,q)
    assert [r["联核批次"]for r in a["rows"]]==[1,1,2,None]
    assert "交叉复核" in a["rows"][1] and "破损" in a["rows"][1]["交叉复核"]
    assert "PCI" in a["summary"] and "RQI" in a["summary"] and "例外" in a["summary"]


def test_emergency_cap_is_neither_cash_nor_a_spending_request():
    rows=[obs(1,79,83),obs(2,83,84)]
    q="评估应急养护预算是否需追加，说明挤占影响。"
    a=check(rows,q,["预留资金上限是36万元。"])
    assert "36万元" in a["summary"] and "下界" in a["summary"] and "应急" in a["summary"]
    assert all(z.get("挤占下界万元") is None for z in a["rows"])
    b=check(rows,q,["预留资金上限是36万元。","应急净需求为43万元。"])
    assert "至少7万元" in b["summary"]
    c=check(rows,q,["应急净需求为32万元，预留资金上限是36万元。"])
    assert "至少0万元" in c["summary"] and "可用" in c["summary"]
    d=check(rows,q,["预留资金上限是36万元。","预留资金上限改为24万元，应急净需求为43万元。"])
    assert "至少19万元" in d["summary"]
    for txt in ("预留资金上限是36万元吗？","预留资金上限是36元。","原方案上限为36万元。"):
        assert "36万元" not in check(rows,q,[txt])["summary"]


def test_relative_scale_review_is_conditional_and_preserves_disagreement():
    rows=[obs(1,76,60,PQI=69),obs(2,70,90,PQI=81),obs(3,86,94,PQI=90),obs(4,98,98,PQI=97)]
    a=check(rows,"按PQI、PCI和RQI做规模复核，哪些可降级或推迟，能否资金释放？")
    assert "维持" in a["rows"][0]["规模复核"] and "维持" in a["rows"][1]["规模复核"]
    assert "推迟" in a["rows"][3]["规模复核"] and "核" in a["rows"][3]["规模复核"]
    assert all(z["可释放万元"] is None for z in a["rows"])
    assert "净工程量" in a["summary"]


def test_traffic_perturbation_does_not_turn_a_proxy_into_fatigue_or_rutting():
    rows=[obs(1,87,86),obs(2,82,89,RDI=78)]
    a=check(rows,"重载车辆比例调整后，评估车辙与疲劳的结构响应风险等级。",["上行重载比例上调10%。"])
    assert "1.1" in a["summary"]
    assert "缺" in a["rows"][0]["车辙风险依据"] and "RDI" in a["rows"][1]["车辙风险依据"]
    assert all(z["结构风险等级"] is None and "裂缝" in z["疲劳风险依据"] for z in a["rows"])


def test_continuous_review_is_cut_by_gaps_directions_and_local_evidence():
    a=[obs(i,85,80,年份=2022) for i in range(5)]
    b=[obs(i,81,79)for i in (0,1,3,4)]
    q="逐年分方向确定预防性养护的连续桩号区间，核对弯沉，列出处理先后。"
    z=check(a+b+[obs(0,81,79,方向="下行")],q)
    records=z["rows"]
    assert records[5]["复核区段"]==records[6]["复核区段"]!=records[7]["复核区段"]
    assert records[-1]["复核区段"]!=records[5]["复核区段"]
    assert "下降" in records[5]["复核条件"] and "前期" in records[-1]["复核条件"]
    assert "缺" in records[5]["结构核验"] and "养护边界" in z["summary"]


def test_zero_and_negative_spans_have_no_demand_rank():
    q="按PCI与RQI说明多指标综合判定规则。"
    rows=[obs(0,60,78,终点m=0),obs(1,72,79,终点m=90),obs(2,68,75)]
    out=check(rows,q)["rows"]
    assert len(out)==3 and all(z.get("联核批次") is None and z["PCI低值位次"] is None for z in out)


def test_fast_ordinal_layers_equal_slow_pareto_removal():
    from random import Random
    from pavement_knowledge.agent_v5.orchestration_v5_5.priorities import layers
    rng=Random(17221)
    for _ in range(80):
        points=[(rng.randrange(8),rng.randrange(9)) for _ in range(35)]
        left=set(points)
        reference={}
        while left:
            tier=1+max(reference.values(),default=0)
            border={p for p in left if not any(q!=p and q[0]<=p[0] and q[1]<=p[1] for q in left)}
            reference.update(dict.fromkeys(border,tier))
            left-=border
        assert layers(points)==reference==layers(reversed(points))


def test_spatial_turning_points_preserve_declining_run_without_reordering_source():
    rows=[obs(3,66,97),obs(1,81,80),obs(4,74,88),obs(2,72,94)]
    x=check(rows,"请根据分项空间分布做施工分段。",["改按PCI梯度确定分界。"])
    assert [r["行号"] for r in x["rows"]]==["行3","行1","行4","行2"]
    assert [(r["候选起点m"],r["候选终点m"]) for r in x["rows"]]==[(100,400),(100,400),(400,500),(100,400)]
    assert x["rows"][2]["相邻主项差分"]==8 and "转折" in x["rows"][2]["分界依据"]
    assert "承载" in x["summary"] and "PCI" in x["summary"]


def test_spatial_candidates_never_cross_missing_scores_gaps_and_pavement_changes():
    rows=[obs(1,82,80),obs(2,None,80),obs(3,74,80),obs(4,67,80,路面="水泥"),obs(6,63,80)]
    x=check(rows,"按PCI梯度给施工分段和边界。")
    assert all(r["候选终点m"]-r["候选起点m"]==100 for r in x["rows"])
    assert "缺测" in x["rows"][1]["分界依据"]
    assert x["rows"][4]["相邻主项差分"] is None
