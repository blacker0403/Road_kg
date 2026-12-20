"""User-visible explanations must describe the same records as the delivered tables."""
from copy import deepcopy
from itertools import product

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.changes import compare_turns
from pavement_knowledge.agent_v5.orchestration_v5_5.longitudinal import analyze_longitudinal
from pavement_knowledge.agent_v5.orchestration_v5_5.screening import screen_needs
from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table
from pavement_knowledge.agent_v5.orchestration_v5_5.tabular_evidence import build_evidence
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet


def obs(i, year=2031, **other):
    return dict(行号=f"摘{i}",路线="S909",方向="下行",车道="B",年份=year,构造物="路基",
                起点m=i*100,终点m=i*100+100,长度m=100,PCI=88,RQI=81) | other


PROJECT="以2031年PCI88、RQI81为基期，PCI每年下降2分、RQI每年下降1分，推演2033年并与实测对照。"


def test_projection_has_distinct_observed_missing_and_rebased_states():
    rows=[obs(1),obs(2,2033,起点m=100,终点m=200,PCI=83,RQI=None)]
    a=analyze_longitudinal(PROJECT,rows)
    assert [r["推演减实测分"] for r in a["rows"]]==[1,None]
    assert [r["实测对照"] for r in a["rows"]]==["同址同口径","有记录但缺唯一有效同口径值"]
    assert "实测83" in a["summary"] and "差+1" in a["summary"]
    b=analyze_longitudinal(PROJECT,rows,followups=["基期改用2033年实测值，重新推演2036年。"])
    assert len(b["rows"])==1 and b["rows"][0]["推演分"]==77
    assert b["rows"][0]["实测对照"]=="目标年无同址记录"
    assert "2036年无同址实测" in b["summary"] and "单列目标年同址实测" not in b["summary"]


def test_one_measured_zero_is_neither_absent_nor_a_different_lane():
    measured=obs(2,2033,起点m=100,终点m=200,PCI=0,RQI=79)
    result=analyze_longitudinal(PROJECT,[obs(1),measured,dict(measured,车道="C")])
    assert [r["实测分"] for r in result["rows"]]==[0,79]
    assert "实测0" in result["summary"] and "差+84" in result["summary"]


def test_uncertain_rollback_does_not_publish_the_superseded_forecast():
    result=analyze_longitudinal(PROJECT,[obs(1)],followups=["PCI每年下降改为3分","撤销PCI年降幅"])
    assert not result["rows"] and "撤销" in result["summary"]
    undone=analyze_longitudinal(PROJECT,[obs(1)],followups=["PCI每年下降改为3分","撤销上次变更"])
    assert [r["推演分"] for r in undone["rows"]]==[84,79]


def test_conflicting_base_claims_are_not_resolved_by_mention_order():
    result=analyze_longitudinal(PROJECT.replace("PCI88","PCI86、PCI88"),[obs(1)])
    assert [(r["指标"],r["推演分"]) for r in result["rows"]]==[("RQI",79)]
    assert "PCI" in "".join(result["warnings"])


@pytest.mark.parametrize("extra",[{"knowledge_kind":"model_prediction"},{"project_id":"beta"}])
def test_raw_projection_never_exposes_a_foreign_or_projected_row_as_observed(extra):
    base=obs(1,project_id="alpha")
    target=obs(2,2033,起点m=100,终点m=200,project_id="alpha") | extra
    result=analyze_longitudinal(PROJECT,[base,target])
    assert len(result["rows"])==2
    assert all(r["实测分"] is None and r["对照行"] is None for r in result["rows"])


def test_segment_ledger_numbers_and_structure_handoff_are_discoverable():
    rows=[obs(8,构造物="桥梁"),obs(9),obs(10)]
    result=analyze_table("请统一编号，检查构造物衔接，列段落台账。",rows)
    assert "SEG-0001" in result["summary"] and "SEG-0003" in result["summary"]
    assert "桥梁→路基" in result["summary"] and "900米" in result["summary"]
    assert not analyze_longitudinal("桥梁接缝与路基的工序衔接。",rows)["applicable"]


def test_unknown_unit_is_a_separate_label_and_not_a_numeric_suffix():
    old=dict(组合="丁",资源单位="小时",负担单位="未明示",负担上限=None,资源上限=9)
    new=dict(old,负担上限=42,资源上限=5)
    title="工作单与情景试算"
    d=compare_turns({title:[old]},{title:[new]})
    assert "42未明示" not in d["summary"] and "9→5小时" in d["summary"]
    assert next(r for r in d["rows"] if r["字段"]=="负担上限")["单位"]=="未明示"


Q="分方向核对连续桩号区间，列出预防性养护的处理先后，核对弯沉。"


def test_review_boundaries_are_shared_only_inside_one_contiguous_cohort():
    rows=[obs(i,year,行号=f"{i}-{year}",PCI=p,RQI=r) for (year,p,r),i in
          product([(2030,89,82),(2031,88,81)],[5,3,2])]
    rows.extend([obs(4,方向="上行"),obs(6,车道="C"),obs(7,终点m=690)])
    original=deepcopy(rows)
    r=screen_needs(Q,rows)
    assert rows==original
    a,b,c,d,e,f=r["rows"][3:]
    assert [(x["区段起点m"],x["区段终点m"],x["区段记录数"]) for x in (a,b,c,d,e)]==[
        (500,600,1),(200,400,2),(200,400,2),(400,500,1),(600,700,1)]
    assert f["复核区段"] is None and f["区段起点m"] is None
    assert b["复核区段"]!=r["rows"][1]["复核区段"]
    assert "2031年下行" in r["summary"] and "[200,400)" in r["summary"]


def test_overlap_does_not_make_an_inner_end_a_new_merge_boundary():
    rows=[obs(1,终点m=450),obs(2),obs(3),obs(4),obs(5)]
    r=screen_needs(Q,rows)
    assert all(z["复核区段"] is None and "重叠" in z["复核条件"] for z in r["rows"][:4])
    assert r["rows"][-1]["区段记录数"]==1


@pytest.mark.parametrize("key",["评分版本","检测方法","检测机构","检测单位","project_id","项目ID"])
def test_continuous_review_respects_evidence_boundaries_for_changes_and_ranks(key):
    rows=[obs(1,2030,**{key:"甲"}),obs(1,2031,PCI=70,RQI=75,**{key:"乙"}),
          obs(2,2031,PCI=73,RQI=76,**{key:"甲"})]
    result=screen_needs(Q,rows)
    old,first,second=result["rows"]
    assert "PCI年均变化" not in first and "RQI年均变化" not in first
    assert first["PCI低值位次"] is None and first["复核区段"]!=second["复核区段"]
    assert "两项均下降" not in first["复核条件"]


def test_partial_basis_change_only_excludes_affected_score():
    result=screen_needs(Q,[obs(1,2030,PCI口径="旧"),obs(1,PCI=71,RQI=80,PCI口径="新")])
    latest=result["rows"][1]
    assert "PCI年均变化" not in latest and latest["RQI年均变化"]==-1
    assert "口径" in "".join(result["warnings"])


@pytest.mark.parametrize("key",["PCI检测方法","PCI评分版本"])
def test_projection_screening_and_model_evidence_share_metric_basis(key):
    rows=[obs(1,**{key:"甲"}),obs(2,2033,起点m=100,终点m=200,PCI=79,RQI=78,**{key:"乙"})]
    evidence=build_evidence(rows,["PCI","RQI"],[],2)
    assert set(evidence["metrics"])==set(evidence["trend"])=={"RQI"}
    projection=analyze_longitudinal(PROJECT,rows)
    assert [r["实测分"] for r in projection["rows"]]==[None,78]
    queue=screen_needs(Q,rows)["rows"][-1]
    assert "PCI年均变化" not in queue and queue["RQI年均变化"]==-1.5
    assert queue[key]=="乙"


ORDER=("摘8、摘9每段连续封闭工期均为5天，可用施工窗口共14天。PCI年降幅分别为7.3分和3.65分。"
       "摘8路段日均交通量为400辆、摘9为200辆，摘8绕行增加成本假设每天3万元、摘9绕行增加成本假设每天1万元。")


def sequence(*updates,question=ORDER,rows=None):
    return analyze_worksheet(question,rows or [obs(8),obs(9,PCI=82)],followups=list(updates))


def test_waiting_scores_and_exposure_are_ordered_with_equal_total_cost():
    report=sequence()
    a,b=report["rows"]
    assert (a["前段暴露车次"],a["后段暴露车次"],a["作业期暴露车次"])==(2000,1000,3000)
    assert (b["前段暴露车次"],b["后段暴露车次"],b["作业期暴露车次"])==(1000,2000,3000)
    assert [r["后段开工前PCI试算"] for r in [a,b]]==[81.95,87.9]
    assert all(r["完工PCI"] is None and r["绕行成本万元"]==20 for r in (a,b))
    assert "3000车次" in report["summary"] and "0.05分" in report["summary"]
    assert "摘8先做" in report["summary"] and not report["complete"]


def test_order_amendments_by_label_skip_unrelated_vehicle_counts_and_allow_undo():
    edit="摘9路段日均交通量改为600辆，摘9路段年降幅改为10.95分。"
    a=sequence(edit)
    assert a["rows"][0]["作业期暴露车次"]==5000 and "摘9先做" in a["summary"]
    assert a["rows"][0]["后段开工前PCI试算"]==81.85
    assert sequence(edit,"撤销上次变更")["rows"]==sequence()["rows"]
    unrelated=ORDER.replace("日均交通量","服务区停车容量")
    assert all(r.get("作业期暴露车次") is None for r in sequence(question=unrelated)["rows"])


@pytest.mark.parametrize("amend",["每段工期改为2.5天","每段工期改为0天","施工窗口改为6.5天"])
def test_invalid_day_counts_cannot_be_silently_truncated(amend):
    report=sequence(amend)
    assert not report["rows"] and report["warnings"]


def test_missing_score_and_revised_traffic_unit_do_not_suppress_costs():
    report=sequence("摘9路段日均交通量改为600辆/小时。",rows=[obs(8),obs(9,PCI=None)])
    assert report["rows"][0]["后段开工前PCI试算"] is None
    assert all(r.get("作业期暴露车次") is None and r["绕行成本万元"]==20 for r in report["rows"])
    assert "交通量" in report["summary"] and "待核" in report["summary"]
