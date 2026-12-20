import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.scenario_checks import analyze_scenarios


SURVEY = "专项调查费用约6万元，工期3天"
REPAIR = "周期性中修费用48万元、工期12天，假设使用寿命8年"
QUESTION = f"比较反复病害的处理。假设{SURVEY}；{REPAIR}。"


def choice(question=QUESTION, followups=(), rows=()):
    result = analyze_scenarios(question, rows, followups=followups)
    row, = [r for r in result["rows"] if r["核查项"] == "调查与中修取舍"]
    return row, result["summary"]


@pytest.mark.parametrize("order", [(SURVEY, REPAIR), (REPAIR, SURVEY)])
def test_conditional_threshold_not_observed_probability(order):
    row, summary = choice("假设" + "；".join(order))
    assert row["盈亏平衡比例%"] == 12.5
    assert row["中修年均万元"] == 6
    assert row["调查后仍中修万元"] == 54 and row["串行工期天"] == 15
    assert all(s in summary for s in ("风险中性", "延误", "病因", "不折现", "不能延寿", "已确认"))


def test_replay_by_role_and_currency():
    edits = ["中修费用改为300000元，工期改为9天", "调查费用调整为0元"]
    row, _ = choice(followups=edits)
    assert row["盈亏平衡比例%"] == 0 and row["串行工期天"] == 12
    row, _ = choice(followups=edits + ["撤销上次修改"])
    assert row["盈亏平衡比例%"] == 20 and row["中修年均万元"] == 3.75


@pytest.mark.parametrize("edit", ["中修费用55万元", "中修费用改为5万元/公里",
                                  "中修费用改为3至6万元", "中修费用改为-2万元", "中修费用改为20"])
def test_unusable_cost_preserves_schedule_only(edit):
    row, _ = choice(followups=[edit])
    assert row["盈亏平衡比例%"] is None and row["中修年均万元"] is None
    assert row["串行工期天"] == 15


def test_no_life_from_unrelated_year_and_no_schedule_from_missing_days():
    row, summary = choice("专项调查费用7万元；中修费用5万元，资料覆盖6年。")
    assert row["盈亏平衡比例%"] == 140 and "无法回本" in summary
    assert row["串行工期天"] is None and row["中修年均万元"] is None


def test_repeat_observations_are_evidence_not_proof_of_recurrence():
    rows = [dict(路线="样线", 方向="上行", 起点m=0, 终点m=200, 横缝=1, 年份=y, 行号=f"测{y}")
            for y in (2031, 2033)]
    _, summary = choice(rows=rows)
    assert "测2031" in summary and "测2033" in summary and "修后复发" in summary
    rows[1]["方向"] = "下行"
    assert "测2031" not in choice(rows=rows)[1]


def test_unrelated_pair_keeps_existing_comparison():
    result = analyze_scenarios("调查资料另附。罩面费用7万元，工期3天；中修费用9万元，工期6天。", [])
    assert "第二项减第一项费用2万元" in result["summary"]


def test_zero_repair_and_zero_life_are_separate_denominators():
    row, _ = choice(followups=["中修费用改为0元"])
    assert row["盈亏平衡比例%"] is None and row["中修年均万元"] == 0
    row, _ = choice(followups=["中修寿命改为0年"])
    assert row["盈亏平衡比例%"] == 12.5 and row["中修年均万元"] is None


def test_missing_quote_keeps_duration_and_does_not_assume_survey_life():
    row, _ = choice("专项调查，工期3天，预期寿命6年；中修，费用8万元，工期4天。")
    assert row["盈亏平衡比例%"] is None and row["串行工期天"] == 7
    assert row["中修年均万元"] is None


def test_unclear_revision_cannot_reuse_old_quote():
    row, _ = choice(followups=["费用改为7万元"])
    assert row["盈亏平衡比例%"] is None


@pytest.mark.parametrize("separator",["，","；","。"])
def test_revisions_in_one_turn_must_agree_but_a_later_correction_can_resolve_them(separator):
    edit="调查费用改为2万元"+separator+"调查费用改为3万元"
    row, _ = choice(followups=[edit])
    assert row["盈亏平衡比例%"] is None and row["串行工期天"]==15
    resolved, _ = choice(followups=[edit,"调查费用更正为3万元"])
    assert resolved["盈亏平衡比例%"]==6.25
    reverted, _ = choice(followups=[edit,"调查费用更正为3万元","撤销上次变更"])
    assert reverted==row


def test_repeat_requires_matching_basis_and_independent_rows():
    rows = [dict(路线="样线", 方向="上行", 起点m=0, 终点m=200, 横缝=1, 年份=y, 行号=f"测{y}")
            for y in (2031, 2033)]
    for override in (dict(横缝单位="米"), dict(knowledge_kind="model_prediction"), dict(横缝=0)):
        assert "测2031" not in choice(rows=[rows[0], {**rows[1], **override}])[1]
    assert "测2031" not in choice(rows=rows + [rows[0]])[1]


def test_explicit_life_extension_and_cost_differences():
    row, _ = choice(f"{SURVEY}；中修费用18万元，工期7天，预计可延长使用寿命3年。")
    assert row["中修年均万元"] == 6
    assert row["中修减调查万元"] == 12 and row["中修减调查天"] == 4
