"""Synthetic historical comparisons, never call the model or a project."""
import json
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.longitudinal import analyze_longitudinal

Q = "以2034年PCI为基准向前追溯突变，核对三年均值。"


def row(year, value, **extra):
    return dict(行号=f"来源{year}", 年份=year, 路线="S12", 管理段="甲", 方向="下行", 车道="B",
                起点m=5000, 终点m=5300, PCI=value, PCI口径="原始") | extra


def audit(rows, *turns, q=Q):
    before = deepcopy(rows)
    result = analyze_longitudinal(q, rows, followups=turns, instructions="参照年改为2099年")
    assert before == rows
    json.dumps(result, allow_nan=False)
    return result, [r for r in result["rows"] if r["核查项"] == "参照年对照"]


def test_sparse_no_implicit_threshold_or_interpolation():
    r, pairs = audit([row(2034, 79), row(2031, 85), row(2033, 78), row(2035, 65)])
    assert [(p["年份"], p["本期减参照分"]) for p in pairs] == [(2031, 6), (2033, -1)]
    assert pairs[0]["间隔年"] == 3 and pairs[0]["年均变化分"] == -2
    assert pairs[0]["参照来源"] == "来源2034"
    assert "2032" in r["summary"] and "阈值" in r["summary"] and "未插值" in r["summary"]
    assert all(p["突变候选"] is None for p in pairs)


def test_explicit_reference_threshold_and_full_calendar_window():
    q = Q + "相对参照年绝对差超过3分列作突变候选。"
    r, pairs = audit([row(2032, 81), row(2033, 77), row(2034, 74)], q=q)
    assert [p["突变候选"] for p in pairs] == [True, False]
    assert next(p for p in r["rows"] if p["核查项"] == "三年窗口")["三年均值"] == 77.3333


def test_replace_and_undo_do_not_leak_future_values():
    rows = [row(2032, 77), row(2033, 82), row(2034, 75)]
    change = "参照年改为2033年"
    assert [p["本期减参照分"] for p in audit(rows, change)[1]] == [-5]
    assert audit(rows, change, "撤销上次修改")[1] == audit(rows)[1]
    assert not audit(rows, "参照年改为2038年")[1]


@pytest.mark.parametrize("changes", [dict(方向="上行"), dict(车道="A"), dict(PCI口径="重算"),
                                     dict(管理段="乙"), dict(项目ID="other"), dict(评分版本="另版"),
                                     dict(年份="未知"), dict(起点m=5010), dict(PCI="-")])
def test_no_cross_scope_and_keep_unaffected_pair(changes):
    r, pairs = audit([row(2034, 79), row(2033, 76), row(2032, 88, **changes)])
    assert [p["年份"] for p in pairs] == [2033]
    assert r["warnings"]


def test_duplicates_block_only_the_contested_year():
    rows = [row(2034, 79), row(2033, 76), row(2032, 88), row(2032, 89)]
    assert [p["年份"] for p in audit(rows)[1]] == [2033]
    assert not audit(rows + [row(2034, 78)])[1]


def test_ambiguous_reference_and_threshold_do_not_create_decisions():
    rows = [row(2034, 79), row(2033, 76)]
    assert not audit(rows, q="以2033年为基准或以2034年为基准比较PCI")[1]
    assert audit(rows, q=Q+"相邻年份降幅超过2分判突变。")[1][0]["突变候选"] is None


def test_no_negative_or_ambiguous_reassignment():
    rows = [row(2031, 80), row(2033, 76), row(2034, 74)]
    assert audit(rows, "参照年不改为2033年")[1] == audit(rows)[1]
    assert not audit(rows, "参照年改为2033年或2031年")[1]
    assert [p["参照年"] for p in audit(rows, "改用2033年作为基准年")[1]] == [2033]


def test_generic_missing_direction_does_not_discard_another_series():
    rows = [row(2031, 80, 方向=""), row(2033, 76), row(2034, 74)]
    assert [p["年份"] for p in audit(rows)[1]] == [2033]


def test_missing_lane_in_explicit_lane_request_not_assumed():
    rows = [row(2031, 80, 车道=""), row(2034, 74, 车道="")]
    assert not audit(rows, q="只核B车道，"+Q)[1]


def test_missing_metric_does_not_block_another_metric():
    rows = [row(2032, 77, RQI="-"), row(2034, 80, RQI=85)]
    assert [p["指标"] for p in audit(rows, q="以2034年为参照年对比PCI、RQI")[1]] == ["PCI"]


def test_unselected_alternative_is_not_an_instruction():
    rows = [row(2031, 80), row(2034, 74)]
    choice = "口径一是以2034年PCI为基准追溯，口径二是三年平均。等我确认后再算。"
    assert not audit(rows, q=choice)[1]
    assert audit(rows, "以2034年PCI为基准追溯", q=choice)[1][0]["年份"] == 2031


def test_three_year_average_without_calendar_support():
    r, pairs = audit([row(2031, 80), row(2034, 74)], q="参照年为2034年，向前追溯PCI，比较三年平均")
    assert pairs and "2032" in r["summary"] and "2033" in r["summary"]
