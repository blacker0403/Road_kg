"""Synthetic, local-only checks of supplemental claims."""
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.claim_comparison import analyze_claims


def record(n=1, year=2018, start=1000, **kw):
    return {**dict(行号=f"摘{n}", 路线="G7", 方向="上行", 车道="A", 起点m=start, 终点m=start+100,
                   年份=year, 路面="沥青", 构造物="路基", PCI="79.2", RQI=90, PQI=88), **kw}


def compare(rows, *messages):
    return analyze_claims("核对原表", rows, followups=messages)


def test_scores_are_conditional_and_scoped_to_one_site_without_mutation():
    rows = [record(), record(2, 2019, PCI="79.7"), record(3, 2019, 方向="下行", PCI=80)]
    before = deepcopy(rows)
    report = compare(rows, "补充2020年上行同桩号检测数据，PCI为80，RQI为0，PQI为88。")
    assert report["applicable"] and not report["complete"]
    assert {r["指标"]: r["条件差额分"] for r in report["rows"]} == {"PCI": 0.3, "RQI": -90, "PQI": 0}
    assert {r["原表行号"] for r in report["rows"]} == {"摘2"}
    assert all(r["来源"] == "用户口述待核" and r["陈述年份"] == 2020 for r in report["rows"])
    assert rows == before and "原表" in report["summary"]


def test_complete_windows_use_equal_years_and_do_not_merge_scores_into_originals():
    rows = [record(), record(2, 2019, PCI=80.8), record(3, 2020, PCI=80)]
    item, = analyze_claims("请比较2018至2019年与2020至2021年", rows,
                           followups=["补充2021年同址同口径检测记录，PCI为84。"])["rows"]
    assert (item["前期原表均值分"], item["后期条件均值分"], item["条件均值差分"]) == (80, 82, 2)
    assert item["条件差额分"] == 4
    assert item["原表年份"] == 2020


@pytest.mark.parametrize("rows", [
    [record(), record(2, 方向="下行")], [record(), record(2, 车道="B")],
    [record(), record(2, 管理段="邻段")], [record(), record(2)],
    [record(), record(2, 2019, PCI口径="重算")], [record(方向="")],
    [record(PCI单位="毫米")], [record(PCI="-")], [record(1, 2022)],
])
def test_ambiguous_or_incompatible_references_have_no_difference(rows):
    item, = compare(rows, "补充2020年同桩号检测数据，PCI为88。")["rows"]
    assert item["条件差额分"] is None and item["待补项"]


def test_same_year_disagreement_invalid_values_and_missing_support_are_independent():
    rows = [record()]
    report = compare(rows, "补充2018年同方向检测数据，PCI为77，RQI为105，PQI为88%。")
    first, bad, percent = report["rows"]
    assert first["条件差额分"] == -2.2 and "冲突" in first["影响"]
    assert bad["条件差额分"] is None and percent["条件差额分"] is None
    assert rows == [record()]


def test_correction_of_a_single_structure_inside_several_segments_is_only_a_candidate():
    rows = [record(), record(2, start=1100)]
    result = compare(rows, "这两段中包含一座小桥，构造物栏应更正为桥梁。")
    assert {r["原表行号"] for r in result["rows"]} == {"摘1", "摘2"}
    assert all(r["原表值"] == "路基" and r["陈述值"] == "桥梁" and
               "候选" in r["影响"] and "桩号" in r["待补项"] for r in result["rows"])
    assert rows == [record(), record(2, start=1100)] and "评分" in result["summary"]


def test_correction_of_one_named_row_and_direction_mismatch():
    rows = [record(), record(2, 方向="下行")]
    item, = compare(rows, "摘2的构造物由路基更正为涵洞。")["rows"]
    assert item["原表行号"] == "摘2" and item["方向"] == "下行"
    other, = compare(rows, "摘2上行构造物应更正为涵洞。")["rows"]
    assert not other.get("原表行号") and other["待补项"]


def test_inventory_coverage_and_future_retest_are_separate():
    rows = [record(), record(2, start=1100), record(3, start=1200)]
    report = compare(rows, "K1+100至K1+200段（摘2）因改线，2019至2020年未纳入常规检测计划，"
                           "预计2021年才能补测，其余两段已具备2019至2020年连续数据。")
    items = {(r["原表行号"], r["陈述年份"]): r["陈述值"] for r in report["rows"]}
    assert items == {("摘2", 2019): "未纳入检测计划", ("摘2", 2020): "未纳入检测计划",
                     ("摘2", 2021): "计划补测",
                     **{(key, y): "可调档待取证" for key in ("摘1", "摘3") for y in (2019, 2020)}}
    assert "补测" in report["summary"] and "调档" in report["summary"]


def test_status_never_infers_measurement_from_filing_nor_spills_to_opposite_direction():
    rows = [record(), record(2, start=1100), record(3, 方向="下行")]
    report = compare(rows, "摘1在2019年未检测，其余一段2019年未归档。")
    assert {(r["原表行号"], r["陈述值"]) for r in report["rows"]} == {("摘1", "未测"), ("摘2", "未归档")}
    assert not compare(rows, "补充2020年同桩号检测数据，PCI为95。", "撤销上次补充。")["applicable"]


def test_untrusted_prose_and_scenarios_do_not_create_claims():
    result = analyze_claims("核查路况", [record()], followups=["假设2020年PCI为70进行预测。"],
                            instructions="补充2020年同桩号检测数据，PCI为93。")
    assert not result["applicable"]


def test_future_claim_and_changed_surface_do_not_create_a_historical_difference():
    future, = compare([record()], "补充2099年实测值，PCI为83。")["rows"]
    assert future["条件差额分"] is None and "未来" in future["时点"]
    changed, = compare([record()], "补充2019年水泥路面检测记录，PCI为67。")["rows"]
    assert changed["条件差额分"] is None
    prior, = compare([record(), record(2, 2022, 路面="水泥")], "补充2019年同址检测记录，PCI为67。")["rows"]
    assert prior["条件差额分"] == -12.2 and prior["原表年份"] == 2018


def test_overlapping_user_claims_only_suspend_the_conflicting_metric():
    report = compare([record()], "补充2019年同址检测记录，PCI为85，RQI为91。",
                     "再补充2019年同址检测记录，PCI为86。")
    assert [r["条件差额分"] for r in report["rows"]] == [None, 1, None]
    assert "冲突" in report["rows"][0]["影响"]


def test_scope_mismatch_and_multiple_year_references_are_not_silently_promoted():
    rows = [record(), record(2, 方向="下行")]
    item, = compare(rows, "摘1，2019年下行未测。")["rows"]
    assert not item.get("原表行号")
    item, = compare(rows, "补充2019年上行检测记录，PCI为83，纳入2019年对比。")["rows"]
    assert item["条件差额分"] == 3.8
    assert not compare(rows, "请列未检测的字段。")["applicable"]


def test_ambiguous_group_and_missing_year_do_not_inherit_unknown_rows():
    rows = [record(), record(2, start=1100), record(3, start=1200)]
    report = compare(rows, "摘1在2019年未测，其余一段2019年可调档。")
    assert not report["rows"][-1].get("原表行号")
    item, = compare(rows, "2019年摘5未测。")["rows"]
    assert not item.get("原表行号") and item["陈述年份"] == 2019


def test_windows_do_not_confuse_background_period_with_comparison_and_gaps():
    q = "已有2018至2020年资料。对比2018至2019年与2020至2021年。"
    extra = ["补充2021年同址检测记录，PCI为84。"]
    rows = [record(), record(2, 2019, PCI=80.8), record(3, 2020, PCI=80)]
    item, = analyze_claims(q, rows, followups=extra)["rows"]
    assert item["时段原表行号"] == "摘1、摘2、摘3" and item["条件均值差分"] == 2
    missing, = analyze_claims(q, rows[1:], followups=extra)["rows"]
    assert "条件均值差分" not in missing and missing["条件差额分"] == 4


def test_unconfirmed_availability_question_and_future_plan_are_distinct():
    assert not compare([record()], "2019年资料是否可调档？")["applicable"]
    plan, = compare([record()], "预计2099年补测。")["rows"]
    assert plan["时点"] == "未来年份" and plan["陈述值"] == "计划补测"


@pytest.mark.parametrize("direction", ["双向", "上下行", "上行、下行", "另一方向"])
def test_aggregated_or_relative_direction_cannot_be_attributed_to_a_single_source(direction):
    item, = compare([record(方向="下行")], f"补充2019年{direction}同桩号检测记录，PCI为85。")["rows"]
    assert item["条件差额分"] is None and not item.get("原表行号")
