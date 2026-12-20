"""Independent synthetic checks at the local delivery boundary."""
from copy import deepcopy

import pytest
from pavement_knowledge.agent_v5.orchestration_v5_5.constraint_audit import audit

TITLE = "工作单与情景试算"
SCENARIO = "基准与假设对照"


def options():
    return dict(rows=[
        dict(组合="甲", 资源=7, 资源单位="万元", 资源上限=12, 余量=5, 负担=5, 负担单位="标准车道小时",
             效果=7, 核验="资源可行", 帕累托前沿=True),
        dict(组合="乙", 资源=10, 资源单位="万元", 资源上限=12, 余量=2, 负担=8, 负担单位="标准车道小时",
             效果=10, 核验="资源可行", 帕累托前沿=True)],
        evidence=dict(resource_cap=12,preferred=["乙"],frontier=["甲","乙"]))


@pytest.mark.parametrize("update,word",[
    ("经费上限从12万调整为9万，其他条件不变","9"),
    ("标准车道小时控制在6以内","6"),
    ("通行影响优先","通行"),
    ("经费上限改为12元","单位"),
    ("乙方案费用改成8万元","乙"),
])
def test_stale_constraints(update,word):
    assert word in audit(["比选方案",update],TITLE,options())


def test_correct_latest_revision_and_other_obligations_are_ignored():
    val = options()
    original = deepcopy(val)
    assert not audit(["比较费用","经费上限改为8万元","经费上限改为12万元"],TITLE,val)
    assert not audit(["其他项目经费上限改为1万元", "尾款预算改为3万元，桥梁工期改为8天"],TITLE,val)
    assert not audit(["乙方案费用改成10万元"],TITLE,val)
    assert not audit(["经费上限改为1万元"],"分项复核顺序",val)
    assert not audit(["预算上限调至9万元"],TITLE,dict(applicable=False,rows=[],warnings=["待核"]))
    assert val==original


def test_infeasible_frontier_or_user_selection_only():
    v=options()
    v["rows"][1].update(核验="超限",帕累托前沿=False,用户点选=True)
    assert "乙" in audit(["请比选"],TITLE,v)
    v["evidence"].update(preferred=["甲"],frontier=["甲"],selected="乙",selected_feasible=False)
    assert not audit(["我选乙"],TITLE,v)


def test_dominated_or_misreported_feasible():
    v=options()
    v["rows"][1]["效果"]=7
    assert "乙" in audit(["比较方案"],TITLE,v)
    v=options()
    v["rows"][1].update(负担上限=7)
    assert "乙" in audit(["比较方案"],TITLE,v)
    v=options()
    v["rows"][1].update(工作="单年全长修复")
    assert "单年" in audit(["单年资金不足以覆盖全长，请比较分期和一次实施"],TITLE,v)


def test_investment_by_label_and_period_not_first_row():
    rows=[dict(方案=k,年度=y,支出=x,可用=30,余额=30-x,新增=30,转入=0,金额单位="万元",整套核验="逐年可行")
          for k,y,x in [("乙",2032,15),("甲",2031,12),("乙",2031,22),("甲",2032,24)]]
    for request in ("将乙方案的首年支出调整为18万元，次年支出相应调增","乙方案2031年支出改为18万元"):
        assert "乙" in audit(["分期投资",request],TITLE,dict(rows=rows))
    assert not audit(["乙方案首年支出改为22万元"],TITLE,dict(rows=rows))
    rows[0].update(余额=-3,支出=33)
    assert "乙" in audit(["比较年度支出"],TITLE,dict(rows=rows))


def test_window_and_review_days_are_recalculated_separately():
    row=dict(安排="丁",开工日序=41,作业天数=5,复核天数=2,交件日序=47,每日班组数=3,每日班组上限=4,
             最迟交件日序=50,余裕天数=3,核验="窗口内可行")
    assert not audit(["核时窗","丁方案的作业天数调整为5天"],TITLE,dict(rows=[row]))
    assert "丁" in audit(["核时窗","丁方案的复核天数改为3天"],TITLE,dict(rows=[row]))
    assert "班组" in audit(["核时窗","每日可用班组上限调至2组"],TITLE,dict(rows=[row]))
    row["交件日序"]=48
    assert "交件" in audit(["核时窗"],TITLE,dict(rows=[row]))


def test_assumption_and_region_bind_only_the_explicit_subject():
    row=dict(核查项="局部情景",来源="摘7、摘8",指标="PCI",假设值分=73,原值分=71,假设减原值分=2)
    assert not audit(["情景","摘8的PCI改为90分"],SCENARIO,dict(rows=[row]))
    assert "摘7" in audit(["情景","摘7的PCI改为90分"],SCENARIO,dict(rows=[row]))
    assert not audit(["情景","摘7的RQI改为90分"],SCENARIO,dict(rows=[row]))
    row["假设减原值分"]=3
    assert "差" in audit([],SCENARIO,dict(rows=[row]))


def test_evidence_cap_and_output_limits_cannot_diverge():
    v=options()
    v["evidence"]["resource_cap"]=15
    assert "上限" in audit([],TITLE,v)
    v=options()
    v["rows"][0]["余量"]=8
    assert "余量" in audit([],TITLE,v)
