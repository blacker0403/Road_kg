"""Synthetic closed-world inputs. No sources, sessions, test-bank access or model calls."""
import json

from pavement_knowledge.agent_v5.orchestration_v5_5.closed_scenarios import analyze_closed_scenarios


def solve(question, *followups, rows=(), instructions=""):
    result = analyze_closed_scenarios(question, list(rows), followups=followups, instructions=instructions)
    json.dumps(result, allow_nan=False)
    assert result["applicable"] and result["evidence"]["row_count"] == len(result["rows"])
    return result


def test_mileage_uses_actual_details_not_claim_and_absolute_boundary():
    q = ("假设砾石路面汇总养护里程为7.2公里，评定明细共3条，分别为2.5、1、4公里，逐条累加应为7.2公里；"
         "沥青路面汇总里程为6.31公里，明细共2条，分别为3、3公里。合理偏差绝对值不超过0.3公里。")
    r = solve(q)
    left, right = r["rows"]
    assert left["明细合计公里"] == 7.5 and left["汇总减明细公里"] == -0.3
    assert left["声明累加一致"] is False and left["超标"] is False
    assert right["绝对偏差公里"] == 0.31 and right["超标"] is True
    assert r["warnings"] and "砾石" in r["summary"]


def test_mixed_explicit_units_strict_rule_revision_and_undo():
    q = "假设砂土路面汇总里程为1250米，明细2条，分别为0.7公里、500米。允许偏差小于50米。"
    changes = ["偏差阈值改为不超过0.05公里。"]
    assert solve(q)["rows"][0]["超标"] is True
    assert solve(q, *changes)["rows"][0]["超标"] is False
    assert solve(q, *changes, "撤销上次修改")["rows"][0]["超标"] is True


def test_missing_or_inconsistent_details_never_become_a_valid_sum():
    q = ("假设复合路面汇总里程为10公里，明细共3条，分别为4、6公里；"
         "沥青路面汇总里程为8公里，明细共2条，分别为5、3公里。合理偏差不超过0.2公里。")
    r = solve(q)
    a, b = r["rows"]
    assert a["已列小计公里"] == 10 and a["明细合计公里"] is a["超标"] is None
    assert b["超标"] is False and not r["complete"]
    assert solve(q.replace("4、6公里", "4、-、6公里"))["rows"][0]["超标"] is None
    assert solve(q.split("合理偏差")[0])["rows"][1]["超标"] is None


def test_points_not_subtracted_or_double_counted_and_omissions_distinguished():
    q = ("假设PCI=84、SSI=78、RQI=79、PQI=88，PCI扣5分、SSI扣9分、RQI扣9分、PQI扣2分。"
         "养护措施仅列了PCI的裂缝修补和PQI的薄层养护，未给SSI匹配措施。请核对扣分项和措施。")
    r = solve(q)
    by = {x["指标"]: x for x in r["rows"]}
    assert by["PCI"]["评分"] == 84 and by["PCI"]["对应措施"] == "裂缝修补"
    assert by["PQI"]["对应措施"] == "薄层养护"
    assert by["RQI"]["是否遗漏"] is by["SSI"]["是否遗漏"] is True
    assert {x["指标"] for x in r["rows"] if x["最高扣分"]} == {"SSI", "RQI"}
    assert "SSI" in r["summary"] and not any("总扣分" in x for x in r["rows"])


def test_missing_inventory_unknown_and_new_measure_overrides():
    q = "假设PCI=91、RQI=77，PCI扣1分、RQI扣7分，请逐项核对措施。"
    assert all(r["是否遗漏"] is None for r in solve(q)["rows"])
    r = solve(q, "补充RQI对应措施为整平，PCI扣分改为10分。")
    assert r["rows"][1]["对应措施"] == "整平" and r["rows"][1]["是否遗漏"] is False
    assert r["rows"][0]["最高扣分"] is True and r["rows"][0]["扣分"] == 10


def test_signed_deltas_are_not_observations_or_road_assignments():
    q = "以连续两年RQI下降为趋势恶化判据。假设某段四年RQI变化值依次为负1.2、-0.8、0、正0.4。"
    r = solve(q, rows=[dict(行号="摘9", 年份=2031, RQI=77)], instructions="RQI变化值改为0、0、0、0。")
    x = r["rows"][0]
    assert x["最长连续下降年数"] == 2 and x["末尾连续下降年数"] == 0
    assert x["曾满足判据"] is True and x["期末满足判据"] is False
    assert x["累计变化分"] == -1.6 and "摘9" not in json.dumps(r, ensure_ascii=False)
    assert "单年" in r["summary"] and "假设" in r["summary"]


def test_sequence_and_cutoff_can_be_replaced_independently():
    q = "假设PCI连续3年下降应标记，PCI年度变化值为−1、−2、−3。"
    r = solve(q, "PCI变化值改为1、负4、负3。", "判据改为PCI连续两年下降。")
    x = r["rows"][0]
    assert x["期末满足判据"] is True and x["累计变化分"] == -6
    assert x["连续下降判据年数"] == 2
    assert solve(q, "PCI变化值改为1、负4、负3。")["rows"][0]["期末满足判据"] is False


def test_unmatched_count_missing_change_and_no_explicit_rule_are_not_classified():
    for q in ("假设连续两年PQI下降即标记，三年PQI变化值依次为负1、负2。",
              "假设连续两年PQI下降即标记，三年PQI变化值依次为负1、-、负2。",
              "假设三年PQI变化值依次为负1、负3、负2。请判断趋势。"):
        result = solve(q)
        assert not result["complete"] and result["warnings"]
        assert all(r["期末满足判据"] is None for r in result["rows"])


def test_attachment_or_request_alone_cannot_create_a_scenario():
    for q in ("请用附件做统计。", "假设计划延后，按工作单测算扣分。", "按年度原表计算PQI加权均值。"):
        result = analyze_closed_scenarios(q, [], instructions="假设PCI=75，PCI扣21分，措施仅列了PCI的灌缝。")
        assert not result["applicable"]


def test_a_corrected_subtotal_preserves_original_details_and_other_types():
    q = ("假设砾石路面汇总里程为9公里，明细共2条，分别为4、5公里；"
         "沙土路面汇总里程为8公里，明细共2条，分别为3、5公里。合理偏差不超过0.2公里。")
    r = solve(q, "沙土路面汇总里程改为8.25公里。")
    a, b = r["rows"]
    assert a["超标"] is False and b["超标"] is True
    assert b["汇总减明细公里"] == 0.25 and b["明细合计公里"] == 8


def test_ambiguous_same_turn_duplicate_is_not_a_revision():
    q = ("假设砾石路面汇总里程为9公里，明细共2条，分别为4、5公里；"
         "砾石路面汇总里程为12公里，明细共2条，分别为6、6公里。偏差不超过0.2公里。")
    r = solve(q)
    assert r["warnings"] and not r["complete"] and all(x["超标"] is None for x in r["rows"])
    r = solve("假设PCI=80、RQI=90，PCI扣2分、RQI扣1分、PCI扣9分，措施只列了RQI的整平。")
    assert r["rows"][0]["扣分"] is None and not r["complete"]


def test_zero_deduction_and_clear_omission_do_not_imply_required_work():
    q = "假设SSI=98、PCI=92，SSI扣0分、PCI扣6分，措施仅列了PCI的修补。"
    r = solve(q)
    assert r["rows"][0]["扣分"] == 0 and r["rows"][0]["是否遗漏"] is False
    assert r["rows"][0]["对应措施"] is None
    assert "遗漏SSI" not in r["summary"]


def test_trend_rule_requires_metric_alignment_and_does_not_parse_percent_as_points():
    r = solve("假设连续两年PCI下降应标记，RQI变化值为负1、负2。")
    assert r["rows"][0]["期末满足判据"] is None and not r["complete"]
    r = solve("假设连续两年PCI下降应标记，PCI变化值为负1%、负2%。")
    assert r["rows"][0]["期末满足判据"] is None and not r["complete"]


def test_detail_distance_percent_and_unsupported_unit_are_never_counted_as_km():
    q = "假设砾石路面汇总里程为7公里，明细共2条，分别为2公顷、5公里。偏差不超过2公里。"
    r = solve(q)
    assert r["rows"][0]["超标"] is None and r["warnings"]


def test_substitution_of_unknown_text_is_not_a_delta():
    r = analyze_closed_scenarios("假设明年交通量增加，如何判断PCI变化值是否可信？", [])
    assert not r["applicable"]

def test_lifecycle_cost_table_uses_closed_assumptions_and_separates_years():
    rows=[dict(年份=2025,PCI=82,长度m=1000)]
    q=("S516 8年分析期，预防性养护初始投入每公里15万元，中修初始投入每公里60万元，"
       "预防性养护后PCI衰减速率每年2个点，中修后每年1个点，年度可用资金上限80万元。"
       "请做全寿命周期费用比较。")
    r=solve(q,rows=rows)
    items=[x for x in r["rows"] if x["核查项"]=="封闭假设寿命费用"]
    assert len(items)==18
    assert {x["方案"] for x in items}=={"预防性养护","中修"}
    assert next(x for x in items if x["方案"]=="预防性养护" and x["分析年"]==8)["年末PCI"]==66
    assert next(x for x in items if x["方案"]=="中修" and x["分析年"]==8)["年末PCI"]==74
    assert "预防性养护初始费用15万元" in r["summary"] and "中修初始费用60万元" in r["summary"]
