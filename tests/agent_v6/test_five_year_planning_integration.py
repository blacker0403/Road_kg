"""Real regional planner, bounded wire receipts, local HTTP handoff and Exp-D3."""
import csv
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.server_v6 import create_agent_v6_app
from pavement_knowledge.agent_v6.tools import ToolRegistry, _REGISTRY
from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress
from pavement_knowledge.agent_v6.verifiers import _unsafe_message

PLAN = "generate_maintenance_plan"
BASE = "/api/v6"
LIB = BASE + "/projects/north/libraries"
SCRIPT = Path("scripts/agent_v6/run_exp_d3_five_year_library.py")


@pytest.fixture
def regional(tmp_path):
    file = tmp_path / "input.csv"
    pd.DataFrame([dict(路线编码="R01", 单元编号=f"A{i}", 方向="下行", 车道="行车道",
                       起点桩号=i*1000, 终点桩号=(i+1)*1000, 技术等级="二级公路",
                       路面类型="沥青", 结构类别="路基", 检测年份=y, PCI=92 + (2025-y),
                       RQI=91, RDI=89, SRI=90, PBI=92, PQI=79)
                  for i in range(5) for y in range(2021, 2026)]).to_csv(file, index=False)
    root = tmp_path / "projects"
    confirm_and_ingest("north", file, propose_schema_mapping(file), projects_root=root,
                       purpose="portfolio", parameters=dict(planning=dict(total_yuan=650000)))
    return root


def test_models_and_wire_summary(regional, tmp_path):
    adapter = DomainAdapter("workspace", regional, "north")
    store = ArtifactStore(tmp_path / "state")
    registry = ToolRegistry(adapter, store, "plans")
    assert len(_REGISTRY) == 19
    ids = []
    for model in ("markov", "modified_s", "exponential", "piecewise"):
        r = registry.call(PLAN, dict(decay_model=model, library_years=5, scope=dict(route="R01")))
        assert r.ok, r.error
        ids.append(r.artifact_id)
        assert len(r.model_dump_json()) <= 2500
        assert [y["year"] for y in r.metrics["years"]] == list(range(2026, 2031))
        assert r.metrics["decay_model"] == model
        assert not _unsafe_message(dict(role="tool", content=r.model_dump_json()), ())
        meta = store.meta("plans", r.artifact_id)
        m = meta.key_metrics
        assert meta.scope_summary["decay_model"] == model
        assert m["route_id"] == "R01" and m["origin"] == 2025
        assert m["data_version"] == adapter.data_version and m["parameter_version"] == adapter.parameter_version
        assert sum(y["spend_yuan"] for y in m["years"]) == pytest.approx(m["spend_yuan"])
        assert sum(y["sections"] for y in m["years"]) == m["scheduled_sections"]
        assert m["comparison_summary"]["paired_units"] > 0
        assert len(m["yearly_assessments"]) == 5
        assert {"group", "metric", "target_percent", "percent", "mean_gap", "gap_pp"} <= m["yearly_assessments"][0].keys()
        assert {"pv_yuan", "carbon_t", "improvement", "net_benefit_yuan"} <= m.keys()
        row = store.read("plans", r.artifact_id)[0]
        assert {"demand_year", "basis_year", "estimate_level", "setup_yuan", "pv_yuan", "carbon_t",
                "improvement", "unit_price", "life_years", "before", "after", "options"} <= row.keys()
    diff = registry.call("compare_scenarios_and_sensitivity",
                         dict(artifact_ids=ids[:2], sensitivity_parameter="decay_model"))
    assert diff.ok and store.read("plans", diff.artifact_id)[0]["changed_constraints"] == ["decay_model"]
    assert not registry.call(PLAN, {"decay_model": "other"}).ok
    assert not (regional / "north/libraries").exists()


@pytest.fixture
def host(regional, tmp_path):
    with TestClient(create_agent_v6_app(tmp_path / "state", projects_root=regional, default_mode="offline")) as c:
        c.headers.update({"Origin": "http://testserver", "X-V6-Host-Token": c.get(BASE + "/health").json()["host_token"]})
        yield c


def preview(c):
    sid = c.post(BASE + "/sessions", json=dict(project_id="north")).json()["session_id"]
    response = c.post(f"{BASE}/sessions/{sid}/chat", json={"message": "五年规划"})
    turn = response.json()["turn"]
    assert turn["failure_reason"] is None, turn
    plan = next(r for r in turn["receipts"] if r.get("artifact_kind") == "plan")
    m = plan["metrics"]
    return dict(session_id=sid, artifact_id=plan["artifact_id"], expected_data_version=m["data_version"],
                expected_parameter_version=m["parameter_version"]), m


def test_host_save_page_export_and_guards(host, regional):
    assert host.get(LIB).status_code == 200
    body, m = preview(host)
    assert m["plan_level"] == "L2"
    url = LIB + "/save_from_artifact"
    seed = host.get(LIB.replace("north", "road_kg_default"))
    assert seed.status_code == 200 and seed.json()["libraries"] == []
    assert not (regional / "road_kg_default").exists()
    assert host.post(url.replace("north", "road_kg_default"), json=body).status_code == 422
    assert host.post(url, json=body, headers={"Origin": "http://other"}).status_code == 403
    origin = host.headers.pop("Origin")
    assert host.post(url, json=body).status_code == 403
    host.headers["Origin"] = origin
    token = host.headers.pop("X-V6-Host-Token")
    assert host.post(url, json=body).status_code == 403
    host.headers["X-V6-Host-Token"] = token
    for key in ("expected_data_version", "expected_parameter_version"):
        assert host.post(url, json=body | {key: "stale"}).status_code == 409
    download = host.get(f"{BASE}/sessions/{body['session_id']}/artifacts/{body['artifact_id']}/export.csv")
    assert download.content.startswith(b"\xef\xbb\xbf") and "首次需求年" in download.text
    assert not (regional / "north/libraries").exists()
    response = host.post(url, json=body)
    assert response.status_code == 200, response.text[:500]
    item = response.json()
    key = item["library_id"]
    assert key.startswith("lib_") and item["summary"]["spend_yuan"] == m["spend_yuan"]
    assert host.get(LIB).json()["libraries"][0]["id"] == key
    page = host.get(f"{LIB}/{key}?year=2026&limit=1&offset=0&status=拟安排").json()
    assert len(page["rows"]) == 1 and page["rows"][0]["year"] == 2026
    assert host.get(f"{LIB}/{key}?year=2040").status_code == 422
    saved = host.get(item["export_url"])
    assert saved.content.startswith(b"\xef\xbb\xbf") and "2030" in saved.text
    assert key in saved.headers["content-disposition"]
    assert host.post(url, json=body).json()["library_id"] != key
    assert host.get(item["export_url"]).content == saved.content


def test_exp_d3_outputs(tmp_path):
    assert SCRIPT.is_file()
    subprocess.run([sys.executable, "-B", str(SCRIPT), "--synthetic", "--output-dir", str(tmp_path)], check=True)
    for file, size in [("a_decay_models", 4), ("b_strategies", 5), ("c_budget_frontier", 5),
                       ("_yearly_trajectories", 70)]:
        with (tmp_path / f"exp_d3{file}.csv").open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        assert len(rows) == size
        if size == 70:
            assert {int(r["year"]) for r in rows} == set(range(2026, 2031))
        elif file.startswith("c"):
            assert float(rows[0]["spend_yuan"]) == 0
            assert all(float(r["spend_yuan"]) <= float(r["budget_yuan"]) + .01 for r in rows)
        else:
            assert len({r["budget_yuan"] for r in rows}) == 1
            assert all(r["selected_available"] == "True" for r in rows)
    assert json.loads((tmp_path / "summary.json").read_text())["seed"] == 42
    assert "合成" in (tmp_path / "exp_d3_report.md").read_text()
    for fig in ("fig_5_3_five_year_decay_and_strategy", "fig_5_4_five_year_budget_frontier"):
        for ext in ("svg", "png"):
            assert (tmp_path / f"{fig}.{ext}").stat().st_size > 10000


def test_plan_render_and_manual_handoff(host):
    from test_server_v6 import run_panel
    body, _ = preview(host)
    snapshot = host.get(f"{BASE}/sessions/{body['session_id']}").json()
    run_panel("""
        const snapshot = JSON.parse(readFileSync(0, "utf8"));
        let saved;
        const api = {libraries: async (pid, body) => {
          assert.equal(pid, "north");
          if (body) {
            saved = body;
            return {library_id:"lib_abc", export_url:"/api/v6/projects/north/libraries/lib_abc/export.csv"};
          }
          return {libraries:[{id:"lib_abc", origin:2025, horizon:5, strategy:"quality", spend_yuan:5}]};
        }};
        renderPanel(root, "plan_compare", snapshot, api);
        for (const title of ["分年度规划汇总","分年度目标达标评估","人工确认落库与导出",
                             "首次需求年","实施年份","导出预览 CSV","已存项目库版本","2030"]) {
          assert.ok(root.text().includes(title), title);
        }
        const save = root.all().find(e => e.textContent === "保存为项目库版本");
        assert.ok(!saved && !save.disabled);
        await save.events.click();
        assert.equal(saved.session_id, snapshot.session.session_id);
        assert.equal(saved.expected_data_version, snapshot.state.data_version);
        assert.ok(root.text().includes("lib_abc") && root.text().includes("导出已存 CSV"));
        const list = root.all().find(e => e.tag === "details" && e.text().includes("已存项目库版本"));
        list.open = true;
        await list.events.toggle();
        assert.ok(list.text().includes("导出 CSV"));
        snapshot.session.project_id = "road_kg_default";
        renderPanel(root, "plan_compare", snapshot, api);
        assert.ok(root.text().includes("保存为项目库版本") && !root.text().includes("只读论文基线"));
    """, snapshot)


def test_plan_wire_rejects_disguised_prose_and_unknown_nested_fields():
    from pavement_knowledge.agent_v6.schemas import ToolReceipt
    from pavement_knowledge.agent_v6.transport import InferenceError, _check_egress

    raw = ToolReceipt(ok=True, tool_name=PLAN, artifact_kind="plan", status="complete", summary="plan",
        metrics=dict(years=[dict(year=2026, sections=1, spend_yuan="内部报价", source_file="private.xlsx")],
                     yearly_assessments=[dict(group="/Users/example/data", metric="PQI", percent=93,
                                               requirements=[{"source": "内部报价"}])],
                     route_id="13800138000", data_version="私密", parameter_version="token=xyz",
                     comparison_summary=dict(paired_units=1, pending_categories={"指标待核": 2, "私密": 5})),
        preview=[dict(before="内部报价", after=84, estimate_level="私密", source_locator="A1")])
    clean = sanitize_receipt_for_egress(raw)
    assert clean.metrics["comparison_summary"]["pending_categories"] == {"指标待核": 2}
    assert clean.metrics["yearly_assessments"][0]["percent"] == 93
    assert clean.preview[0]["after"] == 84
    assert all(s not in clean.model_dump_json() for s in ("私密", "内部报价", "private.xlsx", "/Users/", "13800138000", "token="))
    assert sanitize_receipt_for_egress(clean) == clean
    for key, val in [("sections", "内部报价"), ("source_file", "private.xlsx")]:
        bad = clean.model_copy(deep=True)
        bad.metrics["years"][0][key] = val
        message = dict(role="tool", content=bad.model_dump_json())
        with pytest.raises(InferenceError):
            _check_egress([message])
        assert _unsafe_message(message, ())
    msg = dict(role="tool", content=clean.model_dump_json())
    _check_egress([msg])
    assert not _unsafe_message(msg, ())


def test_gate_claims_and_scope_replay(regional, tmp_path):
    from pavement_knowledge.agent_v6.guardrails import CompletionGate
    from pavement_knowledge.agent_v6.schemas import ScopeBinding, SessionState
    from pavement_knowledge.agent_v6.status_bar import refresh

    adapter = DomainAdapter("workspace", regional, "north")
    store = ArtifactStore(tmp_path/"state")
    registry = ToolRegistry(adapter, store, "segment")
    args = dict(library_years=5, decay_model="piecewise", budget_yuan=350000, strategy="performance")
    r = registry.call(PLAN, args | dict(scope={"segment_id": "A1"}))
    assert r.ok and r.metrics["plan_level"] == "L2"
    meta = store.meta("segment", r.artifact_id)
    scope = ScopeBinding(**meta.scope_summary)
    state = SessionState(session_id="segment", active_scope=scope, **registry.binding, required=["plan"])
    refresh(state, [meta])
    gate = CompletionGate(store)
    claim = dict(answer="已列出五年试排。", deliverables=["plan"], artifact_ids=[r.artifact_id], plan_level="L2",
                 horizon_years=5, decay_model="piecewise")
    assert not gate.check(json.dumps(claim), state)[1]
    for change in (dict(decay_model="markov"), dict(horizon_years=1), dict(plan_level="L3")):
        assert gate.check(json.dumps(claim | change), state)[1]
    data, demands, rows = adapter.regional_preview(meta.scope_summary, args)
    assert data["unit_count"] == 1 and {d["segment_id"] for d in demands} == {"A1"}
    assert rows == store.read("segment", r.artifact_id)
    follow = registry.call(PLAN, {"budget_yuan": 400000}, scope=scope)
    assert follow.metrics["decay_model"] == "piecewise"


def test_library_rejects_cross_session_uncommitted_and_l1(host, regional, tmp_path):
    body, _ = preview(host)
    url = LIB + "/save_from_artifact"
    sid = host.post(BASE + "/sessions", json=dict(project_id="north")).json()["session_id"]
    assert host.post(url, json=body | dict(session_id=sid)).status_code == 404
    store = ArtifactStore(tmp_path / "state")
    orphan = ToolRegistry(DomainAdapter("workspace", regional, "north"), store, sid).call(PLAN, {})
    assert orphan.ok
    assert host.post(url, json=body | dict(session_id=sid, artifact_id=orphan.artifact_id)).status_code == 422
    inv = host.post(f"{BASE}/sessions/{sid}/chat", json={"message": "盘点"}).json()["turn"]
    aid = next(r["artifact_id"] for r in inv["receipts"] if r.get("artifact_kind") == "inventory")
    assert host.post(url, json=body | dict(session_id=sid, artifact_id=aid)).status_code == 422
    setting = BASE + "/projects/north/parameters"
    current = host.get(setting).json()
    current["parameters"]["planning"]["total_yuan"] = 0
    assert host.post(setting, json={k: current[k] for k in ("expected_version", "parameters")}).is_success
    assert host.post(url, json=body).status_code == 409
    l1, m = preview(host)
    assert m["plan_level"] == "L1" and host.post(url, json=l1).status_code == 422
    assert not (regional / "north/libraries").exists()


@pytest.mark.parametrize("operation,status", [("aba", 404), ("parameters", 409), ("drift", 422)])
def test_save_rechecks_after_replay(host, regional, monkeypatch, operation, status):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    body, _ = preview(host)
    entered, release = Event(), Event()
    original = DomainAdapter.regional_preview

    def pause(self, *args, **kwargs):
        data, units, rows = original(self, *args, **kwargs)
        entered.set()
        assert release.wait(10)
        if operation == "drift":
            rows[0]["year"] += 1
        return data, units, rows

    monkeypatch.setattr(DomainAdapter, "regional_preview", pause)
    project = BASE + "/projects/north"
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(host.post, LIB+"/save_from_artifact", json=body)
        try:
            assert entered.wait(10)
            if operation == "aba":
                deleted = host.post(project+"/delete", json={"expected_version": body["expected_data_version"]}).json()
                assert host.post(project+"/restore", json={"display_name": "恢复",
                                 "expected_version": deleted["management_version"]}).is_success
            elif operation == "parameters":
                config = host.get(project+"/parameters").json()
                config["parameters"]["planning"]["total_yuan"] = 500000
                assert host.post(project+"/parameters", json={k: config[k] for k in ("expected_version", "parameters")}).is_success
        finally:
            release.set()
        assert task.result().status_code == status
    assert not (regional/"north/libraries").exists()


def test_exp_d3_import_copy_isolated(regional, tmp_path):
    from scripts.agent_v6.run_exp_d3_five_year_library import main

    def snapshot():
        return {p: sha256(p.read_bytes()).digest() for p in regional.rglob("*") if p.is_file()}

    before = snapshot()
    args = ["--project-dir", str(regional), "--project-id", "north", "--output-dir"]
    with pytest.raises(SystemExit):
        main([*args, str(regional/"north/results")])
    out = tmp_path / "study"
    main([*args, str(out)])
    result = json.loads((out/"summary.json").read_text())
    assert not result["synthetic"] and result["common_budget_yuan"] == 650000
    assert len(result["yearly"]) == 70
    assert before == snapshot()


def test_scoped_http_save_replays_model_metric_and_units(host, regional, monkeypatch):
    from pavement_knowledge.agent_v6 import server_v6
    demo = server_v6._workbench_demo

    def scoped(*args, **kwargs):
        result = demo(*args, **kwargs)
        for call in result.get("tool_calls", []):
            fn = call["function"]
            if fn["name"] == PLAN:
                fn["arguments"] = json.dumps(dict(scope=dict(route="R01", segment_id="A2", metric="PQI"),
                    library_years=5, strategy="performance", budget_yuan=350000, decay_model="modified_s"))
        return result

    monkeypatch.setattr(server_v6, "_workbench_demo", scoped)
    body, m = preview(host)
    assert m["decay_model"] == "modified_s" and m["demand_count"] == 1
    response = host.post(LIB+"/save_from_artifact", json=body)
    assert response.status_code == 200, response.text[:300]
    summary = response.json()["summary"]
    assert summary["investment_yuan"] == 350000 and summary["strategy"] == "performance"
    assert summary["decay_model"] == "modified_s" and summary["route_id"] == "R01"
    assert summary["unit_count"] == 1 and summary["preview_scope"]["segment_id"] == "A2"
    path = regional / "north/libraries" / summary["id"]
    assert set(pd.read_parquet(path/"units.parquet").segment_id) == {"A2"}
    assert json.loads((path/"summary.json").read_text()) == summary


def test_counterfactual_cannot_be_saved_as_a_normal_plan(host, regional, monkeypatch):
    from pavement_knowledge.agent_v5 import regional_library
    build = regional_library.build

    def hypothetical(*args, **kwargs):
        data, units = build(*args, **kwargs)
        return data | {"is_counterfactual": True}, units

    monkeypatch.setattr(regional_library, "build", hypothetical)
    body, m = preview(host)
    monkeypatch.setattr(regional_library, "build", build)
    assert host.post(LIB+"/save_from_artifact", json=body).status_code == 422
    assert m["is_counterfactual"] and not (regional/"north/libraries").exists()


def test_project_boundary_and_formula_safe_preview(host, regional, tmp_path):
    from test_server_v6 import import_regional
    second, _ = import_regional(host)
    body, _ = preview(host)
    foreign = LIB.replace("north", second["project_id"])
    assert host.post(foreign + "/save_from_artifact", json=body).status_code == 422
    outside = tmp_path / "external"
    outside.mkdir()
    (regional/"north/libraries").symlink_to(outside, target_is_directory=True)
    assert host.post(LIB+"/save_from_artifact", json=body).status_code == 422
    assert not list(outside.iterdir())
    source = tmp_path / "formula.csv"
    source.write_text("路线编码,单元编号,年份,技术等级,路面类型,PCI\nG1,=1+2,2025,一级公路,沥青,89\n")
    confirm_and_ingest("formula", source, propose_schema_mapping(source), projects_root=regional)
    sid = host.post(BASE+"/sessions", json={"project_id": "formula"}).json()["session_id"]
    turn = host.post(f"{BASE}/sessions/{sid}/chat", json={"message": "五年方案"}).json()["turn"]
    aid = next(r["artifact_id"] for r in turn["receipts"] if r.get("artifact_kind") == "plan")
    content = host.get(f"{BASE}/sessions/{sid}/artifacts/{aid}/export.csv").content.decode("utf-8-sig")
    assert list(csv.DictReader(content.splitlines()))[0]["单元编号"] == "'=1+2"


def test_saved_libraries_remain_inspectable_across_table_rebuilds(host):
    body, _ = preview(host)
    old = host.post(LIB + "/save_from_artifact", json=body).json()
    exported = host.get(old["export_url"]).content
    tables = LIB.removesuffix("libraries") + "tables"
    csv_data = ("路线编码,路线方向,起点桩号,终点桩号,观测年份,地质类型\n"
                "R01,DOWN,0,5000,2025,软土\n").encode("utf-8-sig")
    stage = host.post(tables + "/upload", files={"file": ("环境.csv", csv_data)}).json()
    update = dict(staging_token=stage["staging_token"], role=stage["role"], expected_version=stage["data_version"],
                  mapping=stage["proposal"]["mapping"], unit_hints=stage["proposal"]["unit_hints"])
    changed = host.post(tables + "/confirm", json=update)
    assert changed.status_code == 200, changed.text[:500]
    assert changed.json()["data_version"] != old["summary"]["data_version"]
    index = host.get(LIB)
    assert index.status_code == 200 and index.json()["libraries"] == []
    prior, = index.json()["historical_libraries"]
    assert prior["id"] == old["library_id"] and prior["data_version"] == old["summary"]["data_version"]
    assert host.get(f"{LIB}/{prior['id']}?limit=1").json()["summary"]["data_version"] == prior["data_version"]
    assert host.get(old["export_url"]).content == exported
    fresh, _ = preview(host)
    saved = host.post(LIB + "/save_from_artifact", json=fresh)
    assert saved.status_code == 200, saved.text[:300]
    index = host.get(LIB).json()
    assert [item["id"] for item in index["libraries"]] == [saved.json()["library_id"]]
    assert index["historical_libraries"] == [prior]
