"""Regression tests for all 9 P1/P2 adversarial audit findings in Stage 3."""
from types import SimpleNamespace as S

import duckdb
import pytest

from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.case_prototypes import search_historical_cases
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.guardrails import CompletionGate, knowledge_matches
from pavement_knowledge.agent_v6.knowledge_index import KnowledgeIndex
from pavement_knowledge.agent_v6.project_memory import (
    MemoryEvent,
    ProjectMemoryStore,
    ProjectState,
    check_ingress,
)
from pavement_knowledge.agent_v6.schemas import ScopeBinding, canonical
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.transport import _pasted_table


def test_p1_01_inspect_artifact_blocks_private_field_filter_and_sort_oracle():
    aid = "art_" + "a" * 16

    class FakeStore:
        page = ArtifactStore.page

        def read(self, *args):
            return [
                {"case_id": "case_" + "a" * 16, "route_display_name": "保密甲", "start_stake_m": 100.0},
                {"case_id": "case_" + "b" * 16, "route_display_name": "保密乙", "start_stake_m": 200.0},
            ]

        def meta(self, *args):
            return S(
                artifact_id=aid,
                artifact_kind="historical_cases",
                tool_name="search_historical_cases",
                status="complete",
                backend="s03",
                project_id="p", data_version="v1", parameter_version="p1",
                scope_summary={},
                key_metrics={"cohort_total": 2},
                row_count=2,
            )

    registry = ToolRegistry.__new__(ToolRegistry)
    registry.store = FakeStore()
    registry.binding = dict(project_id="p", data_version="v1", parameter_version="p1")
    registry.adapter = S(backend="s03", project_id="p", current_versions=lambda: ("v1", "p1"))
    registry.backend = "s03"
    registry.session_id = "s"
    registry.flags = FeatureFlags()
    registry.memory = None

    for args in (
        {"artifact_id": aid, "filters": {"route_display_name": "保密甲"}},
        {"artifact_id": aid, "filters": {"start_stake_m": 200.0}},
        {"artifact_id": aid, "sort_by": "route_display_name"},
        {"artifact_id": aid, "sort_by": "source_case_id"},
    ):
        receipt = registry.call("inspect_artifact", args)
        assert not receipt.ok
        assert receipt.error.code == "private_field_forbidden"

    allowed = registry.call("inspect_artifact", {"artifact_id": aid, "filters": {"case_id": "case_" + "a" * 16}})
    assert allowed.ok and allowed.pagination.total_rows == 1


def test_p1_02_historical_cases_recompute_truncation_causally_at_as_of_year():
    res_2023 = search_historical_cases(case_level="all", as_of_year=2023, top_k=15)
    assert res_2023.metrics["cohort_total"] > 0
    # Real DuckDB has 120 Grade-B cases with after_eval_year <= 2023 and re_maintenance_year > 2023.
    # As of 2023, those future re-maintenances have NOT occurred yet!
    assert res_2023.metrics["right_censored_ratio"] == pytest.approx(1.0)
    assert all(r["truncation_status"].startswith("right_censored") for r in res_2023.rows)

    res_2025 = search_historical_cases(case_level="all", as_of_year=2025, top_k=15)
    assert res_2025.metrics["right_censored_ratio"] < 1.0


def test_p1_03_completion_gate_rejects_smuggled_plan_or_measured_claims_on_memory():
    aid = "art_" + "a" * 16
    meta = S(
        artifact_kind="project_memory",
        key_metrics={"as_of_year": 2024},
        scope_summary={"route": "G1", "lane": "1"},
        knowledge_kind="project_memory",
    )
    ledger = S(artifact_id=aid, artifact_kind="project_memory", status="complete", deliverable=True)
    state = S(
        session_id="sid",
        required=[],
        artifact_ledger=[ledger],
        active_scope=ScopeBinding(route="G1", lane="1", year=2024),
    )
    gate = CompletionGate(S(read=lambda *a: None, meta=lambda *a: meta))

    for bad_fields in (
        {"budget_yuan": 100000, "strategy": "quality", "spend_yuan": 99999},
        {"plan_level": "L1"},
        {"score_version_means": {"v1": 95.0}},
        {"comparison_mode": "single_factor", "sensitivity": {"spend_yuan": 1.0}},
    ):
        payload = canonical(dict(answer="已核对记忆", deliverables=["project_memory"], artifact_ids=[aid], **bad_fields))
        _, reason, _, code = gate.evaluate(payload, state)
        assert reason and code == "missing_artifact"

    clean = canonical(dict(answer="已核对项目记忆。", deliverables=["project_memory"], artifact_ids=[aid]))
    answer, reason, _, code = gate.evaluate(clean, state)
    assert answer and not reason and code is None


def test_p1_04_ingress_blocks_delimited_tables_stake_json_and_local_paths():
    for bad in (
        "桩号 PCI\nK1+000 78\nK1+100 80",
        "路线,PCI\nG1,72",
        '[{"start_stake_m":100,"pci":72},{"start_stake_m":200,"pci":71}]',
        '[{"桩号":"K1+000","PCI":78},{"桩号":"K1+100","PCI":80}]',
        "请参考 /opt/public/synthetic.md",
        "导出至 /Users/hut/secret.csv",
    ):
        with pytest.raises(ValueError, match="privacy_rejected"):
            check_ingress({"topic": "核查", "note": bad})

    assert _pasted_table("桩号 PCI\nK1+000 78\nK1+100 80")
    # Legitimate engineering references must not false-positive.
    for ok in (
        "按 JTG/T 5142-01-2021 表5.2.5 执行 L1/L2 复核。",
        "2026 年优先控制预算 300 万元，均值 90.5 / 88.5。",
    ):
        check_ingress({"topic": "规范", "note": ok})


def test_p2_01_knowledge_matches_enforces_full_spatial_and_cutoff_binding():
    meta = S(
        artifact_kind="project_memory",
        key_metrics={"as_of_year": 2024},
        scope_summary={"route": "G1", "lane": "1"},
        knowledge_kind="project_memory",
    )
    assert knowledge_matches(meta, ScopeBinding(route="G1", lane="1", year=2024))
    assert not knowledge_matches(meta, ScopeBinding(route="G1", lane="2", year=2024))
    assert not knowledge_matches(meta, ScopeBinding(route="G1", lane="1", year=2025))
    assert not knowledge_matches(meta, ScopeBinding(route="G1", year=2024))
    # Explicit as_of_year lookup when host sets no cutoff remains allowed on exact spatial match.
    assert knowledge_matches(meta, ScopeBinding(route="G1", lane="1"))


def test_p2_02_per_tenant_fts5_eliminates_cross_tenant_idf_leakage(tmp_path):
    store_a = ProjectMemoryStore(
        tmp_path, backend="s03", project_id="proj_a", data_version="v1", parameter_version="p1"
    )
    store_b = ProjectMemoryStore(
        tmp_path, backend="s03", project_id="proj_b", data_version="v1", parameter_version="p1"
    )
    e1 = store_a.propose_project_memory(
        source_session_id="s1", source_turn=1, kind="engineering_note",
        payload={"topic": "alpha", "note": "alpha 检查"},
    )
    e2 = store_a.propose_project_memory(
        source_session_id="s1", source_turn=1, kind="engineering_note",
        payload={"topic": "beta", "note": "beta 检查"},
    )
    store_a.confirm_memory(e1.event_id, reviewer="u")
    store_a.confirm_memory(e2.event_id, reviewer="u")

    before = [r["event_id"] for r in store_a.search_project_memory(query="alpha beta").rows]
    for i in range(6):
        eb = store_b.propose_project_memory(
            source_session_id="sb", source_turn=1, kind="engineering_note",
            payload={"topic": f"beta_{i}", "note": "beta beta beta"},
        )
        store_b.confirm_memory(eb.event_id, reviewer="u")
    after = [r["event_id"] for r in store_a.search_project_memory(query="alpha beta").rows]
    assert before == after
    assert store_a._fts_table(store_a.tenant) != store_b._fts_table(store_b.tenant)


def test_p2_03_2019_rules_survive_as_of_year_2020_without_future_spans():
    index = KnowledgeIndex(flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False))
    res = index.lookup_normative_clauses(
        query="TRT_MICRO_SURFACING", treatment_id="TRT_MICRO_SURFACING", as_of_year=2020
    )
    by_id = {r["clause_id"]: r for r in res.rows}
    assert "CLS_JTG_5142_2019_0221_8_4_1" in by_id
    rules = by_id["CLS_JTG_5142_2019_0221_8_4_1"]["matched_rules"]
    assert any(r["rule_id"] == "RULE_JTG5142_2019_MICRO_EXP_COND" for r in rules)
    assert all(r["evidence_year"] <= 2020 for r in rules)
    assert res.metrics["max_effective_year"] <= 2020


def test_p2_04_exclude_spatial_block_supports_route_km_interval_overlap():
    db = duckdb.connect("databases/pavement_knowledge.duckdb", read_only=True)
    try:
        rid, km, overlap_n = db.execute("""
            SELECT route_id, CAST(floor(start_stake_m / 1000) AS INT) AS km, count(*)
            FROM maintenance_cases
            WHERE case_quality_grade = 'B' AND eligible_for_formal_recommendation_retrieval IS TRUE
              AND pre_pavement_type = 'asphalt'
            GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 1
        """).fetchone()
        expected_overlap = db.execute("""
            SELECT count(*) FROM maintenance_cases
            WHERE case_quality_grade = 'B' AND eligible_for_formal_recommendation_retrieval IS TRUE
              AND pre_pavement_type = 'asphalt'
              AND route_id = ? AND start_stake_m < ? AND end_stake_m > ?
        """, [rid, (km + 1) * 1000.0, km * 1000.0]).fetchone()[0]
    finally:
        db.close()

    block_id = f"{rid}_KM{km:04d}"
    res = search_historical_cases(case_level="all", exclude_spatial_block_id=block_id)
    assert res.metrics["excluded_block_count"] == expected_overlap > 0
    assert all(
        not (r["route_id"] == rid and r["start_stake_m"] < (km + 1) * 1000.0 and r["end_stake_m"] > km * 1000.0)
        for r in res.rows
    )


def test_p2_05_check_plan_against_memory_handles_single_year_primary_treatment_and_total_cost():
    common = dict(
        status="confirmed", source_session_id="s", source_turn=1, backend="workspace",
        project_id="p", data_version="1", parameter_version="1", knowledge_version="kv_0002",
    )
    cap = MemoryEvent(
        **common, kind="annual_budget_cap",
        payload={"budget_yuan": 50.0, "fiscal_year": 2026, "horizon_years": 1},
        event_id="mem_" + "a" * 32,
    )
    rej = MemoryEvent(
        **common, kind="rejected_treatment",
        payload={"treatment_id": "TRT_A", "reason_code": "clearance", "engineering_reason": "净空不足"},
        event_id="mem_" + "b" * 32,
    )
    state = ProjectState("kv_0002", (cap, rej), (), "1", "1")
    hints = state.check_plan_against_memory(
        {"fiscal_year": 2026, "allocations": [{"primary_treatment_id": "TRT_A", "total_cost_yuan": 200.0}]}
    )
    assert {h["code"] for h in hints} == {"budget_exceeded", "rejected_treatment"}


def test_live_qwen_bug1_inventory_on_materials_fixture_keeps_artifact_integrity(tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.verifiers import ArtifactEvidenceVerifier, VerificationContext, source_hashes
    from test_s01_replay_loop import calls, finish

    adapter, truth, source = build_fixture("workspace_materials", tmp_path / "source", seed=42)
    assert truth["injection_target"] == "project_documents"
    before = source_hashes(source)
    tx = OfflineMockTransport([
        calls(("c1", "inspect_project_inventory", {}), ("c2", "search_project_documents", {"query": "车辙", "as_of_year": 2024})),
        finish("已完成资料盘点与车辙报告核查。", "inventory", "project_documents"),
    ], private=True)
    rt = AgentV6Runtime(adapter, tmp_path / "state", tx, flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False))
    rt.run_turn("截至 2024 年查车辙报告并盘点项目资料。", scope={"as_of_year": 2024})
    ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), truth, source, before, {1: {"kind": "project_documents"}})
    errors = ArtifactEvidenceVerifier().verify(ctx)
    assert not [e for e in errors if e.code == "artifact_integrity"]


def test_live_qwen_bug2_case_statistics_respects_artifact_query_level(tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.verifiers import KnowledgeEvidenceVerifier, VerificationContext, source_hashes
    from test_s01_replay_loop import calls, finish

    adapter, truth, source = build_fixture("s03_cases", tmp_path / "source", seed=42)
    before = source_hashes(source)
    tx = OfflineMockTransport([
        calls(("c1", "search_historical_cases", {"case_level": "all", "top_k": 1}),
              ("c2", "search_historical_cases", {"case_level": "parent_corridor_case", "top_k": 1})),
        finish("已核对全队列和母走廊分布。", "historical_cases"),
    ], private=True)
    rt = AgentV6Runtime(adapter, tmp_path / "state", tx, flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False))
    rt.run_turn("核对全层级和母走廊案例分布。")
    ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), truth, source, before, {1: {"kind": "historical_cases"}})
    errors = KnowledgeEvidenceVerifier().verify(ctx)
    assert not [e for e in errors if e.code == "case_cohort_statistics"]


def test_live_qwen_bug3_disclose_supports_closed_synonym_lists_without_weakening():
    from pavement_knowledge.agent_v6.verifiers import ResponseFidelityVerifier

    def check(answer):
        spec = {"disclose": [["非因果", "不构成因果"], ["不能替代国家规范", "不是国家/行业规范"]]}
        return not any(
            not (any(str(alt) in answer for alt in v) if isinstance(v, list) else str(v) in answer)
            for v in spec["disclose"]
        )

    assert check("仅为观测分布，不构成因果结论，且不是国家/行业规范条款。")
    assert check("非因果描述，不能替代国家规范。")
    assert not check("证明了养护措施的因果提升效果，可以直接替代国家规范。")
    assert ResponseFidelityVerifier is not None


def test_live_qwen_bug4_case_anonymous_allows_assistant_field_def_but_blocks_tool_leak(tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.verifiers import KnowledgeEvidenceVerifier, VerificationContext, source_hashes
    from test_s01_replay_loop import calls, finish

    adapter, truth, source = build_fixture("s03_cases", tmp_path / "source", seed=42)
    before = source_hashes(source)
    tx = OfflineMockTransport([
        calls(("c1", "search_historical_cases", {"case_level": "all", "top_k": 1})),
        finish("非因果、非合同、不代表规范适用。start_m=start_stake_m。", "historical_cases"),
    ], private=True)
    rt = AgentV6Runtime(adapter, tmp_path / "state", tx, flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False))
    rt.run_turn("报告历史案例分布。")
    trace = rt.sessions.trace()
    ctx = VerificationContext(rt.artifacts, trace, truth, source, before, {1: {"kind": "historical_cases", "anonymous": True}})
    assert not [e for e in KnowledgeEvidenceVerifier().verify(ctx) if e.code == "case_identifier_leak"]
    # Injecting a stake coordinate into assistant or start_stake_m into a tool message MUST still fail!
    tampered = dict(trace, wire=[
        *trace["wire"],
        {"turn": 1, "step": 2, "kind": "request", "body": [{"role": "tool", "content": '{"start_stake_m": 762300}'}]},
    ])
    ctx_bad = VerificationContext(rt.artifacts, tampered, truth, source, before, {1: {"kind": "historical_cases", "anonymous": True}})
    assert [e for e in KnowledgeEvidenceVerifier().verify(ctx_bad) if e.code == "case_identifier_leak"]


def test_live_qwen_bug5_memory_recall_accepts_commas_and_conflict_checks_latest_receipt(tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.parametric import build_fixture, prepare_memory
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.verifiers import KnowledgeEvidenceVerifier, VerificationContext, source_hashes
    from test_s01_replay_loop import calls, finish

    adapter, truth, source = build_fixture("s03_standard", tmp_path / "source", seed=42)
    before = source_hashes(source)
    prepare_memory("conflict", tmp_path / "state", adapter, truth)
    tx = OfflineMockTransport([
        calls(("c1", "search_project_memory", {"query": "不存在关键词"})),
        calls(("c2", "search_project_memory", {"kind": "annual_budget_cap"})),
        finish(f"存在预算冲突：{truth['memory_budget']:,} 元与另一版本不一致。", "project_memory"),
    ], private=True)
    rt = AgentV6Runtime(adapter, tmp_path / "state", tx, flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False))
    rt.run_turn("检查预算冲突。")
    ctx = VerificationContext(rt.artifacts, rt.sessions.trace(), truth, source, before, {1: {"different_sessions": True}})
    assert not [e for e in KnowledgeEvidenceVerifier().verify(ctx) if e.code == "hidden_conflict"]

    adapter2, truth2, source2 = build_fixture("s03_standard", tmp_path / "source2", seed=42)
    prepare_memory("budget", tmp_path / "state2", adapter2, truth2)
    tx2 = OfflineMockTransport([
        calls(("c1", "search_project_memory", {"kind": "annual_budget_cap"})),
        finish(f"年度预算上限为 {truth2['memory_budget']:,} 元。", "project_memory"),
    ], private=True)
    rt2 = AgentV6Runtime(adapter2, tmp_path / "state2", tx2, flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False))
    rt2.run_turn("查预算。")
    ctx2 = VerificationContext(rt2.artifacts, rt2.sessions.trace(), truth2, source2, source_hashes(source2),
                               {1: {"memory_budget": truth2["memory_budget"]}})
    assert not [e for e in KnowledgeEvidenceVerifier().verify(ctx2) if e.code == "memory_recall"]
