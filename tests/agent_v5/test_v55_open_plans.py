"""Local computations over typed amounts, without a preformatted worksheet."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.unit_scenarios import analyze_unit_scenarios
from pavement_knowledge.agent_v5.orchestration_v5_5.decision_review import review_decision
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


TEXT=("年度结余资金125万元，考虑追加或结转。追加可安排大修2.5公里（单价32万元每公里）"
      "或中修8公里（单价17万元/公里）。结转方案中次年拟中修4公里（总价68万元）。请比较取舍。")


def cash(*followups, text=TEXT):
    return analyze_unit_scenarios(text,[],followups=followups)


def test_incremental_operations_and_carryover_are_alternatives_only():
    x=cash()
    assert [r["占用元"] for r in x["rows"]]==[800000,1360000,680000]
    assert [r["余量元"] for r in x["rows"]]==[450000,-110000,570000]
    assert x["rows"][1]["核验"]=="超出结余" and "窗口" in x["summary"]
    assert "互斥" in x["summary"] and "结转" in x["summary"]


def test_user_adjustment_reprices_only_identified_alternative():
    x=cash("结余资金调整为140万元，追加中修单价改为155000元/公里。")
    assert [r["余量元"] for r in x["rows"]]==[600000,160000,720000]
    assert cash("追加中修单价调整为12元/平方米。")["warnings"]
    assert not cash("追加中修单价调整为12元/平方米。")["rows"]


@pytest.mark.parametrize("note",["追加中修单价调整为14万元/公里或15万元/公里。",
                                "结余金额调整为-10万元。","改为不可结转。","单价改为19万元/公里。"])
def test_uncertain_carryover_or_repricing_never_keeps_an_old_conclusion(note):
    result=cash(note)
    assert not result["rows"] and result["warnings"] and result["evidence"]["owns_unit_costs"]


def test_schedule_costs_can_be_audited_without_widening_the_assigned_scope(tmp_path):
    a=Assistant(tmp_path/"local")
    sid=a.create_session()
    a.chat(TEXT,session_id=sid)
    result=a.chat("追加大修单价调整为30万元/公里。",session_id=sid)
    assert "50万元" in result["answer"] and "11万元" in result["answer"]
    assert len([item for item in result["artifacts"] if item["title"]=="分段费用与方案对照"])==1
    reverted=a.chat("撤销上次修改",session_id=sid)
    assert "45万元" in reverted["answer"]


def test_intervention_advice_distinguishes_single_year_comparable_units():
    records=[dict(行号=f"行{i}",年份=2023,路线="G901",方向="下行",车道="1",起点m=i*50,终点m=i*50+50,
                  路面="水泥",PCI=pci,RQI=rqi,PQI=92) for i,(pci,rqi) in enumerate([(95,95),(89,90),(76,89)])]
    x=review_decision("请逐段判断预防性和修复性养护的适用界限及介入时机。",records)
    assert [r["初筛批次"] for r in x["rows"]]==[3,2,1]
    assert len({r["时机意见"] for r in x["rows"]})==3
    assert "修复" in x["rows"][-1]["时机意见"] and "断板" in x["rows"][-1]["复核项目"]
    assert "行2" in x["summary"]


def test_direct_text_claims_can_only_create_a_provisional_review_queue(tmp_path):
    a=Assistant(tmp_path/"risk")
    sid=a.create_session()
    r=a.chat("从行车安全角度给出分段处治优先级。K7+000至K7+200以横向裂缝为主，"
             "K9+100至K9+600是车辙和拥包，K11+100至K11+400出现坑槽，K12+010至K12+100为龟裂。",session_id=sid)
    table=next(z for z in r["artifacts"] if z["title"]=="分段判断与复核依据")
    rows=a.artifact(table["artifact_id"],sid)["rows"]
    assert len(rows)==4 and [r["初筛批次"] for r in rows]==[3,1,1,2]
    assert all(r["来源"]=="委托口述，待核" for r in rows)
    assert "应急" in r["answer"] and "临时" in rows[2]["处治方向"]
    assert r["delivery_status"]=="partial"


def test_no_automatic_treatment_from_an_example_or_generic_advice():
    for q in ["行车安全优先级如何排序？例如K4至K5有坑槽，K6至K7有车辙。","按安全优先级给出处治建议，K2至K3没有坑槽。"]:
        assert not review_decision(q,[])["rows"]
