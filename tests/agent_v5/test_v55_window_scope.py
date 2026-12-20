"""Cross-check the scope of synthetic handoff decisions from reply to export."""
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import tradeoffs
from pavement_knowledge.agent_v5.orchestration_v5_5.briefing import briefing
from pavement_knowledge.agent_v5.orchestration_v5_5.constraint_audit import audit
from pavement_knowledge.agent_v5.orchestration_v5_5.program_comparison import analyze_program
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

DATA = [dict(行号=f"摘{i}", 方向="上行", 路线="S9", 起点m=i*150, 终点m=i*150+150) for i in range(1, 5)]
WINDOW = """建议年度 | 最早开工日序 | 最迟交件日序 | 每日可用班组上限
2031 | 38 | 70 | 6
安排 | 开工日序 | 作业天数 | 每日班组数 | 复核天数 | 可覆盖摘录行数
丁 | 39 | 5 | 4 | 0 | 3
戊 | 38 | 2 | 1 | 1 | 4
己 | 64 | 6 | 5 | 4 | 4"""
SUBSET = "请比较丁和己两种方案在交件日序和班组占用上的取舍，核对次年接续。"
FOCUS = "请把己方案作为主要比较对象"


def solve(*turns, sheet=WINDOW):
    return analyze_worksheet(turns[0], DATA, instructions=sheet, followups=list(turns[1:]))


def views(r, *turns):
    evidence = r["evidence"]
    b = briefing(list(turns), {tradeoffs.SHEET:evidence}, [])
    p = analyze_program(turns[0], DATA, followups=list(turns[1:]), worksheet=r)
    t = tradeoffs.prepare(list(turns), r["rows"], evidence)
    return b.choices, p, t


@pytest.mark.parametrize("q", [SUBSET, "比较安排丁和安排己，核对次年接续。", "只核丁、己这两种安排，说明次年接续。"])
def test_focus_without_a_viable_plan_cannot_reintroduce_the_unrequested_winner(q):
    turns = [q, "所有路段均需补交，"+FOCUS]
    r = solve(*turns)
    a, b = r["rows"]
    assert [a["安排"], b["安排"]] == ["丁", "己"]
    assert a["核验"] == "覆盖不足1行" and b["核验"] == "逾期3天"
    assert b["最迟可开工日序"] == 61 and b["比较重点"] and not b["用户点选"]
    e = r["evidence"]
    assert e["focus"] == "己" and e["feasible_count"] == 0 and not e.get("selected")
    assert set(e["comparison_members"]) == {"丁","己"}
    assert [x["id"] for x in e["alternatives"]] == ["丁","己"]
    choices, p, t = views(r, *turns)
    assert t is None and "revise" in choices
    assert [x["安排"] for x in p["rows"]] == ["丁","己"]
    assert "戊" not in str([r,p,choices]) and "重点" in r["summary"]
    assert not audit(turns,tradeoffs.SHEET,r)


def test_explicit_selection_keeps_a_different_reference_and_does_not_fall_back():
    turns = [SUBSET, "以丁为基准，选安排己"]
    r = solve(*turns)
    e = r["evidence"]
    assert e["baseline"]=="丁" and e["selected"]=="己" and not e["selected_feasible"]
    assert not r["complete"] and "不自动替换" in r["summary"]
    choices, p, t = views(r,*turns)
    assert "selected" in choices and "先核丁" not in p["summary"]
    assert [row["方案"] for row in t.rows] == ["丁","己"]
    assert t.rows[0]["指定基准"] and t.rows[1]["用户点选"]
    assert t.rows[1]["余裕天数距最优"] is None
    r = solve(*turns, "己开工日序改为61")
    assert r["complete"] and r["evidence"]["selected_feasible"] and r["rows"][1]["余裕天数"] == 0


@pytest.mark.parametrize("turn", ["选戊", "请把戊方案作为主要比较对象", "以戊为基准", "仅比较丁和庚"])
def test_scope_conflicts_leave_supported_rows_visible_without_a_replacement(turn):
    r = solve(SUBSET, turn)
    assert not r["complete"] and r["rows"] and all(x["安排"] in ("丁","己") for x in r["rows"])
    choices, p, t = views(r,SUBSET,turn)
    assert "scope" in choices and t is None and "先核丁" not in p["summary"]


def test_focus_select_and_rollback_are_independent_of_window_and_coverage():
    r = solve(SUBSET, FOCUS, "选丁", "恢复全部方案", "取消点选", "撤销上次变更")
    assert len(r["rows"]) == 3 and r["evidence"]["selected"]=="丁" and r["evidence"]["focus"]=="己"
    assert r["rows"][0]["用户点选"] and r["rows"][2]["比较重点"]
    r = solve(SUBSET, FOCUS, "取消比较重点", "重新纳入戊")
    assert not r["evidence"].get("focus") and len(r["rows"])==3 and r["complete"]


def test_delivery_claim_is_a_separate_check_not_a_shift_of_the_schedule():
    r = solve(SUBSET,"工作单里己方案的交件日序算出来是74，超出了最迟交件日序70。")
    a,b=r["rows"]
    assert "陈述交件日序" not in a
    assert b["交件日序"]==73 and b["陈述交件日序"]==74 and b["陈述减复算天数"]==1
    assert b["余裕天数"]==-3 and not r["complete"] and "开工日计" in r["summary"]
    assert not audit([],tradeoffs.SHEET,r)
    b["陈述减复算天数"]=0
    assert "陈述" in audit([],tradeoffs.SHEET,r)
    equal = solve(SUBSET,"请重新算一下己方案交件日序73超出最迟日序70这个情况。")
    assert equal["rows"][-1]["陈述减复算天数"]==0 and equal["complete"]


@pytest.mark.parametrize("text", ["若选择己方案会怎样？", "不选己，能否重点比较丁？", "己方列的交件日序是70", "比较PCI和RQI", "请只看B车道"])
def test_questions_fields_and_party_names_are_not_schedule_constraints(text):
    result=solve(text)
    assert len(result["rows"])==3 and not result["evidence"].get("focus")
    assert not result["evidence"].get("selected") and not any("陈述交件日序" in x for x in result["rows"])


def test_audit_rejects_stale_views_and_unverified_coverage():
    good = solve(SUBSET, "需全覆盖", "选己")
    for where in ("rows","alternatives"):
        fake = deepcopy(good)
        other = solve("比较所有方案")
        (fake if where=="rows" else fake["evidence"])[where].append(
            (other if where=="rows" else other["evidence"])[where][1])
        assert "范围" in audit([],tradeoffs.SHEET,fake)
    fake=deepcopy(good)
    fake["evidence"]["selected_feasible"]=True
    assert "点选" in audit([],tradeoffs.SHEET,fake)
    fake=deepcopy(good)
    fake["rows"][0]["核验"]="窗口内可行"
    assert "覆盖" in audit([],tradeoffs.SHEET,fake)
