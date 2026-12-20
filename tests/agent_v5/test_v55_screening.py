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
