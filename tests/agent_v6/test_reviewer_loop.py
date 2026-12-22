"""The host accepts a revision only after another complete gate evaluation."""
import json

import pytest

from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.parametric import build_fixture
from pavement_knowledge.agent_v6.reviewer_loop import ReviewFinding, ReviewVerdict, validate_review
from pavement_knowledge.agent_v6.schemas import canonical
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from test_s01_replay_loop import calls, finish


def runtime(root, script, **options):
    adapter, _, _ = build_fixture("s03_standard", root / "source")
    return AgentV6Runtime(adapter, root / "state", OfflineMockTransport(script, private=True), **options)


def plan():
    return calls(("plan", "generate_maintenance_plan", {"library_years": 1}))


def draft(text, **kw):
    return {"content": canonical(dict(answer=text, plan_level="L1", deliverables=["plan"], **kw))}


def test_blocker_requires_verified_reference_and_real_inspection():
    aid = "art_" + "a"*16
    finding = ReviewFinding(finding_id="f1", severity="blocker", category="missing_l2_l3_gap",
                            evidence_ref=aid, fix_condition="补充 L2")
    with pytest.raises(ValueError):
        ReviewVerdict(verdict="pass", findings=[finding], checked_artifact_ids=[aid])
    verdict = ReviewVerdict(verdict="revise", findings=[finding], checked_artifact_ids=[aid])
    with pytest.raises(ValueError, match="evidence"):
        validate_review(verdict, inspected={aid}, required={aid}, references=set(), same_family=True)
    with pytest.raises(ValueError, match="inspected"):
        validate_review(verdict, inspected=set(), required={aid}, references={aid}, same_family=True)
    assert validate_review(verdict, inspected={aid}, required={aid}, references={aid},
                           same_family=True).same_family_warning


def test_automatic_reviewer_sends_revision_and_rechecks_gate(tmp_path):
    rt = runtime(tmp_path, [plan(), draft("仅保留 L1 初筛"), draft("仅供 L1 初筛，L2 和 L3 均待复核。")])
    try:
        result = rt.run_turn("按年度提出养护方案并说明 L2 和 L3 缺口", required=["plan"])
        assert result.delivery_status == "partial" and "L2" in result.answer
        assert not result.state.review_risk
        assert [v.verdict for v in rt.reviewer_loop.history] == ["revise", "pass"]
        assert rt.reviewer_loop.history[0].blockers[0].category == "missing_l2_l3_gap"
        assert rt.transport.requests[-1]["messages"][-1]["content"].startswith("<review_feedback>")
        assert "rev=1" in rt.transport.requests[-1]["messages"][-1]["content"]
        assert len([s for s in rt.last_telemetry.spans if s.name.endswith("delivery_gate")]) == 2
        rows = rt.registry.subagents.list()
        assert len(rows) == 2 and all(r["role"] == "delivery_reviewer" and r["tool_calls"] for r in rows)
        assert rt.last_telemetry.role_usage["delivery_reviewer"]["calls"] == 4
    finally:
        rt.close()


@pytest.mark.parametrize("same,rounds", [(True, 1), (False, 2)])
def test_stagnation_keeps_l1_without_more_calls(tmp_path, same, rounds):
    rt = runtime(tmp_path, [plan(), draft("仅保留 L1"), draft("仅保留 L1" if same else "当前可做 L1 初筛")])
    try:
        result = rt.run_turn("年度养护方案披露 L2、L3", required=["plan"])
        assert result.state.review_risk == "stagnated"
        assert "L1" in result.answer and "停滞" in result.answer and result.delivery_status == "partial"
        assert len(rt.registry.subagents.list()) == rounds
    finally:
        rt.close()


def test_low_risk_no_reviewer_even_with_tools(tmp_path):
    rt = runtime(tmp_path, [calls(("i", "inspect_project_inventory", {})), finish("核对完成", "inventory")])
    try:
        assert rt.run_turn("盘点").delivery_status == "complete"
        assert not rt.registry.subagents.list() and not rt.last_telemetry.role_usage
        assert len(rt.transport.requests) == 2
    finally:
        rt.close()


def test_review_invalid_output_is_not_a_pass_or_a_veto(tmp_path):
    def fabricated(messages, tools):
        return {"content": canonical({"review_verdict": {"verdict": "pass",
            "checked_artifact_ids": ["art_" + "a"*16]}})}
    rt = runtime(tmp_path, [plan(), draft("L1 初筛")], reviewer_transport=OfflineMockTransport(fabricated))
    try:
        result = rt.run_turn("年度养护方案", required=["plan"])
        assert result.state.review_risk == "unverified" and not rt.reviewer_loop.passed
        assert "L1" in result.answer and "人工复核" in result.answer
        assert not rt.registry.subagents.list()[0]["report_artifact_id"]
    finally:
        rt.close()


def test_explicit_review_is_reused_only_for_identical_candidate_in_turn(tmp_path):
    seen = {}
    def explicit(messages, tools):
        aid = json.JSONDecoder().raw_decode(messages[-1]["content"])[0]["artifact_id"]
        candidate = dict(answer="仅供 L1 初筛，L2 和 L3 待核。", deliverables=["plan"],
                         artifact_ids=[aid], plan_level="L1")
        seen["content"] = canonical(candidate)
        return calls(("review", "delegate_subagent", dict(role="delivery_reviewer", goal="独立审校",
            input_artifact_ids=[aid], candidate_delivery=candidate)))
    steps = iter([plan(), explicit, lambda *_: seen, lambda *_: seen])
    def actor(messages, tools):
        step = next(steps)
        return step(messages, tools) if callable(step) else step
    rt = runtime(tmp_path, actor)
    try:
        result = rt.run_turn("核查年度养护方案", required=["plan"])
        assert result.receipts[-1].artifact_kind == "review_report" and result.receipts[-1].ok
        assert not result.state.review_risk and len(rt.registry.subagents.list()) == 1
        assert rt.reviewer_loop.history[0].same_family_warning
        rt.run_turn("再次核查已有方案", required=["plan"])
        assert len(rt.registry.subagents.list()) == 2
    finally:
        rt.close()


def test_verified_inspection_cannot_authorize_a_fabricated_blocker(tmp_path):
    from html import unescape
    def reviewer(messages, tools):
        if len(messages) == 2:
            body = messages[1]["content"].removeprefix("<user_request>").removesuffix("</user_request>")
            task = json.loads(unescape(body))
            return calls(("read", "inspect_artifact", {"artifact_id": task["input_artifact_ids"][0]}))
        actual = json.loads(messages[-1]["content"])["artifact_id"]
        return {"content": canonical({"review_verdict": {"verdict": "revise", "checked_artifact_ids": [actual],
            "findings": [{"finding_id": "fake", "severity": "blocker", "category": "omitted_requirement",
                "evidence_ref": "art_" + "a"*16, "fix_condition": "没有真实依据的要求"}]}})}

    rt = runtime(tmp_path, [plan(), draft("保留 L1")], reviewer_transport=OfflineMockTransport(reviewer))
    try:
        result = rt.run_turn("年度方案", required=["plan"])
        row, = rt.registry.subagents.list()
        assert row["error_code"] == "review_evidence_missing" and row["tool_calls"] == 1
        assert result.state.review_risk == "unverified"
        assert not rt.reviewer_loop.history and "没有真实依据" not in result.answer
        assert len(rt.transport.requests) == 2 and "L1" in result.answer
    finally:
        rt.close()


def test_version_change_during_review_invalidates_previously_accepted_report(tmp_path):
    from pavement_knowledge.agent_v6.subagents import _offline_specialist

    def candidate(messages, tools):
        report = json.loads(messages[-1]["content"].split("\n<agent_status>")[0])
        source = report["preview"][0]["verified_facts"][0]["artifact_id"]
        return {"content": canonical(dict(answer="核验并引用原委托", deliverables=["subagent_report"],
                                          artifact_ids=[report["artifact_id"], source]))}

    def reviewer(messages, tools):
        rt.registry.memory.rollback_memory_version("kv_0000")
        return _offline_specialist(messages, tools)

    actions = iter([calls(("audit", "delegate_subagent", {"role": "evidence_auditor", "goal": "查覆盖及实测",
                    "constraints": {"checks": ["inventory", "measured_query"]}})), candidate])
    def actor(messages, tools):
        item = next(actions)
        return item(messages, tools) if callable(item) else item
    rt = runtime(tmp_path, actor, reviewer_transport=OfflineMockTransport(reviewer), max_steps=2)
    try:
        result = rt.run_turn("核查覆盖", required=["subagent_report"])
        assert rt.registry.subagents.list()[-1]["status"] == "stale_version"
        assert result.delivery_status == "incomplete" and "missing_artifact" in result.gate_codes
        assert "引用原委托" not in result.answer
    finally:
        rt.close()
