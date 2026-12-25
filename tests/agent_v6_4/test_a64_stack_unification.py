"""O1 host bindings, published summaries and local DOM views."""
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import re
from shutil import copyfile
import sqlite3

from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.loop import AgentV6Runtime
from pavement_knowledge.agent_v6.schemas import ScopeBinding
from pavement_knowledge.agent_v6.server_v6 import NewSession, create_agent_v6_app
from pavement_knowledge.agent_v6.subagents import VersionBinding
from pavement_knowledge.agent_v6.tools import _REGISTRY, export_mcp_tools, export_openai_tools
from pavement_knowledge.agent_v6.transport import OfflineMockTransport
from pavement_knowledge.agent_v6_4.stack_unification import STACK_PROFILES, get_stack_profile, load_research_stack_summary
from scripts.agent_v6 import run_cli
from tests.agent_v6.test_aci_tools import TOOL_NAMES
from tests.agent_v6.test_server_v6 import run_panel

API = "/api/v6"
ROAD = "road_kg_default"
PREFIX = "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"


def test_legacy_tools_and_immutable_profiles():
    assert NewSession(project_id=ROAD).stack_profile == get_stack_profile().name == "legacy"
    assert len(_REGISTRY) == len(export_openai_tools()) == len(export_mcp_tools()) == 19
    assert list(_REGISTRY) == [t["name"] for t in export_mcp_tools()] == TOOL_NAMES
    assert [t["function"]["name"] for t in export_openai_tools()] == TOOL_NAMES
    assert ContextManager().prefix_sha256 == PREFIX
    for key, expected in (("legacy", ("v4_1", "v3_1", "v3", "v6_3_1")),
                          ("research_v4", ("v4_2", "v3_3", "v4", "v6_4"))):
        p = get_stack_profile(key)
        assert (p.corpus_version, p.forecast_version, p.decision_version, p.orchestration_version) == expected
        with pytest.raises(FrozenInstanceError):
            p.decision_version = "v5"
    with pytest.raises(TypeError):
        STACK_PROFILES["legacy"] = None
    with pytest.raises(ValueError):
        get_stack_profile("other")


def test_summary_read_only_and_digest_pins(tmp_path):
    root = Path("results/research")
    files = ["knowledge_v4_2/normative_corpus_audit.json", "knowledge_v4_2/exp_k1_plus.json",
             "prediction_v3_3/model_selection_matrix.json",
             "prediction_v3_3/year1_coupling_audit.csv", "decision_v4/d2/dynamic_frontier.csv",
             "decision_v4/d2/robust_comparison.csv", "decision_v4/d2/evpi_evsi_summary.json",
             "decision_v4/d2/evpi_evsi_packages.csv", "decision_v4/d2/jtg5110_kpi_2026_2030.csv"]
    files += [f"{layer}/manifest.json" for layer in ("knowledge_v4_2", "prediction_v3_3", "decision_v4")]
    for name in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        copyfile(root / name, tmp_path / name)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    s = load_research_stack_summary(tmp_path)
    assert {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")} == before
    assert all(s[k] is True for k in ("advisory_only", "is_reference_cost_only", "not_administrative_approval"))
    assert s["knowledge"]["verbatim_matched"] == 3091
    for group in s["knowledge"]["evidence_regions"].values():
        assert sum(group["counts"].values()) == group["pairs"]
    assert s["prediction"]["joint_n"] == 8634 and len(s["prediction"]["dual_track"]) == 2
    d = s["decision"]
    assert len(d["jtg5110_manski_bounds"]) == 5 and sum(d["annual_spend"]) == d["spend_yuan"]
    assert max(r["evsi_yuan"] for r in d["evsi_packages"]) <= d["evpi_yuan"]
    for name in files:
        path = tmp_path / name
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with pytest.raises(ValueError, match="SHA-256"):
            load_research_stack_summary(tmp_path)
        path.write_bytes(original)


def test_server_migration_opt_in_restart_and_d4(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    with sqlite3.connect(state / "workbench_sessions.sqlite3") as db:
        db.execute("""CREATE TABLE workbench_sessions(session_id TEXT PRIMARY KEY, project_id TEXT, title TEXT,
                      mode TEXT, created_at TEXT, updated_at TEXT)""")
        db.execute("INSERT INTO workbench_sessions VALUES('old',?,'old','offline','','')", (ROAD,))

    def app():
        return create_agent_v6_app(state, projects_root=tmp_path / "projects", default_mode="offline")

    url = API + "/sessions"
    with TestClient(app()) as c:
        assert c.get(API + "/health").json()["stack_profile"] == "legacy"
        assert c.get(url).json()["sessions"][0]["stack_profile"] == "legacy"
        assert c.post(url, json={"project_id": ROAD}).json()["stack_profile"] == "legacy"
        assert c.post(url, json={"project_id": ROAD, "stack_profile": "v9"}).status_code == 422
        session = c.post(url, json={"project_id": ROAD, "stack_profile": "research_v4"}).json()
        assert session["stack_profile"] == "research_v4"
        assert c.get(API + "/research_stack/summary").json() == load_research_stack_summary()
        assert c.post(API + "/research_stack/summary").status_code == 405
    with TestClient(app()) as c:
        c.get(API + "/health")
        path = url + "/" + session["session_id"]
        assert c.get(path).json()["session"]["stack_profile"] == "research_v4"
        turn = c.post(path + "/chat", json={"message": "生成五年养护规划方案"}).json()["turn"]
        plan, = [r for r in turn["receipts"] if r["artifact_kind"] == "plan"]
        assert plan["metrics"]["decision_version"] == "v4" and plan["metrics"]["scheduled_sections"] == 61
        assert turn["delivery_status"] == "complete"
    assert not (state / "v6_qwen.sqlite3").exists()


@pytest.mark.parametrize("key", ["legacy", "research_v4"])
def test_cli_binding_and_subagent_version_check(tmp_path, monkeypatch, key):
    captured = []
    monkeypatch.setattr(run_cli, "_interactive", lambda: [])
    def runtime(*args, **kwargs):
        instance = AgentV6Runtime(*args, **kwargs)
        captured.append(instance)
        return instance

    monkeypatch.setattr(run_cli, "AgentV6Runtime", runtime)
    args = ["--backend", "workspace", "--project-id", ROAD, "--source-dir", str(tmp_path / "projects"),
            "--state-dir", str(tmp_path / "state"), "--mode", "offline"]
    run_cli.main(args + ([] if key == "legacy" else ["--stack-profile", key]))
    rt, = captured
    profile = get_stack_profile(key)
    assert rt.stack_profile == key
    adapter = rt.registry.adapter
    assert (adapter.forecast_version, adapter.decision_version) == (profile.forecast_version, profile.decision_version)
    assert getattr(adapter.standards, "corpus_version", "v4_1") == profile.corpus_version
    scope = ScopeBinding()
    binding = rt.registry._subagent_binding(scope)
    assert binding.stack_profile == key
    assert (binding.corpus_version, binding.forecast_version, binding.decision_version) == (
        profile.corpus_version, profile.forecast_version, profile.decision_version)
    assert rt.registry.subagents.check_version(binding, scope=scope) == binding
    with sqlite3.connect(tmp_path / "state/v6_sessions.sqlite3") as db:
        saved = json.loads(db.execute("SELECT binding FROM sessions WHERE sid='cli'").fetchone()[0])
    assert saved.get("stack_profile", "legacy") == key
    if key == "research_v4":
        assert adapter.standards.include_verbatim_verified_pending is True
        with pytest.raises(ValueError, match="stale_version_conflict"):
            VersionBinding.model_validate(binding.model_dump() | {"forecast_version": "v3_1"})
        adapter.decision_version = "v3"
        with pytest.raises(ValueError, match="stale_version_conflict"):
            rt.registry.subagents.check_version(binding, scope=scope)
        with pytest.raises(ValueError, match="会话项目"):
            run_cli.main(args)
    else:
        assert "stack_profile" not in binding.model_dump()


def test_research_runtime_rejects_legacy_adapter(tmp_path):
    adapter = DomainAdapter("workspace", tmp_path / "projects", ROAD)
    with pytest.raises(ValueError, match="stale_version_conflict"):
        AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport(), stack_profile="research_v4")


def test_research_knowledge_and_forecast_read_actual_releases(tmp_path):
    profile = get_stack_profile("research_v4")
    adapter = DomainAdapter("workspace", tmp_path / "projects", ROAD, **profile.adapter_options())
    flags = FeatureFlags(enable_dense_retrieval=False, enable_reranker=False)
    clauses = adapter.execute("lookup_normative_clauses", {"query": "JTG 5210-2018 表4.0.2"}, {}, flags=flags)
    assert clauses.rows and all(r["verbatim_verified"] and r["review_status"] == "pending_review"
                                for r in clauses.rows)
    annual = adapter.execute("run_performance_forecast", {"horizon_years": 1}, {})
    assert annual.metrics["selected_model"] == "annual_v3_3" and annual.metrics["joint_risk_segments"] == 8634
    assert 0 <= annual.metrics["joint_any_exceed_prob"] <= 1
    natural = adapter.execute("run_performance_forecast", {"horizon_years": 5}, {})
    assert natural.metrics["selected_model"] == "appendix_c_modified_s_age"
    assert "joint_any_exceed_prob" not in natural.metrics


def test_native_research_dom():
    ui = Path("app/agent_v6")
    for path in ui.glob("*.js"):
        source = path.read_text()
        assert "innerHTML" not in source and not re.search(r'''\.style\b|setAttribute\(["']style|style\s*=''', source)
    html = (ui / "index.html").read_text()
    assert 'id="stack-profile"' in html and "经典基线 V3" in html and "全栈升级 V4 (K4.2+P3.3+D4)" in html
    run_panel("""
        import {renderResearchSummary} from './app/agent_v6/artifact_views.js';
        const summary = JSON.parse(readFileSync(0, 'utf8'));
        renderResearchSummary(root, summary);
        for (const phrase of ['K4.2', 'POS_L1', 'BND_ADVISORY', 'NEG', '待人工签认', 'P3.3', 'Copula', '自然轨', 'MILP', 'Minimax',
                              'CVaR', 'EVPI', 'EVSI', 'JTG 5110', 'Manski', '6,649,256.25', '2030']) {
          assert.ok(root.text().includes(phrase), phrase);
        }
        const receipt = {artifact_id:'a', artifact_kind:'normative_refs', l2_preview:[{
          retrieval_tier:'verbatim_verified_pending_human_signoff', verbatim_verified:true,
          anchor_verified:true, text:'<img src=x>', standard_code:'JTG 5210-2018'}]};
        renderPanel(root,'normative_docs',{panels:['normative_docs'],turns:[{turn:1,receipts:[receipt]}]}, {});
        assert.match(root.text(), /逐字匹配/);
        assert.match(root.text(), /待人工签认/);
        assert.equal(root.all().some(n => n.tag === 'img'), false);
    """, load_research_stack_summary())
