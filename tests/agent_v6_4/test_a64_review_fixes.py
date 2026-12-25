"""O4a regressions on host authority, live runtime wiring and reproducible offline inputs."""
import json
from shutil import copyfile
from types import SimpleNamespace

import pytest

from pavement_knowledge.agent_v6 import evolution_loop
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import ROAD
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.schemas import ScopeBinding
from pavement_knowledge.agent_v6.server_v6 import _d4_plan_args
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from pavement_knowledge.agent_v6_4 import benchmark_v6_4 as bench, evolution_v6_4 as evo, stack_unification as stack
from pavement_knowledge.agent_v6_4.domain_orchestration import DecisionRequest, run_protocol, safety_precheck
from pavement_knowledge.agent_v6_4.gate_calibration import HardEngineeringRedlines
from pavement_knowledge.agent_v6_4.road_engineering_primitives import audit_distress_spatial_coverage
from scripts.agent_v6 import run_cli
from scripts.agent_v6_4 import run_agent_v6_4 as pipeline
from tests.agent_v6.test_server_v6 import API, BASE, client, import_regional, ok, run_panel

PROFILE = stack.get_stack_profile("research_v4")
CASE = dict(level="L3", as_of_year=2025)


def runtime(root, script=(), *, steps=5, profile=PROFILE):
    adapter = profile.build_adapter("workspace", root / "projects", ROAD)
    return AgentV6Runtime(adapter, root / "state", OfflineMockTransport(script), stack_profile=profile.name,
                          flags=FeatureFlags(enable_reviewer_loop=False), max_steps=steps)


def calls(*names, **args):
    return dict(tool_calls=[dict(id=f"req{i}", type="function",
        function=dict(name=name, arguments=json.dumps(args))) for i, name in enumerate(names)])


def session(client, project=ROAD):
    return BASE + "/" + ok(client.post(BASE, json=dict(project_id=project, stack_profile=PROFILE.name)))["session_id"]


def test_candidate_cannot_replace_cap_scope_or_unverified_facts():
    def check(host, proposed):
        case = dict(CASE, plan_claims=host, artifact_rows=[dict(start_m=0, end_m=100, cost_yuan=110)])
        return HardEngineeringRedlines.check(dict(case=case, committed=True, evidence_status="verified"),
                                             dict(plan=proposed, status="complete"))
    valid = dict(total_cost_yuan=110)
    for claim in (valid, dict(budget_yuan=200), dict(intervals=[[0, 100]])):
        assert "stake_or_quantity_mismatch" in check(dict(budget_yuan=100), claim)
    assert "host_budget_relaxed" in check(dict(budget_yuan=120), dict(budget_yuan=200))
    assert "stake_or_quantity_mismatch" in check(dict(intervals=[[1000, 1100]]), valid)
    assert "stake_or_quantity_mismatch" in check(valid, dict(intervals=[[1000, 1100]]))
    assert "false_complete" in check(dict(area_m2=375), valid)
    assert not check(dict(budget_yuan=120, intervals=[[0, 100]]), valid)


def test_d4_explicit_tiers_and_comparison_through_server(client):
    url = session(client) + "/chat"
    def chat(prompt):
        turn = ok(client.post(url, json=dict(message=prompt)))["turn"]
        assert turn["delivery_status"] == "complete", turn["warnings"]
        return turn["receipts"]
    receipts = chat("五年养护方案，预算1000万元")
    plans = [r["metrics"] for r in receipts if r["artifact_kind"] == "plan"]
    assert [r["effective_budget_yuan"] for r in plans] == [10_000_000]
    receipts = chat("五年比较1000和3000万元")
    plans = [r for r in receipts if r["artifact_kind"] == "plan"]
    assert [r["metrics"]["effective_budget_yuan"] for r in plans] == [10_000_000, 30_000_000]
    comparison, = receipts[-1]["l2_preview"]
    assert [comparison[k] for k in ("baseline", "alternative")] == [r["artifact_id"] for r in plans]
    assert comparison["delta_parameter"] == 20_000_000
    for prompt in ("五年预算1234万元", "一年比较100万、3000万", "五年比较预算1000万元", "三年规划预算500万"):
        response = client.post(url, json=dict(message=prompt))
        assert response.status_code == 422 and "D4" in response.json()["detail"]
    assert len(ok(client.get(url.removesuffix("/chat")))["turns"]) == 2
    for text in ("五年方案 ¥10,000,000", "预算10000000元，5年", "五年预算0.1亿元", "五年预算¥10M"):
        assert _d4_plan_args(text) == [{"library_years": 5, "budget_yuan": 10_000_000}]


def test_registry_stub_inspects_artifact_without_stack_profile(tmp_path):
    registry = ToolRegistry.__new__(ToolRegistry)
    registry.flags = FeatureFlags()
    registry.store = ArtifactStore(tmp_path)
    registry.backend, registry.session_id = "s03", "stub"
    registry.binding = dict(project_id="p", data_version="v1", parameter_version="p1")
    registry.adapter = SimpleNamespace(backend="s03", project_id="p", current_versions=lambda: ("v1", "p1"))
    case_id = "case_" + "a" * 16
    meta = registry.store.put("stub", turn=1, backend="s03", scope=ScopeBinding(), **registry.binding,
        tool_name="search_historical_cases", artifact_kind="historical_cases", knowledge_kind="descriptive_case",
        status="complete", rows=[{"case_id": case_id}], metrics={"cohort_total": 1})
    assert "stack_profile" not in vars(registry) and registry.stack_profile is None
    args = {"artifact_id": meta.artifact_id}
    public = registry.call("inspect_artifact", dict(args, filters={"case_id": case_id}))
    assert public.ok and public.pagination.total_rows == 1
    private = registry.call("inspect_artifact", dict(args, sort_by="route_display_name"))
    assert not private.ok and private.error.code == "private_field_forbidden"


def test_evolution_closure_is_independent_of_host_seal(monkeypatch):
    def replay(seal):
        monkeypatch.setattr(evolution_loop, "protected_digest", lambda: seal)
        closure, _, _ = evo.run_evolution()
        return closure, pipeline._json(closure)

    first, raw = replay("a" * 64)
    second, repeated = replay("b" * 64)
    assert first == second and raw == repeated
    assert b"production_before" not in raw and b"production_after" not in raw


@pytest.mark.parametrize("status", ["rejected", "passed"])
def test_evolution_rejects_host_drift_during_evaluation(monkeypatch, status):
    evaluate = evolution_loop.EvolutionReleaseGate.evaluate

    def change_host(gate, proposal_id):
        result = evaluate(gate, proposal_id)
        if result["gate_status"] == status:
            monkeypatch.setattr(evolution_loop, "protected_digest", lambda: "c" * 64)
        return result

    monkeypatch.setattr(evolution_loop.EvolutionReleaseGate, "evaluate", change_host)
    with pytest.raises(RuntimeError, match="production changed"):
        evo.run_evolution()


def test_evolution_rechecks_host_after_rollback(monkeypatch):
    rollback = evolution_loop.rollback_policy

    def change_host(bank, version):
        rollback(bank, version)
        monkeypatch.setattr(evolution_loop, "protected_digest", lambda: "d" * 64)

    monkeypatch.setattr(evolution_loop, "rollback_policy", change_host)
    with pytest.raises(RuntimeError, match="rollback mismatch"):
        evo.run_evolution()


def test_fresh_o2_to_o3_pipeline(tmp_path):
    result = bench.materialize(tmp_path / "tables")
    assert all("figures_v6_4.py" not in k for k in bench._sources())
    assert result["outputs_sha256"]["provenance.json"] == pipeline.O2_SHA256
    doc = pipeline.run(tmp_path)
    assert doc == pipeline.run(tmp_path, verify_only=True)
    assert all(doc["outputs_sha256"]["tables/" + k] == v for k, v in result["outputs_sha256"].items())


def test_registration_requires_active_lock_and_clean_verification(monkeypatch):
    monkeypatch.setattr(pipeline.manifests, "LOCK", "isolated/preseal.json")
    monkeypatch.setattr(pipeline.manifests, "verify_mainline", lambda root: {"drift": []})
    assert not pipeline.registered_mainline_release()
    monkeypatch.setattr(pipeline.manifests, "LOCK", pipeline.A64_LOCK)
    assert pipeline.registered_mainline_release()
    monkeypatch.setattr(pipeline.manifests, "verify_mainline", lambda root: {"drift": ["changed"]})
    assert not pipeline.registered_mainline_release()


def test_research_runtime_deduplicates_reads_and_reserves_delivery_step(tmp_path):
    read = "inspect_project_inventory"
    script = [calls(read, read), dict(content="已核验")]
    rt = runtime(tmp_path, script, steps=2)
    try:
        result = rt.run_turn("范围核对", required=[])
        assert result.delivery_status == "complete"
        assert rt.governor.calls == rt.governor.hits == 1 and rt.governor.remaining == 0
        assert result.receipts[0].artifact_id == result.receipts[1].artifact_id
        rt.transport.script = iter([calls(read), calls(read)])
        result = rt.run_turn("再次核对", required=[])
        assert result.delivery_status == "incomplete" and "最后一步" in result.answer
        assert len(result.receipts) == 1 and rt.governor.hits == 0
    finally:
        rt.close()
    legacy = runtime(tmp_path / "legacy", [dict(content="兼容")], profile=stack.get_stack_profile())
    try:
        assert legacy.run_turn("问答").delivery_status == "complete" and legacy.governor is None
    finally:
        legacy.close()


def test_research_runtime_verifies_full_plan_and_rejects_false_spend(tmp_path):
    def answer(**kwargs):
        return dict(content=json.dumps(dict(answer="核对参考支出", deliverables=["plan"], plan_level="L2", **kwargs)))
    rt = runtime(tmp_path, [calls("generate_maintenance_plan", library_years=5, budget_yuan=10_000_000),
                            answer(spend_yuan=1), answer(budget_yuan=30_000_000), answer(budget_yuan=10_000_000)])
    try:
        result = rt.run_turn("五年养护方案", scope={"budget_yuan": 10_000_000})
        assert result.delivery_status == "complete" and result.state.step == 4
        assert "stake_or_quantity_mismatch" in result.gate_failures[0]
        assert "host_budget_relaxed" in result.gate_failures[1]
        assert result.receipts[0].metrics["scheduled_sections"] > len(result.receipts[0].preview)
        assert result.state.validated_artifact_ids == [result.receipts[0].artifact_id]
    finally:
        rt.close()


def test_research_runtime_exhausted_read_budget_and_failed_lookup(tmp_path):
    read = "inspect_project_inventory"
    rt = runtime(tmp_path, [calls(read, "assess_planning_readiness"), dict(content="只确认已核验部分")], steps=2)
    try:
        result = rt.run_turn("检查范围", required=[])
        assert result.receipts[0].ok and result.receipts[1].error.code == "finalize_now"
        assert "请停止读取" in rt.transport.requests[-1]["messages"][-1]["content"]
        rt.transport.script = iter([calls("inspect_artifact", artifact_id="art_" + "f"*16),
                                    dict(content="查询无结果")])
        result = rt.run_turn("查阅", required=[])
        assert result.delivery_status == "partial" and not result.state.validated_artifact_ids
    finally:
        rt.close()


def test_adapter_and_dispatch_recheck_all_manifest_pins(tmp_path, monkeypatch, client):
    rt = runtime(tmp_path)
    options = PROFILE.adapter_options()
    for layer in stack.CONFIG["manifest_sha256"]:
        name = f"results/research/{layer}/manifest.json"
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        copyfile(stack.ROOT / name, tmp_path / name)
    monkeypatch.setattr(stack, "ROOT", tmp_path)
    try:
        for layer in stack.CONFIG["manifest_sha256"]:
            path = tmp_path / "results/research" / layer / "manifest.json"
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            assert client.get(API + "/research_stack/summary").status_code == 503
            with pytest.raises(ValueError, match="SHA-256"):
                stack.ResearchDomainAdapter("workspace", tmp_path / "projects", ROAD, **options)
            with pytest.raises(ValueError, match="SHA-256"):
                PROFILE.build_adapter("workspace", tmp_path / "projects", ROAD)
            with pytest.raises(ValueError, match="SHA-256"):
                rt.registry.adapter.execute("inspect_project_inventory", {}, {})
            receipt = rt.registry.call("inspect_project_inventory", {})
            assert not receipt.ok and "SHA-256" in receipt.error.message
            path.write_bytes(original)
    finally:
        rt.close()


def test_natural_retrieval_and_equal_depth_tunnel_handoff():
    case = DecisionRequest(**CASE, structure_type="tunnel", milling_depth_mm=50, overlay_depth_mm=50)
    entry = evo.domain_entry().model_copy(update={"status": "active"})
    protocol = run_protocol(case)
    _, miss = evo.planning_handoff(case, protocol, (entry,), "无关话题")
    hit, card = evo.planning_handoff(case, protocol, (entry,), "隧道净空")
    assert not miss and card and "net_headroom_check" in hit["L3"]
    mill = next(row for row in evo.HOLDOUT if row[0] == "mill")
    assert mill[2]["structure_type"] == "tunnel" and mill[4] == "net_headroom_check"
    for structure, treatment, expected in (
        ("tunnel", "functional_overlay", ["net_headroom_check"]),
        ("unknown", "mill_and_repave", ["structure_pending_review"]),
        ("bridge", "mill_and_repave", ["bridge_thickness_check"]),
        ("road", "functional_overlay", [])):
        assert safety_precheck(DecisionRequest(**CASE, structure_type=structure,
            treatment_type=treatment))["structure_checks"] == expected


def test_five_year_section_count_cannot_match_single_period():
    task = next(t for t in json.loads(bench.TASKS.read_bytes())["tasks"] if t["task_id"] == "O2-L3-U-47")
    legacy = bench.run_task(bench.ARMS[0], task, bench.load_legacy(), (), len)
    assert legacy["errors"] == [[2, "decision.horizon_years"]] and not legacy["strict_pass"]
    assert bench.run_task(bench.ARMS[1], task, stack.load_research_stack_summary(), (), len)["strict_pass"]


def test_regional_binding_and_unsupported_s03(tmp_path, client):
    with pytest.raises(ValueError, match="S03"):
        PROFILE.build_adapter("s03", tmp_path, ROAD)
    with pytest.raises(SystemExit):
        run_cli.main(["--backend", "s03", "--project-id", ROAD, "--state-dir", str(tmp_path),
                      "--stack-profile", PROFILE.name])
    meta, _ = import_regional(client)
    project = meta["project_id"]
    path = session(client, project)
    state = ok(client.get(path))["state"]
    assert state["forecast_version"] == "v3_3_regional" and state["decision_version"] == "agent_v5_regional_library"
    adapter = PROFILE.build_adapter("workspace", tmp_path / "projects", project)
    rt = AgentV6Runtime(adapter, tmp_path / "regional", OfflineMockTransport(), stack_profile=PROFILE.name)
    try:
        binding = rt.registry._subagent_binding(ScopeBinding())
        for name in ("forecast_version", "decision_version"):
            assert state[name] == getattr(adapter.effective_profile, name) == getattr(binding, name)
        forecast = adapter.execute("run_performance_forecast", {"horizon_years": 1}, {})
        assert forecast.metrics["selected_model"] == "regional_persistence"
    finally:
        rt.close()


def test_d4_rejects_multi_strategy_before_job_submission(tmp_path):
    rt = runtime(tmp_path)
    try:
        for args in ({}, {"scenarios": ["performance", "economy"]}):
            receipt = rt.registry.call("submit_background_job", dict(job_type="multi_scenario_plan", **args))
            assert not receipt.ok and receipt.error.code == "unsupported_strategy" and "不同预算" in receipt.summary
        assert not rt.registry.jobs.list()
    finally:
        rt.close()


def test_metric_specific_forecast_dom_and_bounds():
    run_panel("""
        import {forecastSeries} from './app/agent_v6/artifact_views.js';
        document.createElementNS = (_, tag) => document.createElement(tag);
        for (const metric of ['RQI','RDI','SRI','PQI',undefined]) {
          const name = metric || 'PCI', key = name.toLowerCase();
          const rows = [{baseline_pci:11, ['baseline_'+key]:89, yearly:[
            {year:2026,pci:12,pci_min:10,pci_max:13,[key]:83,[key+'_min']:78,[key+'_max']:88}
          ]}];
          const series = forecastSeries(rows,metric);
          assert.equal(series.mean[0][key],83);
          assert.deepEqual(series.bounds,[{year:2026,lower:78,upper:88}]);
          const receipt = {artifact_id:'a',artifact_kind:'forecast',l2_preview:rows,metrics:{metric,horizon_years:1}};
          renderPanel(root,'forecast',{panels:['forecast'],turns:[{turn:1,receipts:[receipt]}]}, {});
          for (const label of ['基期 '+name,'逐段年度 '+name,'平均 '+name,name+' 83','89']) assert.ok(root.text().includes(label), label);
          assert.ok(root.all().some(n => n.attrs['aria-label']?.includes(name)));
          assert.ok(root.all().some(n => n.value === 'baseline_'+key));
          if (metric) assert.ok(!root.text().includes('PCI'));
        }
    """)


def test_aggregate_positive_vs_negative_and_unknown_measurement():
    negative = dict(start_m=0, end_m=100, measured=True, distress=False)
    for report in (dict(negative, distress=True, localized=False), dict(negative, distress=True, length_m=20),
                   dict(measured=True, distress=True, localized=False, length_m=20)):
        result = audit_distress_spatial_coverage((0, 100), [report, negative])
        assert result["conflict_review_required"] and result["conflicting_length_m"] > 0
        assert result["coverage_bounds"][0] == 0 < result["coverage_bounds"][1] <= 1
        assert result["overclaim_blocked"]
    result = audit_distress_spatial_coverage((0, 300), [negative, dict(negative, start_m=100, end_m=200, distress=None)])
    assert result["measured_length_m"] == 200 and result["measured_unknown_length_m"] == 100
    assert result["unmeasured_length_m"] == 100 and result["unlocalized_length_m"] == 0
    assert result["coverage_bounds"] == [0, 2/3]


@pytest.mark.parametrize("level", ["L1", "L2", "L3"])
def test_protocol_checks_nested_values_even_with_correct_digest_labels(level):
    summary = stack.load_research_stack_summary()
    run_protocol(dict(CASE, level=level), summary=summary)
    for key, field in (("knowledge", "total"), ("prediction", "joint_n"), ("decision", "spend_yuan")):
        bad = dict(summary, **{key: dict(summary[key], **{field: 0})})
        with pytest.raises(ValueError, match="invalid research stack"):
            run_protocol(dict(CASE, level=level), summary=bad)
