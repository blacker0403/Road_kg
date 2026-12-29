"""T34–T38. Disposable projects only. The optional Yunluo source is filtered at the parquet scan."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from copy import deepcopy
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from pavement_knowledge.agent_v5 import data_onboarding
from pavement_knowledge.agent_v6 import decision_template, rolling_library
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.forecast_view import select_forecast
from pavement_knowledge.agent_v6.schemas import ScopeBinding
from pavement_knowledge.agent_v6.server_v6 import create_agent_v6_app
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.unified_project import (
    UnifiedProjectManager,
    v36_request,
)
from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner
from pavement_knowledge.decision_v4_1.template_exporter import export_template_xlsx
from pavement_knowledge.prediction_v3_6 import api
from pavement_knowledge.prediction_v3_6.profile import build_vintage
from tests.agent_v6.test_phase1_workbench import save_request
from tests.agent_v6.test_server_v6 import (
    API,
    BASE,
    PROJECTS,
    UI,
    chat,
    ok,
    receipt_of,
    run_panel,
)
from tests.prediction_v3_4.test_v3_4_v6_integration import assert_public

FORECAST = "run_performance_forecast"
PLAN = "generate_maintenance_plan"
PROJECT = "handover"
BUDGET = {"library_years": 2, "policy_mode": "unified_milp", "total_budget_yuan": 5000000}


def _project(root, *, cycles=2, n=72, jumps=False):
    manager = UnifiedProjectManager(root / "projects")
    path = root / "private-survey.csv"
    rows = [
        "路线编码,单元编号,方向,车道,起点桩号,终点桩号,路面类型,检测年份,PCI,RQI,RDI,PBI,SRI,PQI,技术等级,养护记录"
    ]
    for t in range(cycles + 1):
        for i in range(n):
            x = 78 + i % 9 - t * (1 + i % 5 * 0.21)
            if jumps and t == 2 and i % 3 == 0:
                x += 6
            note = "2021年微表处" if i == 1 and t == 1 else ""
            rows.append(
                f"G80,U{i},上行,1,{100 * i},{100 * i + 100},沥青,{2020 + t},{x},85,81,90,90,{x + 4},高速公路,{note}"
            )
    path.write_text("\n".join(rows), encoding="utf-8")
    data_onboarding.confirm_and_ingest(
        PROJECT,
        path,
        data_onboarding.propose_schema_mapping(path),
        projects_root=manager.projects_root,
        purpose="portfolio",
    )
    return manager


def _adapter(manager):
    return DomainAdapter("workspace", manager, PROJECT, forecast_version="v3_6", decision_version="v4_1")


def _app(root):
    return create_agent_v6_app(root / "state", projects_root=root / "projects", default_mode="offline")


def _authorize(c):
    health = ok(c.get(API + "/health"))
    assert health["ui_defaults"] == {"forecast_version": "v3_4", "decision_version": "v4_1"}
    c.headers.update({"Origin": "http://testserver", "X-V6-Host-Token": health["host_token"]})


def _session(c, version):
    return ok(
        c.post(
            BASE,
            json={
                "project_id": PROJECT,
                "forecast_version": version,
                "decision_version": "v4_1",
                "mode": "offline",
            },
        )
    )["session_id"]


@pytest.fixture
def isolated(monkeypatch):
    # No production donor, cache, call ledger or session is needed for a synthetic workspace.
    from pavement_knowledge.agent_v6 import unified_project
    from pavement_knowledge.agent_v6.transport import IntranetQwenTransport

    monkeypatch.setattr(IntranetQwenTransport, "complete", lambda *a, **kw: pytest.fail("network call"))
    monkeypatch.setattr(unified_project, "mounted_database", lambda: Path("/unmounted/reference.duckdb"))
    monkeypatch.setattr(unified_project.WorkspaceManager, "available_default", lambda self: None)


def test_t34_default_legacy_reload_and_check_migration(tmp_path, isolated, monkeypatch):
    from pavement_knowledge.prediction_v3_5 import CFG

    monkeypatch.setitem(CFG, "seeds", [42])
    monkeypatch.setitem(CFG, "epochs", 2)
    _project(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    path = state / "workbench_sessions.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE workbench_sessions(session_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
          title TEXT NOT NULL, mode TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          stack_profile TEXT NOT NULL, forecast_version TEXT CHECK(forecast_version IN ('v3_1','v3_3','v3_4','v3_5')),
          decision_version TEXT)""")
        db.execute("CREATE INDEX project_selector ON workbench_sessions(project_id)")
        db.execute(
            "INSERT INTO workbench_sessions VALUES ('old','sandbox','旧记录','offline','1','1','legacy','v3_5',NULL)"
        )
    with TestClient(_app(tmp_path)) as c:
        _authorize(c)
        sessions = {v: _session(c, v) for v in ("v3_4", "v3_5", "v3_6")}
    with TestClient(_app(tmp_path)) as c:
        _authorize(c)
        for version, sid in sessions.items():
            assert ok(c.get(f"{BASE}/{sid}"))["state"]["forecast_version"] == version
            f = receipt_of(chat(c, sid, "做一年 PCI 预测")["turn"], "forecast")
            assert f["metrics"]["forecast_release_version"] == version
            assert f["metrics"]["forecastable_segments"] == 72
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT forecast_version FROM workbench_sessions WHERE session_id='old'").fetchone() == (
            "v3_5",
        )
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='project_selector'").fetchone()
    html = (UI / "index.html").read_text().split('id="forecast-version"', 1)[1].split("</select>", 1)[0]
    assert 'value="v3_4" selected' in html and 'value="v3_6">' in html


def _forbid_old_models(monkeypatch):
    from pavement_knowledge.prediction_v3_4 import model_cache, planning_v1
    from pavement_knowledge.prediction_v3_5 import model_cache as triad

    def forbidden(*args, **kwargs):
        pytest.fail("legacy model read or fit in a v3.6 tool")

    for owner, name in (
        (model_cache, "load_cached_forecast"),
        (triad, "load_cached_forecast"),
        (planning_v1, "review_pair"),
        (DomainAdapter, "_v34_curves"),
        (DomainAdapter, "_v35_curves"),
    ):
        monkeypatch.setattr(owner, name, forbidden)


def _capture(monkeypatch):
    nodes = {}
    build = planner.build_natural_paths

    def traced(unit, *args, **kwargs):
        nodes[unit.segment_id] = build(unit, *args, **kwargs)
        return nodes[unit.segment_id]

    monkeypatch.setattr(planner, "build_natural_paths", traced)
    return nodes


def _check_nodes(result, handover, nodes):
    paths = api.natural_paths_for_planning(result)
    assert set(handover) == set(nodes) == set(paths.segment_id)
    maximum = 0.0
    for key in ("pci", "rqi", "rdi", "sri", "pbi"):
        for p in paths.itertuples():
            i = p.horizon - 1
            for source in (handover, nodes):
                target = source[p.segment_id][key]
                assert len(target) == result.audit.horizon
                expected = getattr(p, key + "_q50")
                if pd.isna(expected):
                    assert target[i] is None
                else:
                    maximum = max(maximum, abs(target[i] - expected))
    print(f"T35 roster={len(nodes)} nodes={len(paths)} components=5 max_abs_diff={maximum:.12g}")
    assert maximum <= 1e-8


def test_t35_shared_result_and_solver_nodes(tmp_path, isolated, monkeypatch):
    _forbid_old_models(monkeypatch)
    manager = _project(tmp_path)
    a = _adapter(manager)
    historical = a.execute("inspect_project_inventory", {}, {"as_of_year": 2020})
    assert historical.metrics["forecast_readiness"]["years_available"] == 1
    panel = manager.units(PROJECT, history=True)
    req = v36_request(manager, a.meta, 2022, 2)
    vintage = build_vintage(req.panel, 2022)
    assert len(vintage.origin_roster) == 72
    assert len(vintage.pairs) == 144 and vintage.pairs.natural_weight.sum() == 142
    models = []
    run = api.run_unified_forecast

    def spy(request):
        models.append(run(request))
        return models[-1]

    monkeypatch.setattr(api, "run_unified_forecast", spy)
    forecast = a.execute(FORECAST, {"horizon_years": 2}, {"metric": "PCI"})
    _, request = decision_template.planning_inputs(BUDGET, {}, 2022, 2, a.meta.parameters)
    paths, model = decision_template.regional_paths(a, panel, request)
    nodes = _capture(monkeypatch)
    plan = a.execute(PLAN, BUDGET, {})
    assert len(models) == 1
    assert plan.metrics["model"] == "rolling_unified_v4_1"
    assert model == plan.metrics["forecast_model"] == "TwoStage(B4-H)"
    assert forecast.metrics["forecast_input_digest"] == plan.metrics["forecast_input_digest"]
    assert request.forecast_evidence == rolling_library.forecast_binding(plan.metrics)
    _check_nodes(models[0], paths, nodes)
    assert len(forecast.rows) == len(plan.rows) == 72
    assert all("pqi_reconciliation_gap" in y for r in plan.rows for y in r["yearly"])


def test_t35_no_history_persistence_and_cold_donors(tmp_path, isolated, panel, monkeypatch):
    from pavement_knowledge.agent_v6 import unified_project
    from pavement_knowledge.prediction_v3_5 import panel_builder

    _forbid_old_models(monkeypatch)
    m = _project(tmp_path, cycles=0, n=8)
    a = _adapter(m)
    result = a.execute(PLAN, BUDGET, {})
    assert result.metrics["forecast_model"] == "B1_persistence"
    assert len(result.rows) == 8
    assert all(r["yearly"][0]["natural_pci"] == r["yearly"][1]["natural_pci"] for r in result.rows)
    sample = panel(240, cycles=2, routes=4, blocks=24, offset=800)
    sample["evaluation_year"] -= 2
    monkeypatch.setattr(unified_project, "mounted_database", lambda: tmp_path / "private-survey.csv")
    monkeypatch.setitem(unified_project.MOUNT, "h1", tmp_path / "private-survey.csv")
    monkeypatch.setattr(panel_builder, "build_duckdb_asphalt_panel", lambda *args, **kw: sample)
    transferred = a.execute(PLAN, dict(BUDGET, library_years=1), {})
    assert transferred.metrics["forecast_model"] == "CrossRoute_B4-H"
    assert transferred.metrics["forecast_calibration_mode"] == "donor_loro_cross_year"
    assert transferred.metrics["forecast_support_counts"]["donor_routes"] == 4
    assert not (m.project_dir(PROJECT) / "models").exists()


def test_t36_strict_and_minimum_use_same_natural_basis(tmp_path, isolated, monkeypatch):
    _forbid_old_models(monkeypatch)
    a = _adapter(_project(tmp_path))
    args = {
        "library_years": 2,
        "policy_mode": "target_inversion",
        "assessment_rule": "gt_gt",
        "rate_cutoff": 80,
        "target_good_rate": 70,
    }
    regular = a.execute(PLAN, BUDGET, {})
    evidence = rolling_library.forecast_binding(regular.metrics)
    for funding in ("minimum", "capped"):
        trial = a.execute(
            PLAN,
            dict(args, funding_basis=funding, **({"total_budget_yuan": 5000000} if funding == "capped" else {})),
            {},
        )
        assert rolling_library.forecast_binding(trial.metrics) == evidence
        strict = trial.metrics["template_metadata"]["assessment"]["forecast"]
        assert strict["input_digest"] == evidence["input_digest"] and strict["matched_m"] > 0
        broken = deepcopy(trial.metrics)
        broken["template_metadata"]["assessment"]["forecast"]["input_digest"] = "1" * 64
        with pytest.raises(ValueError, match="绑定"):
            rolling_library.forecast_binding(broken)
        for rows in (trial.rows, regular.rows):
            assert len(rows) == 72

        def natural(rows):
            return {r["segment_id"]: [(p["natural_pci"], p["natural_pqi"]) for p in r["yearly"]] for r in rows}

        assert natural(trial.rows) == natural(regular.rows)
    assert not (a.manager.project_dir(PROJECT) / "models").exists()


def test_t35_yunluo_sealed_planning_handover(tmp_path, isolated, monkeypatch):
    """Use the measurement parquet only, never the live project manager or its caches."""
    _forbid_old_models(monkeypatch)
    root = Path(os.environ.get("ROAD_KG_ROOT", Path(sys.prefix).parent))
    source = root / "databases/agent_v5/projects/p_3f07269c49ac4049b5a6a28d98f273b7/panel.parquet"
    if not source.is_file():
        pytest.skip("sealed Yunluo measurement panel unavailable")
    fields = [
        "route_id",
        "segment_id",
        "direction_code",
        "lane_code",
        "start_m",
        "end_m",
        "pavement_type",
        "as_of_year",
        "service_age_years",
        "maintenance_records",
        "pci_standard_t",
        "rqi_t",
        "rdi_t",
        "pbi_t",
        "sri_t",
        "pqi_t",
        "structure_category",
    ]
    raw = pd.read_parquet(source, columns=fields, filters=[("as_of_year", ">=", 2020), ("as_of_year", "<=", 2022)])
    assert set(raw.as_of_year) == {2020, 2021, 2022} and raw.maintenance_records.notna().any()
    # Already normalized lane observations, registered in a fresh local workspace.
    path = tmp_path / "sealed.parquet"
    raw["source_file"] = path.name
    raw.to_parquet(path, index=False)
    m = UnifiedProjectManager(tmp_path / "projects")
    data_onboarding.confirm_and_ingest(
        PROJECT, path, {}, projects_root=m.projects_root, purpose="portfolio", _normalized=(raw, [], [])
    )
    a = _adapter(m)
    nodes = _capture(monkeypatch)
    plan = a.execute(PLAN, dict(BUDGET, total_budget_yuan=0, policy_mode="gradient_remediation"), {})
    result = a._v36_result(2022, 2, planning=True)
    assert plan.metrics["forecast_model"] == "TwoStage(B4-H)"
    assert result.audit.train_max_year <= 2022 and result.audit.cal_max_year <= 2022
    assert plan.metrics["years"] == [2023, 2024]
    baseline = raw.loc[raw.as_of_year.eq(2022)].set_index("segment_id")
    ids = set(baseline.index)
    assert len(plan.rows) == len(ids) == len(result.annual)
    assert {r["segment_id"] for r in plan.rows} == ids == set(nodes)
    req = v36_request(m, a.meta, 2022, 2)
    events = req.panel.attrs["events"]
    assert events and all(e[2] <= 2022 for e in events)
    assert plan.metrics["forecast_support_counts"]["recorded_events"] == len(events)
    pairs = build_vintage(req.panel, 2022).pairs
    treated = {(e[0], e[2]) for e in events}
    mask = [
        (p.segment_id, p.evaluation_year) in treated or (p.segment_id, p.end_year) in treated
        for p in pairs.itertuples()
    ]
    assert any(mask) and pairs.loc[mask, "natural_weight"].eq(0).all()
    assert set(baseline.index[baseline.maintenance_records.notna()]) <= set(nodes)
    _, request = decision_template.planning_inputs(BUDGET, {}, 2022, 2, a.meta.parameters)
    paths, _ = decision_template.regional_paths(a, m.units(PROJECT, history=True), request)
    _check_nodes(result, paths, nodes)
    for t in range(2):
        drops = baseline.pci_standard_t - pd.Series(
            {r["segment_id"]: r["yearly"][t]["natural_pci"] for r in plan.rows}
        )
        assert drops.notna().all() and (drops >= -1e-8).all()
        w = baseline.end_m - baseline.start_m
        ages = baseline.service_age_years
        center = (w * drops).groupby(ages).transform("sum") / w.groupby(ages).transform("sum")
        sigma = np.sqrt(np.average((drops - center) ** 2, weights=w))
        print(
            f"Yunluo 2022->{2023 + t} n={len(ids)} maintenance_exclusions={sum(mask)} "
            f"within_age_std={sigma:.12f} unique={drops.round(6).nunique()}"
        )
        assert sigma > 1e-6
        assert drops.round(6).groupby(ages).nunique().min() > 1
    assert not (m.project_dir(PROJECT) / "models").exists()


@pytest.mark.parametrize("jumps", [False, True])
def test_t35_dual_track_b2_and_bounded_receipt(tmp_path, jumps, isolated):
    a = _adapter(_project(tmp_path, jumps=jumps))
    forecast = a.execute(FORECAST, {"horizon_years": 1}, {"metric": "PQI"})
    assert forecast.metrics["forecast_route"] == "B2"
    assert ("non_stationary_jump_warning" in forecast.metrics["forecast_warning_flags"]) == jumps
    point = forecast.rows[0]["yearly"][0]
    assert set(point["comparison"]) == {"B4-H", "B1_persistence"}
    assert point["pqi_min"] == point["pqi_q10_obs"] <= point["pqi"] <= point["pqi_q90_obs"] == point["pqi_max"]
    assert point["pqi_q10_nat"] <= point["pqi"] <= point["pqi_q90_nat"]
    if jumps:
        assert point["comparison"]["B1_persistence"]["pqi_q10_obs"] is not None
    _, view = select_forecast(forecast.rows, forecast.metrics, query="U11")
    assert view["forecast_comparison"]["n"] == 1
    reg = ToolRegistry(a, ArtifactStore(tmp_path / "state"), "unified")
    with reg.jobs:
        scope = ScopeBinding(as_of_year=2022, horizon_years=1, metric="PQI")
        assert reg._subagent_binding(scope).enable_unified_forecast_v3_6
        public = assert_public(reg.call(FORECAST, {"horizon_years": 1}, scope=scope))
        assert public.metrics["forecast_release_version"] == "v3_6"
        assert "private-survey" not in public.model_dump_json()
        assert "comparison" not in public.preview[0]["yearly"][0]
        assert public.preview[0]["yearly"][0]["pqi_q10_nat"] == point["pqi_q10_nat"]


def test_t37_offline_forecast_plan_replay_and_revision(tmp_path, isolated, monkeypatch):
    _forbid_old_models(monkeypatch)
    _project(tmp_path)
    model_url = f"{PROJECTS}/{PROJECT}/forecast_model"
    libraries = f"{PROJECTS}/{PROJECT}/libraries"
    with TestClient(_app(tmp_path)) as c:
        _authorize(c)
        sid = _session(c, "v3_6")
        sidebar = ok(c.get(f"{PROJECTS}/{PROJECT}/knowledge_profile?forecast_version=v3_6"))
        assert sidebar["forecast_readiness"]["recommended_long_term"] == "TwoStage(B4-H)"
        old = ok(c.get(model_url + "?forecast_version=v3_6&origin=2020"))
        assert old["years_available"] == 1 and old["recommended_short_term"] == "B1_persistence"
        inventory = receipt_of(chat(c, sid, "盘点项目家底")["turn"], "inventory")
        assert inventory["metrics"]["forecast_readiness"]["recommended_short_term"] == "B4-H"
        profile = ok(c.get(model_url + "?forecast_version=v3_6"))
        assert profile["recommended_long_term"] == "TwoStage(B4-H)" and not profile["cached_ready"]
        body = {"expected_version": profile["data_version"], "forecast_version": "v3_6"}
        trained = ok(c.post(model_url + "/train", json=body))
        assert trained["selected_model"] == "B4-H" and not trained["cache_hit"]
        assert ok(c.get(model_url + "?forecast_version=v3_6"))["cached_ready"]
        assert ok(c.post(model_url + "/train", json=body))["cache_hit"]
        annual = receipt_of(chat(c, sid, "做一年 PQI 预测")["turn"], "forecast")
        assert annual["metrics"]["forecast_input_digest"] == trained["forecast_input_digest"]
        assert annual["l2_preview"][0]["yearly"][0]["pqi_q90_obs"] is not None
        multi = receipt_of(chat(c, sid, "做两年 PCI 预测")["turn"], "forecast")
        plan = receipt_of(chat(c, sid, "编两年项目库，总预算500万元")["turn"], "plan")
        metrics = plan["metrics"]
        assert metrics["scheduled_sections"] > 0 and metrics["horizon_years"] == 2
        assert metrics["forecast_input_digest"] == multi["metrics"]["forecast_input_digest"]
        binding = rolling_library.forecast_binding(metrics)
        save = save_request(sid, plan)
    with TestClient(_app(tmp_path)) as c:
        _authorize(c)
        state = ok(c.get(f"{BASE}/{sid}"))["state"]
        assert state["forecast_version"] == "v3_6" and state["enable_unified_forecast_v3_6"]
        run = DomainAdapter.execute
        with monkeypatch.context() as patch:

            def corrupted(*args, **kwargs):
                replay = run(*args, **kwargs)
                replay.metrics["forecast_input_digest"] = "0" * 64
                return replay

            patch.setattr(DomainAdapter, "execute", corrupted)
            assert c.post(libraries + "/save_from_artifact", json=save).status_code == 422
        with monkeypatch.context() as patch:

            def noisy(*args, **kwargs):
                replay = run(*args, **kwargs)
                replay.metrics.update(cache_hit=True, runtime_ms=900, temp_path=str(tmp_path))
                return replay

            patch.setattr(DomainAdapter, "execute", noisy)
            saved = ok(c.post(libraries + "/save_from_artifact", json=save))
        base = f"{libraries}/{saved['library_id']}"
        summary = ok(c.get(base))["summary"]
        assert rolling_library.forecast_binding(summary) == binding
        assert summary["yearly_panel"] == metrics["yearly_panel"] and "temp_path" not in summary
        assert ok(c.get(libraries))["libraries"][0]["forecast_input_digest"] == binding["input_digest"]
        control = {k: v for k, v in save.items() if k.startswith("expected_")}
        trial = ok(
            c.post(
                base + "/revise",
                json=dict(control, lock_years=0, total_budget_yuan=5000000, annual_caps_yuan=[None, None]),
            )
        )
        assert rolling_library.forecast_binding(trial["summary"]) == binding
        assert trial["summary"]["spend_yuan"] == metrics["spend_yuan"]
        new = ok(c.post(base + "/save_revision", json=dict(control, draft_id=trial["draft_id"])))
        assert rolling_library.forecast_binding(new["summary"]) == binding
        # Imported legacy workspaces may retain the parent plan without an active session.
        # Exercise the server's version recovery in the isolated copy only.
        doc = tmp_path / "projects" / PROJECT / "libraries" / saved["library_id"] / "summary.json"
        detached = json.loads(doc.read_text())
        detached.pop("source_session_id")
        doc.write_text(json.dumps(detached))
        controls = dict(control, lock_years=0, total_budget_yuan=5000000, annual_caps_yuan=[None, None])
        revised = ok(c.post(base + "/revise", json=controls))
        assert rolling_library.forecast_binding(revised["summary"]) == binding
        for target in (saved, new):
            response = c.get(target["xlsx_url"])
            assert response.status_code == 200
            wb = load_workbook(BytesIO(response.content))
            assert "v3_6" in [cell.value for cell in wb.worksheets[3]["B"]]
        detached["forecast_input_digest"] = "0" * 64
        doc.write_text(json.dumps(detached))
        assert c.get(base).status_code == 409
        assert c.post(base + "/revise", json=controls).status_code == 409


def _formulas(book):
    return {(s.title, c.coordinate): c.value for s in book for row in s for c in row if c.data_type == "f"}


@pytest.mark.parametrize("strict", [False, True])
def test_t38_excel_formula_addresses_and_declarations(tmp_path, isolated, strict):
    a = _adapter(_project(tmp_path))
    controls = dict(BUDGET)
    if strict:
        controls.update(
            policy_mode="target_inversion",
            assessment_rule="gt_gt",
            rate_cutoff=80,
            target_good_rate=70,
            funding_basis="capped",
        )
    plan = a.execute(PLAN, controls, {})
    template = decision_template.template_from_artifact(plan.rows, plan.metrics)
    legacy = deepcopy(template)
    legacy["metadata"].pop("forecast_release_version")
    before, after = [load_workbook(BytesIO(export_template_xlsx(item))) for item in (legacy, template)]
    assert _formulas(before) and _formulas(before) == _formulas(after)
    old, new = before.worksheets[0], after.worksheets[0]
    headers = [c.value for c in new[1]]
    assert headers[: old.max_column] == [c.value for c in old[1]]
    assert headers[old.max_column] == "预测版本"
    for name in ("预测校准方式", "次年PQI观测下限（10%）", "次年PQI自然上限（90%）", "2024年PQI核对差"):
        assert headers.index(name) >= old.max_column
    assert new.cell(2, headers.index("预测输入摘要") + 1).value == plan.metrics["forecast_input_digest"]
    sheet = after["模型参数与合规声明"]
    notes = {row[0].value: row[1].value for row in sheet}
    assert notes["预测版本"] == "v3_6" and notes["自然预测模型"] == "TwoStage(B4-H)"
    assert notes["预测校准方式"] == plan.metrics["forecast_calibration_mode"]
    assert "missing_age_markov_tail" in notes["预测警示"] and "PCI_STANDARD 曲线保护" in notes


def test_t35_display_both_intervals_and_baselines():
    run_panel("""
        document.createElementNS = (ns, tag) => new Element(tag);
        const metrics = {forecast_release_version:'v3_6', forecast_route:'B2', forecast_model:'B4-H',
          forecast_first_year_model:'B4-H', forecast_calibration_mode:'prequential_cross_year',
          forecast_warning_flags:['non_stationary_jump_warning'], as_of_year:2022,
          metric:'PQI', horizon_years:1, forecast_comparison:{n:1,'B4-H':85,B1_persistence:88}};
        const point = {year:2023, pqi:85, pqi_q10_obs:78.125, pqi_q90_obs:95.125,
          pqi_q10_nat:81.125, pqi_q90_nat:89.125, comparison:{
            'B4-H':{pqi_q50:85}, B1_persistence:{pqi_q50:88,pqi_q10_obs:77.125,pqi_q90_obs:96.125}}};
        const row = {segment_id:'U1',baseline_pqi:88,yearly:[point]};
        const receipt = {artifact_kind:'forecast',artifact_id:'a',metrics,l2_preview:[row],l2_rows:1};
        renderPanel(root,'forecast',{panels:['forecast'],turns:[{turn:1,receipts:[receipt]}]}, {});
        for (const text of ['v3.6','逐年向前校准','历史跳变','次年 PQI 观测 80%','次年 PQI 自然 80%',
                          '78.125','95.125','81.125','89.125','B4-H','B1_persistence','77.125'])
          assert.ok(root.text().includes(text),text);
    """)


def test_t35_historical_maintenance_availability_and_unknown_order(tmp_path, isolated):
    a = _adapter(_project(tmp_path, n=6))
    panel = a.manager.units(PROJECT, history=True).copy()
    panel["maintenance_records"] = None
    item = panel.iloc[0]
    panel.loc[panel.index[0], "maintenance_records"] = "2021年处治，2023年复修"
    panel.loc[panel.index[0], "maintenance_available_year"] = 2022
    panel.attrs["events"] = (
        (item.segment_id, item.route_id, 2020, "unknown", "unknown", True, 2021),
        (item.segment_id, item.route_id, 2020, "late", "late", True, 2024),
    )
    early, late = [v36_request(a.manager, a.meta, year, 1, source=panel).panel for year in (2021, 2022)]
    assert {e[2] for e in early.attrs["events"]} == {2020}
    assert {(e[2], e[6]) for e in late.attrs["events"]} == {(2020, 2021), (2021, 2022)}
    assert all(e[5] for e in late.attrs["events"])
    assert "maintenance_records" not in late
    pairs = build_vintage(late, 2022).pairs
    affected = pairs[pairs.segment_id.eq(item.segment_id)]
    assert len(affected) == 2 and affected.natural_weight.eq(0).all() and affected.maint_weight.eq(0).all()


def test_t34_mounted_training_uses_the_same_cache_as_readiness(tmp_path, isolated, monkeypatch):
    """Training validates projected metadata while the adapter still sees the read-only mount."""
    from pavement_knowledge.agent_v6 import domain_adapter, unified_project
    from pavement_knowledge.prediction_v3_6 import profile

    _forbid_old_models(monkeypatch)
    m = _project(tmp_path, n=8)
    road = unified_project.ROAD
    raw = m.units(PROJECT, history=True).assign(inspection_id=lambda p: np.arange(len(p)))
    meta = m.get_project(PROJECT).model_copy(
        update={"project_id": road, "data_source": "read_only_mount", "parameters": None, "parameter_version": ""}
    )
    seed = raw.rename(columns={"inspection_id": "inspection_id_pqi"})
    seed.attrs["events"] = ()
    monkeypatch.setattr(unified_project, "_seed", lambda: ("0" * 64, {"inspection": len(raw)}))
    monkeypatch.setattr(domain_adapter, "seed_quality_keys", lambda path: frozenset())
    monkeypatch.setattr(domain_adapter, "mounted_database", unified_project.mounted_database)
    monkeypatch.setitem(unified_project.MOUNT, "database", unified_project.mounted_database())
    monkeypatch.setattr(profile, "load_asphalt_panel", lambda *a, **kw: seed)
    monkeypatch.setattr(UnifiedProjectManager, "get_project", lambda self, pid: meta)
    monkeypatch.setattr(UnifiedProjectManager, "units", lambda self, pid, **kw: raw.copy())
    url = f"{PROJECTS}/{road}/forecast_model"
    with TestClient(_app(tmp_path)) as c:
        _authorize(c)
        assert not ok(c.get(url + "?forecast_version=v3_6"))["cached_ready"]
        body = {"forecast_version": "v3_6", "expected_version": meta.data_version}
        result = ok(c.post(url + "/train", json=body))
        assert not result["cache_hit"]
        assert ok(c.post(url + "/train", json=body))["cache_hit"]
        assert ok(c.get(url + "?forecast_version=v3_6"))["model_cache_sha256"] == result["forecast_input_digest"]
    assert not m.project_dir(road).exists()
