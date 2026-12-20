"""Scope, choice and objective are separate for each active comparison."""
from copy import deepcopy

import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5 import tradeoffs
from pavement_knowledge.agent_v5.orchestration_v5_5.briefing import briefing
from pavement_knowledge.agent_v5.orchestration_v5_5.constraint_audit import audit
from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

PLAN = """资金口径 | 万元，不可结转
年度 | 2036 | 2037
新增额度 | 30 | 24
方案 | 首年支出 | 第二年支出 | 预计覆盖行数 | 占用天数
乙 | 21 | 24 | 2 | 6
丙 | 9 | 9 | 3 | 2
丁 | 15 | 33 | 3 | 9"""
OFFERS = """各方案互斥。经费(万元)上限为 60。
代号 | 候选工作 | 对应记录 | 资源·经费(万元) | 效果·服务(组) | 负担·劳力占用(人日)
乙 | 现场 | 摘1 | 30 | 40 | 7
丙 | 复测 | 摘2 | 60 | 50 | 9
丁 | 校准 | 摘3 | 14 | 11 | 6
戊 | 补录 | 摘3 | 30 | 10 | 8"""
ROWS = [dict(行号=f"摘{i}", 起点m=i*250, 终点m=i*250+250) for i in range(1, 4)]


def solve(sheet, original, *later):
    return analyze_worksheet(original, ROWS, instructions=sheet, followups=list(later))


@pytest.mark.parametrize("request_text", [
    "工作单给了乙丁两套跨年投资方案，比较年度投资和覆盖。",
    "只在乙和丁两个方案之间比选。", "比较方案乙与方案丁的投入。", "仅核乙、丁。",
])
def test_named_comparison_is_shared_by_views_even_when_an_unrequested_plan_wins(request_text):
    result = solve(PLAN, request_text, "选丁，覆盖优先。")
    rows, data = result["rows"], result["evidence"]
    assert {r["方案"] for r in rows} == {"乙", "丁"}
    assert {r["id"] for r in data["alternatives"]} == {"乙", "丁"}
    assert data["selected"] == "丁" and data["selected_feasible"] is False
    assert data["baseline"] is None and not result["complete"]
    assert "未自动替换" in result["summary"] and "缺口9万元" in result["summary"]
    comparison = tradeoffs.prepare([request_text, "选丁"], rows, data)
    assert {r["方案"] for r in comparison.rows} == {"乙", "丁"}
    choices = briefing([request_text, "选丁"], {tradeoffs.SHEET: data}, []).choices
    assert "selected" in choices and not any(k.startswith("criterion") for k in choices)


def test_selection_does_not_implicitly_change_scope_and_does_not_imply_approval():
    result = solve(PLAN, "比较所有方案", "选丁", "丁第二年支出调整为12万元")
    assert len(result["rows"]) == 6
    assert result["evidence"]["selected_feasible"] is True
    assert [r["用户点选"] for r in result["rows"]] == [False]*4+[True]*2
    assert "缺口" not in result["summary"]
    assert solve(PLAN, "比较所有方案", "选丁", "改选乙", "撤销上次变更")["evidence"]["selected"] == "丁"


def test_explicit_selection_outside_subset_is_reported_instead_of_silent_substitution():
    r = solve(PLAN, "仅比较乙与丁", "选丙")
    assert {x["方案"] for x in r["rows"]} == {"乙", "丁"}
    assert "点选丙" in r["summary"] and "范围外" in r["summary"]
    assert not r["complete"] and r["evidence"]["selection_conflict"]
    assert not any(k.startswith("criterion") for k in briefing(["比较"], {tradeoffs.SHEET:r["evidence"]}, []).choices)


def test_restore_subset_and_undo_are_distinct_from_exclusions_and_baselines():
    q = "比较乙、丁两个方案的各年支出"
    assert len(solve(PLAN, q, "重新纳入丙")["rows"]) == 6
    assert len(solve(PLAN, q, "恢复全部方案", "撤销上次变更")["rows"]) == 4
    assert len(solve(PLAN, q, "只比较丙和丁", "排除丁")["rows"]) == 2
    assert len(solve(PLAN, q, "恢复全部方案")["rows"]) == 6
    r = solve(PLAN, q, "以乙为基准", "选丁")
    assert r["evidence"]["baseline"] == "乙" and r["evidence"]["selected"] == "丁"


@pytest.mark.parametrize("text", ["乙和丁被举作例子，比较全部方案", "甲方和乙方的合同", "若选择丁方案会怎样？", "我不选丁方案", "选择乙还是丁？", "比较PCI和RQI"])
def test_mentions_are_not_assignments(text):
    result = solve(OFFERS, text)
    assert len(result["rows"]) == 4 and result["evidence"]["selected"] is None


def test_outside_ids_do_not_enlarge_the_declared_set():
    r = solve(PLAN, "只比较乙和戊")
    assert {x["方案"] for x in r["rows"]} == {"乙"}
    assert "戊" in r["summary"] and not r["complete"]
    assert not solve(PLAN, "仅比较庚、壬")["rows"]


def test_options_narrow_before_pairs_and_do_not_reintroduce_excluded_work():
    r = solve(OFFERS.replace("各方案互斥", "可选一个或两个"), "只比较乙和丁两项", "选乙+丁")
    assert {x["组合"] for x in r["rows"]} == {"乙", "丁", "乙+丁"}
    assert r["evidence"]["selected"] == "乙+丁"
    assert r["evidence"]["selected_feasible"]


@pytest.mark.parametrize("goal", ["优先给预算多留余量", "接任人更在意能不能多留点经费余量", "按资金结余从高到低排序", "预算余额最大化"])
def test_rank_all_feasible_by_room_not_just_the_pareto_frontier(goal):
    result = solve(OFFERS, "效果优先", goal)
    assert result["evidence"]["objective"] == "resource"
    assert result["evidence"]["preferred"] == ["丁"]
    assert [r["目标位次"] for r in result["rows"]] == [2, 4, 1, 2]
    assert "余量" in result["summary"] and "46万元" in result["summary"]
    assert not audit(["效果优先", goal], tradeoffs.SHEET, result)


def test_an_unknown_financial_axis_never_ranks_time_as_money():
    offers = OFFERS.replace("经费(万元)", "可用时间(小时)")
    r = solve(offers, "经费余量最大化")
    assert r["evidence"]["objective_status"] == "unmeasured"
    assert not r["evidence"]["preferred"] and not r["complete"]


def test_rank_after_amendments_and_detect_malformed_or_leaked_results():
    r = solve(OFFERS, "只比较乙、丙和丁", "按经费余量从高到低排序", "经费上限改为35万元")
    assert [x["目标位次"] for x in r["rows"]] == [2, None, 1]
    assert not audit([], tradeoffs.SHEET, r)
    changed = deepcopy(r)
    changed["rows"][0]["目标位次"] = 1
    assert "位次" in audit([], tradeoffs.SHEET, changed)
    r["rows"].append(solve(OFFERS, "比较所有方案")["rows"][-1])
    assert "范围" in audit([], tradeoffs.SHEET, r)

def test_missing_scope_exclusion_and_choice_do_not_create_alternate_recommendations():
    r = solve(PLAN, "比较乙、丙、丁三套方案", "排除丁")
    assert r["complete"] and {row["方案"] for row in r["rows"]} == {"乙", "丙"}
    r = solve(OFFERS, "只比较乙和丁", "选丙")
    assert r["evidence"].get("selection_conflict") and "优先复核" not in r["summary"]
    assert "可复核丁" not in r["summary"]


def test_complete_ids_only_and_inverse_order_of_eligible_pairs():
    r = solve(OFFERS.replace("各方案互斥", "可选一个或两个"), "只比较乙和丁", "选丁+乙")
    assert r["evidence"]["selected"] == "乙+丁"
    r = solve(OFFERS, "仅看A车道与B车道的工作，比较PCI差异")
    assert len(r["rows"]) == 4
    assert len(solve(PLAN, "比较乙和丁", "只看2037年的各方案")["rows"]) == 4


def test_explicit_objective_not_overridden_by_prior_mention():
    r = solve(OFFERS, "效果优先", "不再优先保留资金余量")
    assert r["evidence"]["preferred"] == ["丙"]
    r = solve(OFFERS, "优先多留经费余量", "效果优先")
    assert r["evidence"]["preferred"] == ["丙"]
    assert not audit(["优先多留经费余量", "效果优先"], tradeoffs.SHEET, r)
    assert audit(["效果优先"],tradeoffs.SHEET,solve(OFFERS,"按经费余量从高到低排序"))


@pytest.mark.parametrize("q", [
    "只看K1+100至K2+300","只看G80和S15","仅核A1与B2","比如比较乙丁两套方案",
    "不只看乙", "仅查看乙方的验收单", "比较PCI和RQI", "只看B2标段", "不局限于乙丁两套方案",
])
def test_route_markers_and_illustrations_do_not_set_option_scope(q):
    from pavement_knowledge.agent_v5.orchestration_v5_5.comparison_scope import comparison
    assert comparison(q).members is None


@pytest.mark.parametrize("q", ["请在乙、丁之间选出一个", "从方案乙和方案丁中选择", "比较乙丁两种方案","只在乙与丁中选"])
def test_between_explicit_alternatives(q):
    assert {r["方案"] for r in solve(PLAN,q)["rows"]}=={"乙","丁"}


def test_reserve_is_an_audited_objective_even_when_the_receipt_claims_another_goal():
    wrong = solve(OFFERS,"效果优先")
    assert audit(["效果优先","优先给预算多留余量"],tradeoffs.SHEET,wrong)
    assert not audit(["经费余量最大化"],tradeoffs.SHEET,solve(OFFERS,"经费余量最大化"))


def test_uninterrupted_candidate_text_is_not_recognized_as_a_list():
    from pavement_knowledge.agent_v5.orchestration_v5_5.comparison_scope import comparison
    assert comparison("仅看"+"A"*11000).members is None
