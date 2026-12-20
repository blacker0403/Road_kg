"""Synthetic checks for distinct measurement definitions at a shared physical site."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def obs(label, **changes):
    return dict(dict(年份=2031, 路线="甲线", 方向="上行", 车道="A", 行号=label, 起点m=0, 终点m=100,
                     长度m=100, PCI=90, RQI=90, PCI单位="分", RQI单位="分"), **changes)


@pytest.mark.parametrize("key,first,second", [
    ("PCI单位", "分", "%"), ("RQI口径", "甲", "乙"), ("检测方法", "方法一", "方法二"),
    ("评分版本", "v1", "v2"), ("口径", "原始", "重算"), ("RQI检测方法", "车测", "复测"),
])
def test_ledger_preserves_source_bases_without_duplicate_coverage(key, first, second):
    rows = [obs("A", **{key:first}), obs("B", **{key:second}),
            obs("C", 起点m=50, 终点m=150)]
    result = analyze_table("按桩号统一编号，整理段落台账并核对重叠", rows)
    a, b = result["rows"]
    assert a["原记录数"] == 2 and a["行号"] == "A、B"
    assert a["新增覆盖m"] + b["新增覆盖m"] == 150
    assert key in a["冲突列"] and a[key] == f"A={first}、B={second}"
    assert not result["complete"]


def test_ledger_does_not_fill_missing_basis_from_neighbor():
    result = analyze_table("统一编号，列段落台账", [obs("A", RQI口径="旧"), obs("B")])
    assert result["rows"][0]["RQI口径"] == "A=旧、B=未提供"


@pytest.mark.parametrize("key", ["RQI口径", "检测方法", "评分版本", "口径"])
def test_group_comparison_and_duplicate_review_use_same_basis(key):
    rows = [obs("A", **{key:"甲"}), obs("B", RQI=80, **{key:"乙"})]
    result = analyze_table("按记录等权计算RQI均值", rows)
    assert sorted((r[key], r["RQI均值"]) for r in result["rows"]) == [("乙",80), ("甲",90)]
    assert "RQI" not in result["evidence"]["metrics"]
    same = analyze_table("核对重复记录，逐行列出RQI", [rows[0], dict(rows[1], RQI=90)])
    assert all(key in row["核查"] for row in same["rows"])
    later = analyze_table("列出RQI跨年变化、累计劣化和退化速率", [rows[0], dict(rows[1], 年份=2032)])
    last = later["rows"][-1]
    assert key in last["属性变更"] and "RQI变化" not in last and "RQI累计劣化" not in last
    assert "RQI" not in later["evidence"].get("trend", {})


def test_metric_specific_definition_does_not_block_another_metric():
    rows = [obs("A", RQI口径="甲"), obs("B", 年份=2032, RQI口径="乙", RQI=80, PCI=85)]
    result = analyze_table("逐年列出PCI与RQI变化", rows)
    last = result["rows"][-1]
    assert last["PCI变化"] == -5 and "RQI变化" not in last
    assert set(result["evidence"]["metrics"]) == {"PCI"}


def test_ledger_retains_all_source_row_numbers_without_treating_them_as_conflicts():
    rows = [obs("A", 原表行号=3, 文件物理行号=8), obs("B", 原表行号=5, 文件物理行号=10)]
    item, = analyze_table("统一编号列段落台账", rows)["rows"]
    assert item["原表行号"] == "3、5" and item["文件物理行号"] == "8、10"
    assert "冲突列" not in item and item["新增覆盖m"] == 100


def test_revision_change_prevents_pci_delta_even_when_score_is_available():
    rows = [obs("A", 评分版本="甲"), obs("B", 年份=2032, 评分版本="乙", PCI=80)]
    result = analyze_table("逐年列出PCI变化和累计劣化", rows)
    last = result["rows"][-1]
    assert "PCI变化" not in last and "PCI累计劣化" not in last and "评分版本甲→乙" in last["属性变更"]


def test_adjacent_and_cross_year_means_respect_metric_specific_basis():
    rows = [obs("A", RQI口径="实测"), obs("B", RQI口径="重算", RQI=80, PCI=86)]
    adjacent = analyze_table("列出PCI和RQI相邻差值", [rows[0], dict(rows[1], 起点m=100, 终点m=200)])
    assert adjacent["rows"][1]["PCI相邻差"] == -4 and adjacent["rows"][1]["RQI相邻差"] is None
    years = [rows[0], dict(rows[1], 年份=2032)]
    result = analyze_table("计算同址跨年PCI和RQI整体均值", years)
    overall, = [r for r in result["rows"] if r["类型"] == "同址跨年统计"]
    assert "RQI均值" not in overall and overall["PCI均值"] == 88
    mapping = analyze_table("按桩号对照PCI和RQI跨年变化", years)
    pair, = [r for r in mapping["rows"] if r["类型"] == "桩号对照"]
    assert pair["前期RQI口径"] == "实测" and pair["后期RQI口径"] == "重算"
    assert pair["PCI变化"] == -4 and "RQI变化" not in pair
