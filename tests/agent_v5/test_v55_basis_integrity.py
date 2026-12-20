"""Independent checks that changing one scope or period cannot price or fit another."""
import pytest
from pavement_knowledge.agent_v5.orchestration_v5_5.longitudinal import analyze_longitudinal
from pavement_knowledge.agent_v5.orchestration_v5_5.unit_scenarios import analyze_unit_scenarios


def road():
    return [dict(行号=f"摘{i}",路线="S806",方向="下行",车道="A",起点m=3000,终点m=4000,
                 长度m=1000,年份=year,PCI=score)
            for i,(year,score) in enumerate(((2017,98),(2018,94),(2019,76),(2020,78)),1)]


def selected(msg,kind="方案对照",rows=()):
    return [r for r in analyze_unit_scenarios(msg,list(rows))["rows"] if r["核查项"]==kind]


def test_scope_filters_all_requested_references_before_multiplication():
    rows = [road()[0],dict(road()[1],方向="上行")]
    options = "，方案甲每公里15万元，方案乙每公里17万元"
    assert [r["费用元"] for r in selected("仅算上行K3至K4"+options,rows=rows)]==[150000,170000]
    assert [r["费用元"] for r in selected("仅算摘1、摘2"+options,rows=rows)]==[300000,340000]
    assert not selected("仅算摘1、摘3"+options,rows=rows)


def test_each_year_keeps_its_own_cap_and_unallocated_years_are_not_zero():
    r=selected("全长1公里，2026年度预算为21万元，2027年度预算为7万元，方案甲2026年每公里15万元，方案乙2027年每公里14万元，方案丙2028年每公里9万元","年度费用")
    assert [x["余额元"]for x in r]==[60000,-70000,None]


def test_annual_costs_and_widths_stay_bound_to_each_alternative():
    r=selected("全长1公里，方案甲2026年每公里14万元，每年日常养护1万元；方案乙2027年每公里16万元，每年日常养护2万元","累计费用")
    assert [x["日常年费用元"] for x in r]==[10000,20000]
    r=selected("全长2公里，方案甲10元/平方米，方案乙15元/平方米，方案甲宽度3米，方案乙宽度5米")
    assert [x["费用元"] for x in r]==[60000,150000]


def test_cannot_convert_compound_price_into_an_upfront_cost_or_reverse_rejected_edit():
    assert not selected("全长1公里，方案甲10万元/公里·年，方案乙每公里20万元")
    r=selected("全长1公里，方案甲每公里13万元，方案乙每公里14万元，方案甲不改为每公里18万元")
    assert [x["费用元"] for x in r]==[130000,140000]


def test_historical_window_does_not_publish_other_dates_or_overwrite_road_direction():
    report=analyze_longitudinal("仅算2018至2019年PCI逐年变化",road())
    total,=[x for x in report["rows"]if x["核查项"]=="跨期汇总"]
    assert total["方向"]=="下行" and total["净变化分"]==-18
    assert total["趋势"] and total["来源"]=="摘2、摘3"


def test_projection_ignores_every_record_after_cutoff_and_rejects_mixed_scale():
    msg="以2018年PCI94为基期，按年均变化恒定预测至2020年"
    result=analyze_longitudinal(msg,road())
    assert [r["推演分"] for r in result["rows"] if r["核查项"]=="恒定年变化"]==[90,86]
    assert "摘3" not in str(result)
    for key,value in (("PCI口径","新口径"),("PCI单位","毫米"),("检测机构","不同机构")):
        items=road()
        items[1][key]=value
        r=analyze_longitudinal(msg,items)
        assert not any(x["核查项"]=="恒定年变化"for x in r["rows"])


@pytest.mark.parametrize("grade,delay",[("86.5","一"),("86","二")])
def test_integer_one_year_model_never_truncates_a_grade_or_changes_the_delay(grade,delay):
    msg=f"假设两段2020年PCI分别为86、85，每年下降2分，等级A≥{grade}，B<{grade}，立即养护PCI恢复到95，推迟{delay}年"
    result=analyze_longitudinal(msg,[])
    assert not result["complete"] and not any(x["核查项"]=="降级占比" for x in result["rows"])
