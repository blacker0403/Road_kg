"""Executable Stage 5 audit reproductions. All data, actors and ledgers are local fixtures."""
from hashlib import sha256
from html import unescape
import json

import pytest

from pavement_knowledge.agent_v6 import subagents
from pavement_knowledge.agent_v6.artifact_store import connect
from pavement_knowledge.agent_v6.guardrails import Delivery
from pavement_knowledge.agent_v6.project_memory import ProjectMemoryStore
from pavement_knowledge.agent_v6.reviewer_loop import ReviewerLoop, ReviewVerdict, candidate_key
from pavement_knowledge.agent_v6.schemas import ScopeBinding, canonical
from pavement_knowledge.agent_v6.subagents import SubagentManager, _offline_specialist
from pavement_knowledge.agent_v6.tools import Branch, export_openai_tools
from pavement_knowledge.agent_v6.transport import OfflineMockTransport, wire_bytes
from pavement_knowledge.agent_v6.verifiers import MultiAgentCollaborationVerifier
from test_s01_replay_loop import calls, finish
from test_stage4_audit_fixes import complete_job, regional_rt
from test_stage5_eval_and_ablation import capture
from test_subagents import rt


AUDIT = dict(role="evidence_auditor", goal="核对委托范围内的来源")
MEMORY = dict(role="normative_case_analyst", goal="检查现有记忆", constraints={"checks": ["project_memory"]})


def delegate(rt, branch=None, **kwargs):
    return rt.registry.call("delegate_subagent", branch or AUDIT, **kwargs)


def inventory(messages, tools):
    if len(messages) == 2:
        return calls(("check", "inspect_project_inventory", {}))
    return {"content": canonical({"evidence_artifact_ids": [json.loads(messages[-1]["content"])["artifact_id"]]})}


def run_script(rt, steps, **options):
    steps = iter(steps)

    def respond(messages, tools):
        item = next(steps)
        return item(messages, tools) if callable(item) else item

    rt.transport = OfflineMockTransport(respond, private=True)
    return rt.run_turn("核查本次交付", **options)


def test_01_reviewer_reads_host_scenario_ledger(rt):
    job = complete_job(rt, "multi_scenario_plan")
    result = run_script(rt, [{"content": canonical(dict(answer="L1 初筛", artifact_ids=[job["artifact_id"]],
        deliverables=["scenario_plan"], plan_level="L1", horizon_years=1))}], required=["scenario_plan"],
        scope={"as_of_year": 2025})
    row, = rt.registry.subagents.list()
    assert row["status"] == "completed", row["error_code"]
    assert not result.state.review_risk and result.delivery_status == "partial"
    assert rt.reviewer_loop.history[0].checked_artifact_ids == [job["artifact_id"]]
    assert not (rt.artifacts.path.parent / "subagents" / row["subagent_id"] / "v6_events.sqlite3").exists()


@pytest.mark.parametrize("version", ["data", "parameter"])
def test_02_inflight_release_change_blocks_plan(rt, monkeypatch, version):
    adapter = rt.registry.adapter
    original = adapter.current_versions()

    def change(messages, tools):
        current = ("next", original[1]) if version == "data" else (original[0], "next")
        monkeypatch.setattr(adapter, "current_versions", lambda: current)
        return _offline_specialist(messages, tools)

    rt.reviewer_loop.reviewer_transport = OfflineMockTransport(change)
    rt.max_steps = 2
    result = run_script(rt, [calls(("p", "generate_maintenance_plan", {"library_years": 1})),
        {"content": canonical(dict(answer="本期方案 L1", plan_level="L1", deliverables=["plan"]))}], required=["plan"])
    assert rt.registry.subagents.list()[0]["status"] == "stale_version"
    assert result.delivery_status == "incomplete" and "missing_artifact" in result.gate_codes
    assert not result.state.validated_artifact_ids and "本期方案" not in result.answer


@pytest.mark.parametrize("version,broken", [(2, False), (2, True), (3, False)])
def test_02_fixture_replays_publications_only_through_requested_version(tmp_path, version, broken):
    from pavement_knowledge.agent_v6.parametric import build_fixture
    adapter, truth, _ = build_fixture("s03_append_restore", tmp_path / "source",
                                     params={"version": version, "broken": broken})
    assert adapter.versions == list(range(1, version + 1))
    assert adapter.current_versions() == (str(version), adapter.parameter_version)
    assert truth["exclusions"] == (None if broken else 2 if version == 2 else 1)


def test_02_historical_mount_does_not_authorize_stale_delivery(tmp_path):
    from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    latest, _, source = build_fixture("s03_append_restore", tmp_path / "source")
    historical = DomainAdapter("s03", source, latest.project_id, "2")
    runtime = AgentV6Runtime(historical, tmp_path / "state", OfflineMockTransport())
    try:
        receipt = runtime.registry.call("inspect_project_inventory", {})
        assert receipt.ok and historical.current_versions()[0] == "3"
        runtime._refresh()
        outcome = runtime.gate.evaluate(finish("旧盘点", "inventory")["content"], runtime.state)
        assert outcome[-1] == "missing_artifact" and not runtime.state.validated_artifact_ids
    finally:
        runtime.close()


@pytest.mark.parametrize("field", ["backend", "project_id"])
def test_02_host_identity_change_blocks_inspection_and_delivery(rt, monkeypatch, field):
    receipt = rt.registry.call("inspect_project_inventory", {})
    rt._refresh()
    monkeypatch.setattr(rt.registry.adapter, field, "other")
    inspect = rt.registry.call("inspect_artifact", {"artifact_id": receipt.artifact_id})
    assert not inspect.ok and inspect.error.code == "stale_version_conflict"
    assert rt.gate.evaluate(finish("盘点", "inventory")["content"], rt.state)[-1] == "missing_artifact"


@pytest.mark.parametrize("kind,change", [
    ("plan", {"horizon_years": 1}), ("plan", {"budget_yuan": 10000}),
    ("plan", {"strategy": "economy"}), ("plan", {"metric": "RQI"}),
    ("forecast", {"decay_model": "exponential"}), ("forecast", {"horizon_years": 1}),
    ("screening", {"budget_yuan": 10000}), ("screening", {"metric": "RQI"}),
])
def test_03_report_cannot_rebind_planning_constraints(regional_rt, kind, change):
    rt = regional_rt
    name, args = {
        "plan": ("generate_maintenance_plan", {"library_years": 5, "budget_yuan": 500000, "strategy": "quality"}),
        "forecast": ("run_performance_forecast", {"horizon_years": 5}),
        "screening": ("screen_treatments_and_voi", {}),
    }[kind]
    source = rt.registry.call(name, args, scope={"as_of_year": 2025, "budget_yuan": 500000})
    assert source.ok, source.error
    bound = rt.registry._meta(source.artifact_id).scope_summary
    assert any(bound.get(k) != v for k, v in change.items()), bound
    receipt = delegate(rt, dict(AUDIT, input_artifact_ids=[source.artifact_id]), scope=bound | change)
    assert not receipt.ok and receipt.error.code == "stale_version_conflict"
    assert not rt.registry.subagents.list()


def test_03_host_audits_distinct_forecast_and_plan_commissions(regional_rt):
    rt = regional_rt
    result = run_script(rt, [calls(("forecast", "run_performance_forecast",
        {"scope": {"metric": "PCI"}, "decay_model": "markov"}),
        ("plan", "generate_maintenance_plan", {"scope": {"metric": "PQI"}, "strategy": "economy",
                                               "budget_yuan": 500000})),
        {"content": canonical(dict(answer="两项成果", plan_level="L2", deliverables=["forecast", "plan"]))}],
        required=["forecast", "plan"])
    assert result.delivery_status == "complete" and not result.state.review_risk
    verdict, = rt.reviewer_loop.history
    assert set(verdict.checked_artifact_ids) == {r.artifact_id for r in result.receipts}
    forecast = result.receipts[0].artifact_id
    assert not delegate(rt, dict(AUDIT, input_artifact_ids=[forecast]), scope=result.state.active_scope).ok


@pytest.mark.parametrize("empty", [False, True])
def test_04_race_without_winner_publishes_nothing(rt, empty):
    if empty:
        branch = MEMORY
    else:
        def partial(messages, tools):
            if len(messages) == 2:
                return inventory(messages, tools)
            answer = json.loads(inventory(messages, tools)["content"])
            return {"content": canonical(dict(answer, status="partial", missing_evidence=["cell_trace"]))}
        rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport(partial)
        branch = AUDIT
    result = delegate(rt, {"mode": "first_valid_winner", "branches": [branch, branch]})
    assert not result.ok
    manager = rt.registry.subagents
    rows = manager.list()
    assert len(rows) == 2 and not manager.group(rows[0]["group_id"]).winner_subagent_id
    assert not rt.artifacts.list(rt.state.session_id)
    assert all(not r["report_artifact_id"] and r["missing_evidence"] for r in rows)
    assert not any(r.get("verified_facts") or r.get("report_artifact_id") for r in result.preview)
    rt._refresh()
    assert rt.gate.evaluate(finish("候选", "subagent_report")["content"], rt.state)[-1] == "missing_artifact"


@pytest.mark.parametrize("expired", ["intent", "deadline"])
def test_05_register_sweeps_crashed_workers_after_restart(rt, monkeypatch, expired):
    reg, old = rt.registry, rt.registry.subagents
    clock = subagents.time()
    monkeypatch.setattr(subagents, "time", lambda: clock)
    spec = reg._task(Branch(**AUDIT, timeout_seconds=1), ScopeBinding())
    gid, runs = old._register([spec] * 3, "all_required", 1, 0)
    if expired == "intent":
        old._request([r.sid for r in runs], "parent_cancelled")
    reg.subagents = new = SubagentManager(old.state_dir, registry=reg, binding=reg._subagent_binding,
        artifact_store=rt.artifacts, backend=reg.backend, project_id=reg.adapter.project_id,
        session_id=reg.session_id, parent_prefix_sha256=old.parent_prefix_sha256)
    assert len(new.list(active_only=True)) == 3
    clock += 3
    result = delegate(rt, turn=2)
    assert result.ok, result.error
    assert not new.list(active_only=True)
    assert all(r["forced_reclaim"] and not r["cancel_acked"] for r in new.list(group_id=gid))


@pytest.mark.parametrize("verdict", ["revise", "escalate_hitl"])
@pytest.mark.parametrize("automatic", [True, False])
def test_06_later_blocker_revokes_explicit_pass(tmp_path, request, verdict, automatic):
    from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
    from test_reviewer_loop import runtime
    rt = runtime(tmp_path, [], flags=FeatureFlags(enable_reviewer_loop=automatic))
    request.addfinalizer(rt.close)
    source = rt.registry.call("inspect_project_inventory", {})
    aid = source.artifact_id
    candidate = Delivery(answer="盘点", artifact_ids=[aid], deliverables=["inventory"])
    action = dict(role="delivery_reviewer", goal="独立核查", input_artifact_ids=[aid],
                  candidate_delivery=candidate.model_dump(exclude_none=True))
    answers = iter(["pass", verdict])

    def reviewer(messages, tools):
        if len(messages) == 2:
            return calls(("read", "inspect_artifact", {"artifact_id": aid}))
        decision = next(answers)
        findings = [] if decision == "pass" else [dict(finding_id="b1", severity="blocker",
            category="omitted_requirement", fix_condition="人工核实覆盖", evidence_ref=aid)]
        return {"content": canonical(dict(review_verdict=dict(verdict=decision, findings=findings,
                                                               checked_artifact_ids=[aid])))}

    rt.reviewer_loop.reviewer_transport = OfflineMockTransport(reviewer)
    result = run_script(rt, [calls(("one", "delegate_subagent", action)),
        calls(("two", "delegate_subagent", action)), {"content": candidate.model_dump_json()}], required=["inventory"])
    assert [r.verdict for r in rt.reviewer_loop.history] == ["pass", verdict]
    assert candidate_key(candidate, [aid]) not in rt.reviewer_loop.passed
    assert result.state.review_risk == ("limit_reached" if verdict == "revise" else "escalate_hitl")
    assert result.delivery_status == "partial" and "人工复核" in result.answer


@pytest.mark.parametrize("later", ["pass", "revise"])
def test_06_parallel_result_cannot_supersede_escalation(later):
    reviews = ReviewerLoop()
    aid = "art_0123456789abcdef"
    key = candidate_key(Delivery(answer="待核", artifact_ids=[aid]), [aid])
    blocker = dict(finding_id="b", severity="blocker", category="omitted_requirement",
                   evidence_ref=aid, fix_condition="复核")
    for verdict in ("escalate_hitl", later):
        reviews.record(key, ReviewVerdict(verdict=verdict, checked_artifact_ids=[aid],
            findings=[] if verdict == "pass" else [blocker]), "art_fedcba9876543210")
    assert reviews.stop_reason == "escalate_hitl" and key not in reviews.passed


def test_07_required_failure_marks_implicit_delivery_partial(rt):
    rt.registry.subagents.transport_factory = lambda spec: OfflineMockTransport(
        inventory if spec.role == "evidence_auditor" else [{"content": "{}"}])
    action = dict(mode="all_required", branches=[AUDIT, MEMORY])
    result = run_script(rt, [calls(("two", "delegate_subagent", action)), finish("保留覆盖", "subagent_report")],
                        required=["subagent_report"])
    receipt, = result.receipts
    assert receipt.ok and receipt.status == "partial" and receipt.artifact_id
    assert result.delivery_status == "partial" and result.state.validated_artifact_ids == [receipt.artifact_id]
    # A later implicit citation has no delegation receipt in the new turn.
    followup = run_script(rt, [finish("沿用核查报告", "subagent_report")], required=["subagent_report"])
    assert not followup.receipts and followup.delivery_status == "partial"


def test_07_newer_host_inventory_wins_implicit_selection(rt):
    result = run_script(rt, [calls(("first", "delegate_subagent", AUDIT)),
        calls(("second", "inspect_project_inventory", {})), finish("盘点", "inventory")], required=["inventory"])
    assert result.delivery_status == "complete"
    assert result.state.validated_artifact_ids == [result.receipts[1].artifact_id]


def test_08_child_reasoning_never_replayed_or_logged(rt):
    child = OfflineMockTransport(inventory)
    rt.registry.subagents.transport_factory = lambda spec: child
    assert delegate(rt).ok
    assert len(child.requests) == 2
    assert "reasoning_content" not in canonical(child.requests)
    wire, = (rt.artifacts.path.parent / "subagents").glob("*/messages.jsonl")
    assert "reasoning_content" not in wire.read_text()


@pytest.mark.parametrize("text", ["source_file=survey.xlsx", "cell=G19", "raw_value=78.9",
    "SOURCE_FILE = local.xls", "原格 raw_value：91", "/private/tmp/local.csv", "电话 13800138000"])
def test_08_raw_gap_never_enters_handoff(rt, text):
    def unsafe(messages, tools):
        reply = inventory(messages, tools)
        if reply["content"]:
            reply["content"] = canonical(json.loads(reply["content"]) | {"missing_evidence": [text]})
        return reply

    rt.registry.subagents.transport_factory = lambda spec: OfflineMockTransport(unsafe, private=False)
    receipt = delegate(rt)
    row, = rt.registry.subagents.list()
    assert not receipt.ok and row["error_code"] == "privacy"
    assert not rt.artifacts.list(rt.state.session_id) and text not in receipt.model_dump_json()
    wire, = (rt.artifacts.path.parent / "subagents").glob("*/messages.jsonl")
    assert text not in wire.read_text()


def test_09_stale_confirmed_memory_preserves_caveat(rt):
    reg = rt.registry
    prior = ProjectMemoryStore(rt.artifacts.path.parent, backend=reg.backend,
        **(reg.binding | {"data_version": "older"}))
    event = prior.propose_project_memory(kind="engineering_note", payload={"topic": "补测", "note": "检查排水"},
                                         source_turn=1, source_session_id="prior")
    prior.confirm_memory(event.event_id, "host")
    source = reg.call("search_project_memory", {"include_stale": True})
    assert source.ok and source.preview
    receipt = delegate(rt, dict(MEMORY, input_artifact_ids=[source.artifact_id], constraints={}))
    assert receipt.ok
    fact, = receipt.preview[0]["verified_facts"]
    meta = reg._meta(fact["artifact_id"])
    row, = rt.artifacts.read(reg.session_id, fact["artifact_id"])
    assert row["status"] == "confirmed" and row["stale"] and meta.key_metrics["stale_count"] == 1
    assert fact["qualifier"] == "pending_hitl"
    for rows, metrics in [([row | {"stale": False}], meta.key_metrics), ([row], {"stale_count": 0})]:
        source = meta.model_copy(update={"key_metrics": metrics})
        assert subagents.evidence_facts(source, rows)[0].qualifier == "pending_hitl"


@pytest.mark.parametrize("tag", ["review_feedback", "delivery_check"])
def test_10_compaction_excludes_rejected_draft(rt, tag):
    messages = [{"role": "user", "content": "<user_request>原始请求</user_request>"},
                {"role": "assistant", "content": "退回的草案"},
                {"role": "user", "content": f"<{tag}>请补证据</{tag}>\n<agent_status>rev=1</agent_status>"},
                {"role": "assistant", "content": "最终决定"}]
    handoff = rt.context.handoff(messages, rt.state)
    assert handoff["decisions"] == ["最终决定"]
    assert handoff["failures"] == [{"code": tag, "message": "请补证据"}]


@pytest.mark.parametrize("count", [6, 10])
def test_11_reviewer_inspects_every_large_input(rt, count):
    ids = [rt.registry.call("inspect_project_inventory", {}, position=i).artifact_id for i in range(count)]
    receipt = rt.registry.review(Delivery(answer="核查上述成果", artifact_ids=ids), ids, ScopeBinding(), 1, [])
    row, = rt.registry.subagents.list()
    assert receipt.ok and row["tool_calls"] == count, row["error_code"]
    assert rt.reviewer_loop.history[-1].checked_artifact_ids == ids
    body, *_ = (rt.artifacts.path.parent / "subagents" / row["subagent_id"] / "messages.jsonl").read_text().splitlines()
    task = unescape(json.loads(body)["body"]["content"])
    assert json.loads(task.removeprefix("<user_request>").removesuffix("</user_request>"))["max_tool_calls"] == count + 2


@pytest.mark.parametrize("kind,also_cite,expected", [
    ("inventory", True, 0), ("plan", False, 1), ("scenario_plan", False, 1),
    ("comparison", False, 1), ("mixed", False, 1)])
def test_11_review_risk_uses_wrapped_domain_kinds(rt, kind, also_cite, expected):
    branch, scope = AUDIT.copy(), {}
    if kind == "plan":
        created = rt.registry.call("generate_maintenance_plan", {"library_years": 1})
        assert created.ok
        scope = rt.registry._meta(created.artifact_id).scope_summary
        branch.update(input_artifact_ids=[created.artifact_id])
    elif kind == "scenario_plan":
        job = complete_job(rt, "multi_scenario_plan")
        scope = rt.registry._meta(job["artifact_id"]).scope_summary
        branch.update(input_artifact_ids=[job["artifact_id"]])
    elif kind == "comparison":
        ids = [rt.registry.call("run_performance_forecast", {"horizon_years": n}).artifact_id for n in (1, 2)]
        comparison = rt.registry.call("compare_scenarios_and_sensitivity", dict(artifact_ids=ids,
                                       sensitivity_parameter="horizon_years"))
        assert comparison.ok, comparison.error
        scope = rt.registry._meta(comparison.artifact_id).scope_summary
        branch.update(input_artifact_ids=[comparison.artifact_id])
    elif kind == "mixed":
        branch.update(constraints=dict(checks=["inventory", "measured_query"]))

    def deliver(messages, tools):
        report = json.JSONDecoder().raw_decode(messages[-1]["content"])[0]
        ids = [report["artifact_id"]]
        if also_cite:
            ids.extend(f["artifact_id"] for f in report["preview"][0]["verified_facts"])
        return {"content": canonical(dict(answer="提交核查结果", artifact_ids=ids, deliverables=["subagent_report"]))}

    result = run_script(rt, [calls(("audit", "delegate_subagent", branch)), deliver],
                        required=["subagent_report"], scope=scope)
    assert result.receipts[0].ok and result.delivery_status != "incomplete", result.gate_failures
    assert len(rt.reviewer_loop.history) == expected and not result.state.review_risk
    assert len([r for r in rt.registry.subagents.list() if r["role"] == "delivery_reviewer"]) == expected


@pytest.mark.parametrize("change", ["empty", "fabricated", "wrong_verdict", "wrong_status", "dropped", "gap"])
def test_12_terminal_must_match_sealed_report(tmp_path, monkeypatch, change):
    ctx = capture(tmp_path, monkeypatch, "MAC-05" if change == "wrong_verdict" else "MAC-01")
    root = ctx.store.path.parent
    pattern = "sub_review_*/messages.jsonl" if change == "wrong_verdict" else "sub_evidence_*/messages.jsonl"
    path = next((root / "subagents").glob(pattern))
    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert records[-1]["kind"] == "response"
    terminal = records[-1]["body"]
    obj = json.loads(terminal["content"])
    if change == "empty":
        obj = {}
    elif change == "fabricated":
        obj["evidence_artifact_ids"] = ["art_0123456789abcdef"]
    elif change == "wrong_status":
        obj["status"] = "failed"
    elif change == "dropped":
        obj["evidence_artifact_ids"].pop()
    elif change == "gap":
        obj["missing_evidence"] = ["invented_gap"]
    else:
        verdict = obj["review_verdict"]
        verdict.update(verdict="pass" if verdict["verdict"] == "revise" else "revise", findings=[])
    terminal["content"] = canonical(obj)
    raw = b"".join(wire_bytes(record) + b"\n" for record in records)
    path.write_bytes(raw)
    with connect(root / "v6_subagents.sqlite3") as db:
        db.execute("UPDATE subagent_runs SET wire_sha256=? WHERE subagent_id=?",
                   (sha256(raw).hexdigest(), path.parent.name))
    failures = MultiAgentCollaborationVerifier().verify(ctx)
    assert "subagent_terminal_mismatch" in {f.code for f in failures}


@pytest.mark.parametrize("name,extra", [
    ("delegate_subagent", "MQI"), ("generate_maintenance_plan", "MQI"), ("search_project_memory", "all")])
def test_13_native_enum_unions_are_flat(name, extra):
    exported = export_openai_tools()
    assert len(exported) == 19
    schema = next(t["function"]["parameters"] for t in exported if t["function"]["name"] == name)
    prop = (schema["properties"]["status"] if name == "search_project_memory"
            else schema["$defs"]["PlanFilters"]["properties"]["metric"])
    assert "anyOf" not in prop and prop["type"] == "string"
    assert prop["enum"] == (["proposed", "confirmed", "rejected", "superseded", "archived", extra]
                           if extra == "all" else ["PCI", "PQI", "RQI", "RDI", "SRI", "PBI", "PWI", "PSSI", extra])


def scoped_query(filters):
    def query(messages, tools):
        if len(messages) == 2:
            return calls(("narrow", "query_measured_records", {"scope": filters}))
        return inventory(messages, tools)
    return query


@pytest.mark.parametrize("at_handoff,filters", [
    (True, {"route": "G1"}), (False, {"route": "G1", "direction": "上行"}),
    (True, {"as_of_year": 2025}), (False, {"as_of_year": 2025}),
    (True, {"metric": "PCI"}), (False, {"metric": "PCI"}),
])
def test_14_compatible_narrowing_preserves_parent(rt, at_handoff, filters):
    reg = rt.registry
    scope = ScopeBinding(year=2025, budget_yuan=500000, horizon_years=1)
    reg.subagents.transport_factory = lambda _: OfflineMockTransport(scoped_query({} if at_handoff else filters))
    task = dict(AUDIT, scope=filters if at_handoff else {})
    receipt = delegate(rt, task, scope=scope)
    assert receipt.ok, (receipt.error, [r["error_code"] for r in reg.subagents.list()])
    fact, = receipt.preview[0]["verified_facts"]
    source = reg._meta(fact["artifact_id"])
    assert source.scope_summary.get("year") == 2025 and not source.scope_summary.get("as_of_year")
    assert source.scope_summary.get("budget_yuan") == 500000 and source.scope_summary["horizon_years"] == 1
    for key in ("route", "direction"):
        assert source.scope_summary.get(key) == filters.get(key)
    assert scope.route is None and scope.year == 2025
    assert reg.call("inspect_artifact", {"artifact_id": receipt.artifact_id}, scope=scope).ok
    assert not reg.call("inspect_artifact", {"artifact_id": receipt.artifact_id}, scope=scope.merge(route="G2")).ok


@pytest.mark.parametrize("filters", [
    {"route": None}, {"route": "G2"}, {"all_segments": True}, {"year": None},
    {"as_of_year": 2024}, {"horizon_years": 1}, {"budget_yuan": None},
    {"strategy": "quality"}, {"decay_model": None}, {"metric": "RQI"}])
def test_14_contradictory_scope_fails_closed(rt, filters):
    parent = ScopeBinding(year=2025, route="G1", budget_yuan=500000, strategy="economy", decay_model="markov")
    result = delegate(rt, dict(AUDIT, scope=filters), scope=parent)
    assert not result.ok and result.error.code == "subagent_scope_forbidden"
    assert not rt.registry.subagents.list()
    rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport(scoped_query(filters))
    assert not delegate(rt, scope=parent).ok
    row, = rt.registry.subagents.list()
    assert row["error_code"] == "subagent_scope_forbidden" and row["tool_calls"] == 0
    assert not rt.artifacts.list(rt.state.session_id)


def test_14_child_cannot_escape_narrowed_branch_or_clear_top_level_budget(rt):
    parent = ScopeBinding(year=2025, budget_yuan=500000)
    branch = dict(AUDIT, scope={"route": "G1"})
    replies = [calls(("widen", "query_measured_records", {"scope": {"route": "G2"}})),
               calls(("change", "assess_planning_readiness", {"budget_yuan": 1})),
               calls(("clear", "assess_planning_readiness", {"budget_yuan": None}))]
    for reply in replies:
        rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport([reply])
        assert not delegate(rt, branch, scope=parent).ok
    rows = rt.registry.subagents.list()
    assert len(rows) == len(replies)
    assert all(r["error_code"] == "subagent_scope_forbidden" and r["tool_calls"] == 0 for r in rows)


def test_14_narrowing_preserves_all_bound_controls_and_verifies_trace(rt):
    parent = ScopeBinding(year=2025, budget_yuan=500000, horizon_years=1, strategy="economy", decay_model="markov")
    branch = dict(AUDIT, scope={"route": "G1", "metric": "PCI", "as_of_year": 2025},
                  constraints={"checks": ["measured_query", "cell_trace"]})
    result = delegate(rt, branch, scope=parent)
    assert result.ok and len(result.preview[0]["verified_facts"]) == 2
    for fact in result.preview[0]["verified_facts"]:
        meta = rt.registry._meta(fact["artifact_id"])
        assert meta.scope_summary == parent.summary() | {"route": "G1"}
    assert rt.registry.call("inspect_artifact", {"artifact_id": result.artifact_id}, scope=parent).ok
    assert not delegate(rt, dict(AUDIT, scope={"route": "G2"}, input_artifact_ids=[
        result.preview[0]["verified_facts"][0]["artifact_id"]]), scope=parent).ok


def test_14_verifier_binds_narrowed_sources_to_actual_tool_scope(tmp_path, monkeypatch):
    def narrowed(messages, tools):
        reply = _offline_specialist(messages, tools)
        for call in reply.get("tool_calls", []):
            if call["function"]["name"] == "query_measured_records":
                call["function"]["arguments"] = canonical({"scope": {"route": "G1", "as_of_year": 2025}})
        return reply
    monkeypatch.setattr(subagents, "_offline_specialist", narrowed)
    ctx = capture(tmp_path, monkeypatch, "MAC-01")
    root = ctx.store.path.parent
    path, = (root / "subagents").glob("sub_evidence_*/messages.jsonl")
    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    for entry in records:
        body = entry["body"]
        for message in body if isinstance(body, list) else [body]:
            for call in message.get("tool_calls", []):
                if call["function"]["name"] == "query_measured_records":
                    call["function"]["arguments"] = canonical({"scope": {"route": "G2", "as_of_year": 2025}})
    raw = b"".join(wire_bytes(record) + b"\n" for record in records)
    path.write_bytes(raw)
    with connect(root / "v6_subagents.sqlite3") as db:
        db.execute("UPDATE subagent_runs SET wire_sha256=? WHERE subagent_id=?",
                   (sha256(raw).hexdigest(), path.parent.name))
    assert "subagent_source_scope" in {f.code for f in MultiAgentCollaborationVerifier().verify(ctx)}


@pytest.mark.parametrize("wrapper", ["```json\n%s\n```", "```\n%s\n```", "查验完毕。%s 以上为核对结果。",
    "结果如下\n```json\n%s\n```\n已核查。"])
def test_15_single_wrapped_conclusion(rt, wrapper):
    def wrapped(messages, tools):
        reply = inventory(messages, tools)
        if reply["content"]:
            reply["content"] = wrapper % reply["content"]
        return reply

    rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport(wrapped)
    result = delegate(rt)
    assert result.ok and result.preview[0]["verified_facts"]


@pytest.mark.parametrize("bad", ['{} %s', '%s {}', '[%s]', '{"outer":%s}',
    '{"evidence_artifact_ids":[],"evidence_artifact_ids":["art_0123456789abcdef"]}',
    '证据 {"evidence_artifact_ids":["art_0123456789abcdef"]}'])
def test_15_rejects_ambiguous_or_ungrounded_conclusions(rt, bad):
    def wrapped(messages, tools):
        reply = inventory(messages, tools)
        if reply["content"]:
            reply["content"] = bad.replace("%s", reply["content"])
        return reply

    rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport(wrapped)
    assert not delegate(rt).ok and not rt.artifacts.list(rt.state.session_id)


@pytest.mark.parametrize("malformed", ['{"scope":', '["invalid"]', 'null', '{"limit":1,"limit":2}'])
def test_15_retry_bad_arguments_within_budget(rt, malformed):
    responses = []
    def correcting(messages, tools):
        if len(messages) == 2:
            bad = calls(("bad", "inspect_project_inventory", {}))
            bad["tool_calls"][0]["function"]["arguments"] = malformed
            return bad
        if len(messages) == 4:
            responses.append(json.loads(messages[-1]["content"]))
            return calls(("retry", "inspect_project_inventory", {}))
        return inventory(messages, tools)

    rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport(correcting, private=True)
    receipt = delegate(rt)
    row, = rt.registry.subagents.list()
    assert receipt.ok, row["error_code"]
    assert responses[0]["error"]["code"] == "invalid_json" and responses[0]["error"]["retryable"]
    assert (row["calls"], row["tool_calls"]) == (3, 2)
    assert len(receipt.preview[0]["verified_facts"]) == 1


def test_15_malformed_forbidden_call_still_blocks(rt):
    reply = calls(("bad", "delegate_subagent", {}))
    reply["tool_calls"][0]["function"]["arguments"] = "{"
    rt.registry.subagents.transport_factory = lambda _: OfflineMockTransport([reply])
    assert not delegate(rt).ok
    row, = rt.registry.subagents.list()
    assert row["error_code"] == "subagent_tool_forbidden" and not row["tool_calls"]


@pytest.mark.parametrize("bad", ["{", "null", '{"limit":1,"limit":2}'])
def test_15_verifier_replays_retry_and_fenced_conclusion(tmp_path, monkeypatch, bad):
    def correcting(messages, tools):
        if "evidence_auditor" in messages[0]["content"] and len(messages) == 2:
            reply = calls(("retry", "inspect_project_inventory", {}))
            reply["tool_calls"][0]["function"]["arguments"] = bad
            return reply
        reply = _offline_specialist(messages, tools)
        if reply.get("content"):
            reply["content"] = "核查结果\n```json\n" + reply["content"] + "\n```"
        return reply

    monkeypatch.setattr(subagents, "_offline_specialist", correcting)
    ctx = capture(tmp_path, monkeypatch, "MAC-01")
    assert not MultiAgentCollaborationVerifier().verify(ctx)
