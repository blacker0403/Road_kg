"""Read-only comparisons, professional notation and hard negative controls."""
from itertools import product

import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import MOUNT, ROAD
from pavement_knowledge.agent_v5.domain_search import check_span
from pavement_knowledge.agent_v5.planning_inputs import ARCHIVE, SOLVE
from pavement_knowledge.agent_v5.evidence_selector import search
from pavement_knowledge.agent_v5.llm_client_v5 import PrivacyError, sanitize_message
from pavement_knowledge.agent_v5.verifier_v5 import verify_answer
from scripts.agent_v5.evaluation_support import prepare_project


@pytest.mark.parametrize("term", ["日常养护", "灌缝", "预防性养护"])
def test_open_vocabulary_needs_verified_topical_text(agent, term):
    t = agent.chat(f"{term}的规范依据是什么？")
    assert t.evidence_status == "relevant_verified" and t.verification.ok
    cards = t.receipts[0].result["cards"]
    assert cards and any(c["standard"] in t.answer for c in cards)
    for c in cards:
        assert term in c["text"] and c["review_status"] in {"active", "approved"}
        assert c["anchor_verified"] and check_span(c["source_locator"], c["text"])


@pytest.mark.parametrize(("query", "term"), [("请给出日常养护的规范依据", "日常养护"),
                                             ("查规范，什么是预防性养护？", "预防性养护")])
def test_verified_subject_with_attached_request(query, term):
    cards = search(query)["cards"]
    assert cards and all(term in c["text"] and check_span(c["source_locator"], c["text"]) for c in cards)


@pytest.mark.parametrize("query", ["除了 Pro 模式，还有别的吗？", "未知系统有什么规范依据？",
                                    "检索星云量子模式的相关条文",
                                    "哪条规范条款规定养护系统要启用星云量子模式？"])
def test_generic_matches_do_not_supply_a_citation(query):
    assert not search(query)["verified_anchors"]


@pytest.mark.parametrize("question", ["解释 PCI/RQI/SRI 的关系", "为什么成本用元/平方米表示？",
                                       "说明 PCI／RQI 和元/m² 的含义", "JTG/T 规范怎么查？",
                                       "65元/平方米是怎么计价的？", "65.5元/㎡包含进场费吗？"])
def test_notation_survives_local_and_model_projection(agent, question):
    assert sanitize_message(question) == question
    t = agent.chat(question)
    assert t.stop_reason != "privacy_blocked" and t.verification.ok
    if "PCI" in question:
        assert all(term in t.answer for term in ("路面损坏", "行驶质量", "抗滑性能", "PQI"))
    if "元/" in question:
        assert all(term in t.answer for term in ("处治面积", "进场费", "工程量"))


@pytest.mark.parametrize("path", ["/PCI/RQI/SRI", "PCI/RQI/SRI/notes.txt", "元/平方米/报价.csv",
                                  "../PCI/RQI", "读取.env文件", "data/private.csv", "PCI/RQI /Users/test/data",
                                  "65元/㎡/价格.txt", "../65元/平方米", "65元/平方米/.env"])
def test_notation_cannot_mask_private_paths(path):
    with pytest.raises(PrivacyError):
        sanitize_message(path)


def test_organizational_counts_do_not_justify_unbound_costs(mock_agent):
    intro = "我建议分 2 步，先筛查，再复核。"
    cost = "本项目支出为 500 万元。"
    raw = lambda text: dict(action_kind="direct_reply", route_kind="discussion", direct_answer=text)
    a, _ = mock_agent(raw(intro), raw(cost), raw(intro + cost))
    t = a.chat("简述初步调查流程")
    assert t.final_source == "model_raw" and t.answer == intro
    assert a.chat("项目支出是多少").final_source == "execution_failed"
    partial = a.chat("说明调查流程及支出")
    assert partial.final_source == "model_partial" and intro in partial.answer and "500" not in partial.answer
    assert not verify_answer("分 2 步，PCI 为 98。", model_direct=True).ok


@pytest.mark.parametrize("question", ["预算42万元，请试排方案并解释依据", "预算42万元，请分别试排方案",
                                       "请按42万元试排方案，解释依据"])
def test_affirmative_portfolio_request_is_independent_of_punctuation(agent, tmp_path, question):
    prepare_project(tmp_path, "basin_short")
    t = agent.chat(question, project_id="basin_short")
    assert t.verification.ok and [r.tool_name for r in t.receipts] == [SOLVE]
    assert t.plan_events and t.receipts[0].result["spend_yuan"] <= 420000


@pytest.mark.parametrize("question", ["不要按42万元试排并解释依据", "是否按42万元试排方案并解释依据？",
                                       "请解释按42万元试排方案的含义", "不要分别试排方案，预算42万元",
                                       "禁止试排，预算42万元", "预算42万元，不用试排方案"])
def test_explanation_is_not_standalone_authority(mock_agent, tmp_path, question):
    prepare_project(tmp_path, "basin_short")
    a, _ = mock_agent(dict(action_kind="execute_tools", route_kind="portfolio", actions=[dict(tool=SOLVE)]))
    t = a.chat(question, project_id="basin_short")
    assert not t.plan_events and not t.tool_calls
    assert not a.manager.plans_dir("basin_short").exists()


@pytest.mark.parametrize(("question", "years", "scenarios"), [
    ("对比2030年低增长和高增长情景下的PCI预测", [2030], ["low", "high"]),
    ("对比2028年和2030年的PCI预测", [2028, 2030], ["medium"]),
    ("对比2028和2030年的PCI预测", [2028, 2030], ["medium"]),
    ("对比2028年和2030年低增长和高增长情景下的PCI预测", [2028, 2030], ["low", "high"]),
])
def test_comparisons_have_bound_scope_weighted_values(agent, question, years, scenarios):
    t = agent.chat(question, project_id=ROAD)
    receipt, = t.receipts
    assert receipt.tool_name == ARCHIVE and t.verification.ok
    rows = receipt.result["comparison"]
    assert {(r["target_year"], r["scenario"]) for r in rows} == set(product(years, scenarios))
    assert not receipt.result["rapid_decay"] and not t.plan_events
    raw = pd.read_parquet(MOUNT["envelope"], columns=["target_year", "scenario", "pci_stabilized_ipcw"],
                          filters=[("target_year", "in", years), ("scenario", "in", scenarios)])
    expected = raw.groupby(["target_year", "scenario"]).pci_stabilized_ipcw.mean()
    for i, row in enumerate(rows):
        value = expected.at[row["target_year"], row["scenario"]]
        assert row["pci_stabilized_ipcw"] == pytest.approx(value)
        assert row["units"] == receipt.result["unit_count"]
        assert str(row["target_year"]) in t.answer and f"{value:.2f}" in t.answer
        assert any(c.result_path == f"comparison.{i}.pci_stabilized_ipcw" and c.value == pytest.approx(value)
                   for c in t.claims)


def test_comparison_rejects_unknown_year_before_execution(agent):
    t = agent.chat("对比2028年和2099年的PCI预测", project_id=ROAD)
    assert t.stop_reason == "invalid_parameters" and not t.tool_calls
