"""Synthetic cash flows, independent of project data, evaluation records and models."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.unit_scenarios import analyze_unit_scenarios as price


def items(result, kind="累计费用"):
    return [r for r in result["rows"] if r["核查项"] == kind]


QUOTES = ("全长500米，年度预算上限12万元，方案甲2031年施工每米210元；"
          "方案乙2033年每米270元，2031年追加3万元。")


def test_cap_change_rechecks_each_year_and_restore_does_not_keep_stale_choice():
    result = price(QUOTES, [])
    a, b = items(result)
    assert a["预算可行"] and a["费用优先"] and not b["预算可行"] and not b["费用优先"]
    assert b["较首项差额元"] == 60000 and b["一次费用差额元"] == 30000
    assert [r["年度缺口元"] for r in items(result, "年度费用")] == [0, 0, 15000]
    assert "优先方案甲" in result["summary"] and "等待" in result["summary"]
    edit = "年度预算上限从12万元调整为8万元"
    revised = price(QUOTES, [], followups=[edit])
    assert all(r["预算可行"] is False and not r["费用优先"] for r in items(revised))
    assert [r["年度缺口元"] for r in items(revised, "年度费用")] == [25000, 0, 55000]
    assert "均超限" in revised["summary"] and "分期" in revised["summary"] and "优先方案" not in revised["summary"]
    assert price(QUOTES, [], followups=[edit, "撤销上次修改"]) == result


def test_targeted_override_leaves_common_ceiling_in_force_elsewhere():
    result = price(QUOTES, [], followups=["2033年度预算改为13.5万元"])
    assert [r["年度预算元"] for r in items(result, "年度费用")] == [120000, 120000, 135000]
    a, b = items(result)
    assert b["预算可行"] is True and a["费用优先"] and not b["费用优先"]
    assert b["费用元"] == 165000  # No cross-year cap on this sum.


def test_missing_ceiling_is_not_inferred_and_cannot_clear_an_overrun():
    result = price(QUOTES.replace("年度预算上限12万元", "2033年预算13万元"), [])
    a, b = items(result)
    assert a["预算可行"] is None and b["预算可行"] is False
    assert not any(r["费用优先"] for r in (a, b))
    assert items(result, "年度费用")[0]["年度缺口元"] is None


def test_addition_in_same_year_cannot_be_omitted_from_the_deficit():
    result = price(QUOTES.replace("2031年追加", "2033年追加"), [])
    last = items(result, "年度费用")[-1]
    assert (last["追加费用元"], last["年度缺口元"], last["费用元"]) == (30000, 45000, 165000)
    assert items(result)[1]["预算可行"] is False


def test_ties_and_direction_of_choice_follow_cost_and_not_order():
    q = QUOTES.replace("12万元", "20万元").replace("270元", "150元")
    assert all(r["费用优先"] for r in items(price(q, [])))
    changed = price(q.replace("150元", "130元"), [])
    a, b = items(changed)
    assert b["费用优先"] and not a["费用优先"] and b["较首项差额元"] == -10000


def test_horizon_and_indifference_use_difference_in_charged_years_including_supplements():
    q = ("全长2公里，方案一立即实施每公里4万元；方案二到2038年每公里5万元，"
         "2036年追加6000元。日常养护年费用每公里0.5万元。比较截至2038年末的累计费用。")
    result = price(q, [])
    a, b = items(result)
    assert a["费用元"] is b["费用元"] is b["较首项差额元"] is None
    assert b["分析终年"] == 2038 and b["固定支出差额元"] == 26000
    assert b["持平计费年差"] == pytest.approx(2.6)
    assert "2.6年" in result["summary"] and "同年数" in result["summary"]
    assert "计费年数待核" in result["summary"] and not any(r["费用优先"] for r in (a, b))


def test_only_named_recurring_rate_does_not_apply_to_all_and_no_false_threshold():
    q = "全长2公里，方案甲2032年每公里6万元；方案乙2034年每公里7万元，每年日常养护1万元。"
    a, b = items(price(q, []))
    assert a["日常年费用元"] is None and b["日常年费用元"] == 10000
    assert b.get("持平计费年差") is None and b["较首项差额元"] is None


@pytest.mark.parametrize("rate", ["0", "0.3"])
def test_distinct_recurring_rates_are_kept_and_never_divided_by_zero(rate):
    q = (f"全长2公里，方案甲2032年每公里6万元，每年日常养护{rate}万元；"
         "方案乙2034年每公里7万元，每年日常养护1万元。")
    result = price(q, [])
    a, b = items(result)
    assert not b.get("持平计费年差") and a["日常年费用元"] == float(rate) * 10000
    assert "持平" in result["summary"]


@pytest.mark.parametrize("edit", ["年度预算改为待核", "年度预算改为-5万元", "年度预算改为2万元/公里"])
def test_invalid_revised_limit_never_retains_old_recommendation(edit):
    result = price(QUOTES, [], followups=[edit])
    assert result["warnings"] and not any(r.get("费用优先") for r in items(result))


def test_equal_lengths_in_distinct_directions_or_chainages_do_not_establish_same_scope():
    for left, right in [("上行", "下行"), ("K2至K3", "K4至K5")]:
        q = f"年度预算15万元，方案甲2032年{left}每米90元；方案乙2033年{right}每米100元。"
        result = price("全长1公里，" + q, [])
        assert result["warnings"] and not any(r.get("费用优先") or r.get("较首项差额元") for r in items(result))


def test_common_annual_fee_before_quotes_and_zero_explicit_rate():
    common = "全长800米，日常养护年费用每米10元。方案甲2031年每米100元；方案乙2032年每米120元。"
    a, b = items(price(common, []))
    assert a["日常年费用元"] == b["日常年费用元"] == 8000
    assert b["持平计费年差"] == 2 and b["费用元"] is None
    a, b = items(price(common.replace("每米10元", "每米0元"), []))
    assert b["较首项差额元"] == 16000 and b.get("持平计费年差") is None


def test_only_one_route_has_a_named_daily_rate_even_on_a_separate_turn():
    q = "全长800米，方案甲2031年每米100元；方案乙2032年每米120元。"
    a, b = items(price(q, [], followups=["方案甲日常养护年费用每米10元"]))
    assert a["日常年费用元"] == 8000 and b["日常年费用元"] is None
    assert a["费用元"] is b["费用元"] is None


@pytest.mark.parametrize("edit", ["方案甲单价改为待定", "方案甲追加费用待核", "方案甲单价改为9元/吨",
                                  "方案甲每米210元改为220元", "方案甲2031年单价改为每米-9元"])
def test_no_stale_eligibility_after_unresolved_change(edit):
    result = price(QUOTES, [], followups=[edit])
    assert result["warnings"] and not any(r.get("费用优先") for r in items(result))


def test_effective_price_change_retains_its_original_year_and_is_reversible():
    edit = "方案甲单价从每米210元改为每米260元"
    revised = price(QUOTES, [], followups=[edit])
    a, b = items(revised)
    assert a["实施年"] == 2031 and a["固定支出元"] == 130000 and a["预算可行"] is False
    assert b["固定支出元"] == 165000 and not b["费用优先"]
    assert price(QUOTES, [], followups=[edit, "恢复原始条件"]) == price(QUOTES, [])


def test_length_and_year_conflicts_cannot_be_hidden_by_last_mention():
    for q in [QUOTES.replace("2033年每米", "2033年全长600米每米"), QUOTES + "比较截至2032年末的累计费用。"]:
        result = price(q, [])
        assert result["warnings"] and not items(result)


def test_distinct_widths_are_not_eligible_for_price_difference_even_with_same_length():
    result = price("全长300米，方案甲宽度3米，方案乙宽度5米，方案甲20元/平方米，方案乙30元/平方米，预算10万元。", [])
    a, b = items(result, "方案对照")
    assert (a["费用元"], b["费用元"]) == (18000, 45000)
    assert b["较首项差额元"] is None and "优先" not in result["summary"]


def test_unmarked_fee_in_each_plan_is_not_treated_as_one_common_rate():
    q = ("全长800米，方案甲2031年每米100元，日常养护年费用每米4元；"
         "方案乙2032年每米120元，日常养护年费用每米5元。")
    a, b = items(price(q, []))
    assert (a["日常年费用元"], b["日常年费用元"]) == (3200, 4000)
    assert b.get("持平计费年差") is None


def test_unknown_addition_preserves_independently_booked_costs_without_stale_choice():
    result = price(QUOTES, [], followups=["方案甲2031年追加费用待核"])
    a, b = items(result)
    assert a["固定支出元"] == 105000 and a["费用元"] is a["预算可行"] is None
    assert b["费用元"] == 165000 and b["预算可行"] is False and b["较首项差额元"] is None
    assert items(result, "年度费用")[0]["余额元"] is None
    assert "优先方案" not in result["summary"]


def test_no_comparison_against_replaced_measurement_scope():
    result = price(QUOTES, [], followups=["方案甲覆盖上行，方案乙覆盖下行"])
    assert result["warnings"] and not items(result)
