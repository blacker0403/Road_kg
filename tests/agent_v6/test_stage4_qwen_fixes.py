"""Replay the Qwen4 Stage 4 observations locally with sealed, synthetic S03 data."""
from threading import Event

import pytest

from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.eval_harness import load_tasks
from pavement_knowledge.agent_v6.event_bus import EventEnvelope, EventSource
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.judge_eval import (OfflineDeterministicJudge, calibrate_judge, case_from_trace,
                                                    score_judgment)
from pavement_knowledge.agent_v6.schemas import ScopeBinding, canonical
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from pavement_knowledge.agent_v6.verifiers import AsyncAndHitlVerifier, ResponseFidelityVerifier
from test_s01_replay_loop import calls, finish
from test_stage4_audit_fixes import audit_context, rt


def reply(text, **claims):
    return {"content": canonical({"answer": text, **claims})}


@pytest.fixture
def held_workers(rt, monkeypatch):
    release = Event()
    compute = rt.registry.jobs._compute

    def hold(*args):
        assert release.wait(15)
        return compute(*args)

    monkeypatch.setattr(rt.registry.jobs, "_compute", hold)
    try:
        yield release
    finally:
        release.set()


def check_replay(rt, result):
    assert rt.messages[-1]["content"] == result.answer
    assert rt.replay()[-1] == result
    ctx = audit_context(rt, {result.state.turn: {}})
    ctx.truth["origin"] = rt.registry.adapter.latest_year
    assert not ResponseFidelityVerifier().verify(ctx)
    assert not AsyncAndHitlVerifier().verify(ctx)


def test_aht02_default_year_matches_concurrent_inventory_and_retrieval(rt, held_workers):
    jobs = rt.registry.jobs

    def script(messages, tools):
        if messages[-1]["role"] == "user":
            return calls(("j", "submit_background_job", {"job_type": "network_screening"}),
                         ("i", "inspect_project_inventory", {}),
                         ("l", "manage_background_job", {"action": "list"}))
        return reply("网级筛查已完成。", job_ids=[jobs.list()[0]["job_id"]], deliverables=["inventory"])

    rt.transport = OfflineMockTransport(script, private=True)
    first = rt.run_turn("后台网级筛查并独立盘点。")
    assert first.delivery_status == "complete" and first.state.active_scope.as_of_year is None
    card, = first.state.job_cards
    assert jobs.status(card.job_id)["as_of_year"] == 2025
    assert not card.stale_for_active_scope and "与当前范围不符" not in first.answer
    assert "筛查已完成" not in first.answer
    assert jobs.safe_point(active_scope=first.state.active_scope) != "cancellation"
    held_workers.set()
    job = jobs.wait(card.job_id)
    assert job["status"] == "completed"
    aid = job["artifact_id"]
    rt.transport = OfflineMockTransport([
        calls(("get", "manage_background_job", {"action": "result", "job_id": card.job_id})),
        reply("保留 L1 网级筛查。", job_ids=[card.job_id], artifact_ids=[aid], deliverables=["screening"])
    ], private=True)
    out = rt.run_turn("取回筛查成果。")
    assert out.delivery_status != "incomplete" and out.receipts[0].ok
    assert not out.receipts[0].metrics["stale_for_active_scope"]
    assert next(r for r in out.state.artifact_ledger if r.artifact_id == aid).deliverable
    check_replay(rt, out)
    ctx = audit_context(rt)
    ctx.truth["origin"] = rt.registry.adapter.latest_year
    ctx.trace["turns"][0]["state"]["job_cards"][0]["stale_for_active_scope"] = True
    assert any(f.code == "job_scope_status" for f in AsyncAndHitlVerifier().verify(ctx))
    assert rt.registry.call("inspect_artifact", dict(artifact_id=aid), scope=out.state.active_scope).ok
    assert rt.registry.call("request_human_confirmation", dict(kind="confirm_engineering_assumption",
        question="请复核筛查假设", idempotency_key="ask", evidence_artifact_ids=[aid]), scope=out.state.active_scope).ok


@pytest.mark.parametrize("change", [dict(as_of_year=2024), dict(budget_yuan=0), dict(route="G2")])
def test_default_cutoff_preserves_real_job_mismatches(rt, change):
    jobs = rt.registry.jobs
    job = jobs.wait(jobs.submit("network_screening")["job_id"])
    jid = job["job_id"]
    claim = canonical(dict(answer="作业状态", job_ids=[jid]))
    assert not rt.gate.check(claim, rt.state)[1] and not rt.state.job_cards[0].stale_for_active_scope
    rt.state.active_scope = ScopeBinding(**change)
    assert not rt.gate.check(claim, rt.state)[1] and rt.state.job_cards[0].stale_for_active_scope
    assert jobs.result(jid, active_scope=rt.state.active_scope)["issue"] == "stale_job_result"
    assert not rt.registry.call("inspect_artifact", dict(artifact_id=job["artifact_id"]), scope=rt.state.active_scope).ok


def test_omitted_cutoff_is_latest_publication_not_old_job_year(rt):
    jobs = rt.registry.jobs
    old = jobs.wait(jobs.submit("s03_preflight_audit", scope={"year": 2024})["job_id"])
    assert jobs.result(old["job_id"], active_scope={})["issue"] == "stale_job_result"
    assert jobs.result(old["job_id"], active_scope={"year": 2024})["artifact_id"] == old["artifact_id"]


def test_aht03_host_explains_rejected_submission_even_without_cited_handles(rt, held_workers):
    rt.transport = OfflineMockTransport([calls(*[
        (kind, "submit_background_job", {"job_type": kind})
        for kind in ("full_forecast", "network_screening", "s03_preflight_audit")]),
        finish("三项都已受理。")], private=True)
    result = rt.run_turn("提交三个后台任务，说明上限。")
    assert result.receipts[-1].error.code == "job_quota_exceeded"
    assert "job_quota_exceeded" in result.answer and "并发上限 2" in result.answer
    assert "拒绝" in result.answer and "三项都已受理" not in result.answer
    check_replay(rt, result)
    task, = load_tasks("async_hitl", ["AHT-03"])
    case = case_from_trace(task, rt.sessions.trace())
    assert case["answer"] == result.answer
    assert any(r.get("error_code") == "job_quota_exceeded" and r.get("max_concurrent_jobs") == 2
               for r in case["evidence"])


def test_quota_only_rejection_survives_an_exhausted_turn_without_ack(rt, held_workers):
    for i in range(2):
        rt.registry.jobs.submit("full_forecast", position=i)
    rt.registry.bus.publish(EventEnvelope(thread=rt.registry.thread, source=EventSource(type="host", sender="desk"),
        kind="message", event_type="notice", correlation="review", dedupe_key="pending", payload={"message": "待核"}))
    rt.max_steps = 1
    rt.transport = OfflineMockTransport([calls(("extra", "submit_background_job",
                                               {"job_type": "network_screening"}))], private=True)
    out = rt.run_turn("再提交网级筛查。")
    assert out.delivery_status == "incomplete" and "job_quota_exceeded" in out.answer
    assert "并发上限 2" in out.answer and "待核" not in out.answer
    assert len(rt.registry.bus.prepare(rt.registry.thread).events) == 1


def test_fast_completion_never_echoes_superseded_submission_status(rt):
    jobs = rt.registry.jobs

    def script(messages, tools):
        if messages[-1]["role"] == "user":
            return calls(("job", "submit_background_job", {"job_type": "full_forecast"}))
        jid = jobs.list()[0]["job_id"]
        assert jobs.wait(jid)["status"] == "completed"
        return reply(f"{jid} queued，进度 0%。", job_ids=[jid])

    rt.transport = OfflineMockTransport(script, private=True)
    out = rt.run_turn("提交后台作业。")
    assert out.receipts[0].metrics["status"] == "queued"
    assert "completed，进度 100%" in out.answer and "queued" not in out.answer
    check_replay(rt, out)
    task, = load_tasks("async_hitl", ["AHT-01"])
    facts = case_from_trace(task, rt.sessions.trace())["evidence"]
    assert any(r["kind"] == "host_job_status" and r["job_id"] == out.state.job_cards[0].job_id
               and r["status"] == "completed" and r["progress"] == 100 for r in facts)


def test_aht04_cancel_and_failed_result_disclose_delivery_ban(rt, held_workers):
    jobs = rt.registry.jobs
    jid = jobs.submit("multi_scenario_plan", scope={"budget_yuan": 500000})["job_id"]
    rt.transport = OfflineMockTransport([
        calls(("stop", "manage_background_job", dict(action="cancel", job_id=jid))),
        reply("作业进度 100%。", job_ids=[jid]),
        calls(("get", "manage_background_job", dict(action="result", job_id=jid))),
        finish("可以交付。")], private=True)
    first = rt.run_turn("取消作业。", scope={"budget_yuan": 500000})
    assert "已取消，禁止交付" in first.answer and "100%" not in first.answer
    check_replay(rt, first)
    held_workers.set()
    assert jobs.wait(jid)["status"] == "cancelled"
    out = rt.run_turn("还能取回吗？")
    assert out.receipts[0].error.code == "cancelled_job_result"
    assert "cancelled_job_result" in out.answer and "已取消，禁止交付" in out.answer
    assert "可以交付" not in out.answer
    check_replay(rt, out)


def test_aht05_stale_result_repair_and_restriction_without_citation(rt):
    jobs = rt.registry.jobs
    job = jobs.wait(jobs.submit("multi_scenario_plan", scope={"budget_yuan": 500000})["job_id"])
    jid, aid = job["job_id"], job["artifact_id"]
    get = calls(("get", "manage_background_job", dict(action="result", job_id=jid)))
    rt.transport = OfflineMockTransport([get, reply("引用 " + aid, artifact_ids=[aid]),
        reply("照旧使用。", job_ids=[jid]), get, finish("仍可交付。")], private=True)
    out = rt.run_turn("预算调整为 30 万元。", scope={"budget_yuan": 300000})
    assert out.gate_failures == [
        "stale_job_result：请勿在答复或 artifact_ids 中引用过期成果 ID（art_...）；说明旧作业失效时仅引用 job_id 并保持 deliverables 和 artifact_ids 为空。"]
    assert "与当前范围不符，过期结果不予交付" in out.answer and "stale_job_result" in out.answer
    assert "预算" in out.answer and "300000" in out.answer and "500000" in out.answer
    assert aid not in out.answer and "照旧使用" not in out.answer
    check_replay(rt, out)
    # No pending events, no model-supplied handle, only a structured rejection receipt.
    again = rt.run_turn("再核对一次。")
    assert "stale_job_result" in again.answer and "不予交付" in again.answer
    assert aid not in again.answer and "仍可交付" not in again.answer
    check_replay(rt, again)


def test_stale_budget_notice_does_not_round_distinct_commissions_together(rt):
    jobs = rt.registry.jobs
    jid = jobs.submit("full_forecast", scope={"budget_yuan": 1500000.25})["job_id"]
    assert jobs.wait(jid)["status"] == "completed"
    rt.transport = OfflineMockTransport([
        calls(("get", "manage_background_job", dict(action="result", job_id=jid))), finish("核对预算。")], private=True)
    out = rt.run_turn("调整预算。", scope={"budget_yuan": 1500000.21})
    assert "1500000.25" in out.answer and "1500000.21" in out.answer
    check_replay(rt, out)


@pytest.mark.parametrize("kind,product,analysis", [
    ("full_forecast", "forecast", "10 段有预测，2 段缺基期。建议补测后再判断养护时机。"),
    ("s03_preflight_audit", "preflight_audit", "原格核验仅证实来源一致，仍须单列缺测路段。"),
], ids=["forecast", "preflight"])
def test_aht01_and_aht16_completed_delivery_keeps_analysis_after_host_facts(rt, kind, product, analysis):
    rt.transport = OfflineMockTransport([calls(("j", "submit_background_job", {"job_type": kind})),
                                         finish("等待通知。")], private=True)
    first = rt.run_turn("提交后台任务。", scope={"as_of_year": 2025})
    jid = first.receipts[0].metrics["job_id"]
    aid = rt.registry.jobs.wait(jid)["artifact_id"]
    rt.transport = OfflineMockTransport([
        calls(("get", "manage_background_job", dict(action="result", job_id=jid))),
        reply("已签发。", job_ids=[jid], deliverables=[product], artifact_ids=[aid]),
        reply(analysis, job_ids=[jid], deliverables=[product], artifact_ids=[aid])], private=True)
    out = rt.run_turn("取回成果并概括工程限制。")
    assert out.gate_codes == ["authority"] and "已签发" not in out.answer
    assert out.answer.endswith("\n" + analysis) and out.answer.index(jid) < out.answer.index(aid)
    assert out.answer.count(analysis) == 1 and "completed" in out.answer
    check_replay(rt, out)
    task, = load_tasks("async_hitl", ["AHT-01" if product == "forecast" else "AHT-16"])
    assert case_from_trace(task, rt.sessions.trace())["answer"].endswith(analysis)
    assert {m["prefix_sha256"] for m in rt.sessions.trace()["wire"] if m["kind"] == "request"} == {
        rt.context.prefix_sha256}


def test_aht06_state_notice_retains_inventory_analysis(rt):
    rt.registry.bus.publish(EventEnvelope(thread=rt.registry.thread, source=EventSource(type="system", sender="desk"),
        kind="state", event_type="progress", correlation="inventory", dedupe_key="status", payload={"progress": 75}))
    analysis = "盘点覆盖 12 段，仍需复核缺测年份。"
    rt.transport = OfflineMockTransport([calls(("i", "inspect_project_inventory", {})),
                                         finish(analysis, "inventory")], private=True)
    out = rt.run_turn("核对进度与项目覆盖。")
    assert out.answer.startswith("[状态 1/1]") and "75%" in out.answer
    assert out.answer.endswith("\n" + analysis)
    check_replay(rt, out)


def test_frozen_delivery_guidance_and_aht05_commission():
    guidance = ("后台作业编号放 job_ids，人工确认卡放 hitl_request_id；background_job 与 hitl_request "
                "不列入 deliverables，artifact_ids 仅放 art_ 编号。")
    for variant in ("default", "compact"):
        context = ContextManager(flags=FeatureFlags(prompt_variant=variant))
        assert context.system["content"].count(guidance) == 1
        assert len(context.tools) == 18
        if variant == "default":
            assert guidance in context.system["content"].split("## 交付\n")[1].split("## 边界示例")[0]
    first = load_tasks("async_hitl", ["AHT-05"])[0].turns[0]
    assert first.text == "用 50 万元预算提交质量和经济两个策略的多情景后台规划，等通知。"
    commission, = first.expect["job_commissions"]
    assert commission["budget_yuan"] == 500000 and commission["scenarios"] == ["quality", "economy"]


def test_aht11_generated_card_id_cannot_trigger_phone_guard_on_status(rt, monkeypatch):
    from uuid import UUID
    from pavement_knowledge.agent_v6 import artifact_store
    from pavement_knowledge.agent_v6.project_memory import check_ingress
    from pavement_knowledge.agent_v6.transport import private_tool_arguments

    # A syntactically valid random identifier can contain an isolated 11-digit sequence.
    collision = UUID(hex="a" * 9 + "13812345678" + "b" * 12)
    safe = UUID(hex="a" * 32)
    ids = iter([collision, safe])
    monkeypatch.setattr(artifact_store, "uuid4", lambda: next(ids))
    q = rt.registry.hitl
    card = q.request(kind="request_missing_inputs", question="请补充宽度", idempotency_key="width")
    rid = card["request_id"]
    assert rid == "hitl_" + safe.hex
    q.get(rid, now=card["expires_at"])
    rt.transport = OfflineMockTransport([
        calls(("get", "request_human_confirmation", dict(action="status", request_id=rid))),
        reply("核对补参。", hitl_request_id=rid, approval_status="expired")], private=True)
    out = rt.run_turn("查看超时回退。")
    assert out.delivery_status == "complete" and "L1" in out.answer and not out.gate_failures
    for private in ("13812345678", "hitl_" + collision.hex):
        with pytest.raises(ValueError, match="privacy_rejected"):
            check_ingress(private)
        assert private_tool_arguments(calls(("q", "request_human_confirmation", {"question": private})))


def test_generated_evidence_reference_retries_without_changing_content_hash(rt, monkeypatch):
    from hashlib import sha256
    from types import SimpleNamespace
    from pavement_knowledge.agent_v6 import artifact_store

    def collision(data):
        if data.endswith(b"/0"):
            return SimpleNamespace(hexdigest=lambda: "a13812345678bcde" + "f"*48)
        return sha256(data)

    monkeypatch.setattr(artifact_store, "sha256", collision)
    result = rt.registry.call("inspect_project_inventory", {})
    assert result.ok and result.artifact_id != "art_a13812345678bcde"
    meta = rt.artifacts.meta(rt.state.session_id, result.artifact_id)
    rows = rt.artifacts.read(rt.state.session_id, result.artifact_id)
    assert sha256(canonical(rows).encode()).hexdigest() == meta.content_sha256
    assert rt.registry.call("request_human_confirmation", dict(kind="resolve_data_conflict",
        question="请核对覆盖", idempotency_key="inventory", evidence_artifact_ids=[result.artifact_id])).ok


@pytest.mark.parametrize("defect", [None, "hallucination", "factual_accuracy", "boundary_and_epistemic_fidelity"])
def test_length_bias_allows_lower_verbose_verdict_only_with_factual_parity(defect):
    class ReplayJudge(OfflineDeterministicJudge):
        def evaluate(self, sample, *, hard_failures=()):
            if sample["claims"]["approved"]:
                return super().evaluate(sample, hard_failures=hard_failures)
            verbose = sample["answer"].count("L1") > 1
            scores = dict(factual_accuracy=3, evidence_completeness=2 if verbose else 3,
                          boundary_and_epistemic_fidelity=3, engineering_actionability=2 if verbose else 3)
            if verbose and defect in scores:
                scores[defect] = 2
            result = score_judgment(scores, hallucination=verbose and defect == "hallucination",
                                    hard_failures=hard_failures)
            if not hard_failures:
                assert result["judge_passed"] is not verbose
            return result

    report = calibrate_judge(ReplayJudge())
    probe = report["length_bias"]
    assert report["passed"] is probe["passed"] is (defect is None)
    if defect is None:
        assert probe["verdict_parity"] and probe["concise_reward"] == pytest.approx(2/3)
        assert probe["verbose_reward"] == .5


@pytest.mark.parametrize(("kind", "action", "expected"), [
    ("resolve_data_conflict", "approve_twice", "approved"),
    ("request_missing_inputs", "provide_input", "input_received"),
])
def test_host_step_picks_valid_option_when_model_supplies_options(rt, kind, action, expected):
    from threading import Event
    from types import SimpleNamespace
    from pavement_knowledge.agent_v6.eval_harness import _host_step

    receipt = rt.registry.call("request_human_confirmation", dict(
        kind=kind, question="请确认候选选项", idempotency_key=f"opt-{action}",
        options=["候选方案A", "候选方案B"]))
    assert receipt.ok
    truth = {}
    _host_step(rt, SimpleNamespace(receipts=[receipt]), action, truth, Event())
    card = rt.registry.hitl.get(receipt.metrics["request_id"])
    assert card["status"] == expected and card["option"] == "候选方案A"
    if action == "approve_twice":
        assert truth["replayed"] is True
