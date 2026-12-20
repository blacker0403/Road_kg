"""Scenario contracts, independent of the model and project files."""
import json

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
from pavement_knowledge.agent_v5.orchestration_v5_5.scenario_checks import analyze_scenarios


def unit(year=2027, score=90, **extra):
    return {**dict(年份=year, 行号=f"样{year}", 起点m=250, 终点m=750, 长度m=500, PCI=score, 路线="S18"), **extra}


Q = ("S18 12年分析期，薄层罩面初始投入每公里24万元，铣刨加铺约每公里46万元，"
     "铣刨加铺后PCI衰减速率每年1个点，薄层罩面后每年2个点，年度可用资金上限23万元。"
     "请比较全寿命周期费用和性能风险。")


def examine(q=Q, *updates, rows=None):
    result = analyze_scenarios(q, [unit()] if rows is None else rows, followups=list(updates))
    json.dumps(result, allow_nan=False)
    return result, [r for r in result["rows"] if r["核查项"] == "假设年度递推"]


def test_prior_years_are_not_quantities_and_order_of_decay_can_differ_from_prices():
    r, data = examine(rows=[unit(2023, 75), unit()])
    assert len(data) == 26
    a, b = [x for x in data if x["分析年"] == 12]
    assert (a["方案"], a["推演分"], a["初始费用万元"], a["简单年均万元"]) == ("薄层罩面", 66, 12, 1)
    assert (b["方案"], b["推演分"], b["初始费用万元"], b["首年余额万元"]) == ("铣刨加铺", 78, 23, 0)
    assert b["首年可承担"] is True and a["来源"] == "样2027"
    assert sum(x["当期初投万元"] for x in data) == 35
    assert "折现" in r["summary"] and "期末" in r["summary"]


def test_rebase_reprice_and_undo_do_not_change_the_observed_score():
    update = "以2023年PCI 75为基期，按每年自然衰减1个点推算到2027年，衰减速率统一改为每年1.5个点。"
    rows = [unit(2023, 75), unit()]
    r, data = examine(Q, update, "年度可用资金上限改为12万元，薄层罩面初始投入改为每公里20万元。", rows=rows)
    assert len(data) == 26 and {x["推演分"] for x in data if x["分析年"] == 0} == {71}
    assert {x["推演分"] for x in data if x["分析年"] == 12} == {53}
    assert data[0]["首年余额万元"] == 2 and data[-1]["首年可承担"] is False
    assert data[0]["同年原表分"] == 90 and "薄层罩面" in r["summary"]
    _, undone = examine(Q, update, "撤销上次修改", rows=rows)
    assert undone[0]["推演分"] == 90 and undone[0]["年衰减分"] == 2


def test_one_owner_in_runtime_and_no_trigger_from_attachment():
    q = ("S516 8年分析期，预防性养护初始投入每公里15万元，中修初始投入每公里60万元，"
         "预防性养护后PCI衰减速率每年2个点，中修后每年1个点，年度可用资金上限80万元。"
         "请做全寿命周期费用比较。")
    rows = [unit(2025, 82, 起点m=0, 终点m=1000, 长度m=1000, 路线="S516")]
    results = list(_calculate(q, [], rows, ""))
    tables = [(name, v) for name, v in results if any("初始费用万元" in z or "年末PCI" in z for z in v["rows"])]
    assert len(tables) == 1
    name, r = tables[0]
    assert name == "基准与假设对照" and len(r["rows"]) == 18
    assert [(x["方案"], x["推演分"]) for x in r["rows"] if x["分析年"] == 8] == [("预防性养护", 66), ("中修", 74)]
    assert "预防性养护初始费用15万元" in r["summary"] and "中修初始费用60万元" in r["summary"]
    assert not analyze_scenarios("请查原表。", rows, instructions=q)["applicable"]


@pytest.mark.parametrize("text", ["0年分析期", "101年分析期", "2026年分析期", "12.5年分析期"])
def test_bad_horizon_never_truncated(text):
    _, data = examine(Q.replace("12年分析期", text))
    assert not data


@pytest.mark.parametrize("length", ["", None, 0, -1, "NaN", 499, 501])
def test_unknown_length_is_never_one_kilometre(length):
    _, data = examine(rows=[unit(长度m=length)])
    assert not any(r["初始费用万元"] is not None for r in data)


def test_conflicting_unit_rates_and_invalid_observations_do_not_get_an_arbitrary_winner():
    for rows in ([unit(), unit()], [unit(PCI单位="%")], [unit(2024, 96, 长度m=400), unit()]):
        r, data = examine(rows=rows)
        assert not r["complete"] and not any(x.get("推演分") is not None and x.get("初始费用万元") is not None for x in data)
    _, data = examine(Q.replace("2个点", "2%"))
    assert not any(x["方案"] == "薄层罩面" and x["分析年"] and x["推演分"] is not None for x in data)
    _, data = examine(Q.replace("PCI衰减", "RQI衰减"))
    assert not any(x["推演分"] is not None and x["指标"] == "PCI" for x in data)


def test_rates_zero_bounded_scores_and_cap_in_yuan():
    q = Q.replace("每年2个点", "每年0个点").replace("每年1个点", "每年9个点").replace("23万元", "120000元")
    r, data = examine(q)
    assert data[0]["首年余额万元"] == 0 and data[0]["首年可承担"] is True
    assert data[-1]["推演分"] == 0 and data[12]["推演分"] == 90
    assert not data[-1]["首年可承担"] and "超限" in r["summary"]


def test_published_comparison_is_derived_from_all_rows_and_survives_replay(tmp_path):
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
    agent = Assistant(tmp_path/"engine")
    csv = ("行号,年份,路线,方向,起点m,终点m,长度m,路面,PCI,RQI\n"
           "摘1,2027,S18,上行,250,750,500,沥青,90,91\n")
    pid = agent.import_project("test.csv", csv.encode(), "试算", "m")["project_id"]
    sid = agent.create_session(pid)
    response = agent.chat(Q, session_id=sid)
    item = next(x for x in response["artifacts"] if x["title"] == "基准与假设对照")
    assert len(item["preview"]) == 8
    chart = item["trajectory"]
    assert [c["label"] for c in chart] == ["薄层罩面", "铣刨加铺"]
    assert [c["scores"][-1] for c in chart] == [66, 78]
    assert [c["balance"] for c in chart] == [11, 0]
    complete = agent.artifact(item["artifact_id"], sid)["rows"]
    for c in chart:
        assert c["scores"] == [r["推演分"] for r in complete if r["方案"] == c["label"]]
    assert agent.session(sid)["turns"][0]["result"]["artifacts"] == response["artifacts"]


def test_conflicting_or_invalid_updates_do_not_revive_old_rates_and_limits():
    for limit in ("年度预算改为-12万元", "年度预算改为20万元，年度预算改为30万元"):
        result, rows = examine(Q, limit)
        assert rows and all(r["首年可承担"] is None for r in rows)
        assert "额度为负或同轮冲突" in result["summary"] and "优先看" not in result["summary"]
    for loss in ("-2分", "3%"):
        _, rows = examine(Q, "薄层罩面后PCI年均下降改为"+loss)
        assert rows[12]["推演分"] is None and rows[-1]["推演分"] == 78
    _, rows = examine(Q, "薄层罩面初始投入改为每公里-1万元")
    assert rows[0]["初始费用万元"] is None and rows[-1]["初始费用万元"] == 23
    _, rows = examine(Q, "铣刨加铺后PCI衰减改为每年3分，铣刨加铺后PCI衰减改为每年2分")
    assert rows[-1]["推演分"] is None and rows[12]["推演分"] == 66


def test_rebase_and_horizon_conflicts_have_local_effect_and_allow_correction():
    for bad in ("分析期改为-1年", "分析期改为5年，分析期改为9年"):
        assert not examine(Q, bad)[1]
        assert len(examine(Q, bad, "分析期改为8年")[1]) == 18
    rows = [unit(2023, 82), unit()]
    bad = "基期改为2026年"
    assert not examine(Q, "以2023年PCI为基期", bad, rows=rows)[1]
    assert examine(Q, bad, "以2027年PCI为基期", rows=rows)[1][0]["基期年"] == 2027


def test_year_independent_terms_compared_once_without_losing_year_changes():
    from pavement_knowledge.agent_v5.orchestration_v5_5.changes import compare_turns
    name = "基准与假设对照"
    def receipt(*updates):
        return {name: examine(Q, *updates)[1]}
    before = receipt()
    after = receipt("年度可用资金上限改为12万元，薄层罩面初始投入改为每公里20万元。")
    diff = compare_turns(before, after)
    assert diff["evidence"]["changed"] == 8 and len(diff["rows"]) == 8
    assert all("推演年" not in r["对象"] and "方案=" in r["对象"] for r in diff["rows"])
    after = receipt("薄层罩面后PCI衰减改为每年3分")
    items = compare_turns(before, after)["rows"]
    assert sum(r["字段"]=="年衰减分" for r in items) == 1
    yearly = [r for r in items if r["字段"]=="推演分"]
    assert len(yearly) == 12 and {r["对象"].split("推演年=")[1][:4] for r in yearly} == {str(y) for y in range(2028,2040)}
