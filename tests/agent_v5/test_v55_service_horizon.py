"""Small invented horizons, independent of project records."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.service_horizon import analyze_service_horizon

BASE = ("路线全长2公里，初始SFC=63，年自然衰减3/年，SFC<57，"
        "候选介入年份为第1、3、6年，3年分析期，折现率10%。"
        "恢复SFC至67，介入后年降幅6，寿命3年，费用每公里8万元，年均维护费1万元/公里，"
        "不介入每年预防性养护费2万元/公里。初始交通量100辆/日，年增长率10%，交通量>120辆，"
        "封闭2小时，延误费=交通量×5元/辆·小时。")


def run(text=BASE, *changes):
    report = analyze_service_horizon(text, [], followups=changes, instructions="折现率改为80%")
    json.dumps(report, allow_nan=False)
    return report, {(r["候选介入年"],r["分析年"]):r for r in report["rows"]}


def test_annual_cash_flows_and_strict_threshold():
    report,r = run()
    assert report["complete"]
    assert len(r)==12
    assert r[6,2]["年末SFC"]==57 and not r[6,2]["严格低于门槛"]
    assert r[6,3]["叠加高风险"] and r[6,None]["低于门槛年数下界"]==1
    assert r[3,3]["年末SFC"]==67 and r[3,None]["低于门槛年数上界"]==0
    assert r[1,3]["年末SFC"]==55 and r[1,None]["低于门槛年数上界"]==1
    assert r[6,None]["社会现值万元"]==0 and "期后" in r[6,None]["介入状态"]
    assert r[1,None]["道路现值万元"]==pytest.approx(16/1.1+2/1.1**2+2/1.1**3)
    assert r[3,None]["社会现值万元"]==pytest.approx(.1)
    assert r[3,None]["合计现值万元"]==pytest.approx(4/1.1+4/1.1**2+16/1.1**3+.1)


def test_wrong_distance_dimension_is_not_money():
    report,r = run(BASE+"社会成本=延误费×2×2公里")
    assert not report["complete"] and "量纲" in report["summary"]
    assert r[1,1]["声明算式万元公里"]==pytest.approx(.22)
    assert r[1,None]["合计现值万元"] is None and r[1,None]["道路现值万元"]>0
    _,r = run(BASE.replace("辆·小时","辆·小时·公里"))
    assert r[1,None]["社会现值万元"]==pytest.approx(.2)


def test_missing_rates_and_expiry_are_not_zero():
    report,r = run(BASE.replace("介入后年降幅6，","").replace("寿命3年","寿命1年"))
    assert not report["complete"]
    assert r[1,2]["年末SFC"] is None and r[1,3]["道路万元"] is None
    assert r[1,None]["低于门槛年数上界"]==2 and r[1,None]["道路现值万元"] is None
    assert r[1,None]["道路可核年数"]==2 and r[3,None]["道路可核年数"]==3


def test_missing_or_conflicting_units_and_undo():
    _,r = run(BASE.replace("费用每公里8万元","费用8万元/平方米"))
    assert r[1,1]["道路万元"] is None and r[6,1]["道路万元"]==4
    _,r = run(BASE, "折现率改为0%，候选介入年份改为第2年")
    assert set(k for k,_ in r)=={2} and r[2,None]["道路现值万元"]==22
    assert run(BASE,"折现率改为0%","撤回上次修改")==run()
    _,r = run(BASE+"折现率5%")
    assert r[1,1]["道路现值万元"] is None


def test_no_document_trigger_and_bounded_period():
    assert not run("比较养护费用")[0]["applicable"]
    assert not run(BASE.replace("3年分析期","9999年分析期"))[1]


def test_subscript_and_period_are_not_amounts_or_candidates():
    q = BASE.replace("初始SFC=63","通车年SFC₀=63").replace("年自然衰减3","年自然衰减速率ΔSFC_nat=3")
    q = q.replace("第1、3、6年，3年分析期","第1、3、6年，4年分析期")
    _,r = run(q)
    assert r[6,1]["年末SFC"]==60 and (4,None) not in r
    for op in ("<=","≤"):
        assert run(q.replace("SFC<57","SFC"+op+"57"))[1][6,2]["严格低于门槛"] is None


def test_declared_arithmetic_remains_separate_from_direct_comparison():
    text = BASE.replace("SFC<57", "SFC<50")+"单次社会成本=延误费×2×2公里"
    report,r = run(text)
    assert r[6,None]["较最低增加万元"]==0 and r[1,None]["比较口径"]=="道路现值万元"
    assert "优先复核第6年" in report["summary"] and "期内暂缓" in report["summary"]


@pytest.mark.parametrize("expression", ["延误费×9×2公里","延误费×2×9公里"])
def test_inconsistent_multiplier_does_not_enter_present_value(expression):
    report,r = run(BASE+"社会成本="+expression)
    assert r[1,None]["社会现值万元"] is None and ("延误" in report["summary"] or "冲突" in report["summary"])
    assert r[1,1]["声明算式万元公里"] is None
