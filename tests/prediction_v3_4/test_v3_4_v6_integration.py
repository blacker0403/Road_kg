"""Offline Plan 1 integration. All writes, including seed overlays, live under tmp_path."""
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import subprocess
from threading import Event

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import MOUNT, ROAD, data_onboarding
from pavement_knowledge.agent_v6 import supplemental_tables
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.async_jobs import AsyncJobManager
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.schemas import REDACTED_YEAR, ScopeBinding
from pavement_knowledge.agent_v6.subagents import VersionBinding
from pavement_knowledge.agent_v6.tools import ToolRegistry, export_openai_tools
from pavement_knowledge.agent_v6.transport import InferenceError, _check_egress, sanitize_receipt_for_egress
from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager, knowledge_profile
from pavement_knowledge.agent_v6.verifiers import ArtifactEvidenceVerifier, VerificationContext, _unsafe_message
from pavement_knowledge.prediction_v3_4 import universal_selector as policy
from pavement_knowledge.prediction_v3_4.model_cache import cache_key, load_cached_forecast
from tests.agent_v6.test_server_v6 import BASE, PROJECTS, UI, chat, ok, run_panel, workbench

TOOL = "run_performance_forecast"
REGION = "example"
FLAGS = FeatureFlags(default_forecast_version="v3_4")
HEADERS = {"Origin": "http://testserver"}


def test_frozen_contracts(tmp_path):
    assert ContextManager().prefix_sha256 == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"
    assert len(export_openai_tools()) == len(export_openai_tools(FLAGS)) == 19
    assert FeatureFlags().flags_sha256 == "bdd2971a7a8a77408f8c18c38cf29ab33e57ea73b968c84a6180bd2608cd0047"
    assert FeatureFlags(default_corpus_version="v4_3").flags_sha256 == (
        "f24dd7451c380bc25b248cc6c3abbb8b8c757228542ed7bb5942ded7dce32961")
    assert FLAGS.flags_sha256 != FeatureFlags().flags_sha256
    assert DomainAdapter("workspace", tmp_path, ROAD).forecast_version == "v3_1"
    with pytest.raises(ValueError):
        DomainAdapter("workspace", tmp_path, ROAD, forecast_version="v3_2")


def add_table(tmp_path, manager, role, **values):
    rows = [dict(route_id=f"R{r}", direction_code="上行", start_m=j*1000, end_m=j*1000+100, **values)
            for r in range(2) for j in range(18)]
    path = tmp_path / (role + ".csv")
    pd.DataFrame(rows).to_csv(path, index=False)
    result = supplemental_tables.commit_table(manager, manager.get_project(REGION), path, role=role)
    assert result["matched_rows"] > 0


def regional(tmp_path, years=4, *, include_pqi=True):
    manager = UnifiedProjectManager(tmp_path / "projects")
    path = tmp_path / "private-survey.csv"
    rows = ["路线编码,单元编号,路线方向,车道,起点桩号,终点桩号,评定年份,PCI,RQI,RDI,SRI,PBI,PQI,技术等级,路面类型,构造物"]
    for year in range(2026-years, 2026):
        for j in range(36):
            pos = j % 18 * 1000
            x = 98 - (j % 12)*.5 - (year-2022)*(1+(j % 7)*.08)
            rows.append(f"R{j//18},A{j},上行,1,{pos},{pos+100},{year},{x},{x-1},{x-.5},{x-2},{x+1},{x-.3},高速公路,沥青,路基")
    if not include_pqi:
        rows = [",".join(line.split(",")[:12] + line.split(",")[13:]) for line in rows]
    path.write_text("\n".join(rows), encoding="utf-8")
    data_onboarding.confirm_and_ingest(REGION, path, data_onboarding.propose_schema_mapping(path),
                                       projects_root=manager.projects_root)
    if years > 1:
        add_table(tmp_path, manager, "section", opening_year=2019, lane_count=4)
        add_table(tmp_path, manager, "traffic", traffic_year=2022, natural_traffic_veh_per_day=4200,
                  heavy_vehicle_veh_per_day=400)
        add_table(tmp_path, manager, "distress_detail", lane_code="1", evaluation_year=2023,
                  distress_name_cn="坑槽", measured_value=.8, unit="m²")
    return manager


def adapter(manager, project_id=REGION, **options):
    return DomainAdapter("workspace", manager, project_id, forecast_version="v3_4", **options)


def full_segment():
    observations = pd.read_parquet(MOUNT["observations"], columns=["segment_id", "input_mode"])
    return observations.loc[observations.input_mode.eq("full_5"), "segment_id"].iloc[0]


def assert_public(receipt):
    assert receipt.ok, receipt.error
    public = sanitize_receipt_for_egress(receipt)
    message = dict(role="tool", content=public.model_dump_json())
    _check_egress([message])
    assert not _unsafe_message(message, ())
    assert sanitize_receipt_for_egress(public) == public
    return public


def test_frozen_seed_routes_and_wire(tmp_path):
    manager = UnifiedProjectManager(tmp_path / "projects")
    seed = adapter(manager, ROAD)
    assert seed.uses_seed_snapshot
    scope = dict(segment_id=full_segment(), metric="PBI")
    registry = ToolRegistry(seed, ArtifactStore(tmp_path / "state"), "seed", flags=FLAGS)
    for horizon, model in [(1, "annual_v3_3"), (5, "appendix_c_modified_s_age")]:
        receipt = assert_public(registry.call(TOOL, dict(scope=scope, horizon_years=horizon)))
        assert receipt.metrics["data_maturity_tier"] == "L0_seed_frozen"
        assert receipt.metrics["forecast_release_version"] == "v3_4"
        assert receipt.metrics["selected_model"] == model
        assert len(receipt.preview[0]["yearly"]) == horizon
        assert "pbi" in receipt.preview[0]["yearly"][0]
    stress = seed.execute(TOOL, dict(horizon_years=3, stress_test=True), scope)
    assert stress.metrics["selected_model"] == "mechanistic_multi_index_v3_3"
    assert stress.metrics["valid_values"] == 3
    assert not manager.project_dir(ROAD).exists()


def assert_dual_cache(bound, segment_id):
    scope = {"segment_id": segment_id}
    annual = bound.execute(TOOL, {"horizon_years": 1}, scope)
    m = annual.metrics
    assert m["selected_model"] == policy.FULL and not m["cache_hit"]
    assert m["advisory_only"] and m["data_maturity_tier"] == "L3_multi_year_adaptive"
    assert m["valid_values"] == m["joint_risk_segments"] == 1
    assert 0 <= m["joint_any_exceed_prob"] <= 1 and m["year1_coupling_gap"]["n"] > 1
    directory = bound.manager.project_dir(bound.project_id)
    key = cache_key(bound.project_id, bound.data_version, bound.latest_year)
    manifest = directory / "models" / "prediction_v3_4" / key / "manifest.json"
    assert m["model_cache_sha256"] == sha256(manifest.read_bytes()).hexdigest()
    cached = load_cached_forecast(directory, project_id=bound.project_id, data_version=bound.data_version,
                                  origin=bound.latest_year, strict=True)
    assert cached.model_cache_sha256 == m["model_cache_sha256"]
    assert len(cached.long_term) == 5 * len(cached.short_term) > 5
    assert "modified_s_age" in cached.metadata["fitted_parameters"]["pci_standard"]
    long = bound.execute(TOOL, {"horizon_years": 5}, scope)
    assert long.metrics["selected_model"] == "appendix_c_modified_s_age"
    assert long.metrics["cache_hit"] and long.metrics["model_cache_sha256"] == m["model_cache_sha256"]
    assert len(long.rows[0]["yearly"]) == 5
    return m


def test_full_seed_overlay_is_a_local_project(tmp_path):
    manager = UnifiedProjectManager(tmp_path / "projects")
    manager.ensure_overlay(ROAD)
    bound = adapter(manager, ROAD)
    assert bound.has_overlay and not bound.uses_seed_snapshot
    metrics = assert_dual_cache(bound, full_segment())
    assert metrics["training_years"] == len(bound.meta.years)
    assert metrics["training_pairs"] > metrics["year1_coupling_gap"]["n"]
    assert knowledge_profile(manager.project_dir(ROAD), bound.meta)["forecast_readiness"]["cached_ready"]


def test_full_regional_panel_identity_holdouts_and_invalidation(tmp_path):
    manager = regional(tmp_path)
    bound = adapter(manager)
    m = assert_dual_cache(bound, "A1")
    assert m["training_pairs"] == 108 and m["training_years"] == 4
    assert m["feature_tier"] == "tier_3_rich_knowledge" and m["active_feature_count"] > 0
    assert m["model_coverage_counts"] == {policy.FULL: 36}
    assert "private-survey" not in json.dumps(m) and str(tmp_path) not in json.dumps(m)
    for metric in ("RQI", "RDI", "PBI", "SRI", "PQI"):
        result = bound.execute(TOOL, {"horizon_years": 1}, {"metric": metric, "route": "R1"})
        assert result.metrics["cache_hit"] and result.metrics["training_pairs"] == 108
        assert len(result.rows) == 18 and all(metric.lower() in r["yearly"][0] for r in result.rows)
    held = adapter(manager, exclude_route_id="R1", exclude_spatial_block_id="R0_KM0000")
    reduced = held.execute(TOOL, {"horizon_years": 1}, {})
    assert reduced.metrics["training_pairs"] == 51 and len(reduced.rows) == 17
    assert all(r["route"] == "R0" and r["start_m"] >= 1000 for r in reduced.rows)
    assert bound.execute(TOOL, {"horizon_years": 1}, {}).metrics["cache_hit"]
    add_table(tmp_path, manager, "environment", observation_year=2024, annual_rainfall_mm=1300)
    changed = adapter(manager)
    assert bound.data_version != changed.data_version
    with pytest.raises(ValueError, match="版本"):
        bound.execute(TOOL, {}, {})
    assert not knowledge_profile(manager.project_dir(REGION), changed.meta)["forecast_readiness"]["cached_ready"]
    assert assert_dual_cache(changed, "A1")["model_cache_sha256"] != m["model_cache_sha256"]


def test_synthesized_pqi_does_not_invent_a_measured_baseline(tmp_path):
    bound = adapter(regional(tmp_path, include_pqi=False))
    for horizon in (1, 5):
        result = bound.execute(TOOL, {"horizon_years": horizon}, {"metric": "PQI"})
        assert result.metrics["valid_values"] == 36 * horizon
        assert all(row["baseline_pqi"] is None and "pqi" in row["yearly"][0] for row in result.rows)


def test_async_training_delivery_and_forged_egress(tmp_path):
    manager = regional(tmp_path)
    store = ArtifactStore(tmp_path / "state")
    registry = ToolRegistry(adapter(manager), store, "async", flags=FLAGS)
    scope = ScopeBinding(as_of_year=2025, horizon_years=1, metric="PBI")
    with registry.jobs as jobs:
        assert isinstance(jobs, AsyncJobManager)
        submitted = registry.call("submit_background_job", {"job_type": "full_forecast"}, scope=scope)
        job_id = submitted.metrics["job_id"]
        job = jobs.wait(job_id)
        assert job["status"] == "completed" and job["progress"] == 100, job
        with sqlite3.connect(jobs.path) as db:
            milestones = db.execute("SELECT envelope FROM inbox_events WHERE correlation=? ORDER BY seq", (job_id,))
            assert [json.loads(e)["payload"]["progress"] for e, in milestones] == [25, 50, 75, 100]
        delivered = registry.call("manage_background_job", dict(action="result", job_id=job_id), scope=scope)
        assert delivered.ok and delivered.artifact_id == job["artifact_id"]
        receipt = registry.call("inspect_artifact", dict(artifact_id=job["artifact_id"], limit=1), scope=scope)
        public = assert_public(receipt)
        assert public.artifact_kind == "forecast" and public.metrics["selected_model"] == policy.FULL
        assert public.metrics["cache_hit"] is False and public.metrics["training_pairs"] == 108
        assert "pbi_q50" in public.preview[0]["yearly"][0] and "baseline_pbi" not in public.preview[0]
        ctx = VerificationContext(store, dict(session_id="async", turns=[], wire=[]), {}, tmp_path, {}, {})
        assert [m.artifact_id for m in ctx.metas()] == [job["artifact_id"]]
        assert not ArtifactEvidenceVerifier().verify(ctx)
        forged = public.model_copy(update={"summary": "伪造的自由文本"})
        message = dict(role="tool", content=forged.model_dump_json())
        assert _unsafe_message(message, ())
        with pytest.raises(InferenceError):
            _check_egress([message])
        assert sanitize_receipt_for_egress(forged) == public
        for key, value in (("selection_rationale", "未授权说明"), ("normative_basis", "未经核实"),
                           ("model_cache_sha256", "a"*63), ("training_pairs", True), ("cache_hit", "yes"),
                           ("feature_tier", "arbitrary"), ("ood_warning_level", "raw text"),
                           ("year1_coupling_gap", {"mean_gap": "raw text"}),
                           ("model_coverage_counts", {"unknown": 1})):
            forged = public.model_copy(deep=True)
            forged.metrics[key] = value
            message = dict(role="tool", content=forged.model_dump_json())
            assert _unsafe_message(message, ()), key
            with pytest.raises(InferenceError):
                _check_egress([message])


def test_cancel_at_training_checkpoint(tmp_path, monkeypatch):
    manager = regional(tmp_path)
    ready, resume = Event(), Event()
    original = policy.fit_and_predict_short_term

    def pause(*args, progress, **kwargs):
        def checkpoint(done, total):
            if done > 0 and not ready.is_set():
                ready.set()
                assert resume.wait(30)
            progress(done, total)
        return original(*args, progress=checkpoint, **kwargs)

    monkeypatch.setattr(policy, "fit_and_predict_short_term", pause)
    with AsyncJobManager(tmp_path / "state", adapter(manager)) as jobs:
        job = jobs.submit("full_forecast", scope={"horizon_years": 1})
        try:
            assert ready.wait(30)
            jobs.cancel(job["job_id"])
        finally:
            resume.set()
        finished = jobs.wait(job["job_id"])
        assert finished["status"] == "cancelled" and finished["artifact_id"] is None
    assert not list(manager.project_dir(REGION).glob("models/prediction_v3_4/*/manifest.json"))


def authorize(client):
    client.headers["X-V6-Host-Token"] = ok(client.get("/api/v6/health"))["host_token"]


@pytest.mark.parametrize("stack", ["legacy", "research_v4"])
def test_session_restart_and_delegated_binding(tmp_path, stack):
    regional(tmp_path)
    body = dict(project_id=REGION, stack_profile=stack, forecast_version="v3_4")
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        session = ok(client.post(BASE, json=body))
        assert session["forecast_version"] == "v3_4"
        sid = session["session_id"]
        assert client.post(BASE, json=body | {"forecast_version": "v3_2"}).status_code == 422
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        state = ok(client.get(f"{BASE}/{sid}"))["state"]
        assert state["forecast_version"] == "v3_4" and state["enable_universal_forecast_v3_4"] is True
        turn = chat(client, sid, "做一年 PBI 预测")["turn"]
        receipt, = [r for r in turn["receipts"] if r.get("artifact_kind") == "forecast"]
        assert receipt["metrics"]["selected_model"] == policy.FULL
        assert receipt["metrics"]["metric"] == "PBI" and receipt["metrics"]["valid_values"] == 36
        chat(client, sid, "委托审校当前证据")
        with sqlite3.connect(tmp_path / "state/v6_subagents.sqlite3") as db:
            record = db.execute("SELECT binding_json,status FROM subagent_runs ORDER BY created_at DESC LIMIT 1").fetchone()
        assert record and record[1] == "completed"
        raw = json.loads(record[0])
        binding = VersionBinding.model_validate(raw)
        assert binding.stack_profile == stack and binding.forecast_version == "v3_4"
        assert binding.enable_universal_forecast_v3_4 is True
        for patch in ({"enable_universal_forecast_v3_4": False}, {"enable_universal_forecast_v3_4": None},
                      {"forecast_version": "v3_3"}, {"backend": "s03"}):
            with pytest.raises(ValueError, match="stale_version_conflict"):
                VersionBinding.model_validate(raw | patch)
        with sqlite3.connect(tmp_path / "state/workbench_sessions.sqlite3") as db:
            db.execute("UPDATE workbench_sessions SET forecast_version=NULL WHERE session_id=?", (sid,))
        assert client.get(f"{BASE}/{sid}").status_code == 409


@pytest.mark.parametrize("stack,engine", [("legacy", "v3_3"), ("research_v4", "v3_1")])
def test_explicit_older_engine_is_distinct_from_an_omitted_selector(tmp_path, stack, engine):
    regional(tmp_path)
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        body = dict(project_id=REGION, stack_profile=stack)
        default = ok(client.post(BASE, json=body))
        assert "forecast_version" not in default
        inherited = ok(client.get(f"{BASE}/{default['session_id']}"))["state"]
        assert inherited.get("forecast_version", "v3_1") == ("v3_1" if stack == "legacy" else "v3_3_regional")
        sid = ok(client.post(BASE, json=body | {"forecast_version": engine}))["session_id"]
        assert ok(client.get(f"{BASE}/{sid}"))["state"]["forecast_version"] == engine
        chat(client, sid, "委托审校当前证据")
        with sqlite3.connect(tmp_path / "state/v6_subagents.sqlite3") as db:
            raw, status = db.execute("SELECT binding_json,status FROM subagent_runs").fetchone()
        binding = VersionBinding.model_validate_json(raw)
        assert status == "completed" and binding.forecast_version == engine
        assert binding.enable_universal_forecast_v3_4 is None


def test_model_endpoints_are_versioned_and_host_guarded(tmp_path):
    manager = regional(tmp_path)
    url = f"{PROJECTS}/{REGION}/forecast_model"
    train = url + "/train"
    with TestClient(workbench(tmp_path)) as client:
        profile = ok(client.get(url))
        assert profile["years_available"] == 4 and profile["transition_cycles"] == 3
        assert profile["training_pairs"] == 108 and profile["age_coverage_ratio"] == 1
        assert profile["active_feature_count"] > 0 and profile["feature_tier"] == "tier_3_rich_knowledge"
        assert not profile["cached_ready"] and profile["latest_year"] == 2025
        assert not profile["seed_backed"] and not profile["has_overlay"]
        assert profile["recommended_short_term"] == policy.FULL
        assert profile["recommended_long_term"] == "appendix_c_modified_s_age"
        assert not (manager.project_dir(REGION) / "models").exists()
        body = {"expected_version": profile["data_version"]}
        assert client.post(train, json=body, headers=HEADERS).status_code == 403
        authorize(client)
        assert client.post(train, json=body).status_code == 403
        assert client.post(train, json=body, headers={"Origin": "https://invalid.example"}).status_code == 403
        assert client.post(train, json=body, headers=HEADERS | {"X-V6-Host-Token": "wrong"}).status_code == 403
        assert client.post(train, json={"expected_version": "stale"}, headers=HEADERS).status_code == 409
        for invalid in ({"origin": 2026}, {"origin": 2022}, {"allow_zero_shot_transfer": "false"}):
            assert client.post(train, json=body | invalid, headers=HEADERS).status_code == 422
        trained = ok(client.post(train, json=body, headers=HEADERS))
        assert trained["selected_model"] == policy.FULL and not trained["cache_hit"]
        assert trained["calibration_mode"] and trained["year1_coupling_gap"]["n"] == 36
        assert re.fullmatch("[a-f0-9]{64}", trained["model_cache_sha256"])
        again = ok(client.post(train, json=body, headers=HEADERS))
        assert again == trained | {"cache_hit": True}
        ready = ok(client.get(url))
        assert ready["cached_ready"] and ready["fitted_parameters"] == trained["fitted_parameters"]
        assert "modified_s_age" in trained["fitted_parameters"]["pci_standard"]
        assert str(tmp_path) not in json.dumps(trained) and "private-survey" not in json.dumps(ready)
        assert adapter(manager).execute(TOOL, {"horizon_years": 5}, {}).metrics["cache_hit"]
        seed_url = f"{PROJECTS}/{ROAD}/forecast_model"
        seed = ok(client.get(seed_url))
        assert seed["data_maturity_tier"] == "L0_seed_frozen" and seed["seed_backed"] and not seed["has_overlay"]
        assert client.post(seed_url + "/train", json={"expected_version": "stale"}, headers=HEADERS).status_code == 409
        assert not manager.project_dir(ROAD).exists()
        trained = ok(client.post(seed_url + "/train", json={"expected_version": seed["data_version"]},
                                 headers=HEADERS))
        ready = ok(client.get(seed_url))
        assert ready["has_overlay"] and ready["cached_ready"] and ready["training_pairs"] > 0
        assert ready["model_cache_sha256"] == trained["model_cache_sha256"] and not trained["cache_hit"]
        assert ready["data_version"] == seed["data_version"] and ready["data_maturity_tier"] != "L0_seed_frozen"


def test_single_year_is_redacted_and_transfer_is_explicit(tmp_path):
    manager = regional(tmp_path, years=1)
    url = f"{PROJECTS}/{REGION}/forecast_model"
    with TestClient(workbench(tmp_path)) as client:
        authorize(client)
        profile = ok(client.get(url))
        assert profile["data_maturity_tier"] == "L1_cold_start"
        body = {"expected_version": profile["data_version"]}
        assert client.post(url + "/train", json=body, headers=HEADERS).status_code == 422
        transfer = ok(client.post(url + "/train", json=body | {"allow_zero_shot_transfer": True}, headers=HEADERS))
        assert transfer["selected_model"] == policy.TRANSFER
        assert ok(client.get(url))["cached_ready"]
    bound = adapter(manager)
    reg = ToolRegistry(bound, ArtifactStore(tmp_path / "state"), "l1", flags=FLAGS)
    receipt = assert_public(reg.call(TOOL, {"horizon_years": 1}))
    assert receipt.metrics["selected_model"] == "regional_persistence"
    assert receipt.metrics["data_status"] == "insufficient_local_pairs"
    assert receipt.preview and all(r["yearly"] == [REDACTED_YEAR] for r in receipt.preview)
    assert receipt.metrics["model_cache_sha256"] != transfer["model_cache_sha256"]
    choice = bound.execute(TOOL, dict(horizon_years=1, allow_zero_shot_transfer=True), {}).metrics
    assert choice["cache_hit"] and choice["ood_warning_level"] == "HIGH_UNSEEN_ROUTE_MODE"
    assert choice["transfer_warning"] == "cross_network_prior_only_uncalibrated_locally"


def test_workbench_forecast_rendering_and_dom_safety():
    for path in UI.rglob("*"):
        if path.suffix in (".js", ".html"):
            source = path.read_text()
            assert "innerHTML" not in source
            assert not re.search(r"""\bstyle\s*=|setAttribute\(\s*['"]style['"]|\.style\.""", source)
            if path.suffix == ".js":
                subprocess.run(["node", "--check", str(path)], check=True)
    html = (UI / "index.html").read_text()
    drawer = html.split('id="research-advanced"', 1)[1].split("</details>", 1)[0]
    assert 'id="forecast-version"' in drawer and 'value="v3_4"' in drawer and "预测引擎" in drawer
    run_panel("""
        const metrics = {forecast_release_version:'v3_4', selected_model:'regional_three_state_v3_4',
          data_maturity_tier:'L3_multi_year_adaptive', feature_tier:'tier_3_rich_knowledge',
          calibration_mode:'clustered_asymmetric_cqr', cache_hit:true, ood_warning_level:'HIGH_UNSEEN_ROUTE_MODE',
          selection_rationale:'<img src=x>', year1_coupling_gap:{n:36, mean_gap:-0.5}, metric:'PCI'};
        const receipt = {artifact_kind:'forecast',artifact_id:'a',metrics,l2_preview:[],l2_rows:0};
        const draw = () => renderPanel(root,'forecast',{panels:['forecast'],turns:[{turn:1,receipts:[receipt]}]}, {});
        draw();
        for (const phrase of ['P3.4 · 本地自适应三态分布','命中缓存','L3 多年自适应','多源知识','CQR',
                              '高不确定性','首年耦合差','-0.5','<img src=x>']) assert.ok(root.text().includes(phrase),phrase);
        assert.ok(!root.all().some(n=>n.tag==='img'));
        metrics.cache_hit = false;
        draw();
        assert.match(root.text(),/实时拟合/);
        receipt.metrics = {selected_model:'annual_v3_3',forecast_release_version:'v3_3'};
        draw();
        assert.match(root.text(),/P3.3 · 年度观测预警/);
        assert.ok(!root.text().includes('首年耦合差'));
    """)
