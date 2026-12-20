"""Synthetic amendments to independent contract and construction conditions."""
from pavement_knowledge.agent_v5.orchestration_v5_5.evidence_review import review_records
from pavement_knowledge.agent_v5.orchestration_v5_5.operation_windows import analyze_operations
from pavement_knowledge.agent_v5.orchestration_v5_5.review_boundaries import scenario_review


def payment(*updates):
    return review_records("以PCI为计量唯一依据，新增抗滑指标SRI作为附加条件。",
                          [{"PCI": 80, "SRI": 91}], followups=updates)["summary"]


def test_scope_and_extra_are_independently_replayable():
    expand = "排他约定涵盖SRI和PCI。"
    change = "附加条件改为RQI。"
    assert "SRI不在" in payment()
    assert "SRI已在" in payment(expand)
    assert "RQI不在" in payment(expand, change)
    assert payment(expand, change, "撤回上次修改") == payment(expand)
    assert payment(expand, "撤回附加条件", "撤销上次变更") == payment(expand)
    assert "附加条件已撤回" in payment(expand, "取消附加条件")
    assert "排他约定已撤回" in payment(expand, "撤销排他约定")
    assert "新增项未明确" in payment("附加条件改为RQI或PBI")


def plan(question, *updates):
    report = analyze_operations(question, [], followups=updates)
    return {r["前置关系"] for r in report["rows"] if r["核查项"] == "协同施工"}


def test_before_after_pair_replacement_and_withdrawal():
    q = "工序要求排水施工必须在路面铺筑前完成，比较共用窗口。"
    swapped = "排水施工需在铺筑后完成"
    assert plan(q) == {"排水→铺筑"}
    assert plan(q, swapped) == {"铺筑→排水"}
    assert plan(q, swapped, "撤回上次调整") == plan(q)
    assert plan(q, "取消前置关系") == {"未指定"}
    assert plan("排水是否在路面铺筑前完成？比较工序。") == {"未指定"}


def test_contract_boundaries_do_not_reassert_inactive_order():
    q = "合同工序护栏安装须在加铺前完成，比较共用窗口。"
    update = "调整为先加铺再安装护栏"
    assert plan(q, update) == {"加铺→护栏"}
    _, notes = scenario_review(q+"\n"+update, [{"起点m": 10, "终点m": 20}], "")
    assert "先换护栏" not in "".join(notes)
    conflict = q + "加铺先于护栏。"
    assert not plan(conflict)
    assert plan(conflict, update) == {"加铺→护栏"}
    assert plan(q, "撤回前置关系", "撤销上次变更") == plan(q)
