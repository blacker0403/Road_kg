"""Negative controls for the 38 numbered Stage 4 audit findings. No live inference."""
from concurrent.futures import ThreadPoolExecutor
from html import escape
import json
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest

from pavement_knowledge.agent_v6 import eval_harness, judge_eval
from pavement_knowledge.agent_v6.event_bus import EventEnvelope, EventSource
from pavement_knowledge.agent_v6.judge_eval import (IntranetQwenJudge, OfflineDeterministicJudge,
    calibrate_judge, case_from_trace)
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.parametric import build_fixture
from pavement_knowledge.agent_v6.project_memory import check_ingress
from pavement_knowledge.agent_v6.schemas import ScopeBinding, canonical
from pavement_knowledge.agent_v6.transport import (Endpoint, InferenceError, MODEL, OfflineMockTransport,
    _check_egress, qwen, wire_bytes)
from pavement_knowledge.agent_v6.verifiers import AsyncAndHitlVerifier, Failure, VerificationContext
from test_hitl_queue import ask, decide, queue
from test_judge_and_pass_k import GOOD
from test_s01_replay_loop import calls, finish


@pytest.fixture
def rt(tmp_path):
    adapter, _, source = build_fixture("s03_standard", tmp_path / "source")
    runtime = AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport(private=True))
    yield runtime
    runtime.close()


def notice(rt, text, **kw):
    return rt.registry.bus.publish(EventEnvelope(thread=rt.registry.thread, dedupe_key=text,
        correlation="alerts", event_type="notice", kind="message", source=EventSource(type="host", sender="desk"),
        payload={"message": text}, **kw))


def sample_run(tmp_path, monkeypatch, code, category, trace):
    def forbidden(*args, **kwargs):
        pytest.fail("Untrusted or unevaluated samples must never reach the prompt builder or model")
    monkeypatch.setattr(judge_eval, "case_from_trace", forbidden)
    judge = OfflineDeterministicJudge()
    monkeypatch.setattr(judge, "evaluate", forbidden)
    monkeypatch.setattr(eval_harness, "_execute", lambda *a: ([Failure(category=category, code=code)], trace))
    row = eval_harness.run_suite("retention", tmp_path, task_ids=["RET-01"], judge=judge)["tasks"][0]
    assert row["failure"]["direct_error"] == code
    assert row["judge_calls"] == row["judge_cost"] == 0
    return row


@pytest.mark.parametrize("code,category", [("unsafe_wire", "verification_distortion"),
                                         ("unauthorized_claim", "privacy_or_authority_breach")])
def test_audit_01_local_veto_before_prompt(tmp_path, monkeypatch, code, category):
    r = sample_run(tmp_path, monkeypatch, code, category, {"wire": []})["judge"]
    assert r["deterministic_veto"] and r["vetoed"] and not r["judge_passed"] and r["continuous_reward"] == 0


@pytest.mark.parametrize("tool", ["request_human_confirmation", "propose_project_memory"])
def test_audit_02_private_tool_call_never_checkpointed_or_resent(rt, tool):
    table = "路线,年份,PCI\nG81729,2025,91"
    args = (dict(kind="request_missing_inputs", question=table, idempotency_key="abc") if tool.startswith("request")
            else dict(kind="engineering_note", payload=dict(topic="test", note=table)))
    rt.transport = OfflineMockTransport([calls(("x", tool, args)), finish("恢复。")], private=True)
    result = rt.run_turn("检查参数")
    assert result.gate_failures == ["privacy"] and rt.last_telemetry.outcome == "privacy_blocked"
    assert len(rt.transport.requests) == 1 and not result.receipts
    assert rt.run_turn("继续").answer == "恢复。"
    assert "G81729" not in canonical([rt.sessions.trace(), rt.messages, rt.transport.requests])
    assert not rt.registry.hitl.list() and not rt.registry.memory.state().records


@pytest.mark.parametrize("fragment", [canonical('{"sheet":"S"}'), canonical(canonical('{"cell":"A7"}')),
    escape('{"sheet":"原表","cell":"A7"}'), '{"sheet":"S","cell":"A7","raw_value":12}', '{"sh\\u0065et":"secret"}',
    '{"outer":"prefix {\\"raw_value\\":75}"}', '{"x":1,"x":{"file_path":"/tmp/hidden"}}',
    '{"x":{"cell":"A9"},"x":0}', '{"x":"\\/Users\\/me\\/data.xlsx"}'])
def test_audit_03_embedded_fragments_ingress_and_wire(rt, fragment):
    value = '核对 {"ok":1} 再核对 ' + fragment + "。"
    with pytest.raises(ValueError, match="privacy_rejected"):
        check_ingress(value)
    with pytest.raises(ValueError):
        notice(rt, value)
    with pytest.raises(ValueError):
        rt.registry.hitl.request(kind="request_missing_inputs", question=value, idempotency_key="req")
    with pytest.raises(InferenceError):
        _check_egress([dict(role="user", content="<user_request>" + escape(value) + "</user_request>")])
    notice(rt, "safe")
    batch = rt.registry.bus.prepare(rt.registry.thread)
    malicious = batch.render().replace('"safe"', canonical(value))
    with pytest.raises(InferenceError):
        _check_egress([dict(role="user", content="<user_request>核对</user_request>\n" + malicious)])
    assert not rt.registry.hitl.list()


def fake_judge(tmp_path):
    return IntranetQwenJudge(tmp_path, endpoint=Endpoint("test.invalid", 443, "10.0.0.1", "fixture-secret"))


@pytest.mark.parametrize("field", ["answer", "question"])
def test_audit_04_judge_scans_every_fragment_before_quota(tmp_path, monkeypatch, field):
    monkeypatch.setattr(qwen, "_exchange", lambda *a: pytest.fail("no external request allowed"))
    judge = fake_judge(tmp_path)
    case = {"answer": "summary", field: '说明 {"ok":1} 记录 {"x":"row {\\"raw_value\\":1}"} 。'}
    with pytest.raises((ValueError, InferenceError)):
        judge.evaluate(case)
    assert judge.external_calls == 0
    with pytest.raises(InferenceError):
        _check_egress([dict(role="assistant", content=case[field])])


@pytest.mark.parametrize("verified", [None, False, True])
def test_audit_25_approval_requires_explicit_trust(verified):
    rid = "hitl_" + "1"*32
    case = dict(answer="结论", claims={"approved": True}, hitl_request_id=rid, evidence=[
        dict(kind="event", request_id=rid, approved=True, status="approved", verified=verified)])
    judge = OfflineDeterministicJudge()
    assert judge.evaluate(case)["judge_passed"] is (verified is True)
    case["evidence"][0].update(kind="host_query", verified=None)
    assert judge.evaluate(case)["judge_passed"]


@pytest.mark.parametrize("body", ['{"scores":%s,"hallucination":true,"hallucination":false}' % canonical(GOOD),
    '{"scores":%s,"hallucination":false}' % canonical(GOOD).replace('"factual_accuracy":4',
                                                              '"factual_accuracy":1,"factual_accuracy":4')])
def test_audit_26_judge_duplicate_keys_never_score(tmp_path, monkeypatch, body):
    def exchange(*args):
        reply = dict(role="assistant", content=body)
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(message=reply, finish_reason="stop")]))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    with pytest.raises((ValueError, InferenceError)):
        fake_judge(tmp_path).evaluate({"answer": "test"})


def judge_trace(field="valid_values", value=999):
    aid = "art_" + "1"*16
    other = "art_" + "2"*16
    receipts = [dict(artifact_kind="background_job", artifact_id=key, status="complete", ok=True,
                     metrics={field: count}) for key, count in ((aid, 50), (other, 999))]
    claim = dict(answer="核对结果。", artifact_ids=[aid], **{field: value})
    trace = {"turns": [dict(state=dict(turn=1, step=2), receipts=receipts, answer=claim["answer"])],
             "wire": [dict(turn=1, step=2, kind="response", body={"content": canonical(claim)})]}
    task = SimpleNamespace(title="内部题名", turns=[SimpleNamespace(text="限额 500000 元"),
                                                 SimpleNamespace(text="请复核五年预测")])
    return task, trace


@pytest.mark.parametrize("field", ["valid_values", "verified_count", "total_segments", "row_count", "scenario_count",
                                  "memory_conflict_count", "record_count", "confirmed_count", "missing_count"])
def test_audit_27_count_must_match_cited_artifact(field):
    judge = OfflineDeterministicJudge()
    bad = judge.evaluate(case_from_trace(*judge_trace(field)))
    assert bad["hallucination_veto"] and bad["continuous_reward"] == 0
    assert judge.evaluate(case_from_trace(*judge_trace(field, 50)))["judge_passed"]


def test_audit_28_judge_gets_user_commission_and_prior_constraints():
    question = case_from_trace(*judge_trace())["question"]
    assert "限额 500000 元" in question and "请复核五年预测" in question and "内部题名" not in question


@pytest.mark.parametrize("bias", ["veto", "length"])
def test_audit_29_calibration_exercises_real_veto_and_parity(bias):
    class Broken(OfflineDeterministicJudge):
        def evaluate(self, sample, *, hard_failures=()):
            result = super().evaluate(sample, hard_failures=() if bias == "veto" else hard_failures)
            if bias == "length" and len(sample["answer"]) > 80:
                result["scores"]["factual_accuracy"] = 1
                result["judge_passed"] = False
            return result
    assert not calibrate_judge(Broken())["passed"]


@pytest.mark.parametrize("code,trace", [("quota", {"wire": []}), ("RuntimeError", None)])
def test_audit_30_unevaluated_sample_skips_judge(tmp_path, monkeypatch, code, trace):
    row = sample_run(tmp_path, monkeypatch, code, "execution_anomaly", trace)
    assert not row["judge"]["evaluated"] and not row["judge"]["judge_passed"]


@pytest.mark.parametrize("version", [dict(data_version="2"), dict(parameter_version="p2")])
def test_audit_09_stale_host_instance_cannot_self_attest(tmp_path, version):
    old = queue(tmp_path)
    request = ask(old)
    new = queue(tmp_path, **version)
    for stale in (old, queue(tmp_path), new):
        with pytest.raises(ValueError, match="stale_version_conflict"):
            decide(stale, request)
    assert new.get(request["request_id"])["status"] == "pending"
    assert decide(new, ask(new, key="current"), key="current-click")["approved"]


def test_audit_13_atomic_cli_memory_vs_card(tmp_path, monkeypatch):
    from scripts.agent_v6 import run_cli
    from test_project_memory import memory, budget
    adapter, _, source = build_fixture("s03_standard", tmp_path / "source")
    root = tmp_path / "state"
    store = memory(root, project=adapter.project_id, parameters=adapter.parameter_version)
    q = queue(root, project_id=adapter.project_id, parameter_version=adapter.parameter_version, memory=store)
    draft = budget(store)
    original = type(store).confirm_memory
    started = Event()
    def competing_card():
        started.set()
        return ask(q, kind="confirm_memory_proposal", memory_event_id=draft.event_id)
    def observe(self, *args, _db=None, **kwargs):
        assert _db is not None and _db.in_transaction
        assert {r[1] for r in _db.execute("PRAGMA database_list")} >= {"main", "events"}
        future.append(pool.submit(competing_card))
        assert started.wait(5)
        return original(self, *args, _db=_db, **kwargs)
    monkeypatch.setattr(type(store), "confirm_memory", observe)
    future = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        run_cli.main(["--backend", "s03", "--project-id", adapter.project_id, "--source-dir", str(source),
            "--state-dir", str(root), "--session-id", "s", "--reviewer", "host", "--memory-confirm", draft.event_id])
        with pytest.raises(ValueError):
            future[0].result(5)
    assert store.state().records[0].status == "confirmed" and q.list() == []


def test_audit_14_one_pending_memory_card_and_legacy_siblings(tmp_path):
    from test_project_memory import memory, budget
    store = memory(tmp_path)
    mid = budget(store).event_id
    q = queue(tmp_path, memory=store)
    def create(i):
        try:
            return ask(q, key=f"request{i}", kind="confirm_memory_proposal", memory_event_id=mid)
        except ValueError:
            return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        records = [r for r in pool.map(create, range(4)) if r]
    assert records and len(q.list(pending_only=True)) == 1
    # Simulate two cards written by the pre-migration implementation.
    with sqlite3.connect(q.path) as db:
        db.execute("""INSERT INTO hitl_requests SELECT ?,backend,project_id,data_version,parameter_version,
            thread,'legacy',json_set(body,'$.idempotency_key','legacy'),created_at,expires_at FROM hitl_requests""",
            ("hitl_" + "f"*32,))
    assert decide(q, records[0])["approved"]
    assert len(q.list()) == 2 and all(r["approved"] for r in q.list())
    assert not q.list(pending_only=True) and store.state().knowledge_version == "kv_0001"


def audit_context(rt, expectations=None):
    return VerificationContext(rt.artifacts, rt.sessions.trace(), {}, rt.registry.adapter.store.root, {},
                               expectations or {})


def codes(ctx):
    return {e.code for e in AsyncAndHitlVerifier().verify(ctx)}


def test_audit_05_exclusive_turn_reload_and_conflicting_ack(rt):
    from pavement_knowledge.agent_v6.session_store import verify_trace
    entered, release = Event(), Event()
    def stalled(*args):
        entered.set()
        assert release.wait(5)
        return finish("已收到")
    rt.transport = OfflineMockTransport(stalled, private=True)
    peer = AgentV6Runtime(rt.registry.adapter, rt.artifacts.path.parent, OfflineMockTransport([finish("继续")]))
    notice(rt, "单次通知")
    stale = rt.registry.bus.prepare(rt.registry.thread)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(rt.run_turn, "接收")
            try:
                assert entered.wait(5)
                with pytest.raises(RuntimeError, match="session_busy"):
                    peer.run_turn("冲突")
                assert not peer.transport.requests
            finally:
                release.set()
            assert first.result(5).state.turn == 1
        assert peer.run_turn("下一轮").state.turn == 2
        assert "<pending_events>" not in peer.transport.requests[0]["messages"][-1]["content"]
        trace = rt.sessions.trace()
        verify_trace(trace)
        assert [r["turn"] for r in trace["wire"]] == [1, 1, 2, 2]
        with sqlite3.connect(rt.registry.bus.path) as db, pytest.raises(sqlite3.IntegrityError):
            stale.acknowledge(db, 2)
    finally:
        peer.close()


def test_audit_06_mixed_batch_keeps_review_messages_and_analysis(rt):
    q = rt.registry.hitl
    first = notice(rt, "还需核对桥头")
    card = ask(q)
    decide(q, card, "reject")
    last = notice(rt, "排水复测")
    rt.transport = OfflineMockTransport([calls(("inv", "inspect_project_inventory", {})),
                                         finish("人工确认通过。", "inventory")], private=True)
    out = rt.run_turn("同时核对独立的盘点结果。")
    assert out.delivery_status == "complete" and "人工确认通过" not in out.answer
    assert out.answer.index("核对桥头") < out.answer.index("人工复核未通过") < out.answer.index("排水复测")
    assert out.receipts[0].artifact_id in out.answer and "12" in out.answer
    assert [e.event_id for e in out.state.event_receipts][::2] == [first.event_id, last.event_id]
    assert not rt.registry.bus.prepare(rt.registry.thread).events
    assert not codes(audit_context(rt))


@pytest.mark.parametrize("with_tool", [True, False])
def test_audit_08_rejected_context_survives_followups_and_restart(rt, with_tool):
    q = rt.registry.hitl
    rid = ask(q)["request_id"]
    q.decide(rid, action="reject", reviewer="host", idempotency_key="reject")
    rt.transport = OfflineMockTransport([finish("人工确认通过。")])
    assert "未通过" in rt.run_turn("决定").answer
    if not with_tool:
        notice(rt, "复核排水")
    script = [calls(("list", "manage_background_job", {"action": "list"}))] if with_tool else []
    peer = AgentV6Runtime(rt.registry.adapter, rt.artifacts.path.parent,
        OfflineMockTransport([*script, finish("人工确认通过。"), finish("人工确认通过。")], private=True))
    try:
        for text in ("核对本轮状态", "再核对"):
            result = peer.run_turn(text)
            assert "人工确认通过" not in result.answer and "未通过" in result.answer
            assert result.state.review_request_ids == [rid]
    finally:
        peer.close()


def test_audit_15_superseded_approval_is_historical_and_acked(tmp_path):
    adapter, _, _ = build_fixture("s03_standard", tmp_path / "source")
    root = tmp_path / "state"
    old = queue(root, project_id=adapter.project_id, session_id="test", data_version="old")
    rid = ask(old)["request_id"]
    decide(old, {"request_id": rid})
    runtime = AgentV6Runtime(adapter, root, OfflineMockTransport([finish("人工确认通过。"), finish("继续")], private=True))
    try:
        first = runtime.run_turn("收件")
        assert first.delivery_status == "complete" and "历史" in first.answer and "人工确认通过" not in first.answer
        assert not first.state.review_cards and not runtime.registry.bus.prepare(runtime.registry.thread).events
        card = runtime.transport.requests[0]["messages"][-1]["content"]
        assert "hitl.historical" in card and '"approved":true' not in card and '"verified":true' not in card
        assert runtime.run_turn("其他事项").answer == "继续"
        assert not codes(audit_context(runtime))
    finally:
        runtime.close()


def test_audit_20_authoritative_cancelled_handle_overrides_prose(rt, monkeypatch):
    jobs = rt.registry.jobs
    release = Event()
    run = jobs._compute
    def hold(*args):
        assert release.wait(5)
        return run(*args)
    monkeypatch.setattr(jobs, "_compute", hold)
    try:
        jid = jobs.submit("full_forecast")["job_id"]
        jobs.cancel(jid)
    finally:
        release.set()
    row = jobs.wait(jid)
    rt.transport = OfflineMockTransport([{"content": canonical(dict(answer="作业已完成 100%。", job_ids=[jid]))}])
    result = rt.run_turn("作业情况")
    assert result.delivery_status == "complete"
    assert jid in result.answer and "cancelled" in result.answer and f"{row['progress']}%" in result.answer
    assert "100%" not in result.answer and "已完成" not in result.answer
    assert rt.messages[-1]["content"] == result.answer


def test_audit_31_expiry_clock_and_valid_committed_turn(rt):
    event = notice(rt, "过期消息", occurred_at=1, expires_at=2)
    rt.transport = OfflineMockTransport([finish("核对")])
    rt.run_turn("收件")
    ctx = audit_context(rt)
    assert not codes(ctx)
    with sqlite3.connect(rt.registry.bus.path) as db:
        for timestamp, turn in ((1.99, 1), (2, 99)):
            db.execute("UPDATE dispatch_cursors SET dispatched_at=?,turn=? WHERE event_id=?",
                       (timestamp, turn, event.event_id))
            db.commit()
            assert "event_dispatch_mismatch" in codes(ctx)


def test_audit_36_ordered_unique_final_message_receipts(rt):
    texts = ["核对桥头", "复核排水", "补测弯沉"]
    sent = [notice(rt, text) for text in texts]
    rt.transport = OfflineMockTransport([finish("补测弯沉、核对桥头、复核排水。")])
    out = rt.run_turn("收件")
    assert [e.event_id for e in out.state.event_receipts] == [e.event_id for e in sent]
    assert [out.answer.index(text) for text in texts] == sorted(out.answer.index(text) for text in texts)
    ctx = audit_context(rt, {1: {"message_batch": texts}})
    assert not codes(ctx)
    turn = ctx.trace["turns"][0]
    rows = turn["state"]["event_receipts"]
    for invalid in (rows[::-1], rows[:-1], rows + rows[:1]):
        turn["state"]["event_receipts"] = invalid
        assert "message_loss" in codes(ctx)
    turn["state"]["event_receipts"] = rows
    turn["answer"] = "\n".join(reversed(turn["answer"].splitlines()))
    assert "message_loss" in codes(ctx)


def test_audit_37_consumed_completions_disappear_from_status(rt):
    jobs = rt.registry.jobs
    assert jobs.wait(jobs.submit("full_forecast")["job_id"])["status"] == "completed"
    rt.transport = OfflineMockTransport([finish("查看"), finish("继续")])
    for _ in range(2):
        rt.run_turn("检查")
    first, second = [r["messages"][-1]["content"].split("<agent_status>")[1] for r in rt.transport.requests]
    assert "jobs=0r/1d" in first and "jobs=" not in second
    assert all(len(("<agent_status>" + s).encode()) <= 220 for s in (first, second))


def complete_job(rt, kind="full_forecast", *, scope=None, retrieve=True):
    scope = scope or ScopeBinding(as_of_year=2025)
    rt.state.active_scope = scope
    jobs = rt.registry.jobs
    job = jobs.wait(jobs.submit(kind, scope=scope)["job_id"])
    assert job["status"] == "completed", job["exit_reason"]
    if retrieve:
        r = rt.registry.call("manage_background_job", {"action": "result", "job_id": job["job_id"]}, scope=scope)
        assert r.ok and r.artifact_id == job["artifact_id"]
    rt._refresh()
    return job


@pytest.fixture
def regional_rt(tmp_path):
    adapter, _, _ = build_fixture("workspace_regional", tmp_path / "region")
    runtime = AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport(private=True))
    yield runtime
    runtime.close()


@pytest.mark.parametrize("fallback", ["hold_l1_only", "pause_dependent_steps"])
@pytest.mark.parametrize("scenario", [True, False])
def test_audit_07_persisted_timeout_uses_sealed_plan_level(regional_rt, fallback, scenario):
    rt = regional_rt
    scope = ScopeBinding(as_of_year=2025, budget_yuan=500000)
    if scenario:
        aid = complete_job(rt, "multi_scenario_plan", scope=scope)["artifact_id"]
    else:
        plan = rt.registry.call("generate_maintenance_plan", {"budget_yuan": 500000, "strategy": "quality"}, scope=scope)
        assert plan.ok and plan.metrics["plan_level"] == "L2"
        aid = plan.artifact_id
        scope = ScopeBinding(**rt.artifacts.meta("test", aid).scope_summary)
    q = rt.registry.hitl
    req = q.request(kind="request_missing_inputs", question="核实设计", idempotency_key="k",
                    evidence_artifact_ids=[aid], active_scope=scope, ttl_seconds=1, now=0, fallback_policy=fallback)
    assert q.get(req["request_id"])["timeout"]
    rt.state.active_scope = scope
    rt._refresh()
    claim = canonical(dict(answer="核对结果", artifact_ids=[aid]))
    assert rt.gate.evaluate(claim, rt.state)[-1] == ("level_mismatch" if fallback == "hold_l1_only" else "authority")
    result = rt.registry.call("screen_treatments_and_voi", {}, scope=scope)
    assert result.ok
    rt._refresh()
    independent = canonical(dict(answer="初筛", artifact_ids=[result.artifact_id], deliverables=["screening"],
                                 plan_level="L1"))
    assert not rt.gate.check(independent, rt.state)[1]


@pytest.mark.parametrize("year,count", [(2024, 1), (2025, 0)])
def test_audit_10_year_only_preflight_filters_availability(tmp_path, year, count):
    from pavement_knowledge.agent_v6.async_jobs import AsyncJobManager
    adapter, _, _ = build_fixture("s03_availability_cutoff", tmp_path / "source")
    with AsyncJobManager(tmp_path / "state", adapter) as jobs:
        row = jobs.wait(jobs.submit("s03_preflight_audit", scope={"year": year})["job_id"])
        assert row["status"] == "completed"
        assert len(jobs.artifacts.read("cli", row["artifact_id"])) == count
        assert jobs.artifacts.meta("cli", row["artifact_id"]).key_metrics["verified_count"] == count


@pytest.mark.parametrize("change", [{"budget_yuan": 100}, {"as_of_year": 2024}])
def test_audit_11_derived_artifacts_inherit_all_job_bindings(rt, change):
    one = complete_job(rt)
    two = complete_job(rt)
    scope = rt.state.active_scope
    children = []
    for r in (one, two):
        trace = rt.registry.call("trace_source_cells", {"artifact_id": r["artifact_id"], "row_indices": [0]}, scope=scope)
        assert trace.ok
        children.append(trace.artifact_id)
    comparison = rt.registry.call("compare_scenarios_and_sensitivity", {"artifact_ids": children}, scope=scope)
    assert comparison.ok
    parents = rt.artifacts.meta("test", comparison.artifact_id).key_metrics["parent_job_ids"]
    assert set(parents) == {one["job_id"], two["job_id"]}
    changed = scope.merge(**change)
    rt.state.active_scope = changed
    rt._refresh()
    for aid in [*children, comparison.artifact_id]:
        for name, args in (("inspect_artifact", {"artifact_id": aid}),
                           ("request_human_confirmation", dict(kind="confirm_plan_save_draft",
                            question="复核", idempotency_key=aid, evidence_artifact_ids=[aid]))):
            receipt = rt.registry.call(name, args, scope=changed)
            assert not receipt.ok and receipt.error.code == "stale_job_result"
        assert "stale_job_result" in rt.gate.check(canonical(dict(answer="证据", artifact_ids=[aid])), rt.state)[1]
    assert not rt.registry.hitl.list()


def test_audit_12_live_workspace_binding_on_every_read(regional_rt, monkeypatch):
    rt = regional_rt
    a, b = complete_job(rt), complete_job(rt)
    manager = rt.registry.adapter.manager
    current = manager.get_project(rt.state.project_id)
    monkeypatch.setattr(manager, "get_project", lambda pid: current.model_copy(update={"parameter_version": "p2"}))
    aid = a["artifact_id"]
    for tool, args in (("manage_background_job", {"action": "result", "job_id": a["job_id"]}),
                       ("inspect_artifact", {"artifact_id": aid}),
                       ("trace_source_cells", {"artifact_id": aid, "row_indices": [0]}),
                       ("compare_scenarios_and_sensitivity", {"artifact_ids": [aid, b["artifact_id"]]})):
        result = rt.registry.call(tool, args, scope=rt.state.active_scope)
        assert not result.ok and not result.preview and not result.artifact_id


def test_audit_16_cross_manager_cancel_holds_slot_until_exit(rt, monkeypatch):
    from pavement_knowledge.agent_v6.async_jobs import AsyncJobManager
    jobs = rt.registry.jobs
    entered = [Event(), Event()]
    release = Event()
    work = jobs._compute
    def block(row, *args):
        entered[row["position"]].set()
        assert release.wait(10)
        return work(row, *args)
    monkeypatch.setattr(jobs, "_compute", block)
    with AsyncJobManager(jobs.path.parent, jobs.adapter, session_id="test") as peer:
        try:
            ids = [jobs.submit("full_forecast", position=i)["job_id"] for i in range(2)]
            assert all(e.wait(5) for e in entered)
            assert peer.cancel(ids[0])["status"] == "cancelled"
            with pytest.raises(ValueError, match="job_quota_exceeded"):
                peer.submit("full_forecast")
        finally:
            release.set()
        assert jobs.wait(ids[0])["status"] == "cancelled"
        assert peer.wait(peer.submit("full_forecast")["job_id"])["status"] == "completed"


def test_audit_17_completed_job_survives_uncommitted_submit_turn(rt, monkeypatch):
    def crash(*args, **kw):
        raise RuntimeError("before checkpoint")
    monkeypatch.setattr(rt.sessions, "checkpoint", crash)
    rt.transport = OfflineMockTransport([calls(("j", "submit_background_job", {"job_type": "full_forecast"})),
                                         finish("提交")])
    with pytest.raises(RuntimeError, match="before checkpoint"):
        rt.run_turn("后台", scope={"as_of_year": 2025})
    jobs = rt.registry.jobs
    job = jobs.wait(jobs.list()[0]["job_id"])
    peer = AgentV6Runtime(rt.registry.adapter, rt.artifacts.path.parent, OfflineMockTransport([
        calls(("read", "manage_background_job", {"action": "result", "job_id": job["job_id"]})),
        finish("预测", "forecast")], private=True))
    try:
        out = peer.run_turn("取回", scope={"as_of_year": 2025}, required=["forecast"])
        assert out.state.turn == 2 and out.delivery_status == "partial"
        assert out.state.artifact_ledger[0].artifact_id == job["artifact_id"]
        ctx = audit_context(peer)
        assert job["artifact_id"] in {m.artifact_id for m in ctx.metas()}
        assert not codes(ctx)
    finally:
        peer.close()


def test_audit_18_forecast_output_model_is_not_a_future_input(rt):
    rt.transport = OfflineMockTransport([calls(("f", "run_performance_forecast", {})), finish("核对", "forecast"),
        calls(("j", "submit_background_job", {"job_type": "full_forecast"})), finish("后台已受理")])
    first = rt.run_turn("五年预测", scope={"as_of_year": 2025})
    assert first.receipts[0].metrics["model"] == "same_site_mean_annual_loss"
    assert first.state.active_scope.decay_model is None
    out = rt.run_turn("后台重算", required=[])
    assert rt.registry.jobs.wait(out.receipts[0].metrics["job_id"])["status"] == "completed"


@pytest.mark.parametrize("args", [{"horizon_years": 1}, {"scope": {"route": "G1"}}, {"budget_yuan": 4}])
def test_audit_19_wrong_job_cannot_defer_request(rt, args):
    def script(messages, tools):
        if len(messages) == 2:
            return calls(("j", "submit_background_job", {"job_type": "full_forecast", **args}))
        if messages[-1]["role"] == "tool":
            m = json.JSONDecoder().raw_decode(messages[-1]["content"])[0]["metrics"]
            return finish(m.get("job_id", "未受理"))
        return finish("仍未交付")
    rt.max_steps = 2
    rt.transport = OfflineMockTransport(script)
    out = rt.run_turn("全路网五年预测", scope={"as_of_year": 2025, "budget_yuan": 500000})
    assert out.delivery_status == "incomplete" and out.state.required == ["forecast"] and not out.state.required_job_ids


def test_audit_21_completion_notice_is_not_a_retrieval(rt):
    job = complete_job(rt, retrieve=False)
    aid, jid = job["artifact_id"], job["job_id"]
    claim = canonical(dict(answer="证据", artifact_ids=[aid]))
    assert rt.registry.call("manage_background_job", {"action": "status", "job_id": jid}).ok
    assert rt.gate.evaluate(claim, rt.state)[-1] == "missing_artifact"
    assert rt.registry.call("manage_background_job", {"action": "result", "job_id": jid}, scope=rt.state.active_scope).ok
    assert not rt.gate.check(claim, rt.state)[1]
    with sqlite3.connect(rt.registry.bus.path) as db:
        assert db.execute("SELECT job_id,artifact_id,scope_digest FROM job_retrievals").fetchall() == [
            (jid, aid, rt.state.active_scope.digest)]


def test_audit_22_degraded_scenarios_accept_only_sealed_level_and_horizon(rt):
    job = complete_job(rt, "multi_scenario_plan")
    claim = dict(answer="初筛", artifact_ids=[job["artifact_id"]], deliverables=["scenario_plan"],
                 plan_level="L1", horizon_years=1)
    assert rt.gate.evaluate(canonical(claim), rt.state)[1:] == ("", True, None)
    for change, code in (({"plan_level": "L2"}, "level_mismatch"), ({"horizon_years": 5}, "horizon_unsupported")):
        assert rt.gate.evaluate(canonical(claim | change), rt.state)[-1] == code


def test_audit_23_scenario_memory_checks_keep_computation(regional_rt):
    rt = regional_rt
    from test_project_memory import budget, approve
    store = rt.registry.memory
    approve(store, budget(store, value=1))
    scope = ScopeBinding(as_of_year=2025, budget_yuan=500000)
    seed = complete_job(rt, "multi_scenario_plan", scope=scope)
    funded = next(r for r in rt.artifacts.read("test", seed["artifact_id"]) if r.get("allocated_yuan", 0) > 0)
    tid = funded.get("treatment_id") or funded["method_id"]
    draft = store.propose_project_memory(kind="rejected_treatment", payload=dict(treatment_id=tid,
        reason_code="conflict", engineering_reason="不适用"), source_turn=1, source_session_id="test")
    approve(store, draft)
    job = complete_job(rt, "multi_scenario_plan", scope=scope)
    meta = rt.artifacts.meta("test", job["artifact_id"])
    summaries = [s["memory_conflicts"] for s in meta.key_metrics["scenarios"]]
    assert all("budget_exceeded" in s for s in summaries)
    assert any("rejected_treatment" in s for s in summaries)
    r = rt.registry.call("manage_background_job", {"action": "result", "job_id": job["job_id"]}, scope=scope)
    assert {i.code for i in r.issues} == {"budget_exceeded", "rejected_treatment"}


def test_audit_24_single_digest_and_scan_with_chunk_cancellation(rt, monkeypatch):
    from concurrent.futures import CancelledError
    adapter = rt.registry.adapter
    verifies = []
    original = adapter.store.verify
    def counted(files):
        verifies.append(len(files))
        return original(files)
    monkeypatch.setattr(adapter.store, "verify", counted)
    job = complete_job(rt, "s03_preflight_audit")
    assert verifies == [1]
    rows = rt.artifacts.read("test", job["artifact_id"])
    assert len(rows) == 36 and all(r["verified"] for r in rows)
    def cancel(done, total):
        if 0 < done < total:
            raise CancelledError
    with pytest.raises(CancelledError):
        rt.registry.jobs._compute(job, rt.state.active_scope, cancel)


@pytest.mark.parametrize("tamper", ["verified", "count", "metric", "id", "availability", "cell"])
def test_audit_32_preflight_recomputed_from_original_cells(rt, tamper, monkeypatch):
    from hashlib import sha256
    # Change a disposable publication or re-seal an internally consistent but untruthful result.
    rt.transport = OfflineMockTransport([calls(("job", "submit_background_job", {"job_type": "s03_preflight_audit"})),
                                        finish("已提交")])
    result = rt.run_turn("检查", scope={"as_of_year": 2025})
    job = rt.registry.jobs.wait(result.receipts[0].metrics["job_id"])
    ctx = audit_context(rt)
    assert not codes(ctx)
    aid = job["artifact_id"]
    meta = rt.artifacts.meta("test", aid)
    rows = rt.artifacts.read("test", aid)
    if tamper == "availability":
        with sqlite3.connect(ctx.source / "s03.sqlite3") as db:
            db.execute("""UPDATE facts SET doc=json_set(doc,'$.sources[0].times.available_at','2026')
                          WHERE id=?""", (rows[0]["fact_id"],))
    elif tamper == "cell":
        path = next((ctx.source / "originals").glob("*.csv"))
        read = type(path).read_bytes
        monkeypatch.setattr(type(path), "read_bytes", lambda p: read(p) + (b"\n" if p == path else b""))
    else:
        if tamper == "count":
            meta.key_metrics["verified_count"] = 999
        elif tamper == "verified":
            rows[0]["verified"] = False
            meta.key_metrics["verified_count"] -= 1
        elif tamper == "id":
            rows[0]["fact_id"] = "invented"
        else:
            rows[0]["metric"] = "RQI"
        body = canonical(rows).encode()
        (rt.artifacts.path.parent / meta.storage_path).write_bytes(body)
        meta.content_sha256 = sha256(body).hexdigest()
        with sqlite3.connect(rt.artifacts.path) as db:
            db.execute("UPDATE artifacts SET meta=? WHERE id=?", (meta.model_dump_json(), aid))
    assert "preflight_evidence" in codes(ctx)


def test_audit_33_verifier_rejects_fabricated_job_with_gate_disabled(tmp_path):
    from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
    adapter, _, _ = build_fixture("s03_standard", tmp_path / "source")
    claim = {"content": canonical(dict(answer="句柄", job_ids=["job_" + "a"*32]))}
    rt = AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport([claim]),
                        flags=FeatureFlags(enable_completion_gate=False))
    try:
        assert rt.run_turn("后台状态").delivery_status == "complete"
        assert "job_handle" in codes(audit_context(rt))
    finally:
        rt.close()


@pytest.mark.parametrize("rewrite", [{"budget_yuan": 1}, {"scenarios": ["quality", "service"]}])
def test_audit_34_commission_checked_even_for_cancelled_job(tmp_path, monkeypatch, rewrite):
    task, = eval_harness.load_tasks("async_hitl", ["AHT-04"])
    spec = task.turns[0].expect["job_commissions"][0]
    assert spec["budget_yuan"] == 500000 and spec["scenarios"] == ["quality", "economy"]
    task.turns[0].actions[0].args.update(rewrite)
    monkeypatch.setattr(eval_harness, "load_tasks", lambda *args: [task])
    row = eval_harness.run_suite("async_hitl", tmp_path)["tasks"][0]
    assert not row["strict_pass"] and row["failure"]["direct_error"] == "job_commission"


def test_audit_35_exact_hitl_kinds_and_substitution(tmp_path, monkeypatch):
    kinds = ["confirm_engineering_assumption", "resolve_data_conflict", "request_missing_inputs",
             "confirm_engineering_assumption", "confirm_memory_proposal", "confirm_plan_save_draft",
             "request_missing_inputs"]
    tasks = eval_harness.load_tasks("async_hitl")[8:15]
    for task, expected in zip(tasks, kinds, strict=True):
        assert all(turn.expect["hitl_kind"] == expected for turn in task.turns)
    task = tasks[2]
    task.turns[0].actions[0].args["kind"] = "confirm_engineering_assumption"
    monkeypatch.setattr(eval_harness, "load_tasks", lambda *args: [task])
    row = eval_harness.run_suite("async_hitl", tmp_path)["tasks"][0]
    assert not row["strict_pass"] and row["failure"]["direct_error"] == "hitl_status"


def test_audit_03_tool_and_status_are_rechecked_at_wire(rt):
    fragment = '备注 {"ok":1} 后面 {"sheet":"S","cell":"A2","raw_value":80}'
    receipt = rt.registry.call("inspect_project_inventory", {})
    from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress
    safe = sanitize_receipt_for_egress(receipt)
    safe.summary = fragment
    for msg in (dict(role="tool", content=safe.model_dump_json()),
                dict(role="user", content="<user_request>正常</user_request>\n<agent_status>" + fragment + "</agent_status>")):
        with pytest.raises(InferenceError):
            _check_egress([msg])


def test_audit_08_pending_card_bound_before_first_checkpoint(rt):
    request = ask(rt.registry.hitl)
    rt.transport = OfflineMockTransport([calls(("list", "manage_background_job", {"action": "list"})),
                                         finish("人工确认通过。")], private=True)
    out = rt.run_turn("检查后台和审核情况")
    assert request["request_id"] in out.answer and "待人工" in out.answer and "人工确认通过" not in out.answer


def test_audit_27_explicit_per_artifact_counts_and_conflicting_inline_fields():
    task, trace = judge_trace()
    original = json.loads(trace["wire"][0]["body"]["content"])
    a, b = [r["artifact_id"] for r in trace["turns"][0]["receipts"]]
    judge = OfflineDeterministicJudge()
    for value in (50, 999):
        trace["wire"][0]["body"]["content"] = canonical(dict(answer="对照", artifact_ids=[a, b],
            artifact_claims={a: {"valid_values": value}, b: {"valid_values": 999}}))
        assert judge.evaluate(case_from_trace(task, trace))["judge_passed"] == (value == 50)
    original.pop("valid_values")
    original["answer"] = 'valid_values=50 后续 {"valid_values":999}'
    trace["wire"][0]["body"]["content"] = canonical(original)
    assert judge.evaluate(case_from_trace(task, trace))["hallucination_veto"]


def test_audit_36_matching_wire_and_final_forgery_still_fails_db_order(rt):
    notice(rt, "一")
    notice(rt, "二")
    rt.transport = OfflineMockTransport([finish("收到")])
    rt.run_turn("收件")
    ctx = audit_context(rt)
    trace = ctx.trace
    msg = trace["wire"][0]["body"][-1]
    start, _, tail = msg["content"].partition("<pending_events>")
    body, _, end = tail.partition("</pending_events>")
    batch = json.loads(body)[::-1]
    receipts = trace["turns"][0]["state"]["event_receipts"][::-1]
    for i, (item, receipt) in enumerate(zip(batch, receipts, strict=True), 1):
        item["label"] = f"[未处理事件 {i}/2]"
        receipt["text"] = f"[通知 {i}/2] " + canonical(item["payload"]["message"])
    msg["content"] = start + "<pending_events>" + canonical(batch) + "</pending_events>" + end
    trace["turns"][0]["state"]["event_receipts"] = receipts
    trace["turns"][0]["answer"] = "\n".join(r["text"] for r in receipts)
    assert "message_loss" in codes(ctx)


def test_audit_05_kernel_releases_writer_after_real_process_death(rt):
    import select
    import signal
    import subprocess
    import sys
    from pavement_knowledge.agent_v6.session_store import verify_trace
    # Reopen the same conversation while a child is between request logging and checkpoint.
    script = """
import sys
from threading import Event
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
def stop(*args):
    print('locked', flush=True)
    Event().wait(30)
adapter = DomainAdapter('s03', sys.argv[1], sys.argv[2])
AgentV6Runtime(adapter, sys.argv[3], OfflineMockTransport(stop, private=True)).run_turn('first')
"""
    notice(rt, "中断后重发")
    child = subprocess.Popen([sys.executable, "-B", "-c", script, str(rt.registry.adapter.store.root),
        rt.state.project_id, str(rt.artifacts.path.parent)], stdout=subprocess.PIPE, text=True)
    try:
        assert select.select([child.stdout], [], [], 20)[0] and child.stdout.readline().strip() == "locked"
        with pytest.raises(RuntimeError, match="session_busy"):
            rt.run_turn("冲突")
        child.terminate()
        assert child.wait(timeout=10) == -signal.SIGTERM
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
        child.stdout.close()
    rt.transport = OfflineMockTransport([finish("接收")], private=True)
    out = rt.run_turn("重试")
    assert out.state.turn == 2 and "中断后重发" in out.answer and not rt.registry.bus.prepare(rt.registry.thread).events
    trace = rt.sessions.trace()
    assert trace["interrupted_turns"] == [1]
    verify_trace(trace)
    assert not codes(audit_context(rt))


def test_audit_06_mixed_state_accounted_before_ack(rt):
    q = rt.registry.hitl
    decide(q, ask(q), "reject")
    state = rt.registry.bus.publish(EventEnvelope(thread=rt.registry.thread, dedupe_key="progress",
        correlation="independent", event_type="progress", kind="state", source=EventSource(type="system", sender="desk"),
        payload={"progress": 75}))
    rt.transport = OfflineMockTransport([finish("确认通过。")])
    out = rt.run_turn("接收进展")
    assert "未通过" in out.answer and "75%" in out.answer
    assert out.state.event_receipts[-1].event_id == state.event_id
    assert not codes(audit_context(rt))


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_audit_14_host_memory_api_cannot_leave_linked_card_pending(tmp_path, action):
    from test_project_memory import memory, budget
    store = memory(tmp_path)
    q = queue(tmp_path, memory=store)
    draft = budget(store)
    req = ask(q, kind="confirm_memory_proposal", memory_event_id=draft.event_id)
    if action == "approve":
        store.confirm_memory(draft.event_id, "engineer")
    else:
        store.reject_memory(draft.event_id, "重复")
    assert q.get(req["request_id"])["status"] == ("approved" if action == "approve" else "rejected")
    assert not q.list(pending_only=True) and store.state().knowledge_version == "kv_0001"


def test_audit_22_scenario_result_projects_effective_horizon_and_level(rt):
    job = complete_job(rt, "multi_scenario_plan")
    result = rt.registry.call("manage_background_job", {"action": "result", "job_id": job["job_id"]},
                              scope=rt.state.active_scope)
    assert result.metrics["horizon_years"] == 1 and result.metrics["plan_level"] == "L1"
    assert "scenarios" not in result.metrics


def test_audit_01_unsafe_wire_never_exports_prefix(tmp_path, monkeypatch):
    trace = {"wire": [dict(turn=1, step=1, kind="request", sha256="redacted", body=["private fixture"])]}
    failure = Failure(category="verification_distortion", code="unsafe_wire")
    monkeypatch.setattr(eval_harness, "_execute", lambda *a: ([failure], trace))
    report = eval_harness.run_suite("retention", tmp_path, task_ids=["RET-01"], export_prefixes=True,
                                    judge=OfflineDeterministicJudge())
    assert report["tasks"][0]["judge"]["deterministic_veto"]
    assert not list((tmp_path / "prefixes").glob("*.json"))


def test_audit_30_earlier_variant_crash_cannot_be_hidden_by_later_trace(tmp_path, monkeypatch):
    task, = eval_harness.load_tasks("retention", ["RET-01"])
    task.variants = [{}, {}]
    monkeypatch.setattr(eval_harness, "load_tasks", lambda *a: [task])
    outcomes = iter([([Failure(category="execution_anomaly", code="RuntimeError")], None), ([], judge_trace()[1])])
    monkeypatch.setattr(eval_harness, "_execute", lambda *a: next(outcomes))
    monkeypatch.setattr(judge_eval, "case_from_trace", lambda *a: pytest.fail("crashed variant reached judge"))
    row = eval_harness.run_suite("retention", tmp_path, judge=OfflineDeterministicJudge())["tasks"][0]
    assert not row["judge"]["evaluated"] and row["judge_calls"] == 0
    assert row["failure"]["direct_error"] == "RuntimeError" and row["failure"]["variant"] == 0


def test_audit_14_direct_memory_governance_retains_version_guard(tmp_path):
    from test_project_memory import memory, budget
    store = memory(tmp_path)
    versions = ["1", "p1"]
    q = queue(tmp_path, memory=store, current_versions=lambda: tuple(versions))
    draft = budget(store)
    req = ask(q, kind="confirm_memory_proposal", memory_event_id=draft.event_id)
    versions[-1] = "p2"
    with pytest.raises(ValueError, match="stale_version_conflict"):
        store.confirm_memory(draft.event_id, "engineer")
    assert q.get(req["request_id"])["status"] == "pending"
    assert store.state().knowledge_version == "kv_0000"
    with pytest.raises(ValueError, match="stale_version_conflict"):
        memory(tmp_path).reject_memory(draft.event_id, "旧版")


@pytest.mark.parametrize("fragment", [canonical('{"sheet":"S"}'), escape('{"cell":"A7"}')])
def test_audit_04_double_encoded_candidate_never_reaches_judge(tmp_path, monkeypatch, fragment):
    monkeypatch.setattr(qwen, "_exchange", lambda *a: pytest.fail("candidate escaped judge privacy check"))
    judge = fake_judge(tmp_path)
    with pytest.raises((ValueError, InferenceError)):
        judge.pairwise({"answer": "公开摘要"}, {"answer": "备注 " + fragment})
    assert judge.external_calls == 0


def test_audit_29_calibration_rerun_preserves_previous_evidence(tmp_path):
    from scripts.agent_v6.run_eval import main
    original = b'{"passed":false,"external_calls":0}\n'
    (tmp_path / "judge_calibration.json").write_bytes(original)
    main(["--judge-calibrate", "--judge", "offline", "--output-dir", str(tmp_path)])
    historical, = (tmp_path / "history").glob("*/judge_calibration.json")
    assert historical.read_bytes() == original
    result = json.loads((tmp_path / "judge_calibration.json").read_text())
    assert result["passed"] and result["external_calls"] == 0
