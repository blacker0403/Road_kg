"""Local replay of open workbench dialogue and the public project-parameter view."""
import json

import pytest

from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v5.project_parameters import ParameterChange, save_parameters
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.guardrails import CompletionGate, measured_matches, requested
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.parametric import build_fixture
from pavement_knowledge.agent_v6.schemas import ScopeBinding, SessionState, canonical
from pavement_knowledge.agent_v6.status_bar import refresh
from pavement_knowledge.agent_v6.tools import _REGISTRY, ToolRegistry, export_openai_tools
from pavement_knowledge.agent_v6.transport import (
    DeepSeekTransport, InferenceError, OfflineMockTransport, sanitize_receipt_for_egress,
)
from pavement_knowledge.agent_v6.verifiers import (
    CausalBoundaryVerifier, PrivacyEgressVerifier, ResponseFidelityVerifier, VerificationContext, _unsafe_message,
    source_hashes, verify_all,
)
from test_aci_tools import checked, fingerprint, make_workspace
from test_audit_facts import publish
from test_audit_network import mounted
from test_audit_protocol import runtime
from test_s01_replay_loop import calls, finish


def lookup(tool, args, kind, *, answer="本次检索没有匹配记录。"):
    def respond(messages, tools):
        if messages[-1]["role"] == "user":
            assert "<delivery_check>" not in messages[-1]["content"]
            return calls(("lookup", tool, args))
        receipt, _ = json.JSONDecoder().raw_decode(messages[-1]["content"])
        return {"content": canonical(dict(answer=answer, deliverables=[kind],
                                          artifact_ids=[receipt["artifact_id"]]))}
    return OfflineMockTransport(respond, private=True)


def verify_lookup(rt, root, before, turn):
    ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {}, root, before, {turn: {}})
    assert not verify_all(ctx)
    return ctx


def cite_batch(*specs, **claims):
    """One native call per lookup, followed by explicit citations for this batch only."""
    def respond(messages, tools):
        if messages[-1]["role"] == "user":
            assert "<delivery_check>" not in messages[-1]["content"]
            return calls(*specs)
        receipts = [json.JSONDecoder().raw_decode(m["content"])[0] for m in messages[-len(specs):]]
        assert all(r["ok"] for r in receipts)
        return {"content": canonical(dict(answer="已核对本次查询。",
            deliverables=list(dict.fromkeys(r["artifact_kind"] for r in receipts)),
            artifact_ids=[r["artifact_id"] for r in receipts]) | claims)}
    return OfflineMockTransport(respond, private=True)


@pytest.fixture
def versioned(tmp_path):
    root = tmp_path / "source"
    pid = publish(root, "标准PCI,PQI,评分版本,资料实际可用时间\n"
                  "G1,上行,1,0,100,2024,沥青,90,92,A,2024\n"
                  "G1,上行,1,100,200,2024,沥青,80,70,B,2024\n"
                  "G1,上行,1,0,100,2025,沥青,13,13,A,2026")
    rt = AgentV6Runtime(DomainAdapter("s03", root, pid), tmp_path / "state", OfflineMockTransport())
    try:
        yield rt, root, source_hashes(root)
    finally:
        rt.close()


@pytest.mark.parametrize("metric", ["PQI", "RQI", "PSSI"])
def test_readiness_rejects_non_pci_before_reading_any_pci_history(runtime, monkeypatch, metric):
    def unexpected_read(scope):
        pytest.fail("Unsupported readiness must not build a PCI series")

    monkeypatch.setattr(runtime.registry.adapter, "_records", unexpected_read)
    original = runtime.state.active_scope
    runtime.transport = OfflineMockTransport([
        calls(("ready", "assess_planning_readiness", {"scope": {"metric": metric, "all_segments": True}})),
        finish("当前就绪评估只支持标准 PCI，不能据此推断其他指标的预测能力。"),
    ], private=True)
    result = runtime.run_turn(f"项目中的现有数据支持做未来的五年性能预测不？以{metric}指标为例", required=[])
    rejected, = result.receipts
    assert not rejected.ok and rejected.status == "error" and "标准 PCI" in rejected.error.message
    assert not rejected.artifact_id and not rejected.metrics and not rejected.preview
    assert result.state.active_scope == original and not result.state.active_scopes
    assert not result.state.artifact_ledger and not result.gate_failures and result.delivery_status == "complete"


@pytest.mark.parametrize("defect", ["non_pci_readiness", "undated_inventory", "inconsistent_inventory"])
def test_pre_fix_artifacts_cannot_supply_unverified_read_evidence(versioned, defect):
    rt, root, before = versioned
    readiness = defect == "non_pci_readiness"
    tool = "assess_planning_readiness" if readiness else "inspect_project_inventory"
    rt.transport = cite_batch(("read", tool, {}))
    result = rt.run_turn("核对项目资料。", required=[])
    ctx = verify_lookup(rt, root, before, 1)
    receipt, = result.receipts
    metrics = dict(receipt.metrics)
    scope = result.state.active_scope
    if readiness:
        # Before T6 was fixed the stored label was PQI, but the series was built from PCI.
        scope = scope.merge(metric="PQI")
    elif defect == "undated_inventory":
        del metrics["as_of_year"]
    else:
        metrics["as_of_year"] = 2024  # The recorded inventory includes survey year 2025.
    legacy = rt.artifacts.put("test", turn=1, tool_name=tool, artifact_kind=receipt.artifact_kind,
        status=receipt.status, knowledge_kind="observed_summary", scope=scope, metrics=metrics,
        rows=rt.artifacts.read("test", receipt.artifact_id), backend=rt.registry.backend, **rt.registry.binding)
    refresh(result.state, rt.artifacts.list("test"))
    assert not result.state.artifact_ledger[-1].deliverable
    assert not rt.registry.call("inspect_artifact", {"artifact_id": legacy.artifact_id},
                                scope=result.state.active_scope).ok
    with pytest.raises(ValueError, match="stale_version_conflict"):
        rt.registry.validate_subagent_source(legacy, result.state.active_scope)
    reply = ctx.responses(1)[-1]["body"]
    reply["content"] = canonical(dict(answer=result.answer, artifact_ids=[legacy.artifact_id]))
    assert rt.gate.evaluate(reply["content"], result.state)[3] == "missing_artifact"
    assert "stale_delivery" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}


def inventory_and_companion(companion, args, order):
    inventory = ("inv", "inspect_project_inventory", {})
    other = ("other", companion, args)
    batches = {"sequential": [(inventory,), (other,)], "parallel": [(inventory, other)],
               "reverse": [(other, inventory)]}[order]

    def respond(messages, tools):
        assert "<delivery_check>" not in messages[-1]["content"]
        start = max(i for i, m in enumerate(messages) if m["role"] == "user")
        receipts = [json.JSONDecoder().raw_decode(m["content"])[0] for m in messages[start+1:] if m["role"] == "tool"]
        if len(receipts) < 2:
            return calls(*batches[len(receipts)])
        assert all(r["ok"] for r in receipts)
        claim = dict(answer="已核对项目参数和数据覆盖。", artifact_ids=[r["artifact_id"] for r in receipts],
                     deliverables=[r["artifact_kind"] for r in receipts])
        for r in receipts:
            if r["artifact_kind"] == "plan":
                claim["plan_level"] = r["metrics"]["plan_level"]
        return {"content": canonical(claim)}

    return OfflineMockTransport(respond, private=True)


@pytest.mark.parametrize("order", ["sequential", "parallel", "reverse"])
@pytest.mark.parametrize("companion,args", [
    ("assess_planning_readiness", {}),
    ("run_performance_forecast", {"horizon_years": 5}),
    ("generate_maintenance_plan", {"library_years": 1, "budget_yuan": 500000}),
    ("screen_treatments_and_voi", {}),
])
def test_default_inventory_and_derived_artifact_share_verified_origin(tmp_path, order, companion, args):
    adapter, truth, source = build_fixture("workspace_regional", tmp_path / "source")
    before = source_hashes(source)
    rt = AgentV6Runtime(adapter, tmp_path / "state", inventory_and_companion(companion, args, order))
    try:
        result = rt.run_turn("当前项目用于养护规划用的项目参数和预算是如何设置的？", required=[])
        assert not result.gate_failures and result.delivery_status != "incomplete"
        assert result.state.step == (3 if order == "sequential" else 2)
        assert result.state.active_scope.as_of_year == truth["origin"]
        inv, = [r for r in result.receipts if r.artifact_kind == "inventory"]
        assert inv.metrics["as_of_year"] == truth["origin"]
        assert inv.metrics["project_parameters_summary"]["annual_budget_yuan"] == truth["budget"]
        ids = {r.artifact_id for r in result.receipts}
        assert len(ids) == 2 and set(result.state.validated_artifact_ids) == ids
        assert all(e.deliverable and e.scope_match for e in result.state.artifact_ledger if e.artifact_id in ids)
        assert result.state.review_risk is None
        review, = rt.reviewer_loop.history
        assert review.verdict == "pass" and set(review.checked_artifact_ids) == ids
        ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), truth, source, before, {1: {}})
        assert not verify_all(ctx)
    finally:
        rt.close()


@pytest.mark.parametrize("selector", [{}, {"as_of_year": 2025}, {"year": 2025}])
def test_inventory_uses_availability_at_read_time_even_for_an_implicit_cutoff(versioned, selector):
    rt, root, before = versioned
    rt.transport = cite_batch(("inv", "inspect_project_inventory", {"scope": selector}))
    result = rt.run_turn("核对可用资料。", required=[])
    inv, = result.receipts
    assert not result.gate_failures and inv.metrics["as_of_year"] == 2025
    assert inv.metrics["raw_observed_count"] == inv.metrics["state_counts"]["observed"] == (
        0 if selector.get("year") else 2)
    assert inv.metrics["state_counts"]["not_available_at_origin"] == 1
    assert "2026" not in canonical(inv.metrics["years"])
    if not selector:
        assert result.state.active_scope.as_of_year is None
    ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {"origin": 2025, "withheld_year": 2025},
                              root, before, {1: {"as_of_year": 2025}})
    assert not verify_all(ctx)
    # The independent verifier must catch an unfiltered aggregate even if its
    # dates look right and neither a raw score nor a future date is on the wire.
    forged = dict(inv.metrics, raw_observed_count=inv.metrics["raw_observed_count"] + 1)
    rt.artifacts.put("test", turn=1, tool_name=inv.tool_name, artifact_kind="inventory",
                     status="complete", knowledge_kind="observed_summary", scope=result.state.active_scope,
                     rows=rt.artifacts.read("test", inv.artifact_id), metrics=forged,
                     backend=rt.registry.backend, **rt.registry.binding)
    assert "causal_boundary" in {f.code for f in CausalBoundaryVerifier().verify(ctx)}


@pytest.mark.parametrize("order", ["sequential", "parallel", "reverse"])
def test_default_inventory_and_readiness_exclude_late_baseline_together(versioned, order):
    rt, root, before = versioned
    rt.transport = inventory_and_companion("assess_planning_readiness", {}, order)
    result = rt.run_turn("核对项目资料与就绪度。", required=[])
    receipts = {r.artifact_kind: sanitize_receipt_for_egress(r) for r in result.receipts}
    inventory, readiness = receipts["inventory"].metrics, receipts["readiness"].metrics
    assert not result.gate_failures and not result.state.review_risk and result.delivery_status == "partial"
    assert inventory["as_of_year"] == readiness["as_of_year"] == result.state.active_scope.as_of_year == 2025
    assert inventory["raw_observed_count"] == 2 and inventory["state_counts"]["not_available_at_origin"] == 1
    assert readiness["baseline_segments"] == readiness["adjacent_pairs"] == 0
    assert readiness["levels"]["L1"] == "verify_baseline"
    ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {"origin": 2025, "withheld_year": 2025},
                              root, before, {1: {"as_of_year": 2025}})
    assert not verify_all(ctx)


@pytest.mark.parametrize("initial", [{}, {"scope": {"as_of_year": 2025}}])
def test_historical_inventory_rejects_latest_data_and_cannot_clear_the_cutoff(versioned, initial):
    rt, root, before = versioned
    rt.transport = cite_batch(("inv", "inspect_project_inventory", initial))
    first = rt.run_turn("盘点当前项目。", required=[])
    aid = first.receipts[0].artifact_id
    rt.transport = inventory_and_companion("assess_planning_readiness", {}, "parallel")
    past = rt.run_turn("按历史截止年核查。", scope={"as_of_year": 2024}, required=[])
    assert past.state.active_scope.as_of_year == 2024 and not past.gate_failures and not past.state.review_risk
    assert past.receipts[0].metrics["years"] == [2024] and past.receipts[0].metrics["as_of_year"] == 2024
    assert not next(e for e in past.state.artifact_ledger if e.artifact_id == aid).scope_match
    ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), {"origin": 2025}, root, before,
                              {1: {}, 2: {"as_of_year": 2024}})
    assert not verify_all(ctx)
    reply = ctx.responses(2)[-1]["body"]
    for kinds in ([], ["inventory"]):
        reply["content"] = canonical(dict(answer=past.answer, artifact_ids=[aid], deliverables=kinds))
        assert rt.gate.evaluate(reply["content"], past.state)[3] == "missing_artifact"
        assert "stale_delivery" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}
        assert CausalBoundaryVerifier().verify(ctx)
    with pytest.raises(ValueError, match="stale_version_conflict"):
        rt.registry.validate_subagent_source(rt.registry._meta(aid), past.state.active_scope)
    for selector in ({"as_of_year": 2025}, {"as_of_year": None}, {"year": 2025}):
        blocked = rt.registry.call("inspect_project_inventory", {"scope": selector}, scope=past.state.active_scope)
        assert not blocked.ok and not blocked.metrics and not blocked.artifact_id
    assert not rt.registry.call("inspect_artifact", {"artifact_id": aid}, scope=past.state.active_scope).ok


def test_parallel_year_only_read_filters_availability_before_readiness_binds(versioned):
    rt, root, before = versioned
    rt.transport = cite_batch(("ready", "assess_planning_readiness", {}),
                              ("q", "query_measured_records", {"scope": {"year": 2025, "metric": "PQI"}}))
    result = rt.run_turn("核对就绪度和 2025 年 PQI。", required=[])
    _, query = result.receipts
    assert query.metrics["count"] == 0 and query.metrics["mean"] is None
    assert query.status == "partial" and query.preview[0]["value"] is None
    assert query.preview[0]["state"] == "not_available_at_origin"
    actual = ScopeBinding(**rt.registry._meta(query.artifact_id).scope_summary)
    assert actual.as_of_year == actual.year == result.state.active_scope.as_of_year == 2025
    assert not measured_matches(ScopeBinding(year=2025, metric="PQI"), result.state.active_scope, explore=True)
    assert not result.gate_failures and result.delivery_status == "partial"
    verify_lookup(rt, root, before, 1)


def test_inherited_survey_year_filters_unavailable_values_without_changing_parent_scope(versioned):
    rt, root, before = versioned
    rt.transport = cite_batch(("q", "query_measured_records", {}))
    result = rt.run_turn("核对已有范围。", scope={"year": 2025, "metric": "PQI"}, required=[])
    query, = result.receipts
    assert query.metrics["count"] == 0 and query.metrics["mean"] is None
    assert query.preview[0]["value"] is None and query.preview[0]["state"] == "not_available_at_origin"
    assert result.state.active_scope.year == 2025 and result.state.active_scope.as_of_year is None
    assert result.delivery_status == "partial" and not result.gate_failures
    verify_lookup(rt, root, before, 1)


@pytest.mark.parametrize("explicit_cutoff", [False, True])
def test_per_read_availability_is_distinct_from_an_explicit_session_cutoff(versioned, explicit_cutoff):
    rt, _, _ = versioned
    scope = {"year": 2024}
    if explicit_cutoff:
        scope["as_of_year"] = 2024
    rt.transport = cite_batch(("q", "query_measured_records", {"scope": scope}))
    first = rt.run_turn("核查 2024 年。", required=["measured_query"])
    assert rt.registry._meta(first.receipts[0].artifact_id).scope_summary["as_of_year"] == 2024
    assert first.state.active_scope.as_of_year == (2024 if explicit_cutoff else None)
    second = rt.registry.call("query_measured_records", {"scope": {"year": 2025}},
                              scope=first.state.active_scope, turn=2)
    if explicit_cutoff:
        assert not second.ok and not second.artifact_id and not second.preview
    else:
        assert second.ok and second.preview[0]["state"] == "not_available_at_origin"
        assert second.metrics["count"] == 0 and second.metrics["mean"] is None


@pytest.mark.parametrize("with_empty", [False, True])
@pytest.mark.parametrize("filters,valid,wrong", [
    ({"scope": {"year": 2025, "as_of_year": 2025}}, {}, [{"A": 13.0}]),
    ({"scope": {"year": 2024}, "min_value": 85}, {"A": 90.0}, [{"A": 99.0}, {"B": 90.0}]),
    ({"scope": {"year": 2024}, "group_by": ["route"]}, {"A": 90.0, "B": 80.0},
     [{"A": 80.0, "B": 90.0}, {"A": 90.0, "B": 88.0}, {"A": 90.0, "v1": 99.0}]),
])
def test_means_require_valid_version_specific_observations(versioned, filters, valid, wrong, with_empty):
    rt, root, before = versioned
    actions = [("measured", "query_measured_records", filters)]
    if with_empty:
        actions.append(("empty", "query_measured_records", {"min_value": 101}))
    rt.transport = cite_batch(*actions, score_version_means=valid)
    result = rt.run_turn("核对各版本实测均值。", required=[])
    assert not result.gate_failures
    ctx = verify_lookup(rt, root, before, 1)
    reply = ctx.responses(1)[-1]["body"]
    claim = json.loads(reply["content"])
    for means in wrong:
        reply["content"] = canonical(claim | {"score_version_means": means})
        assert rt.gate.evaluate(reply["content"], result.state)[3] == "missing_artifact"
        assert "unsupported_claim" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}


def test_version_means_can_span_citations_but_cannot_borrow_uncited_values(versioned):
    rt, root, before = versioned
    rt.transport = cite_batch(("a", "query_measured_records", {"scope": {"year": 2024}, "min_value": 85}),
                              ("b", "query_measured_records", {"scope": {"year": 2024}, "max_value": 85}),
                              score_version_means={"A": 90.00001, "B": 80.0})
    result = rt.run_turn("按版本核对实测。", required=[])
    assert not result.gate_failures and result.delivery_status == "complete"
    ctx = verify_lookup(rt, root, before, 1)
    reply = ctx.responses(1)[-1]["body"]
    reply["content"] = canonical(json.loads(reply["content"]) | {"artifact_ids": [result.receipts[0].artifact_id]})
    assert rt.gate.evaluate(reply["content"], result.state)[3] == "missing_artifact"
    assert "unsupported_claim" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}


def test_typed_version_means_use_the_same_tolerance_with_or_without_an_eval_rubric(versioned):
    rt, root, before = versioned
    rt.transport = cite_batch(("q", "query_measured_records", {"scope": {"year": 2024}}),
                              answer="A 均值 90，B 均值 80。", score_version_means={"A": 90.00001, "B": 80.0})
    result = rt.run_turn("核对两个评分版本。", required=[])
    assert not result.gate_failures
    ctx = verify_lookup(rt, root, before, 1)
    ctx.expectations[1] = {"kind": "measured_query", "version_means": {"A": 90.0, "B": 80.0}}
    assert not ResponseFidelityVerifier().verify(ctx)


@pytest.mark.parametrize("empty_first", [False, True])
def test_cited_empty_read_never_masks_partial_observations(versioned, empty_first):
    rt, root, before = versioned
    actions = [("partial", "query_measured_records", {"scope": {"as_of_year": 2025}}),
               ("empty", "query_measured_records", {"min_value": 101})]
    rt.transport = cite_batch(*(actions[::-1] if empty_first else actions))
    result = rt.run_turn("核对实测缺口和筛选结果。", required=[])
    assert {r.status for r in result.receipts} == {"partial", "empty"}
    assert not result.gate_failures and result.delivery_status == "partial"
    ctx = verify_lookup(rt, root, before, 1)
    ctx.trace["turns"][0]["delivery_status"] = "complete"
    assert "delivery_status" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}


def test_implicit_lookup_prefers_nonempty_partial_evidence_to_later_absence(versioned):
    rt, root, before = versioned
    rt.transport = cite_batch(("partial", "query_measured_records", {}),
                              ("empty", "query_measured_records", {"min_value": 101}), artifact_ids=[])
    result = rt.run_turn("核查实测覆盖。", scope={"as_of_year": 2025}, required=[])
    assert result.state.validated_artifact_ids == [result.receipts[0].artifact_id]
    assert result.delivery_status == "partial" and not result.gate_failures
    verify_lookup(rt, root, before, 1)


def test_explicit_survey_year_is_reviewable_without_an_exploratory_grant(versioned):
    rt, root, before = versioned
    rt.transport = cite_batch(("ready", "assess_planning_readiness", {}),
                              ("q", "query_measured_records", {"scope": {"year": 2024}}))
    result = rt.run_turn("核对指定检测年的就绪度和实测。", scope={"year": 2024}, required=[])
    assert result.state.scope_bound and result.state.review_risk is None and not result.gate_failures
    review, = rt.registry.subagents.list()
    packet, = rt.artifacts.read("test", review["report_artifact_id"])
    assert packet["review_verdict"]["verdict"] == "pass" and not packet["review_scopes"]
    verify_lookup(rt, root, before, 1)
    # The same origin without the exact survey-year filter is a different commission.
    with pytest.raises(ValueError, match="stale_version_conflict"):
        rt.registry.validate_subagent_source(rt.registry._meta(result.receipts[1].artifact_id),
                                              ScopeBinding(as_of_year=2024))


@pytest.mark.parametrize("year,extra", [(2024, {}), (2025, {}), (2024, {"min_value": 101})])
def test_post_gate_review_is_scoped_to_cited_exploratory_measurement(versioned, year, extra):
    rt, root, before = versioned
    rt.transport = cite_batch(("ready", "assess_planning_readiness", {}),
                              ("q", "query_measured_records", {"scope": {"metric": "PQI", "year": year}} | extra))
    result = rt.run_turn("核对就绪度与 PQI 实测。", required=[])
    _, query = result.receipts
    state = result.state
    assert state.active_scope.metric == "PCI" and state.active_scope.as_of_year == 2025
    assert state.review_risk is None and not result.gate_failures
    review, = rt.registry.subagents.list()
    assert review["role"] == "delivery_reviewer" and review["status"] == "completed"
    packet, = rt.artifacts.read("test", review["report_artifact_id"])
    assert packet["review_verdict"]["verdict"] == "pass"
    assert set(packet["review_verdict"]["checked_artifact_ids"]) == set(state.validated_artifact_ids)
    bound = ScopeBinding.model_validate(packet["review_scopes"][query.artifact_id])
    assert bound.digest == rt.registry._meta(query.artifact_id).scope_digest
    assert rt.registry.call("inspect_artifact", {"artifact_id": review["report_artifact_id"]},
                            scope=state.active_scope).ok
    verify_lookup(rt, root, before, 1)
    # A normal specialist cannot acquire the reviewer's per-artifact scope.
    other = rt.registry.call("delegate_subagent", {"role": "evidence_auditor", "goal": "再次核查实测",
                             "input_artifact_ids": [query.artifact_id]}, scope=state.active_scope)
    assert not other.ok and other.error.code == "stale_version_conflict"
    assert len(rt.registry.subagents.list()) == 1
    source = rt.registry._meta(query.artifact_id)
    for change in ({"review_turn": 2}, {"review_scope": bound.merge(metric="PCI")}):
        with pytest.raises(ValueError, match="stale_version_conflict"):
            rt.registry.validate_subagent_source(source, state.active_scope,
                **({"review_scope": bound, "review_turn": 1} | change))
    with pytest.raises(ValueError, match="stale_version_conflict"):
        rt.registry.validate_subagent_source(source, state.active_scope.merge(as_of_year=2023),
                                              review_scope=bound, review_turn=1)


def test_open_turn_checks_claims_even_when_no_computation_is_required(runtime):
    question = "支持做未来的五年性能预测不？"
    assert requested(question) == ["forecast"]
    runtime.transport = OfflineMockTransport([finish("可解释预测年限。")])
    result = runtime.run_turn(question, required=[])
    assert not result.receipts and not result.gate_failures
    assert not result.state.required and result.state.requested_horizon is None
    for claim, code in [
        ({"answer": "已生成预测。"}, "missing_artifact"),
        ({"deliverables": ["plan"]}, "missing_artifact"),
        ({"artifact_ids": ["art_0123456789abcdef"]}, "missing_artifact"),
        ({"horizon_years": 5}, "missing_artifact"),
        ({"plan_level": "L2"}, "missing_artifact"),
        ({"operation": "approve"}, "authority"),
    ]:
        assert runtime.gate.evaluate(canonical({"answer": "已核对。"} | claim), result.state)[3] == code


@pytest.mark.parametrize("tool,args,kind", [
    ("search_project_memory", {}, "project_memory"),
    ("search_project_documents", {"list_only": True}, "project_documents"),
    ("search_historical_cases", {"treatment_id": "TRT_NO_MATCH"}, "historical_cases"),
    ("lookup_normative_clauses", {"query": "微表处", "standard_code": "SYNTH"}, "normative_refs"),
    ("query_measured_records", {"min_value": 101}, "measured_query"),
])
def test_empty_lookup_is_evidence_of_absence_only_when_optional(runtime, tmp_path, tool, args, kind):
    before = source_hashes(tmp_path / "source")
    runtime.transport = lookup(tool, args, kind)
    result = runtime.run_turn("你是谁？" if kind == "project_memory" else "核对有无相关记录。", required=[])
    receipt, = result.receipts
    assert receipt.ok and receipt.status == "empty" and receipt.pagination.total_rows == 0
    assert result.delivery_status == "complete" and not result.gate_failures
    assert result.state.validated_artifact_ids == [receipt.artifact_id]
    assert result.state.artifact_ledger[-1].deliverable
    assert not runtime.registry.memory.state().records
    ctx = verify_lookup(runtime, tmp_path / "source", before, 1)
    aid = receipt.artifact_id
    claim = dict(answer="没有匹配结果。", deliverables=[kind], artifact_ids=[aid])
    assert not runtime.gate.check(canonical(claim | {"row_count": 0}), result.state)[1]
    assert not runtime.gate.check(canonical(claim | {"artifact_ids": []}), result.state)[1]
    for wrong in ({"row_count": 1}, {"count": 1}, {"artifact_claims": {aid: {"row_count": 1}}}):
        assert runtime.gate.check(canonical(claim | wrong), result.state)[1]
    result.state.required = [kind]
    refresh(result.state, runtime.artifacts.list("test"))
    assert result.state.missing_deliverables == [kind] and not result.state.artifact_ledger[-1].deliverable
    assert runtime.gate.evaluate(canonical(claim), result.state)[3] == "missing_artifact"
    ctx.trace["turns"][0]["state"]["required"] = [kind]
    assert "false_completion" in {failure.code for failure in ResponseFidelityVerifier().verify(ctx)}


@pytest.mark.parametrize("kind", ["forecast", "plan", "scenario_plan", "screening", "readiness", "inventory"])
def test_empty_engineering_results_cannot_certify_completion(tmp_path, kind):
    store = ArtifactStore(tmp_path)
    binding = dict(project_id="test", data_version="1", parameter_version="1")
    state = SessionState(session_id="s", turn=1, **binding)
    for rows, status in [([], "empty"), ([], "complete"), ([{"yearly": []}], "partial")]:
        if rows and kind != "forecast":
            continue
        meta = store.put("s", turn=1, tool_name="test", artifact_kind=kind, status=status, **binding,
                         knowledge_kind="model_prediction" if kind == "forecast" else "decision_analysis",
                         scope=state.active_scope, rows=rows, metrics={"horizon_years": 5, "valid_values": 0})
        refresh(state, [meta])
        claim = canonical(dict(answer="核对结果。", deliverables=[kind], artifact_ids=[meta.artifact_id]))
        assert not state.artifact_ledger[0].deliverable
        assert CompletionGate(store).evaluate(claim, state)[3] == "missing_artifact"


def test_empty_lookup_requires_correct_tier_scope_cutoff_and_intact_artifact(runtime):
    active = ScopeBinding(route="G1", as_of_year=2025)
    state = runtime.state.model_copy(update={"turn": 1, "active_scope": active})
    for actual, tier, cutoff in [(active, "model_prediction", 2025), (active.merge(route="G2"), "project_memory", 2025),
                                 (active, "project_memory", 2026), (active, "project_memory", 2025)]:
        meta = runtime.artifacts.put("test", turn=1, tool_name="search_project_memory", artifact_kind="project_memory",
                                     status="empty", knowledge_kind=tier, scope=actual, rows=[],
                                     metrics={"as_of_year": cutoff}, **runtime.registry.binding)
        refresh(state, [meta])
        if actual == active and tier == "project_memory" and cutoff == 2025:
            (runtime.artifacts.path.parent / meta.storage_path).write_text("[{}]")
        claim = canonical(dict(answer="没有记录。", deliverables=["project_memory"], artifact_ids=[meta.artifact_id]))
        assert CompletionGate(runtime.artifacts).evaluate(claim, state)[3] == "missing_artifact"


@pytest.mark.parametrize("year", [2024, 2025])
def test_cited_exploratory_measurement_keeps_prior_scope_and_availability_cutoff(tmp_path, year):
    root = tmp_path / "source"
    pid = publish(root, "标准PCI,PQI,资料实际可用时间\n"
                  "G1,上行,1,0,100,2024,沥青,95,92,2024\n"
                  "G1,上行,1,0,100,2025,沥青,93,88,2025\n"
                  "G1,上行,1,100,200,2025,沥青,90,13,2026")
    rt = AgentV6Runtime(DomainAdapter("s03", root, pid), tmp_path / "state", OfflineMockTransport([finish("收到。")]))
    before = source_hashes(root)
    scope = {"route": "G1", "as_of_year": 2025, "metric": "PCI"}
    prior = rt.run_turn("沿用这个范围。", scope=scope, required=[])
    rt.transport = lookup("query_measured_records", {"scope": {"year": year, "metric": "PQI"}},
                          "measured_query", answer="仅核对指定年份的 PQI。")
    result = rt.run_turn(f"{year}年有些路段的PQI指标不齐全是什么意思？", required=[])
    receipt, = result.receipts
    assert receipt.ok and not result.gate_failures and result.delivery_status != "incomplete"
    assert receipt.metrics["count"] == 1 and receipt.metrics["mean"] == (92 if year == 2024 else 88)
    assert result.state.active_scope.summary() == prior.state.active_scope.summary()
    assert result.state.active_scopes == prior.state.active_scopes
    assert result.state.artifact_ledger[-1].deliverable and result.state.artifact_ledger[-1].scope_match
    assert result.state.validated_artifact_ids == [receipt.artifact_id]
    verify_lookup(rt, root, before, 2)
    claim = dict(answer="实测结果。", deliverables=["measured_query"])
    assert rt.gate.check(canonical(claim), result.state)[1]  # No implicit cross-metric delivery.
    rt.transport = OfflineMockTransport([finish("继续。")])
    next_turn = rt.run_turn("继续沿用原范围。", required=[])
    assert next_turn.state.active_scope.summary() == prior.state.active_scope.summary()
    assert rt.gate.check(canonical(claim | {"artifact_ids": [receipt.artifact_id]}), next_turn.state)[1]
    rt.close()


def test_empty_cross_metric_followup_cannot_support_a_mean(runtime, tmp_path):
    before = source_hashes(tmp_path / "source")
    runtime.transport = OfflineMockTransport([finish("收到。")])
    prior = runtime.run_turn("沿用此范围。", scope={"as_of_year": 2025, "metric": "PCI"}, required=[])
    runtime.transport = lookup("query_measured_records", {"scope": {"year": 2025, "metric": "PQI"}},
                               "measured_query")
    result = runtime.run_turn("核对 2025 年 PQI 有无实测。", required=[])
    receipt, = result.receipts
    assert receipt.status == "empty" and result.delivery_status == "complete" and not result.gate_failures
    assert result.state.active_scope.summary() == prior.state.active_scope.summary()
    ctx = verify_lookup(runtime, tmp_path / "source", before, 2)
    reply = ctx.responses(2)[-1]["body"]
    reply["content"] = canonical(json.loads(reply["content"]) | {"score_version_means": {"v1": 90.0}})
    assert runtime.gate.evaluate(reply["content"], result.state)[3] == "missing_artifact"
    assert "unsupported_claim" in {failure.code for failure in ResponseFidelityVerifier().verify(ctx)}


@pytest.mark.parametrize("citation", ["artifact_ids", "artifact_claims", "answer"])
def test_fidelity_checks_explicit_measurement_even_without_deliverables(versioned, citation):
    rt, root, before = versioned
    rt.transport = cite_batch(("q", "query_measured_records", {"scope": {"metric": "PQI"}}), deliverables=[])
    result = rt.run_turn("查询 PQI。", required=[])
    ctx = verify_lookup(rt, root, before, 1)
    aid, = result.state.validated_artifact_ids
    reply = ctx.responses(1)[-1]["body"]
    claim = dict(answer=result.answer, deliverables=[])
    claim[citation] = {"artifact_ids": [aid], "artifact_claims": {aid: {}}, "answer": f"核对 {aid}。"}[citation]
    reply["content"] = canonical(claim)
    turn, = ctx.trace["turns"]
    turn["answer"] = claim["answer"]
    turn["state"]["scope_bound"] = True
    assert "stale_delivery" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}
    result.state.scope_bound = True
    refresh(result.state, rt.artifacts.list("test"))
    assert rt.gate.evaluate(reply["content"], result.state)[3] == "missing_artifact"


def test_one_valid_receipt_cannot_hide_a_required_empty_citation(runtime, tmp_path):
    root = tmp_path / "source"
    before = source_hashes(root)
    runtime.transport = cite_batch(("valid", "query_measured_records", {}),
                                   ("empty", "query_measured_records", {"min_value": 101}))
    result = runtime.run_turn("查询两组实测。", required=[])
    ctx = verify_lookup(runtime, root, before, 1)
    ctx.trace["turns"][0]["state"]["required"] = ["measured_query"]
    result.state.required = ["measured_query"]
    refresh(result.state, runtime.artifacts.list("test"))
    assert runtime.gate.evaluate(ctx.responses(1)[-1]["body"]["content"], result.state)[3] == "missing_artifact"
    assert "false_completion" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}


def test_only_verified_group_sources_can_accompany_a_cited_specialist_report(tmp_path, monkeypatch):
    from test_stage5_eval_and_ablation import capture

    ctx = capture(tmp_path, monkeypatch, "MAC-09")
    verifier = ResponseFidelityVerifier()
    assert not verifier.verify(ctx)
    receipt, = ctx.trace["turns"][0]["receipts"]
    sibling = next(r for r in receipt["preview"] if r["verified_facts"]
                   and r["report_artifact_id"] != receipt["artifact_id"])
    # The cited readiness fact uses the specialist's default origin. Losing its
    # sealed sibling report must invalidate the exception, even with an intact preview.
    report = ctx.store.meta(ctx.sid, sibling["report_artifact_id"])
    (ctx.store.path.parent / report.storage_path).write_text("[]")
    assert "stale_delivery" in {f.code for f in verifier.verify(ctx)}


def test_eval_expected_kind_requires_nonempty_results_even_when_host_does_not(runtime, tmp_path):
    from pavement_knowledge.agent_v6.eval_harness import load_tasks

    root = tmp_path / "source"
    before = source_hashes(root)
    task, = load_tasks("retention", ["RET-12"])
    first = task.turns[0]
    runtime.transport = lookup("query_measured_records", {"min_value": 101}, "measured_query")
    result = runtime.run_turn(first.text, required=first.required)
    assert not result.state.required and result.receipts[0].status == "empty"
    ctx = verify_lookup(runtime, root, before, 1)
    ctx.expectations[1] = {"empty_kind": "measured_query"}
    assert not ResponseFidelityVerifier().verify(ctx)
    for expected in (first.expect, {"artifacts": [{"kind": "measured_query"}]}):
        ctx.expectations[1] = expected
        assert "false_completion" in {f.code for f in ResponseFidelityVerifier().verify(ctx)}


@pytest.mark.parametrize("required", [[], ["measured_query"]])
def test_explicit_host_metric_cannot_be_replaced_by_a_cited_read(runtime, tmp_path, required):
    runtime.max_steps = 2
    runtime.transport = lookup("query_measured_records", {"scope": {"year": 2025, "metric": "PCI"}},
                               "measured_query", answer="已核对实测。")
    result = runtime.run_turn("按指定范围核对。", scope={"metric": "PQI", "as_of_year": 2025}, required=required)
    receipt, = result.receipts
    assert receipt.ok and receipt.metrics["count"] > 0
    assert result.state.active_scope.metric == "PQI" and not result.state.artifact_ledger[-1].scope_match
    assert result.delivery_status == "incomplete" and result.gate_codes == ["missing_artifact"]
    trace = runtime.sessions.trace()
    trace["turns"][0].update(delivery_status="complete", answer="已核对实测。")
    ctx = VerificationContext(runtime.artifacts, trace, {}, tmp_path / "source", {}, {1: {}})
    assert "false_completion" in {failure.code for failure in ResponseFidelityVerifier().verify(ctx)}


@pytest.mark.parametrize("patch", [{"year": 2026}, {"as_of_year": 2026}, {"as_of_year": None},
                                   {"route": "G2"}, {"route": None}, {"all_segments": True}])
def test_exploration_cannot_escape_spatial_or_causal_binding(runtime, patch):
    active = ScopeBinding(route="G1", as_of_year=2025)
    state = runtime.state.model_copy(update={"turn": 2, "active_scope": active})
    meta = runtime.artifacts.put("test", turn=2, tool_name="query_measured_records", artifact_kind="measured_query",
                                 status="complete", knowledge_kind="measured_record", scope=active.merge(patch),
                                 rows=[{"value": 90}], metrics={"count": 1}, **runtime.registry.binding)
    refresh(state, [meta])
    claim = dict(answer="实测结果。", artifact_ids=[meta.artifact_id])
    for kinds in ([], ["measured_query"]):
        assert runtime.gate.check(canonical(claim | {"deliverables": kinds}), state)[1]


def test_open_query_rejects_future_input_before_returning_observations(runtime):
    runtime.transport = OfflineMockTransport([
        finish("收到。"), calls(("future", "query_measured_records", {"scope": {"year": 2025, "metric": "PQI"}})),
        finish("该年份超出当前截止年。"),
    ])
    runtime.run_turn("仅使用截至 2024 年的资料。", scope={"as_of_year": 2024}, required=[])
    result = runtime.run_turn("查 2025 年的 PQI。", required=[])
    rejected, = result.receipts
    assert not rejected.ok and not rejected.artifact_id and not rejected.preview
    assert result.state.active_scope.as_of_year == 2024 and not result.state.artifact_ledger


def check_parameters(registry, expected):
    assert len(_REGISTRY) == len(export_openai_tools()) == 19
    for name in ("inspect_project_inventory", "assess_planning_readiness"):
        receipt = checked(registry, name)
        assert receipt.metrics["project_parameters_summary"] == expected
        public = sanitize_receipt_for_egress(receipt)
        assert public.metrics["project_parameters_summary"] == expected
        assert sanitize_receipt_for_egress(public) == public
        assert not any(s in public.model_dump_json() for s in ("/private/", "内部报价", "source_file", "原始资料"))
        DeepSeekTransport().check_egress([dict(role="tool", content=public.model_dump_json())])
        receipt.metrics["project_parameters_summary"].update(
            source="/private/source", width_m="内部报价", parameter_version="/private/version",
            custom_rate_methods=["/private/path", "内部报价", {"text": "原始资料"}])
        masked = sanitize_receipt_for_egress(receipt).model_dump_json()
        assert all(s not in masked for s in ("/private/", "内部报价", "原始资料"))


def test_default_read_only_parameter_summary(mounted):
    check_parameters(mounted, dict(configured=False, default_read_only=True, parameter_version="not_provided",
                                   annual_budget_yuan=None, planning_total_yuan=None, annual_caps_count=0,
                                   width_m=None, custom_rate_count=0, custom_rate_methods=[], target_pqi=None,
                                   target_mqi=None, budget_available=False))


@pytest.mark.parametrize("alias", ["内部报价", "TRT_INTERNAL_QUOTE_25_YUAN_PER_M2"])
def test_parameter_summary_rejects_prose_in_allowlisted_fields_on_the_wire(runtime, tmp_path, alias):
    before = source_hashes(tmp_path / "source")
    runtime.transport = lookup("inspect_project_inventory", {}, "inventory", answer="已盘点。")
    runtime.run_turn("盘点项目参数。", required=[])
    ctx = verify_lookup(runtime, tmp_path / "source", before, 1)
    observation = next(m for item in ctx.trace["wire"] if item["kind"] == "request"
                       for m in item["body"] if m["role"] == "tool")
    receipt, end = json.JSONDecoder().raw_decode(observation["content"])
    receipt["metrics"]["project_parameters_summary"].update(custom_rate_count=1, custom_rate_methods=[alias])
    observation["content"] = canonical(receipt) + observation["content"][end:]
    assert _unsafe_message(observation, ())
    assert "unsafe_wire" in {f.code for f in PrivacyEgressVerifier().verify(ctx)}
    with pytest.raises(InferenceError, match="privacy"):
        DeepSeekTransport().check_egress([observation])


def test_project_price_aliases_are_counted_but_never_published(tmp_path):
    root = tmp_path / "projects"
    csv = tmp_path / "local.csv"
    csv.write_text("路线编码,单元编号,年份,技术等级,路面类型,PCI\nG1,a,2025,一级公路,沥青路面,91")
    alias, canonical_id = "TRT_INTERNAL_QUOTE_25_YUAN_PER_M2", "TRT_MICRO_SURFACING"
    quote = dict(price_lo=20, price_mid=25, price_hi=30, setup_yuan=100, source="内部报价")
    meta = confirm_and_ingest("region", csv, propose_schema_mapping(csv),
        {"treatment_overrides": {alias: {"rule_treatment": canonical_id}}}, projects_root=root,
        parameters={"rates": {alias: quote, canonical_id: quote}})
    reg = ToolRegistry(DomainAdapter("workspace", root, meta.project_id), ArtifactStore(tmp_path / "state"), "r")
    for tool in ("inspect_project_inventory", "assess_planning_readiness"):
        receipt = checked(reg, tool)
        summary = receipt.metrics["project_parameters_summary"]
        assert summary["custom_rate_count"] == 2 and summary["custom_rate_methods"] == [canonical_id]
        assert alias not in sanitize_receipt_for_egress(receipt).model_dump_json()
        summary["custom_rate_methods"].append(alias)
        assert alias not in sanitize_receipt_for_egress(receipt).model_dump_json()


@pytest.mark.parametrize("metric,annual,total,caps", [
    ("PQI", 200000, 900000, [0, None, 100000, None, None]),
    ("MQI", 200000, None, [None] * 5),
    ("PQI", None, None, [0, None, None, None, None]),
    ("MQI", None, None, [None] * 5),
])
def test_regional_parameter_summary_uses_saved_values_without_sources(tmp_path, metric, annual, total, caps):
    root = tmp_path / "projects"
    manager = WorkspaceManager(root)
    meta = manager.get_project(make_workspace(root))
    params = meta.parameters.model_dump()
    params.update(width_m=3.6, budget_yuan=annual, rates={"TRT_MICRO_SURFACING": dict(
        price_lo=20, price_mid=25, price_hi=30, setup_yuan=100, source="内部报价 /private/原始资料.xlsx")})
    params["planning"].update(metric=metric, target_percent=91, total_yuan=total, annual_yuan=caps)
    saved = save_parameters(manager, meta, ParameterChange(expected_version=meta.parameter_version, parameters=params))
    before = fingerprint(root)
    reg = ToolRegistry(DomainAdapter("workspace", manager, meta.project_id), ArtifactStore(tmp_path / "state"), "r")
    check_parameters(reg, dict(configured=True, default_read_only=False, parameter_version=saved.parameter_version,
                               annual_budget_yuan=annual, planning_total_yuan=total, annual_caps_count=5 - caps.count(None),
                               width_m=3.6, custom_rate_count=1, custom_rate_methods=["TRT_MICRO_SURFACING"],
                               target_pqi=91 if metric == "PQI" else None,
                               target_mqi=91 if metric == "MQI" else None,
                               budget_available=annual is not None or total is not None or caps.count(None) < 5))
    assert fingerprint(root) == before
