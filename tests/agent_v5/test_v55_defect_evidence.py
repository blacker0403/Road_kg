"""Local examples for event identity and comparable survey populations."""
from copy import deepcopy
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.defect_evidence import analyze_defect_evidence


def row(n, start=0, year=2030, **changes):
    return dict(行号=n, 年份=year, 路线="G1", 管理段="东段", 方向="上行", 车道="A",
                起点m=start, 终点m=start+100, PCI=92, 病害编号="E", 病害类型="横缝",
                病害位置m=start+3, 发生单元数=1, 调查单元数=5) | changes


def check(rows, question="核查病害重复记录和跨年复发"):
    before = deepcopy(rows)
    result = analyze_defect_evidence(question, rows)
    assert rows == before and len(result["rows"]) == len(rows)
    assert [r["行号"] for r in result["rows"]] == [r["行号"] for r in rows]
    json.dumps(result, allow_nan=False)
    return result["rows"]


def test_same_score_adjacent_and_repeated_assertions_preserved():
    a, b, c, d = check([row(1), row(2), row(3, 100), row(4, 100, 病害编号="")])
    assert a["同事件候选数"] == b["同事件候选数"] == 2
    assert c["相邻区间数"] == 1 and c["同事件候选数"] == 1
    assert "编号冲突" in a["核对状态"] and "病害编号" in d["待补字段"]


@pytest.mark.parametrize("changes", [dict(路线="G2"), dict(管理段="西段"), dict(方向="下行"),
                                     dict(车道="B"), dict(病害位置m=30), dict(病害类型="纵缝"),
                                     dict(项目ID="第二项目"), dict(年份=2031)])
def test_scope_is_not_inferred_from_score_or_identifier(changes):
    assert check([row(1), row(2, **changes)])[0]["同事件候选数"] == 1


def test_later_same_site_is_not_proof_of_recurrence():
    later, first = check([row(2, year=2032, 病害编号="F"), row(1)])
    assert later["上次同址年份"] == 2030 and "复发待核" in later["核对状态"]
    assert first["上次同址年份"] is None


def test_rate_requires_explicit_population_and_threshold():
    rows = [row(1, 发生单元数=0), row(2, year=2031, 调查单元数=8, **{"发生率阈值%": 12.5})]
    a, b = check(rows, "核对病害跨年发生率和阈值")
    assert a["发生率%"] == 0 and a["阈值对照"] == "阈值待核"
    assert b["发生率%"] == 12.5 and b["变化百分点"] == 12.5 and b["阈值对照"] == "等于阈值"


@pytest.mark.parametrize("v", [0, "-", -1, None, 0.5])
def test_unusable_denominator(v):
    assert check([row(1, 调查单元数=v)], "核查病害发生率")[0]["发生率%"] is None


def test_conflicting_same_year_counts_stop_delta_only():
    a, b, c = check([row(1), row(2, 发生单元数=2), row(3, year=2031)], "病害发生率")
    assert a["变化百分点"] is b["变化百分点"] is c["变化百分点"] is None
    assert c["发生率%"] == 20


def test_unrelated_tasks_are_not_claimed():
    assert not analyze_defect_evidence("核对预算重复列支", [row(1)])["applicable"]


def test_missing_identifier_preserves_site_trace_but_not_duplicate_claim():
    first, later = check([row(1, 病害编号=""), row(2, year=2031)])
    assert first["同事件候选数"] is None
    assert later["上次同址年份"] == 2030


def test_no_adjacent_year_or_comparable_rate_is_invented():
    first, later = check([row(1), row(2, year=2032, 发生单元数=2)], "跨年病害发生率")
    assert first["发生率%"] == 20 and later["发生率%"] == 40
    assert later["变化百分点"] is None
    assert "上年" in later["核对状态"]
