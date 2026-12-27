"""Replay HITL and last-step delivery through the same host, trace and offline views."""
import json

import pytest

from pavement_knowledge.agent_v6 import loop, server_v6
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.event_bus import EventEnvelope, EventSource
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.guardrails import failure, render_host_delivery
from pavement_knowledge.agent_v6.schemas import JobCard, ReviewCard, SessionState, ToolReceipt
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from pavement_knowledge.agent_v6.verifiers import AsyncAndHitlVerifier, ResponseFidelityVerifier, VerificationContext
from test_hitl_queue import ask, decide
from test_s01_replay_loop import finish
from test_stage4_eval_and_ablation import rt
from test_workbench_prompt import PROMPT, ROOT, _runtime


@pytest.mark.parametrize("action, kind, status", [
    ("approve", "confirm_engineering_assumption", "approved"),
    ("input", "request_missing_inputs", "input_received"),
])
def test_review_event_keeps_explanation_once_and_releases_followups(rt, action, kind, status):
    queue = rt.registry.hitl
    request = ask(queue, kind=kind)
    rid = request["request_id"]
    explanation = "只按参考单价估算支出，实际结算另行核对。"
    rt.transport = OfflineMockTransport([finish(explanation), finish(explanation)], private=True)
    first = rt.run_turn("预算如何估算？")
    assert first.answer == f"{rid} 待人工复核。\n{explanation}"
    assert server_v6._offline_visible_answer(first, []) == "待人工复核。\n" + explanation
    decide(queue, request, action=action, option="A")
    notified = rt.run_turn("收到决定后再解释一下。")
    event, = notified.state.event_receipts
    assert event.event_type == "hitl.decision" and notified.state.review_cards[0].status == status
    assert notified.answer == event.text + "\n" + explanation
    assert server_v6._offline_visible_answer(notified, []) == notified.answer.removeprefix(rid + " ")
    assert not rt.registry.bus.prepare(rt.registry.thread).events

    explicit = {"content": json.dumps(dict(answer=explanation, hitl_request_id=rid))}
    resumed = loop.AgentV6Runtime(rt.registry.adapter, rt.artifacts.path.parent,
        OfflineMockTransport([finish("可以。"), explicit, finish("好的。")], private=True))
    try:
        followup = resumed.run_turn("还可以核对其他项目吗？")
        assert followup.answer == "可以。" and not followup.state.review_request_ids
        assert not followup.state.review_cards
        assert resumed.run_turn("再看原确认卡。").answer == notified.answer
        assert resumed.run_turn("谢谢。").answer == "好的。"
        ctx = VerificationContext(rt.artifacts, resumed.sessions.trace(), {}, rt.registry.adapter.store.root,
                                  {}, {n: {} for n in range(1, 6)})
        assert not ResponseFidelityVerifier().verify(ctx)
        assert not AsyncAndHitlVerifier().verify(ctx)
    finally:
        resumed.close()


def test_unacknowledged_approval_retries_with_ordered_notices_and_no_duplicate_host_line(rt):
    queue = rt.registry.hitl
    request = ask(queue)
    rt.registry.bus.publish(EventEnvelope(thread=rt.registry.thread, source=EventSource(type="host", sender="desk"),
        kind="message", event_type="notice", correlation="review", dedupe_key="notice", payload={"message": "核对桩号"}))
    decide(queue, request)
    rt.transport = OfflineMockTransport([], private=True)
    assert rt.run_turn("收取结果。").delivery_status == "incomplete"
    assert len(rt.registry.bus.prepare(rt.registry.thread).events) == 2
    outcome = f"{request['request_id']} 人工复核通过，仅对本项有效。"
    rt.transport = OfflineMockTransport([finish(outcome + "\n请核对起点。"), finish("好的。")], private=True)
    result = rt.run_turn("重试。")
    notice, decision = result.state.event_receipts
    assert "核对桩号" in notice.text and decision.text == outcome
    assert result.answer.splitlines() == [notice.text, outcome, "请核对起点。"]
    assert not rt.registry.bus.prepare(rt.registry.thread).events
    assert rt.run_turn("谢谢。").answer == "好的。"


@pytest.mark.parametrize("status", ["rejected", "expired"])
def test_blocking_card_suppresses_even_benign_prose_across_turns(rt, status):
    queue = rt.registry.hitl
    request = ask(queue)
    if status == "expired":
        queue.get(request["request_id"], now=request["expires_at"])
    else:
        decide(queue, request, action="reject")
    ask(queue, key="other")
    rt.transport = OfflineMockTransport([finish("应核对桩号。"), finish("继续核对。")], private=True)
    for text in ("收取通知", "继续"):
        turn = rt.run_turn(text)
        assert {card.status for card in turn.state.review_cards} == {status, "pending"}
        assert "核对" not in turn.answer


def review_state(status="pending"):
    card = ReviewCard(request_id="hitl_" + "a" * 32, status=status, fallback_policy="hold_l1_only")
    return SessionState(session_id="test", project_id="project", data_version="1", parameter_version="1",
                        review_cards=[card])


@pytest.mark.parametrize("claim", ["人工确认通过", "人工复核通过", "已确认通过", "已获批", "复核通过", "确认通过",
                                   "人工复核已通过", "已审批", "已写入"])
def test_pending_card_suppresses_false_prose_even_after_a_negated_clause(claim):
    rendered = render_host_delivery(review_state(), None, answer=f"尚未人工确认通过。补充说明，{claim}。")
    assert rendered.endswith("待人工复核。") and "补充说明" not in rendered


def test_review_preserves_negated_explanation_but_never_overrides_write_or_job_restrictions():
    state = review_state()
    answer = "尚未人工确认通过，不能据此签发。"
    assert render_host_delivery(state, None, answer=answer).endswith(answer)
    approved = review_state("approved")
    assert "已派工" not in render_host_delivery(approved, None, answer="本项已派工。")
    denied = failure("manage_background_job", "stale_job_result", "已过期")
    assert answer not in render_host_delivery(approved, None, answer=answer, receipts=[denied])
    for status in ("cancelled", "completed"):
        approved.job_cards = [JobCard(job_id="job_" + "b" * 32, status=status, progress=100,
                                      stale_for_active_scope=status == "completed")]
        assert answer not in render_host_delivery(approved, None, answer=answer)


def test_penultimate_rejection_warns_inside_delivery_check_and_preserves_reason(tmp_path):
    script = [finish("尚待核对。", "plan")] * 7 + [finish("目前没有可核验的方案。")]
    with _runtime(tmp_path, script, profile="research_v4") as runtime:
        result = runtime.run_turn("解释一下。", required=[])
        assert result.delivery_status == "complete" and result.state.step == 8
        assert result.gate_codes == ["missing_artifact"] * 7
        requests = runtime.transport.requests
        assert "不要再调用" not in requests[-2]["messages"][-1]["content"]
        warning, end, _ = requests[-1]["messages"][-1]["content"].partition("</delivery_check>")
        assert warning.startswith("<delivery_check>") and end
        assert result.gate_failures[-1] in warning
        assert all(word in warning for word in ("最后一步", "不要再调用任何工具", "立即"))


@pytest.mark.parametrize("kinds, tip", [(("inventory", "readiness"), "补充"), (("readiness", "plan"), "支出")])
def test_incomplete_planning_turn_offers_a_relevant_followup(kinds, tip):
    receipts = [ToolReceipt(ok=True, tool_name="lookup", artifact_kind=kind, status="partial", summary="内部字段")
                for kind in kinds]
    for reason in ("最后一步保留给交付", "本轮工具调用预算不足", "引用的成果缺失或校验失败"):
        answer = loop._format_incomplete_answer(review_state(), receipts, [reason])
        assert tip in answer.partition("下一步，")[2] and "PCI" not in answer and "内部字段" not in answer


def test_workbench_explanations_have_no_new_delivery_claims():
    prompt = (ROOT / PROMPT).read_text(encoding="utf-8")
    assert "只返回一个 JSON 对象" in prompt and "Markdown" in prompt
    instruction, = [line for line in prompt.splitlines() if "解释性追问" in line]
    for term in ('"deliverables":[]', '"artifact_ids":[]', "省略", "plan_level", "budget_yuan", "strategy",
                 "spend_yuan", "horizon_years"):
        assert term in instruction


def test_pre_followup_prompt_resumes_with_its_exact_base_only():
    flags = FeatureFlags(prompt_variant="workbench")
    current = ContextManager(flags=flags)
    saved = "\n".join(line for line in current.system["content"].splitlines()
                      if not line.startswith(("- 正文只写在 answer", "- 纯解释性追问")))
    assert saved != current.system["content"]
    assert ContextManager(flags=flags, saved_system_prompt=saved).system["content"] == saved
    altered = saved.replace("道路养护研究助手", "改写的提示")
    assert ContextManager(flags=flags, saved_system_prompt=altered).system == current.system
