"""Synthetic work zones. All edits must be local to the labelled quantity."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.worksheet import analyze_worksheet

ROWS = [dict(行号=f"摘{i}", 起点m=i*200, 终点m=(i+1)*200, 年份=2032, PCI=90) for i in (21, 22)]
PERIOD = "摘21、摘22每段连续封闭工期均为4天，可用施工窗口共10天。"
RATES = "PCI年降幅分别为3.65分和7.3分。"
FLOW = "摘21日均交通量为100辆，摘22为300辆。"
COST = "摘21绕行增加成本假设每天1万元、摘22绕行增加成本假设每天3万元。"
BASE = PERIOD + RATES + FLOW + COST


def run(*changes, question=BASE):
    return analyze_worksheet(question, ROWS, followups=list(changes))


def test_partial_revisions_in_a_single_turn_and_undo():
    change = "摘22日均交通量改为0辆/日，PCI年降幅调整为0分，绕行成本改为每天5000元。"
    a, b = run(change)["rows"]
    assert (a["后段暴露车次"], a["后段年降幅分"], a["绕行成本万元"]) == (0, 0, 6)
    assert (b["后段暴露车次"], b["后段年降幅分"]) == (400, 3.65)
    assert run(change, "撤销上次调整")["rows"] == run()["rows"]


def test_parallel_declarations_follow_local_order():
    q = (PERIOD + "摘22、摘21的PCI年降幅分别为8分，2分。摘21、摘22日均交通量分别为0辆、35辆。"
         "摘22绕行增加成本每天4万元，摘21为每天0元。")
    a, b = run(question=q)["rows"]
    assert (a["顺序"], a["后段年降幅分"], a["作业期暴露车次"], a["绕行成本万元"]) == ("摘21→摘22", 8, 140, 16)
    assert b["后段年降幅分"] == 2


@pytest.mark.parametrize("bad", ["摘22年降幅改为4分/月", "摘22年降幅改为3分，摘22年降幅改为5分",
                                  "摘22年降幅改为-2分", "摘22年降幅改为未知"])
def test_invalid_rate_replaces_only_its_own_slot(bad):
    report = run(bad)
    a, b = report["rows"]
    assert a.get("后段年降幅分") is None and a["后段开工前PCI试算"] is None
    assert b["后段年降幅分"] == 3.65 and a["绕行成本万元"] == 16
    assert "先做，其假设" not in report["summary"]


@pytest.mark.parametrize("bad", ["摘21绕行成本调整为每天2万元/公里", "摘21绕行成本改为每小时1万元",
                                  "摘21绕行成本每天1万元，摘21绕行成本每天2万元", "摘21绕行成本改为未知"])
def test_unresolved_cost_does_not_erase_wait_and_traffic(bad):
    a, b = run(bad)["rows"]
    assert a["绕行成本万元"] is None and a["作业期暴露车次"] == 1600
    assert b["后段年降幅分"] == 3.65
    assert run(bad, "摘21绕行成本改为0元/天")["rows"][0]["绕行成本万元"] == 12


def test_other_index_does_not_change_pci_or_exposure():
    assert run("摘22路段RQI年降幅改为12分，停车位为250辆。")["rows"] == run()["rows"]


def test_only_one_cost_and_invalid_flow_keep_other_quantities():
    q = PERIOD + RATES + FLOW + "摘21绕行成本每天1万元。"
    a, b = run("摘21日均交通量改为30辆，摘21日均交通量改为50辆。", question=q)["rows"]
    assert a["绕行成本万元"] is None and a.get("作业期暴露车次") is None
    assert b["前段暴露车次"] == 1200 and b["后段年降幅分"] == 3.65


@pytest.mark.parametrize("change", ["每段工期改为3天，每段工期改为5天", "施工窗口改为12天/周", "每段工期改为2"])
def test_no_stale_or_ambiguous_duration(change):
    report = run(change)
    assert not report["rows"] and report["warnings"]


def test_ambiguous_single_edit_does_not_bind_to_the_previous_turn():
    a, b = run("日均交通量调整为500辆。")["rows"]
    assert a.get("作业期暴露车次") is None and b.get("作业期暴露车次") is None
    assert a["绕行成本万元"] == 16


def test_parallel_revisions_allow_spaces_and_reversed_labels():
    a, b = run("摘22、摘21 的 PCI 年降幅分别改为 1 分和 6 分，摘21日均交通量改为 20 辆。")["rows"]
    assert [a["后段年降幅分"], b["后段年降幅分"]] == [1, 6]
    assert a["作业期暴露车次"] == 1280


def test_missing_second_value_cannot_consume_the_next_field():
    a, b = run("PCI年降幅分别改为2分，摘22日均交通量改为600辆。")["rows"]
    assert a["作业期暴露车次"] == 2800
    assert a.get("后段年降幅分") is None and b.get("后段年降幅分") is None


def test_comma_is_not_a_bridge_between_two_different_quantities():
    a, b = run("摘21日均交通量改为20辆，摘22绕行成本改为每天1元，摘21为每天2元。")["rows"]
    assert a["绕行成本万元"] == 0.0012 and b["作业期暴露车次"] == 1280


def test_parallel_rqi_values_do_not_replace_pci():
    assert run("摘21、摘22的RQI年降幅分别为5分和9分。")["rows"] == run()["rows"]
