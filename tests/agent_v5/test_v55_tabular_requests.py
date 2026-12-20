"""Independent synthetic inspections, no project data."""
from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table


def sample(n, start=8000, end=8200, year=2030, **changes):
    return dict(行号=str(n), 年份=year, 路线="S77", 方向="上行", 车道="B", 路面="沥青",
                起点m=start, 终点m=end, 长度m=end-start, PCI=74, RQI=83.12) | changes


def report(q, rows):
    before = deepcopy(rows)
    result = analyze_table(q, rows)
    assert rows == before
    json.dumps(result, allow_nan=False)
    return result


def of_type(result, kind):
    return [r for r in result["rows"] if r["类型"] == kind]


def test_one_site_records_mean_excludes_missing_and_keeps_zero_and_annual_values():
    result = report("求该路段PCI平均值，并列出RQI缺测的桩号。",
                    [sample(1, PCI=0), sample(2, year=2031, PCI="-"), sample(3, year=2032, RQI=None)])
    overall, = of_type(result, "同址跨年统计")
    assert (overall["PCI均值"], overall["PCI有效数"], overall["PCI缺测数"]) == (37, 2, 1)
    assert "RQI均值" not in overall
    assert len(of_type(result, "分组统计")) == 3
    assert "RQI缺测1条" in result["summary"] and "8200" in result["summary"]


@pytest.mark.parametrize("changes", [dict(PCI口径="重算"), dict(车道="C"), dict(方向="下行"),
                                     dict(路面="水泥"), dict(起点m=8020), dict(PCI单位="其他")])
def test_no_mixed_scope_or_basis(changes):
    result = report("该路段跨年PCI整体均值", [sample(1), sample(2, year=2031, **changes)])
    assert not of_type(result, "同址跨年统计") and result["warnings"]


def test_annual_only_or_missing_population():
    rows = [sample(1), sample(2, year=2031)]
    assert not of_type(report("逐年分别算该路段PCI均值", rows), "同址跨年统计")
    r = report("逐年分别计算PCI均值，另给跨年整体均值", rows)
    assert of_type(r, "同址跨年统计")[0]["PCI有效数"] == 2


def test_distances_preserve_null_and_do_not_claim_deductions():
    result = report("按各指标满分90分对照PCI、RQI的扣分差额", [sample(1), sample(2, RQI="-")])
    a, b = of_type(result, "逐行核查")
    assert a["PCI距满分"] == 16 and a["RQI距满分"] == 6.88
    assert b["RQI距满分"] is None and b["满分基准"] == 90
    assert "不能反推" in result["summary"]


def test_coverage_clipped_union_by_lane_preserves_sources():
    rows = [sample(1, 7950, 8100), sample(2, 8050, 8130), sample(3, 8170, 8300),
            sample(4, 8000, 8200, 车道="C")]
    result = report("核查计划覆盖范围K8+000至K8+200，逐段核实覆盖缺口", rows)
    by_lane = {r["车道"]: r for r in of_type(result, "计划覆盖核对")}
    assert by_lane["B"]["覆盖并集m"] == 160 and by_lane["C"]["覆盖并集m"] == 200
    gap, = of_type(result, "计划覆盖缺口")
    assert (gap["起点m"], gap["终点m"]) == (8130, 8170)
    assert len(of_type(result, "逐行核查")) == 4
    assert of_type(result, "逐行核查")[0]["起点m"] == 7950


def test_description_of_values_is_not_annual_only_instruction():
    q = "两年RQI分别为80和90，请算该路段RQI平均值。"
    result = report(q, [sample(1, RQI=80), sample(2, year=2032, RQI=90)])
    assert of_type(result, "同址跨年统计")[0]["RQI均值"] == 85


def test_one_indicator_baseline_does_not_spread_to_other_indicators():
    result = report("逐行核对PCI、RQI，仅PCI满分90分，求距满分差额。", [sample(1)])
    item = of_type(result, "逐行核查")[0]
    assert item["PCI距满分"] == 16 and "RQI距满分" not in item


def test_plan_separate_directions_and_outer_gaps():
    result = report("计划从K8+000到K8+200，核查检测记录是否覆盖。",
                    [sample(1, 8020, 8100), sample(2, 8100, 8200, 方向="下行")])
    assert sorted(r["长度m"] for r in of_type(result, "计划覆盖缺口")) == [20, 100, 100]
