from pavement_knowledge.agent_v5.orchestration_v5_5.decision_review import review_decision
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate


def row(ref="甲", year=2026, **updates):
    return dict(dict(行号=ref, 年份=year, 路线="北路", 方向="左幅", 起点m=250, 终点m=550, 长度m=300,
                     路面="沥青", PCI=78, PQI=56, RQI=82, RDI=85, PBI=78), **updates)


Q = "年度养护资金有限，各分项之间如何取舍？请给路段优先排序、先修和下个周期安排。"


def test_group_dominance_and_component_ties_are_different_comparisons():
    b = row("乙", 起点m=550, 终点m=850, PQI=52, PCI=88, RQI=91, PBI=89)
    a, b = review_decision(Q, [row(), b])["rows"]
    assert a["初筛批次"] == 1 and b["初筛批次"] == 2
    assert a["先核分项"] == "PCI、PBI" and b["先核分项"] == "RDI"
    assert a["后续候选"] == "RQI、RDI"
    assert "病害" in a["现场核对"] and "跳车" in a["现场核对"]
    assert "PQI" not in a["分项低值顺序"]


def test_blank_zero_and_single_measured_member_never_equated():
    result = review_decision("各路段不同分项之间做取舍，哪些优先安排修复？", [
        row(PCI=0, PBI=100, RDI="", RQI=110), row("乙", PCI=80, PBI="", RQI="", RDI="")])
    a, b = result["rows"]
    assert a["先核分项"] == "PCI" and a["未参与分项"] == "RQI、RDI"
    assert b["先核分项"] is None and b["后续候选"] is None


def test_comparable_decline_by_component_and_level_can_disagree():
    result = review_decision("按各分项衰减速度排序并说明资金分配优先级方案。",
                             [row("前", 2025, PCI=76, RQI=93, RDI=96), row("后")])
    a, b = result["rows"]
    assert b["最快下降分项"] == "RQI、RDI" and b["最大年降分"] == 11
    assert b["先核分项"] == "PCI、PBI" and "交叉" in b["核查顺序"]
    assert a["最快下降分项"] is None
    assert "RQI" in result["summary"] and "11" in result["summary"]


def test_mixed_units_or_nonconsecutive_years_do_not_define_a_rate():
    q = "按分项衰减速度给各段排优先级，需列出复核办法。"
    for prev in [row("旧", 2024), row("旧", 2025, 方向="右幅"), row("旧", 2025, 检测方法="另一设备")]:
        result = review_decision(q, [prev, row("新", PCI=65)])
        assert result["rows"][1]["最快下降分项"] is None
        assert "年降幅" in result["summary"]


def test_quality_summary_separates_errors_from_cross_indicator_differences():
    q = "检查分项逻辑和异常记录，复核PQI、PCI和RQI。"
    result = review_decision(q, [row("正"), row("异常", PCI=120), row("空", PCI="—")])
    x, y, z = result["rows"]
    assert x["异常原列"] is None and x["分项极差分"] == 4
    assert y["异常原列"] == "PCI" and z["异常原列"] is None
    assert y["PCI"] is None and z["判读缺项"] == "PCI"
    assert "越界" in result["summary"] and "1条" in result["summary"]


def test_workflow_calls_component_queue_without_required_technical_nouns():
    got = dict(_calculate("各路段分项之间做取舍，哪些分项优先安排修复？", [], [row()], ""))
    assert got["分段判断与复核依据"]["rows"][0]["先核分项"] == "PCI、PBI"
    assert not review_decision("只统计PCI、RQI分项均值，不作推断。", [row()])["applicable"]
