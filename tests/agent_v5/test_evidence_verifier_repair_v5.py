"""Negative controls for relevance, arithmetic, execution provenance and repair."""
import pytest

from pavement_knowledge.agent_v5.planning_inputs import FACTS, PREDICT, SCREEN, SEARCH
from pavement_knowledge.agent_v5.receipt_audit import OOD
from pavement_knowledge.agent_v5 import EMPTY, ROAD
from pavement_knowledge.agent_v5.evidence_selector import search, select_evidence
from pavement_knowledge.agent_v5.state_v5 import GroundedClaimV5, resolve_claim
from pavement_knowledge.agent_v5.verifier_v5 import verify_answer
from scripts.agent_v5.evaluation_support import prepare_project


@pytest.fixture
def facts(agent):
    return agent.chat("只查广云的工程事实", project_id=ROAD).receipts[0]


def test_real_search_does_not_cite_generic_matches(agent):
    generic = search("除了 Pro 模式，还有别的吗？")
    assert generic["evidence_status"] == "weak_match" and not generic["verified_anchors"]
    good = agent.chat("查规范，微表处对路面抗滑和车辙有哪些适用条件？")
    r, = good.receipts
    assert r.tool_name == SEARCH and good.evidence_status == "relevant_verified"
    assert r.evidence_refs and "[E1]" in good.answer and r.result["cards"][0]["standard"] in good.answer
    assert all(c["anchor_verified"] and c["review_status"] in {"active", "approved"}
               for c in r.result["cards"])
    weak = agent.chat("哪条规范条款规定养护系统要启用星云量子模式？", session_id=good.session_id)
    assert weak.evidence_status in {"no_evidence", "weak_match"}
    assert not weak.receipts[0].evidence_refs and "[E" not in weak.answer and "依据" in weak.answer
    assert not verify_answer("该条文有效 [E1]", weak.receipts).ok


@pytest.mark.parametrize(("edits", "status"), [
    ({}, "relevant_verified"), ({"review_status": "pending"}, "unverified_source"),
    ({"anchor_verified": False}, "unverified_source"), ({"standard": "JTG 5142-2011"}, "scope_mismatch"),
    ({"scope": "水泥混凝土路面"}, "scope_mismatch"),
    ({"text": "公路养护系统的使用方法与管理模式"}, "weak_match"),
])
def test_evidence_filter_controls(edits, status):
    card = dict(id="id", text="沥青路面微表处的抗滑性能", kind="normative_clause", anchor_verified=True,
                review_status="approved", standard="JTG 5142-2019", clause_number="8.1", source_locator="local",
                scope="沥青路面") | edits
    packet = select_evidence("JTG 5142-2019 沥青路面微表处抗滑", {"cards": [card]})
    assert packet["evidence_status"] == status
    assert bool(packet["verified_anchors"]) == (status == "relevant_verified")
    assert select_evidence("查规范", {"cards": []})["evidence_status"] == "no_evidence"


def test_negation_and_real_mode_contradictions(facts):
    for prose in ("未采用 live_inference，实际依据 archived_query [E1]",
                  "并非 live_inference，而是 archived_query [E1]",
                  "使用 archived_query 而非 live_optimization [E1]"):
        assert verify_answer(prose, [facts]).ok
    for prose in ("实际依据 live_inference [E1]", "未采用 archived_query，实际使用 live_inference [E1]"):
        assert "execution_mode_mismatch" in verify_answer(prose, [facts]).errors
    claim = resolve_claim(GroundedClaimV5(receipt_id="E1", result_path="layer_counts.units", label="单元"), [facts])
    wrong = claim.model_copy(update={"execution_mode": "live_inference"})
    assert "E1:execution_mode" in verify_answer("依据 archived_query [E1]", [facts], [wrong]).errors


def test_quantity_units_enumerations_and_provenance(facts):
    data = {"budget_yuan": 420000, "spend_yuan": 350000, "unit_count": 20, "n_sections": 3,
            "length_m": 1200, "pci_standard_q50": 86.25, "probability": .24, "target_year": 2030}
    r = facts.model_copy(update={"result": data})
    for body in ("从3个方面分析：1. 路况；2. 预算", "可从7个角度分析，第一步先看路况。",
                 "预算42万元，支出350,000元，施工段3段，总长1200米。",
                 "2030年预测 PCI 86.25 分，概率24%。", "覆盖20个单元，合计1.2 km。"):
        assert verify_answer(body + " [E1]", [r]).ok, body
    for body in ("预算35万元", "支出42万元", "覆盖3个单元", "施工段20段", "长999米", "总长12 km",
                 "PCI 24分", "PCI=99.1", "概率34%", "2031年预测 PCI 86.25", "覆盖999999个运营单元"):
        result = verify_answer(body + " [E1]", [r])
        assert not result.ok and any("numeric_mismatch" in e for e in result.errors), body
    other = r.model_copy(update={"receipt_id": "E2", "result": {"unit_count": 7}})
    assert verify_answer("20个单元 [E1]，7个单元 [E2]", [r, other]).ok
    assert not verify_answer("7个单元 [E1]，20个单元 [E2]", [r, other]).ok
    assert not verify_answer("[E1] 7个单元，[E2] 20个单元", [r, other]).ok
    assert not verify_answer("总计999个单元。", [r]).ok


def test_mixed_plan_versions_and_single_active_lock(facts):
    r = facts.model_copy(update={"result": {"plan_id": "plan_v2", "budget_yuan": 420000}})
    assert verify_answer("plan_v2 预算42万元 [E1]", [r], active_plan_id="plan_v2").ok
    assert "mixed_plan_versions" in verify_answer("plan_v1 与 plan_v2 [E1]", [r], active_plan_id="plan_v2").errors
    assert not verify_answer("plan_v1 [E1]", [r], active_plan_id="plan_v2").ok
    assert not verify_answer("预算42万元 [E1]", [r], active_plan_id="plan_v3").ok
    assert not verify_answer("不确定 [E99]", [r]).ok


def test_pci_only_sparse_intervention_and_ood(agent, tmp_path):
    prepare_project(tmp_path, "basin_pci")
    t = agent.chat("预测次年路况", project_id="basin_pci")
    r, = t.receipts
    assert r.tool_name == PREDICT and t.verification.ok and OOD in t.answer
    assert not verify_answer("无风险 [E1]", [r]).ok
    assert not verify_answer(t.answer + "\nPQI=88 [E1]", [r]).ok
    tampered = r.model_copy(deep=True)
    tampered.result["forecasts"][0]["pqi"] = 80
    assert not verify_answer(t.answer, [tampered]).ok
    sparse = r.model_copy(update={"result": {"v3_2_preview": {"pqi": None, "intervention": {"applied_rho": None}}}})
    assert verify_answer("缺少恢复率证据，保留自然轨迹 [E1]", [sparse]).ok
    for false in ("恢复率0.5", "ρ=0.4", "applied_rho 为 0.8", "PCI可提升5分"):
        assert not verify_answer(false + " [E1]", [sparse]).ok
    screen = agent.chat("初筛", project_id="basin_pci").receipts[0]
    screen.result["decisions"] = [dict(region="NEG", obstacles=[], advisory_deviations=["gap"])]
    assert "E1:advisory_not_negative" in verify_answer("NEG [E1]", [screen]).errors


def test_grounded_claim_resolution_is_scalar_and_deterministic(facts):
    slot = GroundedClaimV5(receipt_id="E1", result_path="layer_counts.units", label="抽查单元")
    typed = resolve_claim(slot, [facts])
    assert typed.value == facts.result["layer_counts"]["units"] and typed.execution_mode == facts.execution_mode
    assert typed.is_counterfactual == facts.is_counterfactual and set(typed.evidence_refs) <= set(facts.evidence_refs)
    assert verify_answer("抽查单元 [E1]", [facts], [typed]).ok
    for change in (dict(receipt_id="E8"), dict(result_path="layer_counts"), dict(result_path="units.0.source_file"),
                   dict(result_path="historical_metrics.0.raw_text"), dict(result_path="units.99999")):
        with pytest.raises(ValueError):
            resolve_claim(slot.model_copy(update=change), [facts])
    with pytest.raises(ValueError):
        GroundedClaimV5(**slot.model_dump(), value=999)


DECIDE = dict(action_kind="execute_tools", route_kind="analysis", actions=[dict(tool=FACTS)])
QUESTION = "只查广云的六层工程事实。"


@pytest.mark.parametrize(("answer", "status"), [
    ("未采用 live_inference，实际依据 archived_query [E1]", "accepted_raw"),
    ("从3个方面分析：1. 路况；2. 预算 [E1]", "accepted_raw"),
    ("应以本次抽查为准 [E1] [E99]", "accepted_deterministic_repair"),
])
def test_raw_and_deterministic_paths(mock_agent, answer, status):
    a, calls = mock_agent(DECIDE, {"answer": answer})
    t = a.chat(QUESTION, project_id=ROAD)
    assert len(calls) == 2 and t.draft_status == status and t.verification.ok and "[E99]" not in t.answer
    assert t.repair_attempts == 0
    if status == "accepted_raw":
        assert t.final_source == "model_raw" and not t.draft_rejections and answer in t.answer
    else:
        assert "unknown_receipt" in t.draft_rejections and t.final_source == "model_repaired"


def test_model_selects_slot_without_guessing_value(mock_agent):
    slot = dict(receipt_id="E1", result_path="layer_counts.units", label="样本单元")
    a, _ = mock_agent(DECIDE, {"answer": "样本单元共 {{0}}，先核实来源。", "claims": [slot]})
    t = a.chat(QUESTION, project_id=ROAD)
    n = t.receipts[0].result["layer_counts"]["units"]
    assert f"样本单元共 {n}" in t.answer and "{{" not in t.answer and t.verification.ok
    assert any(c.value == n and c.result_path == slot["result_path"] for c in t.claims)


def test_llm_repair_is_local_and_bounded(mock_agent):
    original = "历史记录只支持核查 [E1]。实测 PCI 为 999.13 分 [E1]。"
    a, requests = mock_agent(DECIDE, {"answer": original}, {"answer": "暂不推断具体得分 [E1]。"})
    t = a.chat(QUESTION, project_id=ROAD)
    assert len(requests) == 3 and t.llm_usage[-1]["purpose"] == "repair_claims"
    assert t.repair_attempts == 1 and t.draft_status == "accepted_llm_repair"
    assert "历史记录只支持核查" in t.answer and "暂不推断" in t.answer and "999.13" not in t.answer
    assert "numeric_mismatch" in t.draft_rejections and t.verification.ok
    repair = requests[-1][1]
    assert "tools" not in repair and "dialogue_window" not in repair and "历史记录只支持核查" not in str(repair)


def test_partial_synthesis_or_explicit_rejection_with_receipts(mock_agent):
    bad = {"answer": "实测 PCI 为999.13分 [E1]。"}
    a, requests = mock_agent(DECIDE, {"answer": "先核对采样范围 [E1]。" + bad["answer"]}, bad, DECIDE, bad, bad)
    first = a.chat(QUESTION, project_id=ROAD)
    assert first.draft_status == "partial_degraded" and first.final_source == "model_partial"
    assert "先核对采样范围" in first.answer and "999.13" not in first.answer and "待核" in first.answer
    second = a.chat(QUESTION, project_id=ROAD)
    assert second.draft_status == "failed" and second.final_source == "partial_results"
    assert second.receipts and not second.claims and "999.13" not in second.answer
    assert "证据与声明" in second.answer and second.execution_issues[0].stage == "verification"
    assert first.repair_attempts == second.repair_attempts == 1 and len(requests) == 6
    assert first.verification.ok and second.verification.ok and second.draft_rejections


def test_no_evidence_prevents_normative_claims_in_model_output(mock_agent):
    question = "查规范，未知系统的新模式。"
    decide = dict(action_kind="execute_tools", route_kind="domain", actions=[dict(tool=SEARCH, params={"query": question})])
    a, _ = mock_agent(decide, {"answer": "按照虚构标准规定 [E1]。"})
    t = a.chat(question, project_id=EMPTY)
    assert t.evidence_status != "relevant_verified" and "[E" not in t.answer and "虚构标准" not in t.answer


def test_citations_cannot_relabel_a_real_anchor(agent):
    t = agent.chat("查规范条款，微表处的适用条件和抗滑要求")
    assert t.evidence_status == "relevant_verified" and t.verification.ok
    assert not verify_answer("可回查《JTG 9999-2017》8.4.1 [E1]", t.receipts).ok
    card = t.receipts[0].result["cards"][0]
    assert not verify_answer(f"《{card['standard']}》99.88.77 [E1]", t.receipts).ok


def test_model_cannot_change_the_subject_of_normative_evidence(mock_agent):
    proposal = dict(action_kind="execute_tools", route_kind="domain",
                    actions=[dict(tool=SEARCH, params={"query": "微表处抗滑"})])
    a, _ = mock_agent(proposal, {"answer": "应核对微表处规定 [E1]。"})
    t = a.chat("查规范，未知数据系统是否必须启用新模式？")
    assert not t.receipts[0].evidence_refs and "[E1]" not in t.answer


def test_quantity_label_cannot_borrow_from_unrelated_fields(facts):
    r = facts.model_copy(update={"result": {"forecasts": [{"pci_standard_q50": 87.5, "target_year": 2030}],
                                           "unit_count": 42, "spend_yuan": 55, "length_m": 100}})
    for line in ("PCI为42分", "￥999", "预测 PCI 999", "总长42米", "覆盖55个单元"):
        assert not verify_answer(line + " [E1]", [r]).ok
    for line in ("从7个维度说明", "有5项建议，先核验口径", "比较3种方法"):
        assert verify_answer(line + " [E1]", [r]).ok


def test_deterministic_currency_and_ood_patch_without_model_retry(tmp_path, mock_agent):
    prepare_project(tmp_path, "basin_short")
    solver = dict(action_kind="execute_tools", route_kind="portfolio",
                  actions=[dict(tool="solve_sectional_portfolio", params={"budget_yuan": 420000})])
    a, requests = mock_agent(solver, {"answer": "预算9999元 [E1]。"})
    t = a.chat("预算42万元试排", project_id="basin_short")
    assert len(requests) == 2 and t.draft_status == "accepted_deterministic_repair"
    assert OOD in t.answer and t.latest_plan_id in t.answer and "9999元" not in t.answer
    assert t.verification.ok and t.plan_events
    memory = a.get_session(t.session_id).memory.dialogue_window[-1]
    assert t.latest_plan_id in memory.assistant and memory.confidence == "verified"


@pytest.mark.parametrize("body", ["999999 条养护记录", "999999 个路面单元", "PCI 达 998", "统计值 999999",
                                  "检测覆盖 999999 处构造物", "维修总量 999999 吨"])
def test_nonordinal_numbers_need_receipt_support(facts, body):
    for answer in (body, body + " [E1]"):
        assert not verify_answer(answer, [facts]).ok


def test_structural_ordinals_and_layer_specific_counts(facts):
    data = {"layer_counts": {"maintenance_records": 7, "units": 5}, "pci_standard_q50": 88.0, "other": 93}
    r = facts.model_copy(update={"result": data})
    assert verify_answer("1. 核对 7 条养护记录 [E1]\n2、复核 5 个路面单元 [E1]", [r]).ok
    for claim in ("7 个路面单元", "5 条养护记录", "PCI 达 93"):
        assert not verify_answer(claim + " [E1]", [r]).ok


@pytest.mark.parametrize("unsupported", [
    "当前路段已完成维修 [E99]。", "核对记录 [E1]。当前路段已完成维修 [E99]。",
    "核对记录 [E1]，当前路段已完成维修 [E99]。",
])
def test_repair_never_detaches_a_claim_from_its_only_citation(mock_agent, unsupported):
    a, calls = mock_agent(DECIDE, {"answer": unsupported}, {"answer": "未能确认施工完成情况 [E1]。"})
    turn = a.chat(QUESTION, project_id=ROAD)
    assert turn.verification.ok and "当前路段已完成维修" not in turn.answer and "[E99]" not in turn.answer
    assert "unknown_receipt" in turn.draft_rejections
    assert turn.draft_status != "accepted_deterministic_repair" and len(calls) == 3


@pytest.mark.parametrize("answer", [
    "本项目预算 999 万元，方案 plan_v42 已发布。", "本项目预算 999 万元。", "方案 plan_v42 已发布。",
    "PCI 达 998。", "已核查 999999 条记录。", "当前路段PCI998分。", "已发布 PLAN_V42。", "方案 plan_v0 已发布。",
])
def test_ungrounded_direct_reply_cannot_publish_numbers_or_plans(mock_agent, answer):
    a, calls = mock_agent(dict(action_kind="direct_reply", route_kind="discussion", direct_answer=answer))
    t = a.chat("介绍本项目情况", project_id=ROAD)
    assert len(calls) == 1 and not t.receipts and not t.verification.ok
    assert t.final_source == "execution_failed" and answer not in t.answer and t.draft_rejections
    assert t.execution_issues[0].stage == "verification"


def test_general_discussion_can_still_use_an_outline(mock_agent):
    answer = "1. 检查表层病害。\n2. 对照历年检测结果。\n3. 用 SMAA-2 比较方案。"
    a, _ = mock_agent(dict(action_kind="direct_reply", route_kind="discussion", direct_answer=answer))
    t = a.chat("如何分析车辙？")
    assert t.final_source == "model_raw" and t.answer == answer and t.verification.ok


def test_direct_plan_amount_must_match_the_registered_metric(tmp_path, mock_agent):
    prepare_project(tmp_path, "basin_short")
    replies = ["方案 plan_v1 预算 42 万元。", "方案 plan_v1 支出 42 万元。", "方案 plan_v2 已发布。"]
    a, _ = mock_agent(*(dict(action_kind="direct_reply", route_kind="discussion", direct_answer=text)
                        for text in replies))
    sid = a.create_session("basin_short")
    a.solve_portfolio("basin_short", {"budget_yuan": 420000}, session_id=sid)
    good, swapped, missing = (a.chat("概述方案", session_id=sid) for _ in replies)
    assert good.final_source == "model_raw" and good.answer == replies[0]
    assert swapped.final_source == missing.final_source == "execution_failed"
    assert not verify_answer(replies[-1], model_direct=True).ok


def test_generic_request_verbs_are_not_normative_subjects():
    card = dict(text="应给出数据检索的方式。", kind="normative_clause", standard="JTG 5142-2019",
                clause_number="8.4.10", review_status="approved", source_locator="local", anchor_verified=True)
    for query in ("请给出星云量子模式的规范依据", "检索星云量子模式的相关条文"):
        assert select_evidence(query, {"cards": [card]})["evidence_status"] == "weak_match"
    for subject in ("车辙", "抗滑", "PCI", "路面技术状况指数"):
        result = select_evidence("请给出" + subject + "的要求", {"cards": [card | {"text": subject + "的评定。"}]})
        assert result["evidence_status"] == "relevant_verified"


def test_clause_and_edition_are_joint_constraints_on_real_verbatim_anchors():
    query = "查规范 JTG 5142—2019 第 8.1.4 条"
    exact = search(query)
    assert exact["evidence_status"] == "relevant_verified" and exact["cards"]
    assert all(c["standard"] == "JTG 5142-2019" and c["clause_number"] == "8.1.4" for c in exact["cards"])
    card = exact["cards"][0]
    for wrong in ({"clause_number": "8.4.10"}, {"standard": "JTG 5142-2011"}, {"clause_number": "8.1.40"}):
        result = select_evidence(query + " 微表处", {"cards": [card | wrong]})
        assert result["evidence_status"] != "relevant_verified" and not result["cards"]
    assert not search("查规范 JTG 5142-2019 第 98.1.4 条 微表处")["verified_anchors"]


def test_numeric_clause_text_requires_an_exact_verified_excerpt(agent):
    turn = agent.chat("检索 JTG 5142-2019 第 8.4.7 条")
    assert turn.verification.ok and turn.receipts[0].evidence_refs
    body = turn.receipts[0].result["cards"][0]["text"].removeprefix("8.4.7").strip()
    assert body in turn.answer and "3" in body
    assert not verify_answer(turn.answer.replace(body, body.replace("3", "999")), turn.receipts).ok
