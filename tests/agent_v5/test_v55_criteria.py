"""No implicit design limit or fictitious reverse-direction measurement."""
from copy import deepcopy
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.criteria import analyze_criteria, TITLE
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant

def records():
    return [dict(行号=f"行{i}",年份=2019,方向="下行",路线="S303",车道="A",起点m=i*200,终点m=i*200+200,
                 长度m=200,路面="沥青",技术等级="二级公路",PQI=88,RQI=88,PCI=x,原表PCI等级="良")
            for i,x in enumerate((65.99,66,66.01,None),1)]


def check(q,*later,rows=None):
    return analyze_criteria(q,records() if rows is None else rows,followups=later)


@pytest.mark.parametrize("op,expected",[("低于",[True,False,False,None]),("不高于",[True,True,False,None]),
                                       ("高于",[False,False,True,None]),("不低于",[False,True,True,None])])
def test_user_endpoints_and_missing_values_remain_distinct(op,expected):
    src=records()
    old=deepcopy(src)
    r=check(f"分向筛选养护需求，以PCI{op}66分作为假设触发条件。",rows=src)
    assert src==old
    assert [v["条件命中"] for v in r["rows"]]==expected
    assert r["rows"][0]["原分减界值"]==-0.01
    assert r["rows"][-1]["原分减界值"] is None
    assert not r["complete"] and "实测" not in r["rows"][0]["判据来源"]


def test_select_one_threshold_and_restore_pending_without_borrowing_the_opposite():
    prompt="双向比对PQI、PCI、RQI与养护需求。下行PCI为66.01，假设养护阈值为67，若阈值改为64，先定用哪一个。"
    ambiguous=check(prompt)
    assert not ambiguous["rows"] and "待核" in ambiguous["summary"]
    picked=check(prompt,"阈值口径按66执行。")
    assert [r["判据指标"] for r in picked["rows"]]==["PCI"]*4
    assert [r["条件命中"] for r in picked["rows"]]==[True,None,False,None]
    assert "降低阈值" in picked["summary"] and "缺上行" in picked["summary"]
    assert all(z["双向需求"]=="缺上行，不能比较" for z in picked["rows"])
    assert check(prompt,"阈值口径按66执行。","撤销上次补充")["rows"]==[]


def test_row_alignment_and_mixed_measurement_basis():
    x=records()[:2]
    both=x+[dict(x[0],方向="上行",PCI=90,行号="乙"),dict(x[1],方向="上行",PCI=55,行号="丙",PCI口径="不同")]
    r=check("双向分段核查中修需求，试按PCI低于66分触发。",rows=both)
    assert [z["双向需求"] for z in r["rows"]]==["仅下行命中","口径待核","仅下行命中","口径待核"]
    assert all("现场" not in z["判据来源"] for z in r["rows"])
    duplicate=check("分向需求按PCI低于66分触发。",rows=both+[both[0]])
    assert duplicate["rows"][0]["双向需求"]=="同向记录不唯一"


def test_threshold_changes_only_the_comparable_basis():
    r=check("双向中修需求按PCI不高于80分触发。","阈值改为66分。")
    assert [m["条件命中"] for m in r["rows"]]==[True,True,False,None]
    assert not check("双向中修需求按PCI不高于80分触发。","只列出RQI。")["rows"]
    assert not check("双向中修需求按PCI不高于80分触发。","取消阈值筛选。")["rows"]
    assert not check("双向中修需求按PCI低于101分触发。")["rows"]
    assert not check("双向中修需求按PCI低于60且RQI低于70触发。")["rows"]
    assert not check("双向中修需求按PCI低于60%的区间计算。")["rows"]
    assert not check("复核低于60分的PQI，不做养护判断。")["rows"]


def test_acceptance_uses_measured_property_and_no_pqi_proxy():
    r=check("中修工程验收，判断每段构造深度和摩擦系数是否合格。","按PQI替代两项作评定。")
    assert len(r["rows"])==8 and {v["判据指标"] for v in r["rows"]}=={"构造深度","摩擦系数"}
    assert all(v["单项判定"]=="缺单项实测" for v in r["rows"]) and not r["complete"]
    assert "PQI" in r["summary"] and "替代" in r["summary"]
    d=records()
    d[0].update(构造深度=0,构造深度单位="毫米",摩擦系数=0.4)
    r=check("核构造深度和摩擦系数验收等级。",rows=d)
    assert [v["原测值"] for v in r["rows"][:2]]==[0,0.4]
    assert all(v["单项判定"]=="缺可用限值或单位" for v in r["rows"][:2])


def test_grade_is_not_a_limit_and_assumptions_are_not_an_approval():
    r=check("按一级公路验收标准逐段复核PQI、PCI是否达标。")
    assert len(r["rows"])==8 and all(v["条件命中"] is None for v in r["rows"])
    assert all("技术等级不符" in v["范围核查"] for v in r["rows"])
    x=check("工程验收，请按假设PCI不低于66分逐段判断。")
    assert [v["条件命中"]for v in x["rows"]]==[False,True,True,None]
    assert not x["complete"] and "验收合格" not in x["summary"]
    assert check("工程验收，PCI为88分，请核是否达标。")["rows"][0]["判据界值"] is None


def test_full_delivery_contains_only_bound_criteria_and_handles_undo(tmp_path):
    a=Assistant(tmp_path/"state")
    csv="行号,路线,方向,年份,起点m,终点m,长度m,PCI,构造深度,构造深度单位,摩擦系数\n甲,S202,上行,2022,0,100,100,71,0.4,毫米,0.56\n"
    pid=a.import_project("synthetic.csv",csv.encode(),"试用","m")["project_id"]
    sid=a.create_session(pid)
    def ask(q):
        r=a.chat(q,session_id=sid)
        return {t["title"]:a.artifact(t["artifact_id"],sid)["rows"] for t in r["artifacts"]}
    assert [z["原测值"] for z in ask("请逐段判定摩擦系数和构造深度能否达到工程验收标准。")[TITLE]]==[0.4,0.56]
    changed=ask("另一个问题，请按PCI低于75分触发中修需求，分方向列出。")
    assert changed[TITLE][0]["条件命中"]
    assert not ask("阈值改为70分。")[TITLE][0]["条件命中"]
    assert ask("撤销上次补充")[TITLE][0]["条件命中"]


@pytest.mark.parametrize("change",["阈值改为40%。","取消阈值。","阈值上调但数值待核。"])
def test_a_superseded_bound_is_not_an_active_requirement(change):
    result=check("双向中修需求按PCI低于67分触发。",change)
    assert not result["rows"] and not result["complete"]


def test_multiple_limits_applied_per_property_not_copied():
    result=check("验收复核，逐段判断，假设PCI不低于66分且RQI高于89分。")
    assert [v["判据界值"] for v in result["rows"]]==[66,89]*4
    assert [(v["判据指标"],v["条件命中"])for v in result["rows"][:4]]==[
        ("PCI",False),("RQI",False),("PCI",True),("RQI",False)]
