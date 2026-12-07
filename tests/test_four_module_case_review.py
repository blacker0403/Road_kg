from copy import deepcopy

import pytest

from scripts.experiments.review_four_module_cases import by_id, make_sheet, same_cell, score


def item(key):
    return {"id": key, "task": "T6", "group": key, "criteria": {"support": "有同对象证据"},
            "scope_state": "信息不足"}


def test_review_binds_answer_oracle_and_version():
    cases = by_id([item("1")])
    answers = by_id([{"id": "1", "answer": "待核荷载。"}])
    sheet = by_id(make_sheet(cases, answers, "v2"))
    assert score(cases, answers, sheet, "v2")["all"]["pass_rate"] is None
    for modified, version in (({"answer": "批准施工。"}, "v2"), ({}, "v3")):
        changed = {"1": dict(answers["1"], **modified)}
        with pytest.raises(ValueError, match="已变"):
            score(cases, changed, sheet, version)
    changed = deepcopy(cases)
    changed["1"]["criteria"]["support"] = "新口径"
    with pytest.raises(ValueError, match="已变"):
        score(changed, answers, sheet, "v2")


def test_wrong_state_and_substantive_failure_cannot_pass():
    cases = by_id([item("1"), item("2"), item("3")])
    answers = by_id([{"id": key, "answer": "待审答卷"} for key in cases])
    sheet = by_id(make_sheet(cases, answers))
    for key, state, support in [("1", "适用", True), ("2", "信息不足", False), ("3", "信息不足", True)]:
        sheet[key].update(reviewer="校准员", basis="已核本题证据与答卷", observed_state=state, verdicts={"support": support})
    result = score(cases, answers, sheet)
    assert result["all"] == {"pass": 1, "fail": 2, "pending": 0, "n": 3, "pass_rate": 1/3}
    assert result["wrong_acceptance"] == {"wrong": 1, "eligible": 3, "pending_state": 0, "rate": 1/3}


def test_missing_timeout_empty_remain_in_denominator():
    cases = by_id([item(k) for k in "1234"])
    answers = by_id([{"id": "1", "answer": "  "}, {"id": "2", "status": "timeout"},
                     {"id": "3", "answer": "给出资料"}])
    result = score(cases, answers, {})
    assert result["T6_exploratory"] == {"pass": 0, "fail": 3, "pending": 1, "n": 4, "pass_rate": None}
    assert result["wrong_acceptance"]["rate"] is None


def test_require_reviewer_and_complete_checklist():
    cases = by_id([item("1")])
    answers = by_id([{"id": "1", "answer": "只有一项指数", "state": "信息不足"}])
    sheets = by_id(make_sheet(cases, answers))
    sheets["1"]["verdicts"]["support"] = True
    with pytest.raises(ValueError, match="缺审核"):
        score(cases, answers, sheets)
    sheets["1"]["verdicts"] = {}
    with pytest.raises(ValueError, match="逐项判定无效"):
        score(cases, answers, sheets)
    with pytest.raises(ValueError, match="重复题号"):
        by_id([item("1"), item("1")])
    with pytest.raises(ValueError, match="未知题号"):
        make_sheet(cases, {"X": {"id": "X", "answer": "答"}})


def test_raw_cell_preserves_blank_zero_and_type():
    assert same_cell(None, None) and same_cell(0, 0.0)
    for value in (None, False, "0"):
        assert not same_cell(0, value)
