"""Synthetic evidence boundaries for longitudinal diagnostics."""
import json

from pavement_knowledge.agent_v5.orchestration_v5_5.diagnosis import diagnose


def row(i, y, score, **kw):
    return {"行号":f"摘{i}", "路线":"私有测试线", "地区":"区一", "方向":"下行", "车道":"专用",
            "起点m":500, "终点m":650, "年份":y, "PCI":score, **kw}


def test_stage_declaration_does_not_create_a_temporal_pair():
    data = [row(i,2031,70+i,起点m=i*100,终点m=i*100+100) for i in range(1,5)]
    r = diagnose("核验交工验收检测与定期检测差异，核责任归属",data,
                 followups=["摘1到摘2是交工验收检测，摘3和摘4是定期检测，间隔一年。"])
    assert r["evidence"]["stage_unpaired"] == 4 and not r["evidence"]["comparisons"]
    assert [x["口述阶段"] for x in r["rows"]] == ["交工验收"]*2+["定期检测"]*2
    assert "同年" in r["summary"] and "责任" in r["summary"]


def test_supplier_comparison_requires_paired_samples_not_consecutive_sites():
    data = [row(i,2031,90,RDI=91-i,起点m=i*100,终点m=i*100+100) for i in range(1,4)]
    r = diagnose("不同检测单位的断裂类指标PCI和RDI系统性差异",data)
    assert (r["evidence"]["agency_missing"],r["evidence"]["paired_agency_count"]) == (3,0)
    assert "同断面" in r["summary"] and "维修台账" not in r["summary"]
    assert "RDI" in r["summary"] and "机构" in r["summary"]
    paired = diagnose("跨检测单位PCI可比性", [row(1,2031,90,检测单位="一"),row(2,2031,88,检测单位="二")])
    assert paired["evidence"]["paired_agency_count"] == 1 and not paired["evidence"]["comparisons"]


def test_reported_repair_is_a_boundary_not_an_inferred_treatment_effect():
    data = [row(1,2030,90),row(2,2032,70),row(3,2033,76)]
    r = diagnose("不同检测单位的PCI跳变",data,
                 followups=["2030到2032年之间实施过中修，2032年检测的是修复后状态，2033年为修复后运营一年。"])
    assert r["evidence"]["intervention_breaks"] == 1
    assert r["evidence"]["gap_year_count"] == 1
    assert "修后基线" in r["summary"] and "口述" in r["summary"]
    assert not any(x.get("反转") for x in r["rows"])
    assert any(x.get("变化分")==6 and x.get("前期年份")==2032 for x in r["rows"])
    assert not any(x.get("变化分")==-20 for x in r["rows"])


def test_inspection_method_and_turning_points_do_not_establish_drift():
    data = [row(i,2030+i,v,PQI=99-i) for i,v in enumerate([99,99,99,95])]
    r = diagnose("判断PCI、PQI持续劣化还是单年检测偏差",data)
    assert "PCI" in r["summary"] and "末年" in r["summary"] and "持续下降" in r["summary"]
    assert all("方法核验" in x for x in r["rows"])
    jump = diagnose("PCI跃变归因，是否检测方法变更", [row(1,2030,79),row(2,2031,83)])
    assert "回升" in jump["summary"] and "劣化加速" in jump["summary"]


def test_historical_sampling_checks_region_and_absent_baseline():
    r = diagnose("比较历史对照取样，方案甲以2030年对照2032年，方案乙补取2028年的同址记录。",[
        row(1,2030,80),row(2,2032,79,地区="区二")])
    assert r["evidence"]["basis_conflicts"] and not r["evidence"]["comparisons"]
    assert all(k in r["summary"] for k in ("地区","2028","2年","4年","调档"))
    assert not any("变化分" in x for x in r["rows"])


def test_calibration_break_and_absent_deflection_are_explicit():
    r = diagnose("弯沉异常归因，检测设备标定漂移还是退化，是否调整预防时机",[
        row(1,2030,80),row(2,2031,76)],followups=["同一台设备，2031年重新标定，标定系数不同。"])
    assert r["evidence"]["calibration_breaks"] == 1
    assert all(k in r["summary"] for k in ("弯沉","0条","系数","复测","时机"))
    assert not any(x.get("指标")=="PCI" for x in r["rows"])


def test_investment_screen_is_conjunctive_and_requires_money_for_efficiency():
    data = [row(1,2030,73,PQI=80),row(2,2031,75,PQI=81)]
    r = diagnose("筛选PQI投入持续增加但路况没有改善的低投入效率路段",data,
                 followups=["把PCI也纳入判断。"])
    assert r["evidence"]["improvement_excluded"] == 1 and r["evidence"]["financial_missing"]
    assert "未改善" in r["summary"] and "不满足" in r["summary"]
    assert {x["指标"] for x in r["rows"] if "变化分" in x} == {"PCI","PQI"}
    mixed = diagnose("PQI和PCI低投入效率清单", [data[0],row(2,2031,72,PQI=84)])
    assert mixed["evidence"]["improvement_excluded"] == 0


def test_large_table_only_needs_financial_field_availability():
    r = diagnose("按方向算RQI并评价工程投入产出效率", [row(i,2031,73) for i in range(120)])
    assert r["evidence"]["financial_missing"] and len(r["rows"]) < 10
    assert all(k in r["summary"] for k in ("造价","施工前","设计","工程类别"))
    assert "私有测试线" not in json.dumps(r["evidence"],ensure_ascii=False)
    assert all(type(v) is int for v in r["evidence"].values())


def test_joint_specialty_check_and_declared_point_loss_do_not_change_measurements():
    data = [row(1,2029,76),row(2,2030,78)]
    r = diagnose("核查拼宽接缝专项观测是否遗漏",data,
                 followups=["以2030年PCI 78为基期，假设每年PCI下降幅度分别为1和3，请推演2031年PCI。"])
    assert r["evidence"]["joint_missing"] == 2
    assert [x["假设年末值"] for x in r["rows"] if "假设年末值" in x] == [77,75]
    assert [x["低于历史最低"] for x in r["rows"] if "假设年末值" in x] == [False,True]
    assert "专项" in r["summary"] and data[-1]["PCI"] == 78


def test_single_year_cannot_identify_joint_traffic_and_strength_timing():
    r = diagnose("交通负荷与技术衰变时序，比较提前和延后大修", [row(1,2031,63)])
    assert r["evidence"]["single_year_only"] == 1
    assert all(k in r["summary"] for k in ("提前","延后","轴载","弯沉"))


def test_wrong_grade_claim_stays_separate_from_record_and_gap():
    data = [row(1,2030,90,原表PQI等级="优"),row(2,2032,70,原表PQI等级="良"),row(3,2033,76,原表PQI等级="优")]
    r = diagnose("跨检测单位跳变，PQI等级从优跳到中再跳到良",data,
                 followups=["2032年检测的是修复后状态，2033年检测的是修复后运营一年的状态。"])
    assert "未见缺年" not in r["summary"] and "优→良→优" in r["summary"]
    assert r["evidence"]["intervention_breaks"] == 1


def test_hypothetical_repair_and_method_change_are_not_confirmed_continuity():
    data = [row(1,2030,85),row(2,2031,82),row(3,2032,79,检测方法="新"),row(4,2033,76,检测方法="新")]
    r = diagnose("判断PCI持续劣化，假设2031年检测的是修复后状态",data)
    assert not r["evidence"].get("intervention_breaks") and "口述以" not in r["summary"]
    assert "逐年持续下降" not in r["summary"] and r["evidence"]["comparisons"] == 2


def test_basis_change_exposes_both_values_without_financial_attribution():
    r = diagnose("核投资节奏累积影响并比较PCI", [row(1,2030,82,技术等级="一"),row(2,2032,75,技术等级="二")])
    assert r["evidence"]["basis_conflicts"] == 1
    assert any(x.get("前期值")==82 and x.get("本期值")==75 and "变化分" not in x for x in r["rows"])


def test_no_pair_with_invalid_or_backwards_station_and_no_annual_false_positive():
    r = diagnose("PCI跃变归因",[row(1,2030,85,起点m=900),row(2,2031,90,起点m=900)])
    assert not r["evidence"]["comparisons"]
    assert not diagnose("请核空间覆盖与交通量", [row(1,2030,76)])["applicable"]


def test_segment_id_is_scoped_even_if_two_regions_reuse_source_line_numbers():
    data = [row(1,2030,70),row(2,2031,75),row(1,2030,82,地区="区二"),row(2,2031,80,地区="区二")]
    r = diagnose("PCI低投入效率清单",data)
    assert r["evidence"]["improvement_excluded"]==1


def test_joint_comparison_uses_only_same_basis_and_does_not_parse_percent_as_points():
    text = "接缝专项观测，以2030年PCI 78为基期，假设下降幅度分别为1和3，请推演2031年PCI。"
    data = [row(1,2029,71),row(2,2030,78)]
    for request, records in ((text.replace("和3","和3%"),data),
                             (text,[dict(data[0],路面="水泥"),dict(data[1],路面="沥青")])):
        assert not any("假设年末值" in x for x in diagnose(request,records)["rows"])


def test_hypothesized_midseries_repair_does_not_bridge_missing_baseline():
    data = [row(1,2030,70),row(2,2031,None),row(3,2032,79)]
    r = diagnose("PCI跳变归因",data,followups=["2031年为修后基线。"])
    assert not r["evidence"]["comparisons"] and "未见缺年" not in r["summary"]


def test_stages_are_not_filled_from_unresolved_question():
    r = diagnose("摘1是否属于交工验收，摘2是否为定期检测？",[row(1,2030,72),row(2,2031,73)])
    assert r["evidence"]["stage_unpaired"] == 2
    assert all(x["口述阶段"]=="未指定" for x in r["rows"])
