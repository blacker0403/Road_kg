"""Local planning-readiness diagnostics must keep distinct units and denominators."""
from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.project_assessment import assess
from pavement_knowledge.agent_v5.orchestration_v5_5.source_union import combine_sources


def survey(year=2025, **overrides):
    return {**dict(年份=year, 路线="合成S99", 方向="上行", 地区="北", 管理段="西段", 起点m=0,
                   终点m=100, 车道="A", 文件物理行号=2, 行号="摘2", PCI=90, 路面="沥青", 构造物="路基"),
            **overrides}


def item(result, **conditions):
    row, = [row for row in result["rows"] if all(row.get(k) == v for k, v in conditions.items())]
    return row


def test_inventory_distinguishes_zero_missing_unusable_conflict_and_prediction():
    data = [survey(2018, PCI=0, RQI=85, 交通量=0, 养护记录=""),
            survey(2019, PCI=None, RQI=0, 养护记录="修补"),
            survey(2020, PCI="未检测", RQI=1, 交通量=25, 交通量年份=2021),
            survey(2021, PCI=50, PCI单位="毫米", RQI状态="插值", RQI=85),
            survey(2022, PCI=80, 冲突字段="PCI、PQI", RQI="公式结果不可用"),
            survey(2023, PCI=77, knowledge_kind="model_prediction"),
            survey(2024, PCI=69, knowledge_kind="interpolated")]
    original = deepcopy(data)
    report = assess(data, planning=False, material_count=2)
    assert report["complete"] and report["applicable"] and data == original
    info = item(report, 核查项="资料范围")
    assert info["检测记录数"] == 5 and info["排除预测或补值数"] == 2 and info["随件数"] == 2
    assert info["检测年份"] == "2018、2019、2020、2021、2022"
    metric = item(report, 指标="PCI")
    assert metric["有效数"] == metric["零值数"] == metric["冲突数"] == 1
    assert metric["不可用数"] == metric["空白数"] == metric["缺测标记数"] == 1
    assert metric["缺测或不可用数"] == 4 and metric["有效率百分比"] == 20
    assert item(report, 指标="RQI")["有效数"] == 3
    assert item(report, 指标="PBI")["缺列数"] == 5
    assert item(report, 字段="交通量")["有值记录数"] == 2
    assert item(report, 字段="养护记录")["有值记录数"] == 1
    warnings = "".join(report["warnings"])
    assert all(s in warnings for s in ("零值", "未养护", "随件", "晚于检测年", "冲突字段"))
    assert "覆盖" in report["summary"] and "可靠性" in report["summary"]
    assert "合成S99" not in json.dumps(report["evidence"], ensure_ascii=False)
    assert all(type(v) in (int, float, str, bool, type(None)) for r in report["rows"] for v in r.values())


@pytest.mark.parametrize("key,new", [
    ("路线", "S2"), ("管理段", "东段"), ("地区", "南"), ("车道", "B"), ("方向", "下行"),
    ("车道", None), ("方向", None), ("起点m", None), ("终点m", 200), ("路面", "水泥"),
    ("构造物", "桥"), ("技术等级", "一级"), ("PCI口径", "重算"), ("评分版本", "新版"),
    ("检测方法", "人工"), ("检测机构", "甲"), ("PCI单位", "%"), ("单元编号", "B"),
    ("knowledge_kind", "model_prediction"), ("冲突字段", "PCI"), ("PCI状态", "未检测"),
])
def test_non_comparable_pairs_are_not_used(key, new):
    result = assess([survey(2024), survey(2025, **{key: new})], planning=True)
    assert result["evidence"]["comparisons"] == 0


def test_adjacent_pairs_are_counted_by_site_with_gap_duplicate_and_unrelated_conflict():
    rows = [survey(2021), survey(2022, 冲突字段="RQI"), survey(2024), survey(2025), survey(2025),
            survey(2024, 方向="下行", 车道=None, PCI=0), survey(2025, 方向="下行", 车道=None, PCI=1)]
    report = assess(reversed(rows), planning=True)
    assert report["evidence"]["comparisons"] == 2
    assert report["evidence"]["sites"] == 2
    assert item(report, 后期年份=2025)["相邻年可比PCI对数"] == 1
    assert not any(r.get("后期年份") == 2024 for r in report["rows"])
    assert item(report, 核查项="年度分向覆盖", 年份=2025, 方向="上行")["记录数"] == 2
    assert "试算" in report["summary"] and "未生成预测" in report["summary"]


def test_three_questions_yield_inventory_planning_and_direct_next_step():
    data = [survey(2031, 养护记录="", 交通量=0, 构造物=None, PSSI=None)]
    inventory = assess(data, planning=False)
    plan = assess(data, planning=True)
    again = assess(data, planning=True, followup=True)
    assert len({r["summary"] for r in (inventory, plan, again)}) == 3
    assert "未见有效" in inventory["summary"] and "PSSI" in inventory["summary"]
    assert "前期筛查" in plan["summary"] and "未生成预测" in plan["summary"]
    assert "下一步" in again["summary"] and "相邻年度" in again["summary"]
    assert "预算" in again["summary"] and "单价" in again["summary"]
    assert len(again["summary"]) < len(plan["summary"])
    assert item(plan, 字段="构造物")["有值记录数"] == 0
    assert {row["层级"].split()[0] for row in plan["rows"] if "层级" in row} >= {"L1", "L2", "L3"}


def test_cost_inputs_have_presence_only_not_imputed_totals():
    values = dict(年度预算万元=0, 措施单价=250, 养护措施="桥面处治", 宽度=3.75, 重车交通量=0,
                  交通量等级="重交通", 交通量=1800, 交通量年份=2024)
    report = assess([survey(2024, **values), survey(2025, **values)], planning=True)
    assert item(report, 字段="预算")["零值数"] == 2 and item(report, 字段="单价")["有值记录数"] == 2
    assert item(report, 字段="交通量等级")["有值记录数"] == 2
    assert "核数量和单位" in report["summary"]
    assert "重车交通量有2条零值" in "".join(report["warnings"])
    assert "250" not in report["summary"]


def test_union_accounting_counts_original_sources_once_and_suppresses_conflicted_score():
    rows, _, _ = combine_sources([(dict(source_id=f"S{i:03d}", filename="甲.xlsx", sheet_name=str(i)),
                                  [survey(PCI=value)]) for i, value in enumerate([80, 80, 40], 1)])
    result = assess(rows, planning=False)
    info = item(result, 核查项="资料范围")
    assert info["来源表数"] == 3 and info["检测记录数"] == 1
    assert item(result, 核查项="年度分向覆盖")["原件行次"] == 3
    assert item(result, 指标="PCI")["冲突数"] == 1 and not result["evidence"]["valid"]["PCI"]


@pytest.mark.parametrize("data", [[], [survey(knowledge_kind="model_prediction")]])
def test_no_observations_does_not_claim_planning_support(data):
    result = assess(data, planning=True)
    assert not result["complete"] and result["applicable"]
    assert "没有可盘点" in result["summary"]
    assert item(result, 指标="PCI")["有效率百分比"] is None
    assert result["evidence"]["matched"] == 0


@pytest.mark.parametrize("field", ["二级单位", "路段名称", "结构层类型"])
def test_management_names_and_structural_layers_are_not_silent_series_links(field):
    data = [survey(2024, **{field: "甲"}), survey(2025, **{field: "乙"})]
    assert assess(data, planning=True)["evidence"]["comparisons"] == 0


def test_patch_adjusted_pci_is_listed_separately_from_standard_pci_and_raw_readings():
    report = assess([survey(PCI=None, **{"PCI（修补）": 91, "IRI原列": 0, "结构层类型": "面层"})], planning=False)
    assert item(report, 字段="PCI（修补）")["有值记录数"] == 1
    assert item(report, 字段="结构层类型")["有值记录数"] == 1
    assert item(report, 指标="IRI原列")["零值数"] == 1
    assert "IRI" in report["summary"] and "未计入标准 PCI" in "".join(report["warnings"])
    assert report["evidence"]["valid"]["PCI"] == 0


def test_inventory_reports_partial_coverage_gaps_without_counting_missing_as_zero():
    rows=[survey(2024,PSSI=0),survey(2025,PSSI=None),survey(2026)]
    summary=assess(rows,planning=False)["summary"]
    assert "PSSI 有效1条，另2条缺测或不可用" in summary
    assert "PCI" in summary


def test_inventory_separates_route_codes_and_management_sections():
    report = assess([survey(管理段="东段"),survey(管理段="西段"),survey(2023,管理段="西段")],planning=False)
    info = report["rows"][0]
    assert info["路线数"] == 1 and info["管理段数"] == 2
    assert "1个路线编码" in report["summary"] and "2个管理段" in report["summary"]
    blank = assess([survey(管理段=None)],planning=False)
    assert "0个管理段" not in blank["summary"]
