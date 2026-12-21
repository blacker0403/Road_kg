"""Read-only mounted-network regressions with a private, two-site DuckDB fixture."""
from contextlib import closing
from hashlib import sha256
import json
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import ROAD, plan_ledgers, tools_decision, tools_knowledge
from pavement_knowledge.agent_v5.schemas import ProjectMetadata
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.agent_v6 import domain_adapter as domain
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening
from test_aci_tools import checked


@pytest.fixture
def mounted(tmp_path, monkeypatch):
    db_path = tmp_path / "synthetic.duckdb"
    with closing(duckdb.connect(str(db_path))) as db:
        db.execute("""
            CREATE TABLE routes AS SELECT 'G80' route_id,'合成管理段' project_name;
            CREATE TABLE inspections AS
                SELECT 'G80' route_id,'上行' direction_code,'1' lane_code,
                       x*100.0 start_stake_m,(x+1)*100.0 end_stake_m,'asphalt' pavement_type,
                       y evaluation_year, x::VARCHAR||'-'||y inspection_id,
                       'src-'||x||'-'||y source_record_id,'PQI' source_table_type,
                       CASE WHEN x=0 AND y=2025 THEN 5 ELSE 88 END pci_standard,
                       CASE WHEN y=2024 THEN 95 ELSE 75 END rqi, 93 rdi, 92 sri,
                       CASE WHEN x=1 AND y=2024 THEN NULL ELSE 90 END pbi
                FROM range(2) a(x),range(2024,2026) b(y);
            CREATE TABLE source_records AS SELECT source_record_id,'test.xlsx' relative_path,
                       '实测' sheet_name, 2 row_number,'abc' file_sha256 FROM inspections;
            CREATE TABLE segment_inspection_mapping AS
                SELECT inspection_id, 'S'||left(inspection_id,1) segment_id,
                       'exact_lane_interval' match_method FROM inspections;
            CREATE TABLE data_conflicts(record_id VARCHAR,standard_table VARCHAR);
        """)
    before = sha256(db_path.read_bytes()).digest()
    h1 = tmp_path / "h1.jsonl"
    h1.write_text(json.dumps(dict(inspection_id="0-2025", segment_id="S0", evaluation_year=2025,
                                  source_record_id="src-0-2025", status="quality_blocked")) + "\n")
    envelope = tmp_path / "envelope.parquet"
    pd.DataFrame([dict(as_of_year=2025, target_year=2025+h, horizon=h, segment_id=sid,
                       scenario="medium", knowledge_kind="model_prediction", trained_through=2024,
                       advisory_only=True, pci_stabilized_ipcw=88-h, pci_min=75, pci_max=90)
                  for sid in ("S0", "S1") for h in range(1, 6)]).to_parquet(envelope)
    monkeypatch.setattr(domain, "mounted_database", lambda: db_path)
    monkeypatch.setattr(domain, "MOUNT", {"h1": h1, "envelope": envelope})
    monkeypatch.setattr(tools_knowledge, "read_matrix", lambda **kw: pd.DataFrame([
        dict(segment_id=sid, route_id="G80", direction_code="上行", lane_code="1", start_m=x*100,
             end_m=(x+1)*100, source_record_id=f"src-{x}-2025", detail_id=None,
             screening_inputs=json.dumps(dict(pavement_type="asphalt", highway_grade="expressway",
                                              pci=88, rqi=75, rdi=93, sri=92, pbi=90)))
        for x, sid in enumerate(("S0", "S1")) if sid in kw["segment_ids"]]))
    manager = WorkspaceManager(tmp_path / "mount")
    meta = ProjectMetadata(project_id=ROAD, data_version="synthetic", data_source="read_only_mount",
                           completeness_tier="no_fwd", route_ids=["G80"], years=[2024, 2025])
    monkeypatch.setattr(manager, "get_project", lambda _: meta)
    reg = ToolRegistry(domain.DomainAdapter("workspace", manager, ROAD), ArtifactStore(tmp_path / "state"), "m")
    yield reg
    assert sha256(db_path.read_bytes()).digest() == before


def test_h1_blocked_records_visible_but_excluded_from_all_derived_products(mounted):
    query = checked(mounted, "query_measured_records", scope={"year": 2025, "segment_id": "S0"})
    assert query.preview[0]["value"] == 5 and query.preview[0].get("quality_blocked") is True
    past = checked(mounted, "query_measured_records", scope={"year": 2024, "segment_id": "S0"})
    assert not past.preview[0]["quality_blocked"]
    grouped = checked(mounted, "query_measured_records", scope={"year": 2025}, group_by=["route"])
    row, = grouped.preview
    assert row["count"] == row["quality_blocked_excluded"] == 1 and row["missing"] == 0
    assert row["min"] == row["mean"] == row["max"] == 88
    for name in ("inspect_project_inventory", "assess_planning_readiness", "run_performance_forecast",
                 "screen_treatments_and_voi", "generate_maintenance_plan"):
        result = checked(mounted, name)
        assert result.metrics["quality_blocked_excluded"] == 1
        rows = mounted.store.read("m", result.artifact_id)
        if result.artifact_kind == "readiness":
            assert result.metrics["baseline_segments"] == result.metrics["adjacent_pairs"] == 1
        if result.artifact_kind == "forecast":
            assert result.metrics["valid_values"] == 5
            blocked = next(r for r in rows if r["segment_id"] == "S0")
            assert blocked["reason"] == "quality_blocked_excluded" and blocked["yearly"] == []
        if result.artifact_kind in {"screening", "plan"}:
            assert {r["segment_id"] for r in rows} == {"S1"}


def test_historical_screening_uses_origin_indicators_and_asphalt_only(mounted):
    result = checked(mounted, "screen_treatments_and_voi", scope={"as_of_year": 2024})
    rows = {r["segment_id"]: r for r in mounted.store.read("m", result.artifact_id)}
    assert rows["S0"]["missing_indicators"] == []
    assert rows["S1"]["missing_indicators"] == ["pbi"]
    assert rows["S0"]["L1"] != "rehab_review_queue"
    allowed = set(Screening().treatments_for("asphalt"))
    for row in rows.values():
        assert row["treatments"] and {d["treatment_id"] for d in row["treatments"]} <= allowed
    assert result.metrics["quality_blocked_excluded"] == 0


def test_historical_missing_pci_keeps_surveyed_surface_and_secondary_indicators(mounted, monkeypatch):
    original = domain._mounted_frame

    def missing(metric):
        frame = original(metric)
        frame.loc[frame.inspection_id == "0-2024", "pci_standard_t"] = None
        return frame

    monkeypatch.setattr(domain, "_mounted_frame", missing)
    result = checked(mounted, "screen_treatments_and_voi", scope={"year": 2024, "segment_id": "S0"})
    row, = mounted.store.read("m", result.artifact_id)
    assert row["missing_indicators"] == ["pci"] and row["L1"] == "verify_baseline"
    assert {d["treatment_id"] for d in row["treatments"]} <= set(Screening().treatments_for("asphalt"))


@pytest.fixture
def annual(mounted, monkeypatch):
    def solve(project_id, budget, *, segment_ids, projects_root):
        assert project_id == ROAD and segment_ids == ["S1"]
        return SimpleNamespace(result={"plan_id": "trial", "spend_yuan": 1000})

    monkeypatch.setattr(tools_decision, "solve_sectional_portfolio", solve)
    monkeypatch.setattr(plan_ledgers, "read_ledger", lambda *args: (pd.DataFrame([{"segment_id": "S1"}]), None, None))
    return mounted


def test_annual_fallback_binds_executed_horizon_and_cannot_deliver_five_year_plan(annual):
    from pavement_knowledge.agent_v6.guardrails import CompletionGate
    from pavement_knowledge.agent_v6.schemas import SessionState, ScopeBinding
    from pavement_knowledge.agent_v6.status_bar import refresh
    plan = checked(annual, "generate_maintenance_plan", library_years=5, budget_yuan=2000)
    meta = annual.store.meta("m", plan.artifact_id)
    assert meta.scope_summary["horizon_years"] == meta.key_metrics["horizon_years"] == 1
    assert plan.status == "partial" and "annual_only" in {i.code for i in plan.issues}
    state = SessionState(session_id="m", **annual.binding, required=["plan"], requested_horizon=5,
                         active_scope=ScopeBinding(**meta.scope_summary))
    refresh(state, [meta])
    assert state.missing_deliverables == ["plan"]
    assert CompletionGate(annual.store).check("五年养护方案已完成。", state)[1]


def test_native_plan_request_keeps_horizon_when_fallback_is_annual(annual, tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from test_s01_replay_loop import calls, finish

    script = [calls(("p", "generate_maintenance_plan", {"library_years": 5, "budget_yuan": 2000})),
              finish("已有候选结果。", "plan")]
    rt = AgentV6Runtime(annual.adapter, tmp_path / "turns", OfflineMockTransport(script), max_steps=2)
    result = rt.run_turn("生成养护方案。")
    assert result.state.requested_horizon == 5 and result.state.active_scope.horizon_years == 1
    assert result.delivery_status == "incomplete" and result.state.missing_deliverables == ["plan"]


def test_builtin_plan_discloses_unsupported_strategy_and_metric(annual):
    result = checked(annual, "generate_maintenance_plan", library_years=1, budget_yuan=2000,
                     strategy="economy", scope={"metric": "PQI"})
    scope = annual.store.meta("m", result.artifact_id).scope_summary
    assert result.metrics["strategy"] == scope["strategy"] != "economy"
    assert result.metrics["metric"] == scope["metric"] != "PQI"
    assert result.metrics["requested_strategy"] == "economy" and result.metrics["requested_metric"] == "PQI"
    assert {"strategy_mismatch", "metric_mismatch"} <= {i.code for i in result.issues}
