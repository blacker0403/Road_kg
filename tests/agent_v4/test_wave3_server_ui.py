"""HTTP integration against local models and temporary V4 state. No real HTTP transport."""
import json
from pathlib import Path
import re
from shutil import which
import sqlite3
import subprocess
from urllib.parse import unquote, urlsplit

from fastapi.testclient import TestClient
import httpx
import pytest

from pavement_knowledge.agent_v4 import EMPTY, MOUNT as MOUNT_PATHS, ROAD, ROOT, llm_client, server_uploads
from pavement_knowledge.agent_v4.llm_client import DEFAULT_LEDGER, INTERACTIVE_MAX_CALLS, LLMUsageLedger, MAX_CALLS
from pavement_knowledge.agent_v4.planner import HIR
from pavement_knowledge.agent_v4.schemas import ProjectMetadata, SchemaMappingProposal, ToolReceiptV4
from pavement_knowledge.agent_v4.server import create_agent_v4_app
from test_wave1_tools import external_frame, isolated

API = "/api/v4"
PROJECTS = API + "/projects"
MOUNT = PROJECTS + "/" + ROAD
SESSIONS = API + "/sessions"
ROUTE = "G80_GUANGYUN"


@pytest.fixture(autouse=True)
def no_production_io(tmp_path, monkeypatch):
    connect = sqlite3.connect
    before = DEFAULT_LEDGER.stat() if DEFAULT_LEDGER.exists() else None

    def checked(path, *args, **kwargs):
        target = unquote(urlsplit(str(path)).path) if kwargs.get("uri") else path
        assert Path(target).resolve().is_relative_to(tmp_path.resolve()), path
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", checked)
    monkeypatch.setattr(llm_client, "load_llm_settings", lambda root: {})
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *a: pytest.fail("External HTTP disabled"))
    yield
    assert (DEFAULT_LEDGER.stat() if DEFAULT_LEDGER.exists() else None) == before


@pytest.fixture
def client(tmp_path):
    with TestClient(create_agent_v4_app(db_dir=tmp_path/"db", projects_root=tmp_path/"projects",
                                       ledger_path=tmp_path/"usage.sqlite3", mode="offline")) as c:
        yield c


def ok(response):
    assert response.status_code == 200, response.text[:800]
    return response.json()


def new(client, project=EMPTY):
    sid = ok(client.post(SESSIONS, json={"project_id": project}))["session_id"]
    return f"{SESSIONS}/{sid}"


def chat(client, session, message, mode="offline"):
    turn = ok(client.post(session + "/chat", json=dict(message=message, mode=mode)))
    assert turn["answer"] and turn["verification"]["ok"] and turn["llm_mode"] == mode
    assert {"intent", "tool_calls", "receipts", "execution_modes", "plan_events", "latest_plan_id",
            "invalidated", "reused", "llm_usage", "constraints", "delivery", "active_tab_hint"} <= turn.keys()
    return turn


def upload(client, frame):
    files = {"file": ("地区检测.csv", frame.to_csv(index=False).encode("utf-8-sig"), "text/csv")}
    data = ok(client.post(PROJECTS + "/upload", files=files))
    proposal = SchemaMappingProposal.model_validate(data["proposal"])
    assert proposal.profile["row_count"] == len(frame) and proposal.file_path == "地区检测.csv"
    return dict(staging_token=data["staging_token"], mapping=proposal.mapping)


def test_static_assets_health_and_project_inventory(client, tmp_path):
    response = client.get("/", follow_redirects=False)
    assert response.is_redirect and response.headers["location"] == "/agent_v4/"
    page = client.get("/").text
    assert "公路养护通用决策智能体 V4" in page
    assert "DeepSeek AI 模式" in page and 'data-mode="offline"' not in page
    assert '<section id="science" hidden' in page and 'aria-controls="science"' in page
    ids = re.findall(r'\sid="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r'<use href="#([^"]+)"', page)) <= set(ids)
    for tab in ("forecast", "knowledge", "optimization", "compare", "ledgers"):
        assert f'id="tab-{tab}"' in page
    for name in ("index.html", "styles.css", "app.js"):
        r = client.get("/agent_v4/" + name)
        assert r.status_code == 200 and r.text.strip()
        assert "https://" not in r.text and "http://" not in r.text
        assert "access-control-allow-origin" not in r.headers
    assert client.get("/research_v2/").status_code == client.get("/api/v3_research/health").status_code == 404
    health = ok(client.get(API + "/health"))
    assert health["status"] == "ok" and health["forecast_bundle_available"] and health["project_count"] == 2
    assert health["llm"] == dict(used=0, max_calls=260, ready=False, default_mode="offline")
    with TestClient(create_agent_v4_app(db_dir=tmp_path/"live_db", projects_root=tmp_path/"live_projects",
                                        ledger_path=tmp_path/"live_usage.sqlite3")) as default_app:
        assert ok(default_app.get(API + "/health"))["llm"]["default_mode"] == "live"
    projects = ok(client.get(PROJECTS))["projects"]
    assert [p["project_id"] for p in projects] == [EMPTY, ROAD]
    assert ROUTE in projects[1]["route_ids"] and projects[1]["unit_count"] > 0
    assert not (tmp_path/"usage.sqlite3").exists()


@pytest.mark.parametrize("section,name", [
    ("active", "configs/decision_v3/treatment_lcca_catalog.yaml"),
    ("artifacts", "results/research/decision_v3/manifest.json"),
])
def test_mounted_release_isolates_cache_and_plans(client, monkeypatch, section, name):
    from pavement_knowledge.agent_v4 import workspace_manager
    from pavement_knowledge.agent_v4.session_state import SessionStateV4, SolverCache
    from pavement_knowledge.agent_v4.workbench_plans import PlanViews
    from pavement_knowledge.core.hashing import sha256

    agent = client.app.state.agent
    manager = agent.manager
    old = manager.get_project(ROAD)
    legacy = manager.project_dir(ROAD)/"plans"/"plan_v1"
    legacy.mkdir(parents=True)
    (manager.plans_dir(ROAD)/"plan_v2").mkdir(parents=True)
    state = SessionStateV4(session_id="same", project_id=ROAD, input_data_version=old.data_version)
    state.update_context({"budget_yuan": 5_000_000})
    previous = SolverCache(agent.store, state).keys

    lock = workspace_manager.mainline_lock(ROOT)
    lock[section][name] = "0"*64
    monkeypatch.setattr(workspace_manager, "mainline_lock", lambda root: lock)
    with pytest.raises(ValueError, match="differs from its seal"):
        manager.get_project(ROAD)
    monkeypatch.setattr(workspace_manager, "sha256", lambda path: "0"*64 if path == ROOT/name else sha256(path))
    current = manager.get_project(ROAD)
    assert current.data_version != old.data_version
    state.input_data_version = current.data_version
    state.update_context({})
    assert all(previous[k] != v for k, v in SolverCache(agent.store, state).keys.items())
    views = PlanViews(manager, current)
    assert views.ids() == [] and views.resolve() == "archived" and legacy.is_dir()
    with pytest.raises(ValueError, match="Unknown or unsafe"):
        views.resolve("plan_v2")


def test_diagnostic_and_current_agent_adapters_are_both_sealed(monkeypatch):
    from pavement_knowledge.core import manifests
    from pavement_knowledge.core.hashing import sha256

    name = "src/pavement_knowledge/agent_v4/tools_prediction_v3_2.py"
    for source in (ROOT/name, ROOT/"archive/pre_p1_20261215"/name):
        monkeypatch.setattr(manifests, "sha256", lambda path: "corrupt" if path == source else sha256(path))
        with pytest.raises(RuntimeError, match="tools_prediction_v3_2.py"):
            manifests.verify_mainline(ROOT)


def test_workbench_budget_edits_and_read_badges():
    # Execute the shipped renderers without starting a browser, server, or remote transport.
    node = which("node") or "/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node"
    if not Path(node).is_file():
        pytest.skip("Node is required to execute the workbench renderers")
    source = (ROOT/"app/agent_v4/app.js").read_text().split('document.addEventListener("click"', 1)[0]
    subprocess.run([node, "-"], input=source + r"""
const assert = require("node:assert/strict");
state = {meta:{project_id:"north",route_ids:["NC-1"]}, catalog:{}, priced:[], routeNames:{}, constraints:{}};
const budget = () => solveForm(state).match(/<input name="budget"[^>]+>/)[0];
assert.match(budget(), /placeholder="[^"]+" value="" required/);
state.meta.unit_count=1;
assert.doesNotMatch(JSON.stringify(tasks()), /473万|500万|350万/);
state.constraints = {budget_yuan:427350,route_ids:["NC-1"],excluded_treatments:["HIR"],min_length_override_m:75};
assert.match(budget(), /value="42.735"/);
let input="42.735";
global.FormData = class { get(k) { return k==="budget" ? input : ""; } getAll() { return []; } };
assert.deepEqual(solveValues({}), {});
assert.deepEqual(solveValues({}, "route_ids"), {route_ids:[]});
input="35";
state.solveDraft = solveValues({}, "budget");
assert.deepEqual(solveValues({}), {budget_yuan:350000});
assert.match(solveForm(state), /value="NC-1" checked/);
assert.match(budget(), /value="35"/);
assert.deepEqual(solveValues({}, "route_ids"), {budget_yuan:350000,route_ids:[]});
assert.deepEqual(solveValues({}, "min_length_override_m"), {budget_yuan:350000,min_length_override_m:null});
state.meta.project_id = ROAD;
assert.match(budget(), /value="35"/);
state.solveDraft = null;
state.constraints = {};
assert.match(budget(), /value="473"/);
const saved = {execution_mode:"archived_query",source_execution_mode:"live_optimization"};
assert.match(badges(saved), /archived_query.*已保存方案.*原始实时优化/);
assert.match(badges({...saved,cached_reuse:true}), /archived_query.*缓存复用/);
""", text=True, check=True)


def test_chat_and_forecast_rendering_for_reported_unit(client):
    node = which("node") or "/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node"
    if not Path(node).is_file():
        pytest.skip("Node is required to execute the workbench renderers")
    sid = "G80_GUANGYUN_DOWN_B_83200_83300"
    forecast = ok(client.get(MOUNT + "/forecast", params=dict(segment_id=sid)))
    annual, path = forecast["annual"][0], forecast["envelope"]
    assert annual["segment_id"] == sid and all(row["units"] == 1 for row in path)
    assert annual["pci_standard_q50"] < annual["pci_standard_t"]
    trajectory = [annual["pci_standard_t"], *(row["pci_stabilized_ipcw"] for row in path)]
    assert len(trajectory) == 6 and all(a >= b for a, b in zip(trajectory, trajectory[1:]))
    turn = chat(client, new(client, ROAD), "你是什么模型？")
    assert turn["active_tab_hint"] is None and not turn["llm_usage"]
    source = (ROOT/"app/agent_v4/app.js").read_text().split('document.addEventListener("click"', 1)[0]
    subprocess.run([node, "-"], input=source + "\nconst [data, turn]=" + json.dumps([forecast, turn]) + r""";
const assert = require("node:assert/strict");
const html = forecastBody(data);
assert.match(html, /年度模型.*中位数/s);
assert.match(html, /马尔可夫.*期望值/s);
assert.match(html, /下降 2.48 分/);
assert.doesNotMatch(html, /曲线出现回升|规划首年的期望值高于基年实测值/);
for (const score of ["88.96", "86.48", ...data.envelope.map(r => r.pci_stabilized_ipcw.toFixed(2))]) assert.ok(html.includes(score));
assert.doesNotMatch(forecastBody({...data,envelope:[]}), /马尔可夫|回升/);
const falling = data.envelope.map((row,i)=>({...row,pci_stabilized_ipcw:88-i}));
assert.doesNotMatch(forecastBody({...data,envelope:falling}), /出现回升|发生回升/);
falling[0].pci_stabilized_ipcw=91;
const above = forecastBody({...data,envelope:falling});
assert.match(above, /规划首年的期望值高于基年实测值/);
assert.doesNotMatch(above, /曲线出现回升/);
assert.doesNotMatch(renderTurn(turn), /核验通过|0 次工具调用/);
assert.match(renderTurn({...turn,intent:"chat",diagnostics:["unknown_receipt"],llm_usage:[{}]}), /不存在的证据/);
""", text=True, check=True)


def test_empty_conversation_and_archive_boundaries(client, tmp_path, isolated):
    root = PROJECTS + "/empty"
    session = new(client)
    assert ok(client.get(session))["turns"] == []
    t = chat(client, session, "微表处的原理是什么？请查规范依据。")
    assert t["intent"] == "chat" and t["receipts"][0]["result"]["cards"]
    assert not t["receipts"][0]["result"]["case_chars"] and not t["llm_usage"]
    for view in ("strip_map", "smaa", "pareto", "forecast", "voi", "ledgers"):
        assert ok(client.get(f"{root}/{view}"))["notice"]
    for view in ("forecast?mode=archived_query", "ledgers/01?plan_id=archived", "pareto?plan_id=archived"):
        assert client.get(f"{root}/{view}").status_code == 422
    assert client.post(root + "/solve_portfolio", json={"budget_yuan": 4730000}).status_code == 422
    assert client.post(SESSIONS + "/unknown/chat", json={"message": "hello"}).status_code == 404
    assert client.get(session + "/export_report").status_code == 422
    assert not (tmp_path/"usage.sqlite3").exists()


@pytest.mark.parametrize("missing", ["database", "forecasts", "env", "invalid_db", "invalid_parquet"])
def test_startup_and_onboarding_without_default_mount(tmp_path, monkeypatch, missing):
    path = tmp_path/("unavailable.parquet" if missing == "invalid_parquet" else "unavailable.duckdb")
    if missing == "env":
        monkeypatch.setenv("PK_DUCKDB_PATH", str(path))
    elif missing == "invalid_parquet":
        path.write_bytes(b"not a Parquet file")
        monkeypatch.setitem(MOUNT_PATHS, "forecasts", path)
    else:
        if missing == "invalid_db":
            path.write_bytes(b"not a DuckDB file")
        monkeypatch.setitem(MOUNT_PATHS, "database" if missing == "invalid_db" else missing, path)
    with TestClient(create_agent_v4_app(db_dir=tmp_path)) as client:
        assert ok(client.get(API + "/health"))["project_count"] == 1
        assert [p["project_id"] for p in ok(client.get(PROJECTS))["projects"]] == [EMPTY]
        assert not ok(client.get(PROJECTS + "/" + EMPTY + "/plans"))["plans"]
        assert chat(client, new(client), "微表处的原理是什么？")["intent"] == "chat"
        body = upload(client, external_frame())
        ok(client.post(PROJECTS + "/north/confirm_mapping", json=body))
        assert [p["project_id"] for p in ok(client.get(PROJECTS))["projects"]] == [EMPTY, "north"]
        assert chat(client, new(client, "north"), "NORTH-17 的工程事实")["receipts"][0]["project_id"] == "north"
    assert path.exists() == missing.startswith("invalid_")


def test_partial_session_solve_merges_constraints_and_allows_explicit_clear(client, isolated):
    root = PROJECTS + "/north"
    ok(client.post(root + "/confirm_mapping", json=upload(client, external_frame())))
    session = new(client, "north")
    assert client.post(session + "/solve", json={}).status_code == 422
    initial = dict(budget_yuan=500000, route_ids=["NORTH-17"], segment_ids=["U0", "U1", "U2", "U3"],
                   allowed_treatments=[HIR], excluded_treatments=["TRT_MICRO_SURFACING"], voi_budget_yuan=40000,
                   min_length_m=100, safety_budget_cap_ratio=.45, route_equity_cap=.9, cost_basis="mid")
    one = ok(client.post(session + "/solve", json=initial))
    assert one["result"]["plan_id"] == "plan_v1"
    before = ok(client.get(session))["constraints"]
    two = ok(client.post(root + "/solve_portfolio", params={"session_id": session.split("/")[-1]},
                         json={"budget_yuan": 420000}))
    assert two["result"]["plan_id"] == "plan_v2"
    assert two["params"] == one["params"] | {"budget_yuan": 420000}
    assert ok(client.get(session))["constraints"] == before | {"budget_yuan": 420000}
    assert two["result"]["selected_treatments"] == initial["allowed_treatments"]
    assert set(two["result"]["evidence_treatments"]) == set(initial["allowed_treatments"])
    failed = ok(client.post(session + "/solve", json={"budget_yuan": 1}))
    assert failed["result"]["solver_status"] == "infeasible"
    assert ok(client.get(session))["constraints"]["budget_yuan"] == 420000
    changed = ok(client.post(session + "/solve", json={"segment_ids": [], "excluded_treatments": None,
                                                       "allowed_treatments": None, "voi_budget_yuan": None}))
    assert changed["result"]["plan_id"] == "plan_v3"
    assert changed["params"]["budget_yuan"] == 420000 and changed["params"]["min_length_override_m"] == 100
    assert all(changed["params"][k] is None for k in ("allowed_treatments", "excluded_treatments",
                                                       "segment_ids", "voi_budget_yuan"))


def test_adjusted_mapping_isolated_chat_and_form_solve(client, tmp_path, isolated):
    root = PROJECTS + "/north"
    frame = external_frame().drop(columns="highway_grade").rename(columns={"pci_standard_t": "原表评定分"})
    body = upload(client, frame)
    folder = tmp_path/"projects"/"_staging"/body["staging_token"]
    assert (folder/"地区检测.csv").is_file()
    assert client.post(root + "/confirm_mapping", json=body).status_code == 422
    body["mapping"]["原表评定分"] = "pci_standard_t"
    body["metadata_overrides"] = {"cost_overrides": {HIR: {"life_years": [6, 3]}}}
    assert client.post(root + "/confirm_mapping", json=body).status_code == 422
    assert not (tmp_path/"projects"/"north").exists() and folder.is_dir()
    body["metadata_overrides"] = {"highway_grade": "expressway", "cost_overrides": {HIR: 87.},
                                  "treatment_overrides": {HIR: {"life_years": [3, 6]}}}
    meta = ProjectMetadata.model_validate(ok(client.post(root + "/confirm_mapping", json=body)))
    assert meta.overrides["treatment_overrides"][HIR]["life_years"] == [3, 6]
    assert meta.route_ids == ["NORTH-17"] and meta.completeness_tier == "no_history" and not folder.exists()
    assert client.post(root + "/confirm_mapping", json=body).status_code == 404
    session = new(client, "north")
    turn = chat(client, session, "NORTH-17 养护需求分析")
    assert turn["constraints"]["route_ids"] == ["NORTH-17"]
    assert all(r["project_id"] == "north" for r in turn["receipts"])
    response = client.post(root + "/solve_portfolio", params={"session_id": session.split("/")[-1]},
                           json={"budget_yuan": 500000, "route_ids": ["NORTH-17"], "skid_priority_tilt": .1,
                                 "voi_budget_yuan": 50000, "min_length_override_m": 100})
    receipt = ToolReceiptV4.model_validate(ok(response))
    assert receipt.is_counterfactual and receipt.execution_mode == "live_optimization"
    assert receipt.project_id == "north" and receipt.result["plan_id"] == "plan_v1"
    assert 0 < receipt.result["spend_yuan"] <= 500000
    assert chat(client, session, "剩余预算是多少？")["latest_plan_id"] == "plan_v1"
    for view in ("strip_map", "smaa?top_k=3", "forecast", "voi?budget_yuan=50000", "unit/U0", "ledgers/01",
                 "plans", "pareto", "pareto?route_id=NORTH-17"):
        response = client.get(f"{root}/{view}")
        assert ok(response)["project_id"] == "north"
        assert not any(word in response.text for word in (ROAD, ROUTE, "phase_a_matrix"))
    assert ok(client.get(root + "/forecast"))["envelope"] == []
    assert client.get(root + "/forecast?mode=archived").status_code == 422
    assert client.get(root + "/ledgers/01?plan_id=archived").status_code == 422
    assert client.get(root + "/strip_map?route_id=" + ROUTE).status_code == 422
    assert client.get(root + "/unit/unknown").status_code == 404
    assert client.post(root + "/solve_portfolio", json={"budget_yuan": 1, "projects_root": "/"}).status_code == 422
    assert ok(client.get(session))["latest_plan_id"] == "plan_v1"
    assert "north" in client.get(session + "/export_report?format=md").text
    solve = root + "/solve_portfolio?session_id=" + session.split("/")[-1]
    revised = {"budget_yuan": 270000, "excluded_treatments": [HIR], "cost_basis": "mid",
               "gap_mode": "pure_candidates"}
    # A single 150 m unit cannot meet any default minimum on this open corridor.
    blocked = ok(client.post(solve, json=dict(revised, segment_ids=["U0"], min_length_override_m=None)))["result"]
    assert blocked["solver_status"] == "infeasible" and blocked["relaxation_suggestions"]
    assert ok(client.get(session))["latest_plan_id"] == "plan_v1"
    second = ok(client.post(solve, json=revised))
    assert second["params"]["min_length_override_m"] == 100
    assert second["result"]["plan_id"] == "plan_v2"
    state = ok(client.get(session))
    assert state["previous_plan_id"] == "plan_v1" and state["constraints"]["excluded_treatments"] == [HIR]
    diff = ok(client.get(root + "/plans/compare?plan_a=plan_v1&plan_b=plan_v2"))
    assert diff["after"]["cost_yuan"] == second["result"]["spend_yuan"]
    assert diff["before"]["cost_yuan"] == receipt.result["spend_yuan"]
    assert ok(client.get(root + "/pareto?plan_id=plan_v2"))["points"][0]["is_counterfactual"]
    assert "plan_v1" in client.get(session + "/export_report?plan_id=plan_v1").text
    assert ok(client.get(session))["latest_plan_id"] == "plan_v2"
    assert client.get(new(client) + "/export_report?plan_id=plan_v1").status_code == 422


@pytest.mark.parametrize("ext", ["csv", "xlsx", "parquet"])
def test_external_path_staged_copy_and_pci_only(client, tmp_path, ext):
    frame = external_frame()[["route_id", "segment_id", "as_of_year", "pci_standard_t"]]
    frame["segment_id"] = "test/" + frame.segment_id
    path = tmp_path / f"local.{ext}"
    getattr(frame, "to_" + ("excel" if ext == "xlsx" else ext))(path, index=False)
    data = ok(client.post(PROJECTS + "/upload", json={"file_path": str(path)}))
    path.unlink()
    root = PROJECTS + "/local"
    ok(client.post(root + "/confirm_mapping", json=dict(staging_token=data["staging_token"],
                                                        mapping=data["proposal"]["mapping"])))
    project = ok(client.get(PROJECTS))["projects"][-1]
    assert project["project_id"] == "local" and project["completeness_tier"] == "pci_only"
    assert ok(client.get(API + "/health"))["project_count"] == 3
    assert ok(client.get(root + "/strip_map"))["units"][0]["safety_recheck"] is None
    unit = ok(client.get(root + "/unit/test/U0"))
    assert unit["rules"]["partial_l1"] and unit["smaa"]["missing_fields"]
    row = unit["forecast"]["annual"][0]
    assert row["pqi"] is None and row["input_mode"] == "pci_fallback"
    assert ok(client.get(root + "/voi"))["missing_fields"]
    assert not ok(client.get(root + "/pareto"))["points"]


def test_malformed_upload_and_cross_project_rejection(client, tmp_path):
    for files in [{"file": ("a.txt", b"not a table")}, {"file": ("x.xlsx", b"not a workbook")}]:
        assert client.post(PROJECTS + "/upload", files=files).status_code == 422
    assert client.post(PROJECTS + "/upload", json={"file_path": "results/research/decision_v3/network_candidates.csv"}).status_code == 422
    assert client.post(PROJECTS + "/local/confirm_mapping",
                       json={"staging_token": "../file", "mapping": {}}).status_code == 422
    sid = new(client).split("/")[-1]
    assert client.post(MOUNT + "/solve_portfolio?session_id=" + sid, json={"budget_yuan": 1}).status_code == 422
    assert client.post(SESSIONS, json={}, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert not (tmp_path/"projects"/ROAD).exists()


def test_binary_upload_staged_in_database_layout_and_partial_voi(tmp_path, monkeypatch, isolated):
    # Mirror the default path shape without touching the production workspace.
    monkeypatch.setattr(server_uploads, "ROOT", tmp_path)
    root = tmp_path / "databases/agent_v4/projects"
    app = create_agent_v4_app(db_dir=tmp_path/"db", projects_root=root, ledger_path=tmp_path/"usage.sqlite3")
    frame = external_frame()
    frame.loc[0, "highway_grade"] = None
    source = tmp_path/"本地路网.xlsx"
    frame.to_excel(source, index=False)
    with TestClient(app) as c:
        up = ok(c.post(PROJECTS + "/upload", files={"file": (source.name, source.read_bytes())}))
        assert (root/"_staging"/up["staging_token"]/source.name).read_bytes() == source.read_bytes()
        url = PROJECTS + "/mixed"
        meta = ok(c.post(url + "/confirm_mapping", json=dict(staging_token=up["staging_token"],
                                                              mapping=up["proposal"]["mapping"])))
        assert meta["source_file"] == source.name and "highway_grade" in meta["missing_fields"]
        result = ok(c.get(url + "/voi?budget_yuan=50000"))
        assert result["omitted_units"] == 1 and result["workorders"] and result["spent_yuan"] <= 50000
        assert all(o["segment_id"] != "U0" for o in result["workorders"])
        assert not (tmp_path/"usage.sqlite3").exists()


def test_matching_mounted_identifiers_do_not_share_data_or_plans(client, isolated):
    frame = external_frame()
    frame["route_id"] = ROUTE
    sid = "G80_GUANGYUN_DOWN_B_82700_82800"
    frame.loc[0, "segment_id"] = sid
    frame.loc[0, "pci_standard_t"] = 71.25
    url = PROJECTS + "/same_codes"
    ok(client.post(url + "/confirm_mapping", json=upload(client, frame)))
    unit = ok(client.get(url + "/unit/" + sid))
    assert unit["facts"]["data_source"] == "project_parquet"
    assert unit["facts"]["units"][0]["pci_standard_t"] == 71.25
    assert unit["rules"]["execution_mode"] == "live_inference"
    forecast = unit["forecast"]
    assert forecast["annual"][0]["ood_warning_level"] == "HIGH_UNSEEN_ROUTE_MODE"
    assert forecast["annual"][0]["as_of_year"] == 2026 and not forecast["envelope"]
    assert unit["portfolio"]["plan_id"] is None and not unit["voi"]["workorders"]
    assert not ok(client.get(url + "/pareto?route_id=" + ROUTE))["points"]
    assert client.get(url + "/strip_map?plan_id=archived").status_code == 422
    assert client.get(url + "/plans/compare?plan_a=archived&plan_b=plan_v1").status_code == 422


def test_non_grid_solve_compare_and_ledger_files(client):
    result = ok(client.post(MOUNT + "/solve_portfolio", json={"budget_yuan": 4730000}))
    receipt = ToolReceiptV4.model_validate(result)
    r = receipt.result
    assert receipt.execution_mode == "live_optimization" and not receipt.is_counterfactual
    assert (r["plan_id"], r["spend_yuan"], r["n_sections"]) == ("plan_v1", 4722662.5, 60)
    assert r["recomputed_spend_error"] == 0 and len(r["ledgers"]) == 6
    plans = ok(client.get(MOUNT + "/plans"))
    assert plans["latest_plan_id"] == "plan_v1" and len(plans["plans"]) == 1
    diff = ok(client.get(MOUNT + "/plans/compare?plan_a=archived&plan_b=plan_v1"))
    assert diff["cost_delta_yuan"] == 4722662.5 - 4987162.5 and diff["section_delta"] == -1
    assert set(diff["removed_units"]) == set(diff["cancellation_reasons"])
    points = ok(client.get(MOUNT + "/pareto"))["points"]
    assert {p["execution_mode"] for p in points} == {"archived_query"}
    for point in [plans["plans"][0], *(p for p in points if p["plan_id"] == "plan_v1")]:
        assert point["execution_mode"] == "archived_query"
        assert point["source_execution_mode"] == receipt.execution_mode
    assert [p["spend_yuan"] for p in points if p["plan_id"] == "plan_v1"] == [4722662.5]
    assert len(ok(client.get(MOUNT + "/ledgers?plan_id=plan_v1"))["ledgers"]) == 6
    for n in range(1, 7):
        url = MOUNT + f"/ledgers/{n:02d}?plan_id=plan_v1"
        preview = ok(client.get(url + "&limit=2"))
        assert 0 < len(preview["rows"]) <= 2 and preview["columns"]
        if n == 6:
            assert "路线分配" in preview["sheets"]
            assert "路线" in ok(client.get(url + "&sheet=路线分配"))["columns"]
        if n in (1, 6):
            file = client.get(url + "&download=1")
            assert file.status_code == 200 and "attachment" in file.headers["content-disposition"]
            assert file.content.startswith(b"PK") if n == 6 else b"section_id" in file.content
    assert client.get(MOUNT + "/ledgers/07").status_code == 422
    assert client.get(MOUNT + "/ledgers/01?plan_id=../plan_v1").status_code == 422


def test_three_turn_chat_resume_and_report(client, tmp_path):
    session = new(client, ROAD)
    facts = chat(client, session, "请分析广云高速的养护需求并筛查可用工法")
    assert len(facts["receipts"]) == 2 and facts["constraints"]["route_ids"] == [ROUTE]
    solved = chat(client, session, "500万元预算，试排连片投资组合")
    pid = solved["latest_plan_id"]
    assert pid and solved["active_tab_hint"] == "optimization"
    report = chat(client, session, "生成年度报告与六张台账")
    assert report["delivery"]["plan_id"] == pid and report["active_tab_hint"] == "ledgers"
    assert len(ok(client.get(session))["turns"]) == 3 and len(ok(client.get(SESSIONS))["sessions"]) == 1
    for ext, marker in (("md", "# 年度路面养护建议报告"), ("html", "<table>")):
        url = session + f"/export_report?format={ext}&plan_id={pid}"
        res = client.get(url)
        assert res.status_code == 200 and marker in res.text and pid in res.text
        assert "行政批复" in res.text and "ledgers/01?" in res.text
        assert "attachment" in client.get(url + "&download=1").headers["content-disposition"]
    assert not (tmp_path/"usage.sqlite3").exists()


def test_scientific_views_and_route_scope(client):
    strip = ok(client.get(MOUNT + "/strip_map", params=dict(route_id=ROUTE, direction="DOWN", lane="B")))
    assert strip["execution_mode"] == "archived_query" and strip["plan_id"] == "archived"
    assert all(u["route_id"] == ROUTE and u["lane"] == "B" for u in strip["units"])
    chosen = next(u for u in strip["units"] if u["treatment_id"])
    sid = chosen["segment_id"]
    unit = ok(client.get(MOUNT + "/unit/" + sid))
    assert unit["portfolio"]["assignment"]["section_id"] == chosen["section_id"]
    for layer in ("facts", "rules", "forecast", "smaa", "portfolio", "voi"):
        assert "execution_mode" in unit[layer]
    assert all(0 <= d["Bel_hard"] <= d["Pl_hard"] <= 1 for d in unit["rules"]["decisions"])
    forecast = ok(client.get(MOUNT + "/forecast", params=dict(route_id=ROUTE, segment_id=sid)))
    assert forecast["execution_mode"] == "archived_query" and len(forecast["envelope"]) == 5
    assert forecast["conformal_summary"]["displayed_units"] == 1
    row = forecast["annual"][0]
    assert row["pci_standard_q10"] <= row["pci_standard_q50"] <= row["pci_standard_q90"]
    route = ok(client.get(MOUNT + "/forecast", params=dict(route_id=ROUTE, target_year=2028)))
    assert len(route["envelope"]) == 2
    assert route["conformal_summary"]["interval_count"] == route["unit_count"] > len(route["annual"])
    live = ok(client.get(MOUNT + "/forecast", params=dict(segment_id=sid, mode="live_inference")))
    assert live["execution_mode"] == "live_inference" and not live["envelope"]
    assert live["uncertainty"]["structure_effective_time_unknown"] == 1
    assert live["uncertainty"]["causal_availability"] in live["notice"]
    assert live["annual"][0]["pci_standard_q50"] == pytest.approx(row["pci_standard_q50"], abs=1e-5)
    ranks = ok(client.get(MOUNT + "/smaa?top_k=8&weight_regime=W_uniform"))
    assert ranks["contested_units"] and len(ranks["rankings"]) == 8
    assert all(sum(r["rank_acceptability"][:8]) == pytest.approx(r["p_top_k"]) for r in ranks["rankings"])
    assert all(len(r["rank_acceptability"]) == ranks["candidate_pool_size"]
               and sum(r["rank_acceptability"]) == pytest.approx(1) for r in ranks["rankings"])
    local = ok(client.get(MOUNT + "/smaa", params=dict(route_id=ROUTE, top_k=3)))
    assert local["execution_mode"] == "live_optimization" and all(
        r["segment_id"].startswith(ROUTE) for r in local["rankings"])
    points = ok(client.get(MOUNT + "/pareto?route_id=" + ROUTE))["points"]
    assert points and all(p["execution_mode"] == "archived_query" for p in points)
    orders = ok(client.get(MOUNT + "/voi", params=dict(budget_yuan=50000, route_ids=ROUTE, refresh=True)))
    assert orders["execution_mode"] == "live_optimization" and orders["spent_yuan"] <= 50000
    assert len(orders["marginal_curve"]) == 4 and {o["route_id"] for o in orders["workorders"]} == {ROUTE}


def test_mode_switch_uses_only_injected_ledger_and_honors_cap(client, tmp_path, monkeypatch):
    monkeypatch.setattr(llm_client, "load_llm_settings", lambda root: dict(
        base_url="https://provider.invalid", model="deepseek-v4-stub", api_key="stub"))

    def respond(self, request):
        payload = json.loads(request.content)
        schema = json.loads(payload["messages"][1]["content"])["schema"]["title"]
        answer = {"intent": "chat"} if schema == "PlanStep" else {"answer": "先核对检测口径。"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    session = new(client)
    chat(client, session, "车辙的成因是什么？")
    assert len(chat(client, session, "如何理解检测口径？", "live")["llm_usage"]) == 2
    assert chat(client, session, "如何理解抗滑？")["turn_idx"] == 3
    assert ok(client.get(API + "/health"))["llm"]["used"] == 2
    path = tmp_path/"usage.sqlite3"
    LLMUsageLedger(path)
    with sqlite3.connect(path) as db:
        db.executemany("INSERT INTO calls(outcome) VALUES (?)", [("mock",)] * (INTERACTIVE_MAX_CALLS-2))
    assert client.post(session + "/chat", json=dict(message="继续", mode="live")).status_code == 429
    assert chat(client, session, "继续")["turn_idx"] == 4
    identity = ok(client.post(session + "/chat", json=dict(message="你是什么模型？", mode="live")))
    assert not identity["llm_usage"] and "deepseek-v4-stub" in identity["answer"]
    assert ok(client.get(API + "/health"))["llm"]["used"] == INTERACTIVE_MAX_CALLS


def test_server_and_cli_share_interactive_ledger_only(tmp_path, monkeypatch):
    from scripts.agent_v4.cli_chat import main

    monkeypatch.setattr(llm_client, "load_llm_settings", lambda root: dict(
        base_url="https://provider.invalid", model="deepseek-test", api_key="stub"))

    def respond(self, request):
        card = json.loads(json.loads(request.content)["messages"][1]["content"])
        reply = {"intent": "chat"} if "tools" in card else {"answer": "核对抗滑指标。"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    evaluation = tmp_path / "llm_usage_v4.sqlite3"
    path = tmp_path / "interactive_llm_usage_v4.sqlite3"
    monkeypatch.setattr(llm_client, "EVAL_LEDGER", evaluation)
    monkeypatch.setattr(llm_client, "DEFAULT_LEDGER", path)
    f8 = LLMUsageLedger(evaluation, max_calls=240, evaluation=True)
    f8.reserve("benchmark", "stub", "f8", 1)
    frozen = evaluation.read_bytes()
    with TestClient(create_agent_v4_app(db_dir=tmp_path)) as local:
        assert local.app.state.agent.client.ledger_path == path
        health = ok(local.get(API + "/health"))["llm"]
        assert health["default_mode"] == "live" and health["used"] == 0 and health["max_calls"] + f8.max_calls == MAX_CALLS
        assert main(["--prompt", "如何理解抗滑？"], db_dir=tmp_path) == 0
        assert ok(local.get(API + "/health"))["llm"]["used"] == 2
        default_turn = ok(local.post(new(local) + "/chat", json=dict(message="如何理解抗滑？")))
        assert default_turn["llm_mode"] == "live" and len(default_turn["llm_usage"]) == 2
        assert ok(local.get(API + "/health"))["llm"]["used"] == 4
        with sqlite3.connect(path) as db:
            db.executemany("INSERT INTO calls(outcome) VALUES (?)", [("mock",)] * (health["max_calls"]-4))
        limited = local.post(new(local) + "/chat", json=dict(message="继续"))
        assert limited.status_code == 429 and "离线" not in limited.text
    assert evaluation.read_bytes() == frozen and f8.calls == 1
    alias = tmp_path/"eval_alias.sqlite3"
    alias.hardlink_to(evaluation)
    with pytest.raises(ValueError, match="F8"):
        LLMUsageLedger(alias)
    with pytest.raises(ValueError, match="F8"):
        create_agent_v4_app(db_dir=tmp_path, ledger_path=evaluation)
    with pytest.raises(ValueError, match="F8"):
        LLMUsageLedger(path, evaluation=True)
    with pytest.raises(ValueError, match="limit"):
        LLMUsageLedger(tmp_path/"custom.sqlite3", INTERACTIVE_MAX_CALLS+1)


def test_offline_override_survives_restart_without_creating_live_ledger(tmp_path):
    path = tmp_path/"ledger"/"usage.sqlite3"
    dirs = dict(db_dir=tmp_path/"db", projects_root=tmp_path/"projects", ledger_path=path)
    with TestClient(create_agent_v4_app(**dirs, mode="live")) as first:
        session = new(first)
        assert ok(first.get(API + "/health"))["llm"]["default_mode"] == "live"
        assert not chat(first, session, "车辙可能有哪些成因？", "offline")["llm_usage"]
    with TestClient(create_agent_v4_app(**dirs)) as second:
        assert ok(second.get(session))["turns"][0]["turn_idx"] == 1
        t = ok(second.post(session + "/chat", json={"message": "请精简这段话。", "mode": "offline"}))
        assert t["turn_idx"] == 2 and t["llm_mode"] == "offline" and not t["llm_usage"]
        assert not path.exists()
