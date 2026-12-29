"""Offline receipts and migration. Project, session, and cache writes stay under tmp_path."""

import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.agent_v5 import MOUNT, ROAD, ROOT, workspace_manager
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.schemas import ScopeBinding
from pavement_knowledge.agent_v6.tools import ToolRegistry, export_openai_tools
from pavement_knowledge.agent_v6.transport import InferenceError, _check_egress
from pavement_knowledge.agent_v6.unified_project import (
    UnifiedProjectManager,
    forecast_model_profile,
)
from pavement_knowledge.agent_v6.verifiers import _unsafe_message
from pavement_knowledge.prediction_v3_3 import model_selector as v33
from pavement_knowledge.prediction_v3_5 import CFG
from pavement_knowledge.prediction_v3_5.selector import ENGINES, HYBRID_F0
from tests.agent_v6.test_server_v6 import (
    API,
    BASE,
    PROJECTS,
    UI,
    chat,
    ok,
    receipt_of,
    run_panel,
    workbench,
)
from tests.prediction_v3_4.test_v3_4_v6_integration import (
    HEADERS,
    REGION,
    TOOL,
    assert_public,
    authorize,
    regional,
)


def test_contracts():
    assert (
        ContextManager().prefix_sha256 == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"
    )
    assert FeatureFlags().flags_sha256 == "bdd2971a7a8a77408f8c18c38cf29ab33e57ea73b968c84a6180bd2608cd0047"
    flags = FeatureFlags(default_forecast_version="v3_5", prompt_variant="workbench")
    assert len(export_openai_tools()) == len(export_openai_tools(flags)) == 19
    assert "Hybrid-F0" in ContextManager(flags=flags).system["content"]
    assert "Hybrid-F0" not in ContextManager().system["content"]


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setitem(CFG, "seeds", [42])
    monkeypatch.setitem(CFG, "epochs", 2)


def test_regional_cohort_and_cache(tmp_path, fast):
    manager = regional(tmp_path)
    a = DomainAdapter("workspace", manager, REGION, forecast_version="v3_5")
    assert (
        forecast_model_profile(manager, a.meta, forecast_version="v3_5")["recommended_short_term"]
        == HYBRID_F0
    )
    for i, (engine, model) in enumerate(ENGINES.items()):
        r = a.execute(
            TOOL,
            dict(horizon_years=1, **({"decay_model": engine} if i else {})),
            {"metric": ["PCI", "PQI", "PBI"][i], "route": "R0"},
        )
        assert r.metrics["selected_model"] == model
        assert r.metrics["cache_hit"] == bool(i)
        assert r.metrics["forecastable_segments"] == 18
        assert all(m["n_units"] == 18 for m in r.metrics["triad_comparison"].values())
        assert r.metrics["triad_comparison"][engine]["max_abs_diff_vs_primary"] == 0
        assert all(row["knowledge_kind"] == "model_prediction" and row["advisory_only"] for row in r.rows)
    held = DomainAdapter(
        "workspace",
        manager,
        REGION,
        forecast_version="v3_5",
        exclude_route_id="R1",
        exclude_spatial_block_id="R0_KM0000",
    )
    reduced = held.execute(TOOL, {"horizon_years": 1}, {})
    assert reduced.metrics["training_pairs"] == 51 and reduced.metrics["forecastable_segments"] == 17
    assert r.metrics["pbi_carry_forward"]
    assert all(row["baseline_pbi"] == row["yearly"][0]["pbi"] for row in r.rows)
    long = a.execute(TOOL, {"horizon_years": 5}, {"metric": "PCI"})
    assert long.metrics["forecast_release_version"] == "v3_4" and long.metrics["cache_hit"]
    assert all(len(row["yearly"]) == 5 for row in long.rows)


def test_async_and_egress(tmp_path, fast):
    manager = regional(tmp_path)
    a = DomainAdapter("workspace", manager, REGION, forecast_version="v3_5")
    reg = ToolRegistry(a, ArtifactStore(tmp_path / "state"), "triad")
    scope = ScopeBinding(as_of_year=2025, horizon_years=1, metric="PCI")
    with reg.jobs as jobs:
        submission = reg.call("submit_background_job", {"job_type": "full_forecast"}, scope=scope)
        job = jobs.wait(submission.metrics["job_id"])
        assert job["status"] == "completed" and job["progress"] == 100
        receipt = reg.call("inspect_artifact", {"artifact_id": job["artifact_id"], "limit": 1}, scope=scope)
        public = assert_public(receipt)
        assert (
            "private-survey" not in public.model_dump_json() and str(tmp_path) not in public.model_dump_json()
        )
        assert public.metrics["selected_model"] == HYBRID_F0
        assert public.metrics["triad_comparison"]["b4_lgbm"]["n_units"] == 36
        for k, v in (
            ("selected_model", "other"),
            ("scenario_treatment", "unknown"),
            ("calibration_mode", "other"),
            ("knowledge_kind", "fact"),
            ("advisory_only", False),
            ("model_cache_sha256", "f" * 63),
            ("mean_p_deg", 1.1),
            ("mean_q50", -1),
            ("n_units", 37),
        ):
            forged = public.model_copy(deep=True)
            if k in forged.metrics:
                forged.metrics[k] = v
            else:
                forged.metrics["triad_comparison"]["b3_linear"][k] = v
            message = {"role": "tool", "content": forged.model_dump_json()}
            assert _unsafe_message(message, ()), k
            with pytest.raises(InferenceError):
                _check_egress([message])
        assert (
            assert_public(
                reg.call(TOOL, {"decay_model": "b3_linear", "horizon_years": 1}, scope=scope)
            ).metrics["selected_model"]
            == ENGINES["b3_linear"]
        )


def test_read_only_road(tmp_path, monkeypatch, fast):
    root = Path(os.getenv("ROAD_KG_ROOT", ROOT))
    if not (root / "databases/pavement_knowledge.duckdb").is_file():
        pytest.skip("Read-only ROAD mount unavailable")
    if root != ROOT:
        monkeypatch.setattr(workspace_manager, "ROOT", root)
        for key, path in MOUNT.items():
            monkeypatch.setitem(MOUNT, key, root / path.relative_to(ROOT))
        for name in ("DATA", "MANIFEST"):
            monkeypatch.setattr(v33, name, root / getattr(v33, name).relative_to(ROOT))
    manager = UnifiedProjectManager(tmp_path / "projects")
    a = DomainAdapter("workspace", manager, ROAD, forecast_version="v3_5")
    r = a.execute(TOOL, {"horizon_years": 1}, {"metric": "PQI"})
    assert r.metrics["training_pairs"] == 40922
    assert (r.metrics["forecastable_segments"], r.metrics["partial_pqi_count"]) == (8634, 5456)
    assert forecast_model_profile(manager, a.meta, forecast_version="v3_5")["cached_ready"]
    unit = next(row["segment_id"] for row in r.rows if row["yearly"])
    long = a.execute(TOOL, {"horizon_years": 5}, {"segment_id": unit, "metric": "PCI"})
    assert long.metrics["cache_hit"] and long.metrics["selected_model"] == v33.AGE
    assert len(long.rows[0]["yearly"]) == 5
    assert not manager.project_dir(ROAD).exists()
    assert (manager.projects_root / ".v3_5_seed_cache").is_dir()
    assert [p.project_id for p in manager.project_identities()] == [ROAD]


def test_migrate_reload_and_train(tmp_path, fast):
    regional(tmp_path)
    path = tmp_path / "state/workbench_sessions.sqlite3"
    path.parent.mkdir(exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE workbench_sessions(session_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
            title TEXT NOT NULL, mode TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            stack_profile TEXT NOT NULL, forecast_version TEXT CHECK (forecast_version IN ('v3_1','v3_3','v3_4')),
            decision_version TEXT)""")
        db.execute(
            "INSERT INTO workbench_sessions VALUES('old','example','原会话','offline','1','1','legacy','v3_4',NULL)"
        )
        db.execute("CREATE INDEX source_project ON workbench_sessions(project_id)")
        old = db.execute("SELECT * FROM workbench_sessions").fetchone()
    with TestClient(workbench(tmp_path)) as c:
        authorize(c)
        assert ok(c.get(API + "/health"))["ui_defaults"] == {
            "forecast_version": "v3_4",
            "decision_version": "v4_1",
        }
        sid = ok(
            c.post(BASE, json={"project_id": REGION, "forecast_version": "v3_5", "decision_version": "v4_1"})
        )["session_id"]
        url = f"{PROJECTS}/{REGION}/forecast_model"
        model = ok(c.get(url + "?forecast_version=v3_5"))
        assert model["recommended_short_term"] == HYBRID_F0 and not model["cached_ready"]
        trained = ok(
            c.post(
                url + "/train",
                json={"expected_version": model["data_version"], "forecast_version": "v3_5"},
                headers=HEADERS,
            )
        )
        assert trained["selected_model"] == HYBRID_F0
        assert ok(c.get(url + "?forecast_version=v3_5"))["cached_ready"]
    with TestClient(workbench(tmp_path)) as c:
        authorize(c)
        state = ok(c.get(f"{BASE}/{sid}"))["state"]
        assert state["enable_triad_forecast_v3_5"] and state["forecast_version"] == "v3_5"
        receipt = receipt_of(chat(c, sid, "做一年 PCI 预测")["turn"], "forecast")
        assert receipt["metrics"]["selected_model"] == HYBRID_F0
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM workbench_sessions WHERE session_id='old'").fetchone() == old
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='source_project'").fetchone()


def test_ui():
    html = (UI / "index.html").read_text().split('id="forecast-version"', 1)[1].split("</select>", 1)[0]
    assert 'value="v3_4" selected' in html and 'value="v3_5">' in html
    run_panel("""
        const metrics = {forecast_release_version:'v3_5', selected_model:'gd_hybrid_f0_v3_5',
          metric:'PCI',cache_hit:true,triad_comparison:{}};
        for(const name of ['hybrid_f0','b3_linear','b4_lgbm']) metrics.triad_comparison[name] = {
          selected_model:'gd_'+name+'_v3_5',mean_q50:90.2,mean_width80:3.4,mean_p_deg:0.13,n_units:25,max_abs_diff_vs_primary:0};
        const receipt = {artifact_kind:'forecast',artifact_id:'a',metrics,l2_preview:[],l2_rows:0};
        renderPanel(root,'forecast',{panels:['forecast'],turns:[{turn:1,receipts:[receipt]}]}, {});
        for (const text of ['一年期三引擎对比','主模型','Hybrid-F0','B3','B4','90.2','命中缓存'])
          assert.ok(root.text().includes(text),text);
    """)
