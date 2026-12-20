"""Independent arithmetic examples, with no sessions, model or project data."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.unit_scenarios import analyze_unit_scenarios


def segment(start=0, length=100, year=2030, **extra):
    return dict(行号=f"行{start}-{year}", 年份=year, 路线="S1", 方向="下行", 车道="A",
                起点m=start, 终点m=start+length, 长度m=length, **extra)


def totals(result):
    json.dumps(result, allow_nan=False)
    assert result["applicable"] and result["evidence"]["owns_unit_costs"]
    return {r["方案"]: r for r in result["rows"] if r["核查项"] == "方案对照"}


def test_area_tiers_are_alternatives_and_years_are_not_quantities():
    q = "比较分散和集中投入，假设养护单价分别为：罩面48元/m²、重铺80元/㎡，统一宽度按7.5米。"
    rows = [segment(year=2029), segment(), segment(100, 60)]
    r = analyze_unit_scenarios(q, rows)
    a, b = totals(r).values()
    assert a["面积平方米"] == 1200 and a["费用元"] == 57600
    assert b["费用元"] == 96000 and b["较首项差额元"] == 38400
    assert len([x for x in r["rows"] if x["核查项"] == "分段试算"]) == 4
    assert "分散" in r["summary"] and "集中" in r["summary"]


def test_targeted_update_and_rollback_do_not_use_attachment_as_quote():
    q = "面积600㎡，甲档25元/平方米、乙档40元/m2。"
    revisions = ["面积改为1000平方米，乙档单价改为36元/㎡"]
    args = dict(instructions="甲档改为800元/㎡", followups=revisions)
    result = totals(analyze_unit_scenarios(q, [], **args))
    assert result["甲档"]["费用元"] == 25000 and result["乙档"]["费用元"] == 36000
    restored = totals(analyze_unit_scenarios(q, [], followups=[*revisions, "撤销上次修改"]))
    assert restored["乙档"]["费用元"] == 24000


def test_length_ceiling_and_three_valued_exclusions():
    q = ("策略甲为方案一，排除条件为PCI低于85或RQI低于82；策略乙为方案二，排除条件为PCI低于70或PQI低于80。"
         "预算上限为每百米9万元，策略甲每百米约6万元、策略乙每公里100万元，两者互斥。")
    rows = [segment(PCI=85, RQI=82, PQI=90), segment(100, 50, PCI=81, RQI="", PQI=90),
            segment(150, 50, PCI=95, RQI="-", PQI=78)]
    r = analyze_unit_scenarios(q, rows)
    a, b = totals(r).values()
    assert a["全范围预算元"] == 180000 and a["费用元"] == 60000
    assert a["排除段数"] == 1 and a["待核段数"] == 1 and a["覆盖米"] == 100
    assert a["预算可行"] is None
    assert b["预算可行"] is False and b["覆盖米"] == 150
    assert "互斥" in r["summary"]


def test_only_a_cap_no_fabricated_cost_or_feasibility():
    q = "比较预防性养护（如封层、罩面）和修复性养护（如铣刨）的费用效益。"
    r = analyze_unit_scenarios(q, [segment(length=1250)], followups=["预算大约只有每公里32万元。"])
    items = totals(r)
    assert set(items) == {"封层", "罩面", "铣刨"}
    for item in items.values():
        assert item["全范围预算元"] == 400000
        assert item["费用元"] is item["预算可行"] is None
    assert "40万元" in r["summary"] and not r["complete"]


def test_missing_prices_and_lives_remain_missing_then_become_computable():
    q = "比较中修与大修两种养护方案的使用年限与年均成本。"
    r = analyze_unit_scenarios(q, [segment(PCI=99)])
    assert set(totals(r)) == {"中修", "大修"}
    assert all(x["年均下界元"] is None for x in totals(r).values())
    assert "寿命" in r["summary"] and not r["complete"]
    r = analyze_unit_scenarios(q, [segment(length=250)],
        followups=["中修每公里24万元，寿命3至5年；大修每百米4万元，寿命8年。"])
    a, b = totals(r).values()
    assert (a["年均下界元"], a["年均上界元"]) == (12000, 20000)
    assert b["年均下界元"] == b["年均上界元"] == 12500


def test_retesting_lump_sum_once_per_alternative_not_per_segment():
    q = "方案A全段一次性投入约90万元，方案B先对较差区段投入约30万元、余段次年再投。"
    changes = ["先检测再决策，检测费用约4万元，纳入比较。", "复测费改为35000元。"]
    r = analyze_unit_scenarios(q, [segment(), segment(100)], followups=changes)
    a, b = totals(r).values()
    assert a["首期含复测元"] == 935000 and b["首期含复测元"] == 335000
    assert a["费用元"] == 935000 and b["费用元"] is None
    assert b["较首项差额元"] is None and b["首期较首项差额元"] == -600000
    assert "次年" in r["summary"] and "先检测" in r["summary"]


def test_unequal_units_are_not_converted_without_width():
    q = "比较甲档20元/平方米，乙档120元/延米，预算每公里10万元。"
    a, b = totals(analyze_unit_scenarios(q, [segment()])).values()
    assert a["费用元"] is None and b["费用元"] == 12000
    assert b["预算可行"] is False


@pytest.mark.parametrize("extra", [segment(), segment(50), dict(segment(200), 长度m=30)])
def test_overlap_duplicate_or_length_conflict_cannot_create_a_total(extra):
    r = analyze_unit_scenarios("宽度8米，修补80元/m²、重铺90元/m²。", [segment(), extra])
    assert r["warnings"] and not r["complete"]
    assert all(x.get("费用元") is None for x in r["rows"])


@pytest.mark.parametrize("q", [
    "请查原表，列出PCI与面积。",
    "路基段每百米1万元、桥梁段每百米3万元，预算5万元。",
    "每公里造价约11万元但有效期可达3到6年，每公里约8万元但有效期只有2到4年。",
    "年度计划方案：甲路段铣刨，预算单价8元/㎡，计划面积200㎡；乙路段灌缝总长700延米，预算单价5元/延米。",
    "附单的三个候选方案互斥，经费上限200万元，请比选。",
])
def test_unrelated_and_existing_tools_are_left_alone(q):
    assert not analyze_unit_scenarios(q, [segment()])["applicable"]


def test_reporting_words_do_not_overwrite_an_exclusion_or_act_as_thresholds():
    q = ("对沥青路面给出两种策略，策略丙为养护，排除条件为PCI低于80或RQI低于85；"
         "策略丁为翻修，排除条件为PCI低于60或PQI低于70。"
         "预算每百米15万元，策略丙每百米约11万元，策略丁每百米约13万元。请列出排除条件命中情况。")
    r = analyze_unit_scenarios(q, [segment(PCI=90, RQI=92, PQI=90, 路面="沥青")])
    a, b = totals(r).values()
    assert (a["余额元"], b["余额元"]) == (40000, 20000)
    assert a["预算可行"] is b["预算可行"] is True
    assert "策略丙" in r["summary"] and "节省" in r["summary"]


def test_coverage_can_never_cross_a_user_specified_pavement_class():
    q = ("对沥青路面给出两种策略，策略丙为养护，排除条件为PCI低于80；"
         "策略丁为翻修，排除条件为PCI低于60。策略丙每百米约1万元，策略丁每百米约2万元。")
    rows = [segment(PCI=90, 路面="沥青"), segment(100, PCI=90, 路面="水泥"), segment(200, PCI=90)]
    a, b = totals(analyze_unit_scenarios(q, rows)).values()
    assert a["覆盖米"] == b["覆盖米"] == 100
    assert a["待核段数"] == b["待核段数"] == 1
    assert a["排除段数"] == b["排除段数"] == 1


def test_one_scope_split_or_whole_not_summed_together():
    q = "比较全段一次性修复（假设单位造价80万元）与分三段各200米分别修复（假设各32万元），分析剩余寿命。"
    r = analyze_unit_scenarios(q, [segment(length=600)])
    a, b = totals(r).values()
    assert a["费用元"] == 800000 and b["费用元"] == 960000
    assert b["较首项差额元"] == 160000 and not r["complete"]
    assert b["首期较首项差额元"] is None and b["首期含复测元"] is None
    assert "总费用差额16万元" in r["summary"]
    mismatch = analyze_unit_scenarios(q, [segment(length=800)])
    assert mismatch["warnings"] and not mismatch["complete"] and not mismatch["rows"]


def test_no_cross_project_or_malformed_new_price_fallback():
    q = "面积1000平方米，甲档单价8元/㎡、乙档单价12元/㎡。"
    for result in (analyze_unit_scenarios(q, [segment(项目ID="X"),segment(100, 项目ID="Y")]),
                   analyze_unit_scenarios(q, [], followups=["乙档单价改为-8元/㎡。"]),
                   analyze_unit_scenarios(q, [], followups=["乙档单价改为5元/吨。"])):
        assert result["warnings"] and not result["complete"]
        assert all(x.get("费用元") is None for x in result["rows"] if x.get("方案") == "乙档")


def test_revised_budget_changes_only_ceiling_no_retest_if_withdrawn():
    q = "方案甲投入8万元、方案乙投入12万元，预算上限15万元，复测费1万元。"
    r = analyze_unit_scenarios(q, [], followups=["预算改为10万元，复测费改为0元。"])
    a, b = totals(r).values()
    assert a["余额元"] == 20000 and b["余额元"] == -20000
    assert a["预算可行"] is True and b["预算可行"] is False


_COMPARE = "方案甲10元/米，方案乙20元/米，预算10000元。比较费用"


def test_invalid_score_dimension_cannot_clear_or_trigger_an_exclusion():
    q = _COMPARE.replace("，方案乙", "，排除条件为PCI低于60，方案乙")
    rows = [segment(PCI=80, PCI单位="毫米"), segment(100, PCI=40, PCI单位="米"), segment(200, PCI=70)]
    r = analyze_unit_scenarios(q, rows)
    a, b = totals(r).values()
    assert (a["待核段数"], a["排除段数"], a["覆盖米"], a["费用元"]) == (2, 0, 100, 1000)
    assert a["预算可行"] is None and b["费用元"] == 6000 and not r["complete"]
    assert all(row["PCI"] is None for row in r["rows"][:2])


@pytest.mark.parametrize("extra", [{"方向": "全幅"}, {"方向": None}, {"车道": ""}, {"车道": "未知"}])
@pytest.mark.parametrize("start", [-50, 50])
def test_aggregate_or_unknown_scope_cannot_double_count_a_lane(extra, start):
    rows = [segment(100), dict(segment(100+start), **extra)]
    r = analyze_unit_scenarios(_COMPARE, rows)
    assert not r["complete"] and "重叠" in r["summary"]
    assert not r["rows"] and "优先" not in r["summary"]


def test_parallel_lanes_opposite_directions_and_abutting_aggregate_can_be_priced():
    rows = [segment(), dict(segment(), 车道="B"), dict(segment(), 方向="上行"), dict(segment(100), 方向="全幅")]
    a, b = totals(analyze_unit_scenarios(_COMPARE, rows)).values()
    assert (a["费用元"], b["费用元"]) == (4000, 8000)


@pytest.mark.parametrize("change", ["将方案甲单价从10元/米改为30元/米。", "方案甲由每米10元调整至每米30元。"])
def test_replacement_consumes_new_rate_and_undo_restores_original(change):
    rows = [segment(), segment(100)]
    r = analyze_unit_scenarios(_COMPARE, rows, followups=[change])
    a, b = totals(r).values()
    assert (a["费用元"], b["费用元"]) == (6000, 4000) and "优先方案乙" in r["summary"]
    restored = totals(analyze_unit_scenarios(_COMPARE, rows, followups=[change, "撤销上次修改"]))
    assert restored["方案甲"]["费用元"] == 2000


@pytest.mark.parametrize("change", ["方案甲从10元/米改为-30元/米", "方案甲10元/米或30元/米"])
def test_ambiguous_or_invalid_replacement_does_not_reuse_old_price(change):
    r = analyze_unit_scenarios(_COMPARE, [segment()], followups=[change])
    assert r["warnings"] and not r["complete"] and "优先" not in r["summary"]
    assert all(x.get("费用元") is None for x in r["rows"] if x.get("方案") == "方案甲")


def test_expected_lifetime_is_owned_by_last_priced_treatment():
    q=("年度预算上限90万元，薄层罩面单价为每千米30万元、预期寿命6年，"
       "局部修复单价为每千米42万元、预期寿命7年。请逐段比较年均成本。")
    calc = analyze_unit_scenarios(q,[segment(0,500),segment(500,500)])
    a,b=totals(calc).values()
    assert (a["年均下界元"], b["年均上界元"])==(50000,60000)
    assert {z["年均上界元"] for z in calc["rows"] if z["核查项"]=="分段试算"}=={25000,30000}


def test_life_upgrade_scenario_covers_each_unit_once_under_revised_global_budget():
    q=("预算上限80万元。薄层罩面单价每公里20万元，预期寿命4年，"
       "修复单价每公里50万元，预期寿命8年。逐段给出资金安排和取舍。")
    rows=[segment(500,500,PCI=72),segment(0,500,PCI=86),segment(1000,500,PCI=79)]
    r=analyze_unit_scenarios(q,rows,followups=["预算上限改为50万元。"])
    allocation=[z for z in r["rows"] if z["核查项"]=="全覆盖分段情景"]
    assert [(z["起点米"],z["方案"],z["费用元"])for z in allocation]==[
        (500,"修复",250000),(1000,"薄层罩面",100000),(0,"薄层罩面",100000)]
    assert allocation[-1]["累计余额元"]==50000
    assert "适用" in r["summary"]
    for edit in ("预算上限改为15万元。","所有路段只能选一种，方案互斥。"):
        r=analyze_unit_scenarios(q,rows,followups=[edit])
        assert not any(z["核查项"]=="全覆盖分段情景" for z in r["rows"])
