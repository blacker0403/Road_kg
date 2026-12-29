"""Offline decision-template integration. All mutable workspace state belongs to tmp_path."""
from io import BytesIO
import json
import re
import sqlite3
import subprocess

from fastapi.testclient import TestClient
import openpyxl
import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import ROAD, data_onboarding
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.guardrails import Delivery, horizon_in
from pavement_knowledge.agent_v6.schemas import ScopeBinding
from pavement_knowledge.agent_v6.subagents import VersionBinding
from pavement_knowledge.agent_v6.tools import Plan, ToolRegistry, export_mcp_tools, export_openai_tools
from pavement_knowledge.agent_v6.transport import InferenceError, _check_egress, sanitize_receipt_for_egress
from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager, runtime_stack_binding
from pavement_knowledge.agent_v6.verifiers import ArtifactEvidenceVerifier, VerificationContext, _unsafe_message
from pavement_knowledge.agent_v6_4.stack_unification import get_stack_profile
from tests.agent_v6.test_server_v6 import BASE, UI, chat, ok, run_panel, workbench

TOOL = "generate_maintenance_plan"
REGION = "test-roads"
MODES = ("target_inversion", "gradient_remediation", "unified_milp")


def flags(**extra):
    return FeatureFlags(default_decision_version="v4_1", **extra)


def test_frozen_contracts_and_opt_in_schema(tmp_path):
    assert ContextManager().prefix_sha256 == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"
    assert FeatureFlags().flags_sha256 == "bdd2971a7a8a77408f8c18c38cf29ab33e57ea73b968c84a6180bd2608cd0047"
    assert FeatureFlags(default_corpus_version="v4_3").flags_sha256 == (
        "f24dd7451c380bc25b248cc6c3abbb8b8c757228542ed7bb5942ded7dce32961")
    assert len(export_openai_tools()) == len(export_openai_tools(flags())) == 19
    assert flags().flags_sha256 != FeatureFlags().flags_sha256
    old, new = [{t["name"]: t["inputSchema"] for t in export_mcp_tools(f)} for f in (None, flags())]
    assert old[TOOL] == Plan.model_json_schema()
    assert new[TOOL]["title"] == "PlanV41"
    assert old["run_performance_forecast"] == new["run_performance_forecast"]
    args = next(t["function"]["parameters"]["properties"] for t in export_openai_tools(flags())
                if t["function"]["name"] == TOOL)
    assert args["library_years"]["maximum"] == 30 and args["library_years"]["minimum"] == 1
    assert set(args["policy_mode"]["enum"]) == set(MODES)
    assert {"budget_yuan", "annual_budget_yuan", "target_pqi", "target_good_rate", "scope", "decay_model"} <= set(args)
    assert DomainAdapter("workspace", tmp_path, ROAD).decision_version == "v3"
    with pytest.raises(ValueError):
        DomainAdapter("workspace", tmp_path, ROAD, decision_version="v4_2")


@pytest.mark.parametrize("bad", [True, False, 1.0, "3", 0, -2, 31])
def test_horizon_is_a_strict_positive_integer(bad):
    from pavement_knowledge.agent_v6.tools import PlanV41
    for model, field in ((PlanV41, "library_years"), (ScopeBinding, "horizon_years")):
        with pytest.raises(ValueError):
            model.model_validate({field: bad})


def test_legacy_guards_and_extended_delivery():
    from pavement_knowledge.agent_v6.tools import Forecast, PlanV41
    for h in range(1, 31):
        assert PlanV41(library_years=h).library_years == ScopeBinding(horizon_years=h).horizon_years == h
        assert Delivery.parse(json.dumps(dict(answer="规划", deliverables=["plan"], horizon_years=h))).horizon_years == h
        if h not in (1, 5):
            with pytest.raises(ValueError):
                Plan(library_years=h)
        if h > 5:
            with pytest.raises(ValueError):
                Forecast(horizon_years=h)
    for invalid in ({"target_good_rate": -1}, {"target_pqi": 101}, {"annual_budget_yuan": True},
                    {"budget_yuan": float("inf")}, {"policy_mode": "other"}, {"decision_version": "v4_1"}):
        with pytest.raises(ValueError):
            PlanV41(**invalid)


@pytest.mark.parametrize("profile", ["legacy", "research_v4"])
@pytest.mark.parametrize("project,overlay", [(REGION, False), (ROAD, False), (ROAD, True)])
def test_separate_version_selectors_and_tamper_checks(profile, project, overlay):
    stack = get_stack_profile(profile)
    plain = runtime_stack_binding(stack, "workspace", project, FeatureFlags(), has_overlay=overlay)
    assert "enable_template_decision_v4_1" not in plain and "pin_decision_version" not in plain
    selected = runtime_stack_binding(stack, "workspace", project, flags(default_forecast_version="v3_4"),
                                     has_overlay=overlay)
    assert selected["forecast_version"] == "v3_4" and selected["decision_version"] == "v4_1"
    assert selected["enable_template_decision_v4_1"] is True
    raw = dict(backend="workspace", project_id=project, data_version="d", parameter_version="p",
               scope_digest="0"*64, **selected)
    assert VersionBinding.model_validate(raw).decision_version == "v4_1"
    for change in ({"decision_version": "v4"}, {"enable_template_decision_v4_1": False},
                   {"enable_template_decision_v4_1": None}, {"pin_decision_version": True}, {"backend": "s03"}):
        with pytest.raises(ValueError, match="stale_version_conflict"):
            VersionBinding.model_validate(raw | change)


def regional(tmp_path, *, years=3, parameters=None, pcis=(55, 68, 75, 85, 95, 50)):
    manager = UnifiedProjectManager(tmp_path / "projects")
    path = tmp_path / "private-survey.csv"
    data = [dict(路线编码=route, 单元编号=f"A{r}-{i}", 方向="上行", 车道="1",
                 起点桩号=400*i, 终点桩号=400*(i+1), 技术等级=["二级公路", "一级公路"][r],
                 路面类型="沥青", 结构类别="桥梁" if i == 5 else "路基",
                 检测年份=y, PCI=pci+2025-y, RQI=85, RDI=81, PBI=94, SRI=89, PQI=80)
            for r, route in enumerate(["G101", "S202"]) for y in range(2026-years, 2026)
            for i, pci in enumerate(pcis)]
    pd.DataFrame(data).to_csv(path, index=False)
    data_onboarding.confirm_and_ingest(REGION, path, data_onboarding.propose_schema_mapping(path),
                                        purpose="portfolio", parameters=parameters or {},
                                        projects_root=manager.projects_root)
    return manager


def bound(manager, project=REGION, forecast="v3_4", **kwargs):
    return DomainAdapter("workspace", manager, project, decision_version="v4_1", forecast_version=forecast, **kwargs)


def assert_result(result, h, mode):
    rows, m = result.rows, result.metrics
    assert rows and result.knowledge_kind == m["knowledge_kind"] == "decision_analysis"
    assert m["decision_version"] == "v4_1" and m["policy_mode"] == mode
    assert m["horizon_years"] == m["library_years"] == h and m["as_of_year"] == 2025
    years = list(range(2026, 2026+h))
    assert m["years"] == years == [r["year"] for r in m["yearly_panel"]]
    assert all([p["year"] for p in r["yearly"]] == years for r in rows)
    assert m["solver_status"] and m["mip_gap"] >= 0
    assert all(m[k] is True for k in ("advisory_only", "is_reference_cost_only", "not_causal_lift",
                                      "not_administrative_approval"))
    assert m["normative_review_status"] == "pending_review"
    assert m["scheduled_sections"] == sum(y["sections"] for y in m["yearly_panel"])
    assert m["scheduled_units"] == sum(r["scheduled_year"] is not None for r in rows)
    assert m["total_cost_yuan"] == m["spend_yuan"] == m["admin_summary"]["grand_total"]["spend_yuan"]
    assert m["total_cost_yuan"] == pytest.approx(sum(r["allocated_yuan"] for r in rows))
    assert m["total_cost_yuan"] == pytest.approx(m["preventive_cost_yuan"] + m["rehab_cost_yuan"])
    for k in ("preventive_km", "rehab_km"):
        assert m[k] == m["admin_summary"]["grand_total"][k]
    for y in m["yearly_panel"]:
        assert y["target_met"] is {"pass": True, "fail": False, "undetermined": None}[y["kpi_status"]]
        assert y["spend_yuan"] == pytest.approx(y["preventive_cost_yuan"] + y["rehab_cost_yuan"])
    for row in rows:
        assert row["route"] == row["route_id"] and row["method_id"] == row["scheduled_method_id"]
        assert row["allocated_yuan"] == row["total_spend_yuan"] and row["year"] == row["scheduled_year"]
    assert m["extrapolated_after_year"] == (2030 if h > 5 else None)


@pytest.mark.parametrize("h", [1, 3, 5, 8, 30])
@pytest.mark.parametrize("mode", MODES)
def test_regional_rolling_projects(tmp_path, h, mode):
    manager = regional(tmp_path)
    adapter = bound(manager)
    result = adapter.execute(TOOL, dict(library_years=h, policy_mode=mode, annual_budget_yuan=200000,
                                        budget_yuan=475000), dict(route="G101", start_m=400, end_m=2400))
    assert_result(result, h, mode)
    assert len(result.rows) == 5 and {r["route"] for r in result.rows} == {"G101"}
    assert {r["start_m"] for r in result.rows} == {400, 800, 1200, 1600, 2000}
    assert result.rows[-1]["is_special"] and not result.rows[-1]["scheduled_year"]
    assert all(y["spend_yuan"] <= 200000 for y in result.metrics["yearly_panel"])
    assert result.metrics["spend_yuan"] <= result.metrics["effective_budget_yuan"] <= 475000
    assert result.rows[0]["yearly"][0]["initial_pci"] == 67
    assert not (manager.project_dir(REGION) / "libraries").exists()


@pytest.mark.parametrize("args,mode", [
    (dict(strategy="quality"), "target_inversion"),
    (dict(strategy="performance"), "unified_milp"),
    (dict(strategy="economy"), "unified_milp"),
    (dict(strategy="gradient_remediation"), "gradient_remediation"),
    (dict(strategy="unified_milp"), "unified_milp"),
    (dict(budget_yuan=0), "unified_milp"),
    (dict(target_good_rate=0, target_pqi=0, strategy="economy"), "target_inversion"),
    (dict(target_pqi=99, policy_mode="gradient_remediation"), "gradient_remediation"),
])
def test_policy_selection(tmp_path, args, mode):
    result = bound(regional(tmp_path)).execute(TOOL, args | {"library_years": 3}, {})
    assert_result(result, 3, mode)
    if args.get("budget_yuan") == 0 or args.get("target_pqi") == 0:
        assert result.metrics["spend_yuan"] == 0


@pytest.mark.parametrize("h", [1, 3, 5, 8])
def test_readonly_seed_spatial_scope_and_natural_paths(tmp_path, h):
    from pavement_knowledge.agent_v5 import MOUNT
    first = pd.read_parquet(MOUNT["observations"], columns=["route_id", "segment_id", "direction_code",
                                                           "lane_code", "start_stake_m", "end_stake_m"]).iloc[0]
    scope = dict(route=first.route_id, direction=first.direction_code, lane=first.lane_code,
                 start_m=float(first.start_stake_m), end_m=float(first.end_stake_m), segment_id=first.segment_id)
    manager = UnifiedProjectManager(tmp_path / "projects")
    adapter = bound(manager, ROAD)
    assert adapter.uses_seed_snapshot
    before = MOUNT["database"].stat()
    mode = MODES[h % 3]
    result = adapter.execute(TOOL, dict(library_years=h, policy_mode=mode), scope)
    assert_result(result, h, mode)
    assert [r["segment_id"] for r in result.rows] == [first.segment_id]
    assert result.metrics["forecast_model"] == "appendix_c_modified_s_age"
    assert MOUNT["database"].stat().st_mtime_ns == before.st_mtime_ns
    assert not manager.project_dir(ROAD).exists()


def test_regional_price_width_year_caps_and_targets(tmp_path):
    manager = regional(tmp_path, parameters=dict(
        width_m=4.5, budget_yuan=90000, planning=dict(target_percent=87, total_yuan=250000,
                                                       annual_yuan=[30000, 0, 50000, None, None]),
        rates={"TRT_MICRO_SURFACING": dict(price_lo=8, price_mid=9, price_hi=10, setup_yuan=200,
                                           source="仅本地可见报价")}))
    adapter = bound(manager)
    result = adapter.execute(TOOL, dict(library_years=3, policy_mode="unified_milp"), {"segment_id": "A0-3"})
    row, = result.rows
    assert row["area_m2"] == 1800 and row["area_estimated"]
    assert row["method_id"] == "TRT_MICRO_SURFACING" and row["allocated_yuan"] == 18200
    assert [y["cap_yuan"] for y in result.metrics["yearly_panel"]] == [30000, 0, 50000]
    assert all(y["target_rate_pct"] == 87 for y in result.metrics["yearly_panel"])
    assert result.metrics["effective_budget_yuan"] == 80000
    override = adapter.execute(TOOL, dict(library_years=3, budget_yuan=0, annual_budget_yuan=0,
                                          target_good_rate=0, target_pqi=0), {})
    assert override.metrics["effective_budget_yuan"] == override.metrics["spend_yuan"] == 0
    assert all(y["target_rate_pct"] == y["target_mean_pqi"] == 0 for y in override.metrics["yearly_panel"])


def assert_public(receipt):
    assert receipt.ok, receipt.error
    raw = receipt.model_dump_json()
    assert len(raw.encode()) <= 2500
    assert all(value not in raw for value in ("management_unit", "private-survey", "source_record_id",
                                                "G101", "S202", "A0-", "仅本地", "segment_id", "route_id"))
    assert sanitize_receipt_for_egress(receipt) == receipt
    wire = dict(role="tool", content=raw)
    _check_egress([wire])
    assert not _unsafe_message(wire, ())
    return receipt


def reject_public(receipt):
    wire = dict(role="tool", content=receipt.model_dump_json())
    assert _unsafe_message(wire, ())
    with pytest.raises(InferenceError):
        _check_egress([wire])


@pytest.mark.parametrize("h", [1, 3, 5, 8, 30])
def test_bounded_wire_and_inspection(tmp_path, h):
    manager = regional(tmp_path)
    store = ArtifactStore(tmp_path / "state")
    reg = ToolRegistry(bound(manager), store, "offline", flags=flags(default_forecast_version="v3_4"))
    with reg.jobs:
        public = assert_public(reg.call(TOOL, dict(library_years=h, policy_mode="gradient_remediation")))
        m = public.metrics
        assert m["decision_version"] == "v4_1" and m["horizon_years"] == h
        assert m["yearly_panel"][-1]["year"] == 2025+h
        assert {"target_met", "rate_lo_pct", "rate_hi_pct", "mean_lo", "mean_hi", "shortfall_km",
                "additional_budget_needed_yuan", "preventive_cost_yuan", "rehab_cost_yuan"} <= set(m["yearly_panel"][-1])
        assert {r["admin_class"] for r in m["admin_summary"]["rows"]} == {"国道", "省道"}
        assert m["normative_review_status"] == "pending_review" and m["not_causal_lift"]
        meta = store.meta("offline", public.artifact_id)
        assert len(meta.key_metrics["yearly_panel"]) == h
        assert meta.scope_summary["horizon_years"] == h
        assert meta.key_metrics["admin_summary"]["rows"][0]["management_unit"]
        assert len(store.read("offline", public.artifact_id)[0]["yearly"]) == h
        inspect = assert_public(reg.call("inspect_artifact", dict(artifact_id=public.artifact_id, offset=1, limit=1)))
        assert inspect.preview[0]["artifact_row_index"] == 1
        assert inspect.pagination.next_args["offset"] == 2
        assert inspect.metrics["policy_mode"] == "gradient_remediation"
        assert not reg.call("inspect_artifact", dict(artifact_id=public.artifact_id,
                                                    filters={"management_unit": "仅本地"})).ok
        ctx = VerificationContext(store, dict(session_id="offline", turns=[], wire=[]), {}, tmp_path, {}, {})
        assert not ArtifactEvidenceVerifier().verify(ctx)


def test_wire_rejects_forged_fields_and_cursor(tmp_path):
    reg = ToolRegistry(bound(regional(tmp_path)), ArtifactStore(tmp_path / "state"), "audit")
    with reg.jobs:
        public = assert_public(reg.call(TOOL, dict(library_years=8, strategy="performance")))
    altered = public.model_copy(update={"summary": "仅本地报价"})
    reject_public(altered)
    assert sanitize_receipt_for_egress(altered) == public
    for key, value in (("policy_mode", "自由文本"), ("scheduled_units", True), ("mip_gap", "0.3"),
                       ("management_unit", "仅本地"), ("model", "TRT_PRIVATE_ALIAS"),
                       ("normative_review_status", "approved"), ("not_administrative_approval", False),
                       ("not_causal_lift", 1), ("years", [2026, 2028]), ("horizon_years", 31),
                       ("unfunded_km", "项目表格"), ("unfunded_units", True), ("total_treated_km", -1),
                       ("extrapolated_after_year", "已外推"), ("advisory_only", False)):
        forged = public.model_copy(deep=True)
        forged.metrics[key] = value
        reject_public(forged)
    for where, key, value in (
            ("panel", "threshold_summary", "项目说明"), ("panel", "rate_lo_pct", True),
            ("panel", "target_met", "通过"), ("panel", "year", 2040),
            ("admin", "management_unit", "未公开名称"), ("admin", "admin_class", "地方单位"),
            ("admin", "highway_grade", "项目名称"), ("preview", "segment_id", "私有路段"),
            ("preview", "method_id", "TRT_PRIVATE_ALIAS"), ("preview", "source_file", "/Users/private.csv"),
            ("cursor", "filters", {"method_id": "TRT_PRIVATE_ALIAS"})):
        forged = public.model_copy(deep=True)
        target = {"panel": forged.metrics["yearly_panel"][-1], "admin": forged.metrics["admin_summary"]["rows"][0],
                  "preview": forged.preview[0], "cursor": forged.pagination.next_args}[where]
        target[key] = value
        reject_public(forged)


def test_registry_selector_only_and_legacy_validation(tmp_path):
    manager = regional(tmp_path)
    store = ArtifactStore(tmp_path / "state")
    adapter = DomainAdapter("workspace", manager, REGION)
    reg = ToolRegistry(adapter, store, "selected", flags=flags())
    with reg.jobs:
        receipt = assert_public(reg.call(TOOL, {}, scope=ScopeBinding(horizon_years=8)))
        assert receipt.metrics["horizon_years"] == 8
        assert not reg.call("run_performance_forecast", {"horizon_years": 8}).ok
    default = ToolRegistry(adapter, store, "default")
    with default.jobs:
        assert not default.call(TOOL, dict(library_years=8)).ok
        assert not default.call(TOOL, dict(policy_mode="target_inversion")).ok


def authorize(client):
    client.headers["X-V6-Host-Token"] = ok(client.get("/api/v6/health"))["host_token"]


def create(client, *, project=REGION, stack="legacy", **selectors):
    return ok(client.post(BASE, json=dict(project_id=project, stack_profile=stack, **selectors)))


def plan_turn(client, sid, prompt):
    turn = chat(client, sid, prompt)["turn"]
    assert not turn["failure_reason"], (turn["failure_reason"], turn["warnings"], turn["answer"])
    plan, = [item for item in turn["receipts"] if item.get("artifact_kind") == "plan"]
    assert plan["ok"] and plan["artifact_id"] in turn["deliverables"], turn["answer"]
    return plan


@pytest.mark.parametrize("stack", ["legacy", "research_v4"])
@pytest.mark.parametrize("forecast", [None, "v3_4"])
def test_reopen_and_delegate_with_independent_selectors(tmp_path, stack, forecast):
    regional(tmp_path)
    options = dict(decision_version="v4_1")
    if forecast:
        options.update(forecast_version=forecast)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        session = create(client, stack=stack, **options)
        sid = session["session_id"]
        assert session["decision_version"] == "v4_1"
        assert client.post(BASE, json=dict(project_id=REGION, decision_version="v4_2")).status_code == 422
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        state = ok(client.get(f"{BASE}/{sid}"))["state"]
        assert state["decision_version"] == "v4_1" and state["enable_template_decision_v4_1"]
        if forecast:
            assert state["forecast_version"] == forecast and state["enable_universal_forecast_v3_4"]
            turn = chat(client, sid, "预测未来三年 PCI")["turn"]
            result, = [item for item in turn["receipts"] if item.get("artifact_kind") == "forecast"]
            assert result["metrics"]["forecast_release_version"] == forecast
        plan = plan_turn(client, sid, "生成八年养护规划，逐年梯度治差，总预算为 32.5 万元")
        m = plan["metrics"]
        assert m["horizon_years"] == 8 and m["policy_mode"] == "gradient_remediation"
        assert m["effective_budget_yuan"] == 325000
        chat(client, sid, "委托审校当前证据")
        with sqlite3.connect(tmp_path / "state/v6_subagents.sqlite3") as db:
            record = db.execute("SELECT binding_json,status FROM subagent_runs ORDER BY created_at DESC LIMIT 1").fetchone()
        assert record and record[1] == "completed", record
        delegated = VersionBinding.model_validate_json(record[0])
        assert delegated.stack_profile == stack and delegated.enable_template_decision_v4_1
        assert delegated.decision_version == "v4_1"
        if forecast:
            assert delegated.forecast_version == forecast
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        url = f"{BASE}/{sid}/artifacts/{plan['artifact_id']}"
        assert ok(client.get(url + "/template_view"))["years"] == list(range(2026, 2034))
        with sqlite3.connect(tmp_path / "state/workbench_sessions.sqlite3") as db:
            db.execute("UPDATE workbench_sessions SET decision_version=NULL WHERE session_id=?", (sid,))
        for path in (f"{BASE}/{sid}", url + "/template_view", url + "/export.xlsx"):
            assert client.get(path).status_code == 409


@pytest.mark.parametrize("stack,engine", [("legacy", "v4"), ("research_v4", "v3")])
def test_explicit_old_decision_version_and_registry_migration(tmp_path, stack, engine):
    regional(tmp_path)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        original = create(client, stack=stack)
        assert "decision_version" not in original
    with sqlite3.connect(tmp_path / "state/workbench_sessions.sqlite3") as db:
        db.execute("ALTER TABLE workbench_sessions DROP COLUMN decision_version")
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        state = ok(client.get(f"{BASE}/{original['session_id']}"))["state"]
        assert state.get("decision_version", "v3") == ("v3" if stack == "legacy" else "agent_v5_regional_library")
        sid = create(client, stack=stack, decision_version=engine)["session_id"]
        explicit = ok(client.get(f"{BASE}/{sid}"))["state"]
        assert explicit["pin_decision_version"] and explicit["decision_version"] == engine
        assert "enable_template_decision_v4_1" not in explicit
        chat(client, sid, "委托审校当前证据")
        with sqlite3.connect(tmp_path / "state/v6_subagents.sqlite3") as db:
            raw, status = db.execute("SELECT binding_json,status FROM subagent_runs").fetchone()
        binding = VersionBinding.model_validate_json(raw)
        assert status == "completed" and binding.pin_decision_version and binding.decision_version == engine


@pytest.mark.parametrize("text,h", [
    ("一年", 1), ("2年", 2), ("两年", 2), ("三年", 3), ("五年", 5), ("八年", 8), ("10 年", 10),
    ("十年", 10), ("十二年", 12), ("二十一年", 21), ("二十九年", 29), ("三十年", 30),
    ("从2025年开始的8年", 8), ("2025年", None), ("31年", None), ("3.5年", None)])
def test_horizon_language(text, h):
    assert horizon_in(text) == h


@pytest.mark.parametrize("prompt,h,mode", [
    ("按目标反演生成一年养护方案，优良率达到 88%，平均 PQI 不低于 82", 1, "target_inversion"),
    ("做3年养护项目库，年度预算15万元", 3, "unified_milp"),
    ("五年养护规划，逐年梯度治差", 5, "gradient_remediation"),
    ("八年养护方案，优等路率目标为90%", 8, "target_inversion"),
    ("生成10年养护计划，总预算100万元", 10, "unified_milp"),
    ("三十年养护方案，按梯度治理", 30, "gradient_remediation")])
def test_offline_routes_and_exact_domain_arguments(tmp_path, prompt, h, mode):
    regional(tmp_path)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, decision_version="v4_1")["session_id"]
        plan = plan_turn(client, sid, prompt)
        m = plan["metrics"]
        assert m["horizon_years"] == m["library_years"] == h and m["policy_mode"] == mode
        assert len(m["yearly_panel"]) == len(plan["l2_preview"][0]["yearly"]) == h
        trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
        assert trace["turns"][-1]["state"]["active_scope"]["horizon_years"] == h
        if h == 1:
            assert m["target_good_rate"] == 88 and m["target_pqi"] == 82
        if h == 3:
            assert all(y["cap_yuan"] == 150000 for y in m["yearly_panel"])
        if h == 8:
            assert m["target_good_rate"] == 90
        if h == 10:
            assert m["effective_budget_yuan"] == 1000000


def test_invalid_planning_requests_are_rejected_before_turn(tmp_path):
    regional(tmp_path)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, decision_version="v4_1")["session_id"]
        for text in ("0年养护方案", "31年养护方案", "三十一年养护计划", "3.5年养护方案",
                     "三年养护规划，预算-1万元", "一年养护规划，目标优良率101%"):
            assert client.post(f"{BASE}/{sid}/chat", json={"message": text}).status_code == 422, text
        assert ok(client.get(f"{BASE}/{sid}"))["turns"] == []


def assert_book(response, view):
    assert response.status_code == 200, response.content[:250]
    assert response.headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    header = response.headers["content-disposition"]
    legacy, extended = header.split("; filename*=UTF-8''")
    assert re.fullmatch(r'attachment; filename="[A-Za-z0-9_.-]+\.xlsx"', legacy)
    assert extended.isascii() and extended.endswith(".xlsx") and "/" not in extended
    book = openpyxl.load_workbook(BytesIO(response.content), data_only=False)
    assert book.sheetnames == ["养护项目库明细", "年度目标与资金看板", "行政上报汇总表", "模型参数与合规声明"]
    detail, panel, admin, notes = book.worksheets
    from pavement_knowledge.decision_v4_1.template_exporter import ENGINEERING_COLUMNS
    assert detail.max_row == view["total"]+1 and detail.max_column == 25+8*view["horizon_years"]+len(ENGINEERING_COLUMNS)
    assert "连续施工段编号" in [c.value for c in detail[1]]
    assert all(detail.cell(1, 21+6*i).value == f"{year}年初始PCI" for i, year in enumerate(view["years"]))
    for sheet in (panel, admin, notes):
        assert any(c.data_type == "f" for row in sheet for c in row)
    assert any(str(c.value).startswith("=SUM(") for row in admin for c in row)
    assert all("#REF!" not in str(c.value) for sheet in book for row in sheet for c in row)
    book.close()


@pytest.mark.parametrize("source,h", [("v3", 1), ("v4", 5), ("regional_library", 5),
                                      ("v4_1", 1), ("v4_1", 3), ("v4_1", 5), ("v4_1", 8), ("v4_1", 30)])
def test_committed_template_and_excel_across_engines(tmp_path, source, h):
    if source in ("v3", "v4"):
        pid, stack = ROAD, "research_v4" if source == "v4" else "legacy"
    else:
        regional(tmp_path, parameters=dict(planning=dict(total_yuan=500000)))
        pid, stack = REGION, "legacy"
    options = {"decision_version": source} if source == "v4_1" else {}
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, project=pid, stack=stack, **options)["session_id"]
        plan = plan_turn(client, sid, f"生成{h}年养护规划" + ("，梯度治差" if source == "v4_1" else ""))
        url = f"{BASE}/{sid}/artifacts/{plan['artifact_id']}"
        view = ok(client.get(url + "/template_view?limit=2"))
        assert view["horizon_years"] == h
        assert view["years"] == list(range(2026, 2026+h)) == [y["year"] for y in view["yearly_panel"]]
        assert view["template_version"] == "decision_template_v1"
        assert view["total"] == view["admin_summary"]["grand_total"]["total_units"] >= 1
        assert len(view["unit_schedule"]) == min(2, view["total"])
        assert all(len(r["yearly"]) == h for r in view["unit_schedule"])
        if source == "v4_1":
            assert view["yearly_panel"] == plan["metrics"]["yearly_panel"]
            assert view["admin_summary"] == plan["metrics"]["admin_summary"]
            assert view["unit_schedule"][0]["yearly"] == plan["l2_preview"][0]["yearly"]
            assert view["metadata"]["decision_version"] == "v4_1"
            assert f"{2025+h}年".encode() in client.get(url + "/export.csv").content
        if source == "v4":
            assert view["total"] > plan["l2_rows"]
        assert view["total_spend_yuan"] == pytest.approx(plan["metrics"]["spend_yuan"])
        assert view["admin_summary"]["grand_total"]["spend_yuan"] == pytest.approx(view["total_spend_yuan"])
        assert_book(client.get(url + "/export.xlsx"), view)
        if pid == ROAD:
            assert not (tmp_path / "projects" / ROAD).exists()


def test_paging_filtering_and_committed_scope_guards(tmp_path):
    manager = regional(tmp_path)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid, other = (create(client, decision_version="v4_1")["session_id"] for _ in range(2))
        plan = plan_turn(client, sid, "三年梯度治差养护规划")
        root = f"{BASE}/{sid}/artifacts/"
        url = root + plan["artifact_id"]
        all_rows = ok(client.get(url + "/template_view?limit=100"))
        query = url + "/template_view?limit=1&route=G101&treated_only=true"
        first, second = (ok(client.get(query+f"&offset={i}")) for i in (0, 1))
        assert first["total"] > 1 and first["next_offset"] == 1
        assert first["unit_schedule"][0]["segment_id"] != second["unit_schedule"][0]["segment_id"]
        trajectory = first["trajectory_summary"]
        assert trajectory == second["trajectory_summary"]
        assert trajectory["total_units"] == trajectory["treated_units"] == first["total"]
        assert trajectory["all"] == trajectory["treated_only"]
        assert all(r["route_id"] == "G101" for r in trajectory["treated_samples"])
        assert all_rows["trajectory_summary"]["total_units"] > trajectory["total_units"]
        assert "trajectory_summary" not in plan["metrics"]
        assert first["admin_summary"] == all_rows["admin_summary"] and first["yearly_panel"] == all_rows["yearly_panel"]
        assert all(p["unit_schedule"][0]["route_id"] == "G101" for p in (first, second))
        year = first["unit_schedule"][0]["scheduled_year"]
        selected = ok(client.get(url+f"/template_view?year={year}&route=G101"))
        stats = selected["trajectory_summary"]
        assert stats["years"] == [2026, 2027, 2028] and stats["as_of_year"] == 2025
        assert sum(p["treated_units"] for p in stats["all"]["yearly"]) == stats["treated_units"] == selected["total"]
        assert all(p["treated_km"] == 0 for p in stats["all"]["yearly"] if p["year"] != year)
        assert selected["unit_schedule"] == [r for r in all_rows["unit_schedule"]
                                            if r["route_id"] == "G101" and r["scheduled_year"] == year]
        assert ok(client.get(url + "/template_view?route=none"))["unit_schedule"] == []
        empty = ok(client.get(url + "/template_view?route=none"))["trajectory_summary"]
        assert empty["treated_samples"] == [] and empty["total_units"] == empty["treated_units"] == 0
        assert all(p["post_pci"] is None and p["natural_pci"] is None for p in empty["all"]["yearly"])
        assert ok(client.get(url + "/template_view?offset=999"))["next_offset"] is None
        for invalid in ("limit=0", "limit=201", "offset=-1", "year=2025", "year=2029"):
            assert client.get(url + "/template_view?" + invalid).status_code == 422
        inventory = chat(client, sid, "盘点项目")["turn"]
        nonplan = next(r["artifact_id"] for r in inventory["receipts"] if r.get("artifact_kind") == "inventory")
        meta = manager.get_project(REGION)
        orphan = ArtifactStore(tmp_path/"state").put(
            sid, turn=1, tool_name=TOOL, artifact_kind="plan", status="complete", knowledge_kind="decision_analysis",
            backend="workspace", project_id=REGION, data_version=meta.data_version, parameter_version=meta.parameter_version,
            rows=[], metrics={}, scope=ScopeBinding())
        for suffix in ("/template_view", "/export.xlsx"):
            assert client.get(url.replace(sid, other) + suffix).status_code == 404
            assert client.get(root + nonplan + suffix).status_code == 422
            assert client.get(root + orphan.artifact_id + suffix).status_code == 422


def test_trajectory_summary_matches_denominators_and_samples_distinct_years_and_routes():
    from pavement_knowledge.agent_v6.server_v6 import _trajectory_summary

    def row(i, length, score, year, route):
        return dict(segment_id=f"S{i}", route_id=route, scheduled_year=year, scheduled_method_name="薄层罩面",
                    length_m=length, baseline_pci=score, baseline_pqi=None, private_comment="never sample",
                    yearly=[dict(year=y, natural_pci=score-2, post_pci=score+5 if year and y >= year else score-2,
                                 natural_pqi=None, post_pqi=99, spend_yuan=100, private_note="omit",
                                 treated_length_m=length if y == year else 0) for y in [2026, 2027]])
    rows = [row(0, 100, 60, 2026, "G1"), row(1, 300, 80, None, "G1"), row(2, 0, 100, None, "G2")]
    result = _trajectory_summary(rows, 2025, [2026, 2027])
    assert result["all"]["baseline_pci"] == 75 and result["treated_only"]["baseline_pci"] == 60
    first, last = result["all"]["yearly"]
    assert first == dict(year=2026, natural_pci=73, post_pci=74.75, natural_pqi=None, post_pqi=None,
                         treated_units=1, treated_km=.1)
    assert last["treated_km"] == last["treated_units"] == 0
    assert result["treated_only"]["yearly"][1]["post_pci"] == 65
    many = [row(i, 100, 70, 2026, "G1") for i in range(25)] + [
        row(25, 100, 70, 2027, "G2"), row(26, 100, 70, 2026, "G3")]
    many[24]["yearly"][0]["natural_pqi"] = 75
    samples = _trajectory_summary(many, 2025, [2026, 2027])["treated_samples"]
    assert len({s["segment_id"] for s in samples}) == len(samples) == 12
    assert samples[0]["segment_id"] == "S24"  # A paired PQI path beyond the first page.
    assert {s["scheduled_year"] for s in samples} == {2026, 2027}
    assert {s["route_id"] for s in samples} == {"G1", "G2", "G3"}
    assert "private" not in json.dumps(samples)


def test_browser_script_and_selector_safety():
    for path in UI.rglob("*"):
        if path.suffix in (".js", ".html"):
            source = path.read_text()
            assert "innerHTML" not in source
            assert not re.search(r"""\bstyle\s*=|setAttribute\(\s*['"]style['"]|\.style\.""", source)
            if path.suffix == ".js":
                subprocess.run(["node", "--check", str(path)], check=True)
    drawer = (UI / "index.html").read_text().split('id="research-advanced"', 1)[1].split("</details>", 1)[0]
    assert 'id="decision-version"' in drawer and 'value="v4_1"' in drawer and "融合目标决策模板 (v4.1)" in drawer
    source = (UI/"app.js").read_text()
    assert 'options.decision_version' in source and '#decision-version' in source
    assert '"/template_view' in source or '/template_view?' in source
    assert re.search(r'\$\("#decision-version"\).addEventListener\("change", changeVersion\)', source)
    assert "#decision-version" in source.split("function setBusy", 1)[1].split("function exclusive", 1)[0]


def test_local_dom_template_and_no_markup_execution():
    run_panel(r"""
        for (const h of [1, 3, 5, 8, 10, 30]) {
          const years = Array.from({length:h}, (_,i) => 2026+i);
          const yearly_panel = years.map(year => ({year,rate_label:"优良路率", rate_pct:85.5, rate_lo_pct:80,
            rate_hi_pct:88,mean_pqi:78.6,mean_lo:75,mean_hi:80,target_rate_pct:90,target_mean_pqi:80,
            trigger_pci:77, shortfall_pp:4.5,additional_budget_needed_yuan:35000, kpi_status:"fail"}));
          const admin_summary = {rows:[{management_unit:"<img src=x>", admin_class:"省道",highway_grade:"二级公路",
            total_km:10,treated_km:2,spend_yuan:55000}]};
          const metrics = {decision_version:"v4_1",policy_mode:"gradient_remediation",as_of_year:2025,
            horizon_years:h, years, yearly_panel, admin_summary, plan_level:"L2",spend_yuan:55000,scheduled_sections:1};
          const rows = ["S01","S02"].map((route_id,i) => ({route_id,scheduled_year:i ? null : 2026,
            segment_id:"P"+i,start_stake:"K0+000",end_stake:"K1+000",end_pqi_grade:"良",
            yearly:years.map(year => ({year,initial_pci:73,action_name:"<script>方案</script>",
               demand_class:"预防性养护",post_pci:90,post_pqi:87.3,post_mqi:88.6,spend_yuan:55000}))}));
          const receipt = {artifact_id:"a/1",artifact_kind:"plan",metrics,l2_rows:2,l2_preview:rows};
          const session = {project_id:"p",session_id:"s/2"};
          renderPanel(root,"plan_compare",{session,panels:["plan_compare"],turns:[{turn:1,receipts:[receipt]}]}, {});
          for (const phrase of ["年度目标与资金控制看板","行政上报口径汇总表","养护项目库逐年滚动明细","仅看安排养护路段",
            "导出决策模板 (.xlsx)","导出预览 CSV","<img src=x>","<script>方案</script>","87.3","88.6","未达标",
            "优良路率","平均 PQI","治理阈值","资金缺口","期末 PQI","期末 MQI","期末等级","省道","二级公路"]) {
            assert.ok(root.text().includes(phrase),phrase);
          }
          assert.ok(!root.all().some(n => ["img","script"].includes(n.tag)));
          assert.ok(!/\b(?:API|JSON|Schema|DOM|Endpoint|Payload|Mock|SHA-256)\b/.test(root.text()));
          assert.ok(root.all().some(n => n.href === "/api/v6/sessions/s%2F2/artifacts/a%2F1/export.xlsx"));
          const grid = root.all().find(n => n.tag==="table" && n.text().includes("期末等级"));
          for (const year of years) {
            const headers = grid.all().filter(n => n.tag==="th" && n.text().includes(year+"年"));
            assert.equal(headers.length, 6, String(year));
          }
          const toggle = root.all().find(n => n.type==="checkbox");
          toggle.checked = true;
          await toggle.events.change();
          assert.ok(root.text().includes("S01") && !root.text().includes("S02"));
        }
    """)


def test_remote_dom_template_paging_year_filter_and_stale_response():
    run_panel("""
        const session={session_id:"s",project_id:"p"};
        const receipt={artifact_id:"a",artifact_kind:"plan",metrics:{decision_version:"v4",horizon_years:1},
                       l2_preview:[],l2_rows:31};
        const snapshot={session,panels:["plan_compare"],turns:[{turn:1,receipts:[receipt]}]};
        const calls=[], waiting=[];
        const api={templateView:(id,q) => { calls.push([id,q]); return new Promise(ok => waiting.push(ok)); }};
        const page=(name,offset=0)=>({horizon_years:1,years:[2026],offset,limit:15,total:31,
            yearly_panel:[{year:2026,rate_label:"优等路率",kpi_status:"pass"}],admin_summary:{rows:[]},
            unit_schedule:[{route_id:name,yearly:[{year:2026,post_pqi:99}]}]});
        renderPanel(root,"plan_compare",snapshot,api);
        assert.equal(calls[0][0],"a");
        waiting.shift()(page("首段"));
        await new Promise(ok=>setImmediate(ok));
        assert.ok(root.text().includes("首段"));
        assert.ok(root.all().some(n => n.href?.endsWith("/export.xlsx")));
        const toggle=root.all().find(n=>n.type==="checkbox");
        const next=root.all().find(n=>n.textContent==="下一页");
        next.events.click();
        assert.equal(calls.at(-1)[1].offset,15);
        toggle.checked=true;
        toggle.events.change();
        assert.equal(calls.at(-1)[1].offset,0);
        assert.equal(String(calls.at(-1)[1].treated_only),"true");
        waiting.pop()(page("最新筛选"));
        waiting.pop()(page("过时分页",15));
        await new Promise(ok=>setImmediate(ok));
        assert.ok(root.text().includes("最新筛选") && !root.text().includes("过时分页"));
        const year = root.all().find(n=>n.attrs["aria-label"]==="按实施年份筛选");
        year.value = "2026";
        year.events.change();
        assert.equal(String(calls.at(-1)[1].year),"2026");
    """)



def test_full_overlay_uses_local_history_without_materializing_models(tmp_path, monkeypatch):
    from pavement_knowledge.decision_v4_1 import network_loader

    manager = UnifiedProjectManager(tmp_path / "projects")
    manager.ensure_overlay(ROAD)
    adapter = bound(manager, ROAD)
    assert adapter.has_overlay and not adapter.uses_seed_snapshot
    monkeypatch.setattr(network_loader, "load_seed_network_units", lambda **kw: pytest.fail("must use project history"))
    frame = manager.units(ROAD)
    result = adapter.execute(TOOL, dict(library_years=8, policy_mode="gradient_remediation"), {})
    assert_result(result, 8, "gradient_remediation")
    assert len(result.rows) == len(frame) and result.metrics["non_asphalt_excluded"] == 80
    blocked = set(frame.loc[frame.quality_blocked, "segment_id"])
    assert len(blocked) == 654
    assert all(r["quarantined"] and not r["scheduled_year"] for r in result.rows if r["segment_id"] in blocked)
    assert sum(r["safety_recheck"] for r in result.rows if not r["quarantined"]) == 147
    assert not (manager.project_dir(ROAD) / "models").exists()


def test_direct_runtime_uses_selected_schema_and_version(tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    manager = regional(tmp_path)
    runtime = AgentV6Runtime(bound(manager, forecast="v3_1"), tmp_path / "state", OfflineMockTransport())
    try:
        assert runtime.flags == runtime.registry.flags == runtime.context.flags
        with sqlite3.connect(runtime.sessions.path) as db:
            binding = json.loads(db.execute("SELECT binding FROM sessions").fetchone()[0])
        assert binding["decision_version"] == "v4_1" and binding["enable_template_decision_v4_1"]
        assert runtime.context.prefix_sha256 == ContextManager(flags=flags()).prefix_sha256
        assert not runtime.registry.call("submit_background_job", {"job_type": "full_forecast"},
                                         scope=ScopeBinding(horizon_years=8)).ok
    finally:
        runtime.close()


def test_bound_year_and_kpi_semantics_on_wire(tmp_path):
    registry = ToolRegistry(bound(regional(tmp_path)), ArtifactStore(tmp_path/"state"), "tamper")
    with registry.jobs:
        receipt = assert_public(registry.call(TOOL, {"library_years": 8, "policy_mode": "gradient_remediation"}))
    for place, key, value in (
        ("metrics", "extrapolated_after_year", 2035), ("metrics", "effective_budget_yuan", -1),
        ("metrics", "mip_gap", -1), ("metrics", "as_of_year", True),
        ("preview", "scheduled_year", 2020), ("preview", "year", 2034),
        ("panel", "additional_budget_needed_yuan", -1), ("panel", "cap_yuan", -1),
        ("panel", "kpi_status", []), ("panel", "rate_hi_pct", -1),
        ("cursor", "offset", 99), ("cursor", "limit", 0),
    ):
        forged = receipt.model_copy(deep=True)
        dst = {"metrics": forged.metrics, "panel": forged.metrics["yearly_panel"][-1],
               "preview": forged.preview[0], "cursor": forged.pagination.next_args}[place]
        dst[key] = value
        reject_public(forged)


@pytest.mark.parametrize("stack,selector", [("legacy", "v4"), ("research_v4", "v3")])
def test_seed_offline_explicit_historical_decision_override(tmp_path, stack, selector):
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, project=ROAD, stack=stack, decision_version=selector)["session_id"]
        plan = plan_turn(client, sid, "生成一年养护规划")
        assert plan["metrics"].get("decision_version", "v3") == selector
        assert plan["metrics"]["horizon_years"] == 1
        if selector == "v4":
            assert client.post(f"{BASE}/{sid}/chat", json={"message":"生成三年养护规划"}).status_code == 422



def test_all_seven_expressways_rolling_workbench(tmp_path):
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, project=ROAD, stack="research_v4", decision_version="v4_1")["session_id"]
        plan = plan_turn(client, sid, "生成五年养护规划，按预算约束做连片优化")
        m = plan["metrics"]
        assert m["policy_mode"] == "unified_milp"
        assert plan["l2_rows"] == m["total_segments"] == 14090 + 80
        assert m["non_asphalt_excluded"] == 80 and m["template_metadata"]["safety_signal_units"] == 147
        assert m["scheduled_units"] > m["scheduled_sections"] > 0
        assert all(y["spend_yuan"] > 0 for y in m["yearly_panel"])
        url = f"{BASE}/{sid}/artifacts/{plan['artifact_id']}/template_view"
        view = ok(client.get(url, params={"treated_only": True, "limit": 2}))
        assert view["total"] == m["scheduled_units"]
        assert view["admin_summary"]["grand_total"]["total_units"] == plan["l2_rows"]
        assert view["admin_summary"]["grand_total"]["spend_yuan"] == m["spend_yuan"]
        assert len(view["unit_schedule"]) == 2 and all(r["scheduled_year"] for r in view["unit_schedule"])
        assert not (tmp_path/"projects"/ROAD).exists()


def test_status_and_compaction_keep_only_valid_template_years(tmp_path):
    from pavement_knowledge.agent_v6.context_manager import _trim_preview
    from pavement_knowledge.agent_v6.schemas import SessionState
    from pavement_knowledge.agent_v6.status_bar import refresh

    store = ArtifactStore(tmp_path / "state")
    registry = ToolRegistry(bound(regional(tmp_path)), store, "context")
    with registry.jobs:
        receipt = assert_public(registry.call(TOOL, dict(library_years=30, policy_mode="unified_milp")))
    meta = store.meta("context", receipt.artifact_id)
    scope = ScopeBinding(**meta.scope_summary)
    state = SessionState(session_id="context", active_scope=scope, required=["plan"], requested_horizon=30,
                         **registry.binding)
    assert not refresh(state, [meta]).missing_deliverables
    for change in ({"library_years": 5}, {"years": meta.key_metrics["years"][1:]},
                   {"yearly_panel": meta.key_metrics["yearly_panel"][::-1]}):
        invalid = meta.model_copy(update={"key_metrics": meta.key_metrics | change})
        assert refresh(state, [invalid]).missing_deliverables == ["plan"]
    ctx = ContextManager(flags=flags())
    state.active_scope = scope.merge({"section": "内测单位", "route": "私有路线", "segment_id": "私有描述"})
    message, = ctx.observations([("call", receipt)], state, private=True)
    for item in (message, _trim_preview(message), ctx.user("核对养护计划", state)):
        _check_egress([item])
        assert not _unsafe_message(item, ())
        assert not any(s in item["content"] for s in ("内测单位", "私有路线", "私有描述"))
    assert "horizon_years=30" in message["content"]
    handoff = ctx.handoff([message], state)
    assert handoff["active_scope"]["horizon_years"] == 30
    assert not {"section", "route", "segment_id"} & handoff["active_scope"].keys()



def test_new_annual_budget_replaces_inherited_envelope_and_preserves_project_limits(tmp_path):
    regional(tmp_path, parameters={"planning": {"total_yuan": 400000}})
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, decision_version="v4_1")["session_id"]
        first = chat(client, sid, "三年养护规划，预算0元")["turn"]
        assert "未安排养护" in first["answer"] and "0.00 元" in first["answer"]
        second = plan_turn(client, sid, "做3年养护项目库，年度预算15万元")["metrics"]
        assert second["effective_budget_yuan"] == 400000
        assert 0 < second["spend_yuan"] <= 400000
        third = plan_turn(client, sid, "做8年养护项目库，年度预算3万元")["metrics"]
        assert third["effective_budget_yuan"] == 240000
        assert [y["cap_yuan"] for y in third["yearly_panel"]] == [30000]*8
        goal = chat(client, sid, "八年养护规划，优良率目标为0%，平均PQI目标0")["turn"]
        assert "已达标" in goal["answer"] and "未安排养护" in goal["answer"]
        assert not goal["failure_reason"]
    # Independent caller supplies a current total rather than an inherited plan.
    registry = ToolRegistry(bound(UnifiedProjectManager(tmp_path/"projects")), ArtifactStore(tmp_path/"state"), "limits")
    with registry.jobs:
        receipt = registry.call(TOOL, {"library_years":3, "annual_budget_yuan":150000},
                                scope=ScopeBinding(budget_yuan=100000))
        assert receipt.metrics["effective_budget_yuan"] == 100000


@pytest.mark.parametrize("text,expected", [
    ("三年项目库，优良路率达到87%", {"target_good_rate":87, "policy_mode":"target_inversion"}),
    ("三年养护规划，质量优先", {"policy_mode":"target_inversion"}),
    ("做三年养护计划，目标优良率88%，按梯度治差", {"target_good_rate":88, "policy_mode":"gradient_remediation"}),
    ("三年养护规划，年度资金上限12万元，共计30万元", {"annual_budget_yuan":120000, "budget_yuan":300000}),
    ("三年养护规划，按预算约束统一优化，优等路率目标80%", {"target_good_rate":80, "policy_mode":"unified_milp"}),
])
def test_precise_maintenance_intent(text, expected):
    from pavement_knowledge.agent_v6.server_v6 import _route_workbench, _v41_request
    assert _v41_request(text)
    args = _route_workbench(text)
    assert args["library_years"] == 3
    assert expected.items() <= args.items()



def test_dashboard_keeps_local_preview_on_failed_connection():
    run_panel(r"""
        const session={session_id:"s",project_id:"p"};
        const metrics={decision_version:"v4_1",policy_mode:"target_inversion",horizon_years:1,
          yearly_panel:[{year:2026,rate_label:"优良路率",rate_pct:92,kpi_status:"pass"}],
          admin_summary:{rows:[{management_unit:"管养甲",admin_class:"国道",highway_grade:"一级公路"}]}};
        const data=[{route_id:"G101",scheduled_year:2026,yearly:[{year:2026,action_name:"微表处"}]}];
        const receipt={artifact_id:"a",artifact_kind:"plan",metrics,l2_preview:data,l2_rows:35};
        const snapshot={session,panels:["plan_compare"],turns:[{turn:1,receipts:[receipt]}]};
        renderPanel(root,"plan_compare",snapshot,{templateView:async()=>{throw new Error("读取暂时中断");}});
        await new Promise(ok=>setImmediate(ok));
        assert.ok(root.text().includes("管养甲") && root.text().includes("92%") && root.text().includes("微表处"));
        assert.ok(root.text().includes("仅显示本地预览"));
        assert.ok(root.text().includes("重新读取"));
        assert.ok(!/\b(?:API|JSON|Schema|DOM|Endpoint|Payload|Mock|SHA-256)\b/.test(root.text()));
    """)



def test_grade_and_road_scoped_project_targets_are_separate(tmp_path):
    manager = regional(tmp_path, parameters={"planning": {"target_percent": 82, "planning_requirements": [
        {"source": "一级要求", "metric": "PQI", "grade": "class_1", "target_percent": 89, "mean": 86},
        {"source": "国道要求", "metric": "PQI", "road_class": "national", "target_percent": 91},
        {"source": "其他口径", "metric": "MQI", "grade": "class_1", "target_percent": 98},
    ]}})
    adapter = bound(manager)
    args = {"library_years": 3, "policy_mode": "target_inversion", "budget_yuan": 0}
    result = adapter.execute(TOOL, args, {})
    for year in result.metrics["years"]:
        groups = [r for r in result.metrics["group_assessments"] if r["year"] == year]
        assert sorted((g["target_rate_pct"], g["target_mean_pqi"]) for g in groups) == [(89,86), (91,80)]
        assert sum(g["units"] for g in groups) == len(result.rows)
    specific = adapter.execute(TOOL, args, {"route": "S202"})
    assert all(y["target_rate_pct"] == 89 and y["target_mean_pqi"] == 86 for y in specific.metrics["yearly_panel"])
    override = adapter.execute(TOOL, args | {"target_good_rate": 70, "target_pqi": 72}, {})
    assert all(y["target_rate_pct"] == 70 and y["target_mean_pqi"] == 72 for y in override.metrics["yearly_panel"])



def test_delegation_keeps_private_scope_locally_only(tmp_path):
    from html import escape
    from pavement_knowledge.agent_v6.subagents import SubagentTaskSpec
    from pavement_knowledge.agent_v6.status_bar import public_scope

    registry = ToolRegistry(bound(regional(tmp_path)), ArtifactStore(tmp_path / "state"), "delegated")
    parent = ScopeBinding(route="私有路线", section="本地管养单位甲", horizon_years=8, as_of_year=2024,
                          metric="PQI", budget_yuan=150000, inherited_from_turn=1)
    child = parent.refine({"segment_id": "private-survey.csv", "direction": "私有方向", "lane": "专用车道"})
    aid = "art_" + "a"*16
    with registry.jobs:
        spec = SubagentTaskSpec(role="delivery_reviewer", goal="核对方案", scope=parent,
            execution_scope=child, review_scopes={aid: parent}, binding=registry._subagent_binding(parent),
            input_artifact_ids=[aid], candidate_delivery=Delivery(answer="核查", artifact_ids=[aid]),
            parent_prefix_sha256="0"*64)
        wire = spec.handoff()
        assert wire["scope"] == wire["review_scopes"][aid] == public_scope(parent, template=True)
        assert wire["execution_scope"] == public_scope(child, template=True)
        assert spec.binding.scope_digest == parent.digest and spec.execution_scope.digest == child.digest
        assert spec.review_scopes[aid].section == parent.section
        raw = json.dumps(wire, ensure_ascii=False)
        assert all(s not in raw for s in (parent.route, parent.section, child.segment_id, child.direction, child.lane))

        def handoff(view):
            return {"role": "user", "content": "<user_request>" + escape(
                json.dumps(view, ensure_ascii=False)) + "</user_request>"}

        _check_egress([handoff(wire)])
        assert not _unsafe_message(handoff(wire), (), reviewer_handoff=True)
        for key in ("scope", "execution_scope", "review_scopes"):
            forged = json.loads(raw)
            scope = forged[key][aid] if key == "review_scopes" else forged[key]
            scope["section"] = parent.section
            with pytest.raises(InferenceError):
                _check_egress([handoff(forged)])
            assert _unsafe_message(handoff(forged), (), reviewer_handoff=True)


def test_actual_subagent_wire_and_local_execution_scope(tmp_path):
    from html import unescape
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport

    reg = ToolRegistry(bound(regional(tmp_path)), ArtifactStore(tmp_path / "state"), "child")
    scope = ScopeBinding(route="G101", as_of_year=2025)
    with reg.jobs:
        def script(messages, tools):
            if messages[-1]["role"] != "tool":
                return {"content": None, "tool_calls": [dict(id="get", type="function",
                        function=dict(name="query_measured_records", arguments="{}"))]}
            source = json.loads(messages[-1]["content"])["artifact_id"]
            return {"content": json.dumps({"evidence_artifact_ids": [source]})}
        reg.subagents.transport_factory = lambda _: OfflineMockTransport(script, private=True)
        receipt = reg.call("delegate_subagent", dict(role="evidence_auditor", goal="核查实测值",
            scope={"segment_id": "A0-3"}, constraints={"checks": ["measured_query"]}), scope=scope)
        assert receipt.ok, receipt.error
        packet, = reg.store.read("child", receipt.artifact_id)
        assert packet["execution_scope"]["segment_id"] == "A0-3"
        source = reg._meta(packet["produced_artifact_ids"][0])
        assert source.scope_summary == scope.refine({"segment_id": "A0-3"}).summary()
        log, = (tmp_path / "state/subagents").glob("*/messages.jsonl")
        raw = log.read_text()
        assert "A0-3" not in raw and "G101" not in raw
        initial = json.loads(raw.splitlines()[0])["body"]
        task = json.loads(unescape(initial["content"][14:-15]))
        assert "route" not in task["scope"] and "segment_id" not in task["execution_scope"]


@pytest.mark.parametrize("defect", ["duplicate", "stakes", "length"])
def test_duplicate_unit_diagnostic_stays_local(tmp_path, monkeypatch, defect):
    from pavement_knowledge.decision_v4_1 import network_loader
    unit = dict(route_id="G101", segment_id="private-survey.csv", start_m=0, end_m=100)
    if defect == "stakes":
        unit["end_m"] = -1
    if defect == "length":
        unit["length_m"] = 0
    frame = pd.DataFrame([unit, unit] if defect == "duplicate" else [unit])
    with pytest.raises(ValueError) as exc:
        network_loader.units_from_regional_frame(frame)
    assert exc.value.unit_id == "private-survey.csv" and "private-survey" not in str(exc.value)
    reg = ToolRegistry(bound(regional(tmp_path)), ArtifactStore(tmp_path / "state"), "duplicate")
    original = network_loader.units_from_regional_frame
    monkeypatch.setattr(network_loader, "units_from_regional_frame", lambda *a, **kw: original(frame))
    with reg.jobs:
        receipt = reg.call(TOOL, {"library_years": 1})
        assert not receipt.ok and receipt.error.code == "invalid_network_unit"
        assert reg.last_plan_input_diagnostic["unit_id"] == "private-survey.csv"
        assert receipt.summary == receipt.error.message
        wire = {"role": "tool", "content": sanitize_receipt_for_egress(receipt).model_dump_json()}
        assert "private-survey.csv" not in receipt.model_dump_json() + wire["content"]
        _check_egress([wire])
        assert not _unsafe_message(wire, ())
        forged = receipt.model_copy(deep=True)
        forged.summary = forged.error.message = "private-survey.csv"
        reject_public(forged)


def test_template_rejects_mqi_at_schema_adapter_and_inherited_scope(tmp_path):
    from pavement_knowledge.agent_v6.tools import PlanV41
    assert Plan(scope={"metric": "MQI"}).scope.metric == "MQI"
    with pytest.raises(ValueError):
        PlanV41(scope={"metric": "MQI"})
    adapter = bound(regional(tmp_path))
    with pytest.raises(ValueError, match="MQI"):
        adapter.execute(TOOL, {"library_years": 3}, {"metric": "MQI"})
    reg = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "mqi")
    with reg.jobs:
        for args, scope in [({"scope": {"metric": "MQI"}}, {}), ({}, {"metric": "MQI"})]:
            reply = reg.call(TOOL, args, scope=scope)
            assert not reply.ok and "MQI" in reply.error.message
            assert reply.artifact_id is None


def test_direct_adapter_synchronizes_both_versions_and_rejects_conflicts(tmp_path):
    from pavement_knowledge.agent_v6.loop import AgentV6Runtime
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    adapter = bound(regional(tmp_path))
    runtime = AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport())
    try:
        assert runtime.flags == runtime.registry.flags == runtime.context.flags
        assert runtime.flags.default_forecast_version == "v3_4"
        assert runtime.flags.default_decision_version == "v4_1"
        binding = runtime.registry._subagent_binding(ScopeBinding())
        assert binding.forecast_version == "v3_4" and binding.enable_universal_forecast_v3_4
        assert binding.decision_version == "v4_1" and binding.enable_template_decision_v4_1
        with sqlite3.connect(runtime.sessions.path) as db:
            stored = json.loads(db.execute("SELECT binding FROM sessions").fetchone()[0])
        assert stored["forecast_version"] == "v3_4" and stored["decision_version"] == "v4_1"
    finally:
        runtime.close()
    for overrides in (dict(default_forecast_version="v3_3"), dict(default_decision_version="v4"),
                      dict(default_decision_version="v3", pin_decision_version=True),
                      dict(default_forecast_version="v3_4", pin_forecast_version=True)):
        with pytest.raises(ValueError, match="stale_version_conflict"):
            ToolRegistry(adapter, ArtifactStore(tmp_path / "invalid"), "bad", flags=FeatureFlags(**overrides))


def test_template_scope_controls_delivery_comparison_and_legacy_identity(tmp_path):
    from hashlib import sha256
    from pavement_knowledge.agent_v6.schemas import SessionState, canonical
    from pavement_knowledge.agent_v6.status_bar import refresh
    from pavement_knowledge.agent_v6.guardrails import CompletionGate

    legacy = ScopeBinding(route="G101", horizon_years=5, budget_yuan=0)
    original = dict(route="G101", horizon_years=5, budget_yuan=0., metric="PCI")
    assert legacy.summary() == original and legacy.digest == sha256(canonical(original).encode()).hexdigest()
    assert legacy.constraints("plan") == dict(metric="PCI", horizon_years=5, strategy=None,
                                               budget_yuan=0., decay_model=None)
    store = ArtifactStore(tmp_path / "state")
    reg = ToolRegistry(bound(regional(tmp_path)), store, "compare")
    base = dict(library_years=3, budget_yuan=200000, annual_budget_yuan=100000, target_good_rate=82,
                target_pqi=80, policy_mode="target_inversion")
    with reg.jobs:
        trials = [base, base | dict(target_good_rate=86), base | dict(budget_yuan=260000, target_pqi=85),
                  base | dict(annual_budget_yuan=120000), base | dict(policy_mode="gradient_remediation")]
        plans = [reg.call(TOOL, args, position=i) for i, args in enumerate(trials)]
        assert all(p.ok for p in plans), [p.error for p in plans]
        metas = [reg._meta(p.artifact_id) for p in plans]
        assert len({m.scope_digest for m in metas}) == len(trials)
        for m, args in zip(metas, trials):
            scope = ScopeBinding(**m.scope_summary)
            for key in ("annual_budget_yuan", "target_good_rate", "target_pqi", "policy_mode"):
                assert scope.constraints("plan")[key] == args[key]
                assert key not in scope.constraints("forecast")
        active = ScopeBinding(**metas[1].scope_summary)
        state = SessionState(session_id=reg.session_id, turn=1, active_scope=active,
                             required=["plan"], **reg.binding)
        refresh(state, metas)
        assert [r.artifact_id for r in state.artifact_ledger if r.deliverable] == [metas[1].artifact_id]
        gate = CompletionGate(store)
        claim = dict(answer="已核对", deliverables=["plan"], artifact_ids=[metas[1].artifact_id])
        assert gate.evaluate(json.dumps(claim | {"target_good_rate": 86}), state)[-1] is None
        assert gate.evaluate(json.dumps(claim | {"target_good_rate": 82}), state)[-1] == "missing_artifact"
        for i, parameter, changed in [(1, "target_good_rate", ["target_good_rate"]),
                                      (2, "budget_yuan", ["budget_yuan", "target_pqi"]),
                                      (3, "annual_budget_yuan", ["annual_budget_yuan"])]:
            comp, _ = reg._compare([metas[0].artifact_id, metas[i].artifact_id], parameter)
            item, = comp.rows
            assert item["changed_constraints"] == changed
            assert bool(item["sensitivity"]) is (len(changed) == 1)
        with pytest.raises(ValueError, match="stale_version_conflict"):
            reg.validate_subagent_source(metas[0], active)


def test_weibull_template_review_discovery_and_delivery(tmp_path):
    from pavement_knowledge.agent_v6.schemas import SessionState
    from pavement_knowledge.agent_v6.status_bar import refresh
    from pavement_knowledge.agent_v6.guardrails import CompletionGate
    for selected in (False, True):
        schema = next(t["inputSchema"] for t in export_mcp_tools(flags() if selected else None)
                      if t["name"] == "delegate_subagent")
        decay = schema["$defs"]["Delivery"]["properties"]["decay_model"]["anyOf"][0]["enum"]
        assert ("weibull_template" in decay) is selected
    reg = ToolRegistry(bound(regional(tmp_path)), ArtifactStore(tmp_path / "state"), "weibull")
    with reg.jobs:
        result = reg.call(TOOL, dict(library_years=3, decay_model="weibull_template"))
        meta = reg._meta(result.artifact_id)
        active = ScopeBinding(**meta.scope_summary)
        state = SessionState(session_id="weibull", turn=1, active_scope=active, required=["plan"], **reg.binding)
        refresh(state, [meta])
        delivery = Delivery(answer="方案已核对", deliverables=["plan"], artifact_ids=[meta.artifact_id],
                            horizon_years=3, decay_model="weibull_template")
        assert CompletionGate(reg.store).evaluate(delivery.model_dump_json(), state)[-1] is None
        review = reg.call("delegate_subagent", dict(role="delivery_reviewer", goal="检查衰减模型",
                          candidate_delivery=delivery.model_dump(exclude_none=True)), scope=active)
        assert review.ok, review.error



@pytest.mark.parametrize("h", [1, 8, 30])
def test_full_wire_budget_includes_status_and_recomputes_cursor(tmp_path, h):
    from pavement_knowledge.agent_v6.schemas import SessionState, ToolReceipt

    manager = regional(tmp_path, pcis=range(55, 95, 4))
    registry = ToolRegistry(bound(manager), ArtifactStore(tmp_path / "state"), "limits")
    context = ContextManager(flags=registry.flags)
    with registry.jobs:
        generated = registry.call(TOOL, dict(library_years=h, policy_mode="gradient_remediation"))
        assert generated.ok and generated.pagination.total_rows == 20
        state = SessionState(session_id="limits", turn=2, **registry.binding,
                             active_scope=ScopeBinding(**registry._meta(generated.artifact_id).scope_summary))
        seen = []
        page = generated
        while page is not None:
            before = page.model_dump_json()
            wire, = context.observations([("call_plan", page)], state, private=True)
            assert page.model_dump_json() == before
            assert "\n<agent_status>" in wire["content"] and len(wire["content"].encode()) <= 2500
            _check_egress([wire])
            assert not _unsafe_message(wire, ())
            data, _ = json.JSONDecoder().raw_decode(wire["content"])
            public = ToolReceipt.model_validate(data)
            assert public == sanitize_receipt_for_egress(public)
            assert public.preview and public.pagination.offset == len(seen)
            seen.extend(p["artifact_row_index"] for p in public.preview)
            assert len(seen) <= 20
            next_args = public.pagination.next_args
            if next_args is None:
                break
            assert next_args["offset"] == len(seen)
            page = registry.call("inspect_artifact", next_args)
        assert seen == list(range(20))
        forged = {**wire, "content": wire["content"] + " " * (2501 - len(wire["content"].encode()))}
        assert _unsafe_message(forged, ())
        with pytest.raises(InferenceError):
            _check_egress([forged])


def test_effective_annual_constraints_from_project_and_scope(tmp_path):
    # A recurring cap must be declared as such, independent of the one-year project allowance.
    manager = regional(tmp_path, parameters={"budget_yuan": 75000,
                                             "planning": {"target_percent": 81, "annual_yuan": [75000] * 5}})
    registry = ToolRegistry(bound(manager), ArtifactStore(tmp_path / "state"), "effective")
    with registry.jobs:
        result = registry.call(TOOL, {"library_years": 3})
        meta = registry._meta(result.artifact_id)
        assert meta.scope_summary["annual_budget_yuan"] == 75000
        assert meta.scope_summary["target_good_rate"] == 81
        assert meta.scope_summary["policy_mode"] == "unified_milp"
        scope = ScopeBinding(horizon_years=3, annual_budget_yuan=30000, target_good_rate=85,
                             target_pqi=80, policy_mode="gradient_remediation")
        trial = registry.call(TOOL, {}, scope=scope)
        effective = registry._meta(trial.artifact_id)
        for k in ("annual_budget_yuan", "target_good_rate", "target_pqi", "policy_mode"):
            assert effective.scope_summary[k] == effective.key_metrics[k] == getattr(scope, k)
        assert effective.key_metrics["effective_budget_yuan"] == 90000
        follow_up = registry.call(TOOL, {}, scope=scope.merge(strategy="performance"))
        assert registry._meta(follow_up.artifact_id).scope_summary["policy_mode"] == "gradient_remediation"


@pytest.mark.parametrize(("prompt", "expected"), [
    ("只为G101做三年养护规划", {"scope": {"route": "G101"}}),
    ("以2024年为基期，只为 S202 做3年养护规划", {"scope": {"route": "S202", "as_of_year": 2024}}),
    ("基准年为2024年，生成三年方案", {"scope": {"as_of_year": 2024}}),
    ("三年养护规划，每年不超过15万元", {"annual_budget_yuan": 150000}),
    ("三年养护规划，每年预算不超过15万元", {"annual_budget_yuan": 150000}),
    ("三年养护规划，年度经费控制在15万元以内，总预算40万元", {"annual_budget_yuan": 150000, "budget_yuan": 400000}),
    ("三年预算不超过15万元的养护规划", {"budget_yuan": 150000}),
    ("三年养护规划，年度预算上限为0元", {"annual_budget_yuan": 0}),
    ("只为g 101做三年规划，每年不超过150000", {"scope": {"route": "G101"}, "annual_budget_yuan": 150000}),
    ("三年规划，预算2000", {"budget_yuan": 2000}),
    ("三年规划，预算15万元/年", {"annual_budget_yuan": 150000}),
    ("以2024年为基期，只为国道101做三年规划", {"scope": {"as_of_year": 2024, "route": "G101"}}),
    ("三年逐年治差总预算45万元", {"budget_yuan": 450000}),
    ("三 年预算不超过15万元", {"budget_yuan": 150000}),
])
def test_explicit_offline_route_origin_and_budget_cadence(prompt, expected):
    from pavement_knowledge.agent_v6.server_v6 import _route_workbench
    args = _route_workbench(prompt)
    assert args["library_years"] == 3
    assert {k: v for k, v in args.items() if k in ("scope", "budget_yuan", "annual_budget_yuan")} == expected


def test_offline_commission_actually_filters_rows_and_honors_origin(tmp_path):
    regional(tmp_path)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, decision_version="v4_1", forecast_version="v3_4")["session_id"]
        plan = plan_turn(client, sid, "以2024年为基期，只为G101做三年养护规划，每年预算不超过15万元")
        m = plan["metrics"]
        assert m["as_of_year"] == 2024 and m["years"] == [2025, 2026, 2027]
        assert m["effective_budget_yuan"] == 450000 and m["annual_budget_yuan"] == 150000
        assert all(y["cap_yuan"] == 150000 for y in m["yearly_panel"])
        assert plan["l2_rows"] == 6 and {r["route_id"] for r in plan["l2_preview"]} == {"G101"}
        assert plan["l2_preview"][0]["baseline_pci"] == 56
        active = ok(client.get(f"{BASE}/{sid}"))["state"]["active_scope"]
        assert active["route"] == "G101" and active["as_of_year"] == 2024
        assert active["annual_budget_yuan"] == 150000
        next_plan = plan_turn(client, sid, "以2025年为基期，只为S202做三年养护规划，每年不超过10万元")
        assert next_plan["metrics"]["effective_budget_yuan"] == 300000
        assert {r["route_id"] for r in next_plan["l2_preview"]} == {"S202"}


def test_ambiguous_offline_commissions_require_confirmation_before_any_turn(tmp_path):
    regional(tmp_path)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, decision_version="v4_1")["session_id"]
        for text, key in [
            ("请以2023年或2024年为基期做三年养护规划", "基期"),
            ("去年为基期做三年养护规划", "基期"), ("2021年为基期做三年养护规划", "基期"),
            ("只为G101和S202做三年养护规划", "路线"), ("只为G999做三年养护规划", "路线"),
            ("只为某条路线做三年养护规划", "路线"),
            ("三年养护规划，每年或总预算15万元", "预算"),
            ("三年养护规划，15万元是年度还是总预算", "预算"),
            ("只为GXX做三年养护规划", "路线"),
            ("给路线 GXX 做三年养护规划", "路线"),
            ("对广云高速做三年养护规划", "路线"),
            ("以2023或2024年为基期做三年养护规划", "基期"),
            ("三年养护规划，按MQI目标反演", "MQI"),
        ]:
            response = client.post(f"{BASE}/{sid}/chat", json={"message": text})
            assert response.status_code == 422 and key in response.text, (text, response.text[:100])
        assert ok(client.get(f"{BASE}/{sid}"))["turns"] == []
        seed = create(client, project=ROAD, decision_version="v4_1")["session_id"]
        ambiguous = client.post(f"{BASE}/{seed}/chat", json={"message": "只为S14做三年养护规划"})
        assert ambiguous.status_code == 422 and "路线" in ambiguous.text
        assert ok(client.get(f"{BASE}/{seed}"))["turns"] == []


def test_template_dom_displays_review_gaps_budget_states_and_mqi():
    run_panel(r"""
        const yearly_panel = [null,"infeasible",0,32345].map((value,i) => ({
          year:2026+i,metric:"MQI",mean_mqi:89.5,target_mean_mqi:91,mean_lo:75,mean_hi:90,
          additional_budget_needed_yuan:value, kpi_status:"undetermined"
        }));
        const units = [
          {route_id:"G101",safety_recheck:true,l2_verified:false,l2_missing:["rut_depth_mm","<img>现场复核"]},
          {route_id:"G102",safety_recheck:false,l2_verified:true,l2_missing:[]},
          {route_id:"G103",safety_recheck:false,l2_verified:false,l2_missing:[]},
          {route_id:"G104",l2_verified:false,l2_missing:["pssi","untreated_severe_crack_or_pothole",
              "untreated_heavy_deformation"]}
        ].map(r=>({...r,yearly:yearly_panel,scheduled_year:2026}));
        const receipt={artifact_id:"a",artifact_kind:"plan",metrics:{decision_version:"regional_library",metric:"MQI",
            horizon_years:4,yearly_panel,admin_summary:{rows:[]}},l2_rows:4,l2_preview:units};
        renderPanel(root,"plan_compare",{session:{session_id:"s",project_id:"p"},panels:["plan_compare"],
            turns:[{turn:1,receipts:[receipt]}]}, {});
        const board = root.all().find(n=>n.tag==="table" && n.text().includes("资金缺口"));
        const details = root.all().find(n=>n.tag==="table" && n.text().includes("期末等级"));
        for (const word of ["未反演","不可达","3.2345","平均 MQI","目标 MQI","MQI 上下界","89.5","91"])
          assert.ok(board.text().includes(word), word);
        assert.ok(!board.text().includes("平均 PQI"));
        for (const word of ["安全复核","需复核","项目级核验","待补项","车辙深度","<img>现场复核","已核验","待核验"])
          assert.ok(details.text().includes(word),word);
        for (const label of ["路面结构强度","重度裂缝或坑槽","重度变形"])
          assert.ok(details.text().includes(label),label);
        assert.ok(!/rut_depth_mm|untreated_|pssi/.test(details.text()));
        assert.ok(!root.all().some(n=>n.tag==="img"));
        const header=board.all().filter(n=>n.tag==="th").findIndex(n=>n.text().includes("资金缺口"));
        const tr=board.all().filter(n=>n.tag==="tr");
        assert.equal(Number(tr[3].all().filter(n=>n.tag==="td")[header].text()),0);
    """)



def test_real_projected_receipt_matches_local_evidence_and_rejects_changed_targets(tmp_path):
    store = ArtifactStore(tmp_path / "state")
    registry = ToolRegistry(bound(regional(tmp_path)), store, "replay")
    with registry.jobs:
        result = registry.call(TOOL, dict(library_years=8, target_good_rate=86, target_pqi=80,
                                          annual_budget_yuan=150000, policy_mode="gradient_remediation"))
        assert result.ok and len(result.metrics["yearly_panel"]) < 8
        turn = dict(state=dict(turn=1, step=2, **registry.binding), receipts=[result.model_dump(mode="json")])
        ctx = VerificationContext(store, dict(session_id="replay", turns=[turn], wire=[]), {}, tmp_path, {}, {1: {}})
        verifier = ArtifactEvidenceVerifier()
        assert not verifier.verify(ctx)
        turn["receipts"][0]["metrics"]["target_good_rate"] = 90
        assert verifier.verify(ctx)
        turn["receipts"][0]["metrics"] = result.model_dump(mode="json")["metrics"]
        turn["receipts"][0]["metrics"]["yearly_panel"][-1]["spend_yuan"] += 1
        assert verifier.verify(ctx)


@pytest.mark.parametrize("forecast", ["v3_1", "v3_3", "v3_4"])
def test_direct_template_adapter_preserves_explicit_forecast(tmp_path, forecast):
    registry = ToolRegistry(bound(regional(tmp_path), forecast=forecast), ArtifactStore(tmp_path / "state"), "versions")
    with registry.jobs:
        version = registry._subagent_binding(ScopeBinding())
        assert registry.flags.default_forecast_version == version.forecast_version == forecast
        assert registry.flags.default_decision_version == version.decision_version == "v4_1"
        assert version.enable_template_decision_v4_1
        assert bool(version.enable_universal_forecast_v3_4) is (forecast == "v3_4")
        assert version.pin_forecast_version is (forecast == "v3_3")



def _single_survey(tmp_path, *, material="沥青", length=1000, pci=50, rqi=85, safety=False):
    manager = UnifiedProjectManager(tmp_path / "projects")
    path = tmp_path / "survey.csv"
    row = dict(路线编码="G101", 单元编号="A0-3", 方向="上行", 车道="1", 起点桩号=0, 终点桩号=length,
               技术等级="二级公路", 路面类型=material, 结构类别="路基", 检测年份=2025, PCI=pci, RQI=rqi,
               安全复核="是" if safety else "否")
    pd.DataFrame([row]).to_csv(path, index=False)
    data_onboarding.confirm_and_ingest(REGION, path, data_onboarding.propose_schema_mapping(path),
                                        projects_root=manager.projects_root)
    return manager


def test_subagent_screening_strips_nested_package_identifiers(tmp_path):
    from pavement_knowledge.agent_v6.transport import OfflineMockTransport
    from pavement_knowledge.agent_v6.subagents import _without_spatial_selectors

    reg = ToolRegistry(bound(_single_survey(tmp_path, pci=88, rqi=89)), ArtifactStore(tmp_path / "state"), "voi")
    observed = []

    def script(messages, tools):
        observed.extend(messages)
        if messages[-1]["role"] != "tool":
            args = dict(treatment_id="TRT_MICRO_SURFACING", voi_budget_yuan=500000)
            return {"content": None, "tool_calls": [dict(id="screen", type="function",
                function=dict(name="screen_treatments_and_voi", arguments=json.dumps(args)))]}
        source = json.loads(messages[-1]["content"])["artifact_id"]
        return {"content": json.dumps({"evidence_artifact_ids": [source]})}

    with reg.jobs:
        reg.subagents.transport_factory = lambda _: OfflineMockTransport(script, private=True)
        result = reg.call("delegate_subagent", dict(role="normative_case_analyst", goal="核查补测方案",
                          constraints={"checks": ["screening"]}), scope=ScopeBinding(segment_id="A0-3", as_of_year=2025))
        assert result.ok, result.error
        wire, = [m for m in observed if m["role"] == "tool"]
        view = json.loads(wire["content"])
        local, = reg.store.read("voi", view["artifact_id"])
        assert local["selected_packages"][0]["segment_id"] == "A0-3"
        assert view["preview"][0]["selected_packages"][0]["package_id"]
        assert view["metrics"]["spent_yuan"] > 0
        log, = (tmp_path / "state/subagents").glob("*/messages.jsonl")
        assert "A0-3" not in json.dumps(observed) + log.read_text()
        terms = dict(package="FWD", objective=2, cost_yuan=100)
        assert _without_spatial_selectors({"items": [[dict(terms, section="甲", segment_id="A0-3")]]}) == {
            "items": [[terms]]}


def test_repeated_pqi_preserves_zero_ceiling_and_targets(tmp_path):
    reg = ToolRegistry(bound(_single_survey(tmp_path)), ArtifactStore(tmp_path / "state"), "repeat")
    controls = dict(annual_budget_yuan=0, target_good_rate=93, policy_mode="gradient_remediation")
    with reg.jobs:
        first = reg.call(TOOL, dict(library_years=3, **controls))
        previous = ScopeBinding(**reg._meta(first.artifact_id).scope_summary)
        follow = reg.call(TOOL, {"scope": {"metric": "PQI"}}, scope=previous, turn=2)
        assert follow.ok and follow.metrics["spend_yuan"] == 0
        assert reg._meta(follow.artifact_id).scope_digest == previous.digest
        assert controls.items() <= previous.summary().items()
        for metric in ("PCI", "MQI"):
            changed = previous.merge(metric=metric)
            assert changed.strategy is changed.budget_yuan is changed.annual_budget_yuan is None
            assert changed.target_good_rate is changed.policy_mode is None


def test_unfunded_safety_demand_is_public_and_bounded(tmp_path):
    from pavement_knowledge.agent_v6.schemas import SessionState
    manager = _single_survey(tmp_path, pci=99, rqi=99, safety=True)
    reg = ToolRegistry(bound(manager), ArtifactStore(tmp_path / "state"), "safety")
    with reg.jobs:
        result = reg.call(TOOL, dict(policy_mode="unified_milp", library_years=1, budget_yuan=0))
        row, = reg.store.read("safety", result.artifact_id)
        assert (row["status"], row["category"], row["demand_year"]) == ("储备", "安全专项复核", 2026)
        assert row["yearly"][0]["action_name"] == "未获资金安排"
        state = SessionState(session_id="safety", turn=1, **reg.binding)
        wire, = ContextManager(flags=reg.flags).observations([("plan", result)], state, private=True)
        _check_egress([wire])
        assert len(wire["content"].encode()) <= 2500 and "<agent_status>" in wire["content"]
        m = json.JSONDecoder().raw_decode(wire["content"])[0]["metrics"]
        assert m["demand_count"] == m["unmet_safety_recheck_count"] == 1 and m["monitored_count"] == 0


@pytest.mark.parametrize("material,surface,amount", [
    ("沥青砼", "asphalt", 320000), ("非沥青路面", "unknown", 0), ("沥青/水泥待核", "unknown", 0),
    ("水泥砼", "cement", 0),
])
def test_recover_only_verified_onboarding_aliases(tmp_path, material, surface, amount):
    manager = _single_survey(tmp_path, material=material, length=500)
    source = manager.project_dir(REGION) / "import_issues.jsonl"
    original = source.read_bytes()
    assert material in original.decode() and manager.units(REGION).pavement_type.isna().all()
    plan = bound(manager).execute(TOOL, dict(library_years=1, policy_mode="unified_milp"), {})
    row, = plan.rows
    assert row["pavement_type"] == surface and plan.metrics["spend_yuan"] == amount
    assert source.read_bytes() == original and manager.units(REGION).pavement_type.isna().all()


def test_pavement_audit_requires_unique_same_year_source(tmp_path):
    from pavement_knowledge.agent_v6.decision_template import restore_pavement_aliases
    frame = pd.DataFrame([dict(segment_id="A", as_of_year=y, source_file="a", source_sheet="s",
                               source_row=2, pavement_type=None) for y in (2024, 2025)])
    issue = dict(field="pavement_type", reason="unknown_category", source_locator="a#sheet=s!R2",
                 as_of_year=2025, original_value="沥青砼")
    path = tmp_path / "audit.json"
    path.write_text(json.dumps([issue]))
    recovered = restore_pavement_aliases(frame, tmp_path)
    assert pd.isna(recovered.pavement_type.iloc[0]) and recovered.pavement_type.iloc[1] == "asphalt"
    path.write_text(json.dumps([issue, dict(issue, original_value="水泥砼")]))
    assert restore_pavement_aliases(frame, tmp_path).pavement_type.isna().all()


def test_named_route_requires_one_project_match(tmp_path):
    from pavement_knowledge.agent_v6.server_v6 import _PlanConfirmation, _route_workbench
    manager = UnifiedProjectManager(tmp_path / "projects")
    meta = manager.get_project(ROAD)
    for routes in (meta.route_ids, manager.imported_names(meta)[0]):
        for name, rid in [("广云高速", "G80_GUANGYUN"), ("新阳东高速", "S14_XINYANG_EAST")]:
            args = _route_workbench(name + "三年养护规划，总预算15万元", route_ids=routes)
            assert args["scope"] == {"route": rid} and args["budget_yuan"] == 150000
        for name in ("云罗高速", "未知高速", "XX国道", "XX省道"):
            with pytest.raises(_PlanConfirmation, match="路线"):
                _route_workbench(name + "三年养护规划", route_ids=routes)
    project = [("road-A", "G101", "北岸国道"), ("road-B", "S202", "南岸省道")]
    assert _route_workbench("给北岸国道做三年规划", route_ids=project)["scope"]["route"] == "road-A"
    with pytest.raises(_PlanConfirmation, match="路线"):
        _route_workbench("G101和未知省道三年规划", route_ids=project)


@pytest.mark.parametrize("span", ["2023或2024", "2023-2024年", "2023年至2024年", "2023/2024", "2023～2024",
                                   "2023、2024", "2023—2024", "2023或者2024", "2023年和2024年"])
def test_base_year_range_never_selects_one_endpoint(span):
    from pavement_knowledge.agent_v6.server_v6 import _PlanConfirmation, _route_workbench
    with pytest.raises(_PlanConfirmation, match="基期"):
        _route_workbench(f"三年养护规划，基期选{span}")
    with pytest.raises(_PlanConfirmation, match="基期"):
        _route_workbench(f"以{span}为基期做三年养护规划")


@pytest.mark.parametrize("amount", ["15万元或20万元", "10至15万元", "15或20万元", "10-15万", "15万/20万",
                                    "十到十五万元", "十五万元还是二十万元", "10~15万元", "10—15万元"])
def test_budget_range_never_becomes_two_ceilings(amount):
    from pavement_knowledge.agent_v6.server_v6 import _PlanConfirmation, _route_workbench
    with pytest.raises(_PlanConfirmation, match="预算"):
        _route_workbench("三年养护规划，每年预算" + amount)


@pytest.mark.parametrize("amount,yuan", [("十五万元", 150000), ("两百万元", 2000000), ("三千五百万元", 35000000),
                                         ("一点五亿元", 150000000), ("五十万", 500000), ("零元", 0)])
def test_chinese_budget_is_never_unbounded(amount, yuan):
    from pavement_knowledge.agent_v6.server_v6 import _route_workbench
    result = _route_workbench("三年养护规划，每年预算" + amount)
    assert result["annual_budget_yuan"] == yuan and "budget_yuan" not in result


@pytest.mark.parametrize("phrase", ["预算若干万元", "经费十几万", "投资待定", "资金上限未知", "投入三五十万元",
                                    "额度不超过N万元", "预算一百来万", "预算为待确认"])
def test_unparsed_budget_requires_confirmation(phrase):
    from pavement_knowledge.agent_v6.server_v6 import _PlanConfirmation, _route_workbench
    with pytest.raises(_PlanConfirmation, match="预算"):
        _route_workbench("三年养护规划，" + phrase)


def test_revoked_zero_annual_ceiling_does_not_survive_new_total(tmp_path):
    _single_survey(tmp_path)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        sid = create(client, decision_version="v4_1")["session_id"]
        first = plan_turn(client, sid, "三年规划，每年预算0元")
        assert first["metrics"]["effective_budget_yuan"] == 0
        second = plan_turn(client, sid, "三年规划，改为总预算30万元，不设年度上限")
        m = second["metrics"]
        assert m["effective_budget_yuan"] == 300000 and m["annual_budget_yuan"] is None
        assert m["spend_yuan"] == 293250 and m["scheduled_units"] == 1
        third = plan_turn(client, sid, "三年规划，改为每年预算十五万元，取消总预算上限")
        assert third["metrics"]["effective_budget_yuan"] == 450000


def test_budget_null_is_distinct_from_omission():
    from pavement_knowledge.agent_v6.decision_template import planning_inputs
    from pavement_knowledge.agent_v6.server_v6 import _route_workbench
    prior = ScopeBinding(metric="PQI", horizon_years=3, annual_budget_yuan=0, budget_yuan=0)
    assert prior.merge(annual_budget_yuan=None).budget_yuan is None
    for phrase in ("不设年度上限", "取消年度上限", "无年度上限", "不限年度上限", "不限年度", "改为总预算30万元"):
        parsed = _route_workbench("三年规划，" + phrase)
        assert parsed["annual_budget_yuan"] is None
    for phrase in ("不设预算", "无预算上限", "不限预算"):
        parsed = _route_workbench("三年规划，" + phrase)
        assert parsed["annual_budget_yuan"] is parsed["budget_yuan"] is None
    for args, expected in [({}, 0), (dict(annual_budget_yuan=None, budget_yuan=300000), 300000),
                           (dict(budget_yuan=None, annual_budget_yuan=150000), 450000)]:
        assert planning_inputs(args, prior.summary(), 2025, 3, None)[1].total_budget_yuan == expected
