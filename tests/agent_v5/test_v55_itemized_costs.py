"""Synthetic quotes only. Recompute independently of the cost tool."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.unit_scenarios import analyze_unit_scenarios

QUOTE = ("统一面积1250㎡。薄层假设单价：清扫2.4元/m²、摊铺3cm厚13.6元/㎡，合计16元/㎡，总价2万元。"
         "碎石单价：清扫2元/㎡、撒布10元/㎡，合计12元/㎡。请列分项合价与差额。")


def compare(text=QUOTE, *turns):
    result = analyze_unit_scenarios(text, [], followups=turns, instructions="碎石撒布改为800元/㎡")
    assert result["complete"], result["summary"]
    details = [r for r in result["rows"] if r["核查项"] == "分项合价"]
    assert len(details) == 4
    return [r["费用元"] for r in details], [r["较首项差额元"] for r in result["rows"] if r["核查项"] == "方案对照"]


def test_components_are_not_alternatives_or_extra_charges():
    assert compare() == ([3000, 17000, 2500, 12500], [0, -5000])


def test_reprice_one_component_and_recompute_stale_totals():
    turn = "薄层清扫单价调整为4元/㎡"
    assert compare(QUOTE, turn) == ([5000, 17000, 2500, 12500], [0, -7000])
    assert compare(QUOTE, turn, "撤销上次修改") == compare()
    assert compare(QUOTE, "统一面积改为500㎡")[1] == [0, -2000]


@pytest.mark.parametrize("bad", [
    QUOTE.replace("16元", "17元"), QUOTE.replace("2万元", "2元"),
    QUOTE.replace("统一面积", "薄层面积"), QUOTE.replace("10元/㎡", "10元/米"),
    QUOTE.replace("统一面积", "碎石面积900㎡，薄层面积"),
    QUOTE.replace("10元/㎡", "-10元/㎡"), QUOTE.replace("2元/㎡、", "2元、"),
    QUOTE+"\n清扫改为3元/㎡", QUOTE+"\n碎石面积改为600㎡",
    QUOTE+"\n碎石撒布改为9元/㎡，合计14元/㎡",
])
def test_no_comparison_on_conflicting_inputs(bad):
    result = analyze_unit_scenarios(bad, [])
    assert result["warnings"] and not result["complete"] and not result["rows"]


@pytest.mark.parametrize("prefix", ["K1+000至K1+100，宽度10米，", "K1至K2，K3至K4，", "计量比例为50%，"])
def test_scope_conflicts_are_not_ignored(prefix):
    result = analyze_unit_scenarios(prefix + QUOTE, [])
    assert result["warnings"] and not result["rows"]


def test_matching_geometry_two_explicit_areas_and_currency_conversion():
    q = QUOTE.replace("统一面积1250㎡", "K3+000至K3+250，单向宽5米，薄层面积1250㎡，碎石同样1250㎡")
    assert compare(q.replace("10元/㎡", "0.001万元/㎡")) == compare()
