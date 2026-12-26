"""8788 project capabilities, copy-on-write and local presentation."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import json
import re
import sqlite3
import subprocess

from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.agent_v5.config_v5 import MOUNT
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.knowledge_index import KnowledgeIndex
from pavement_knowledge.agent_v6.tools import export_openai_tools
from test_document_pipeline_and_vision import host, photo, vlm
from test_server_v6 import (BASE, DEFAULT, PROJECTS, UI, chat, client, new_session, ok, run_panel,
                            upload_material, workbench)
from test_supplemental_tables import STRUCTURE, TRAFFIC, inspections, project, sheet
from test_unified_5310_tables import ENV, HERE, LOCATION, MAINTENANCE, SLOTS

SEED = PROJECTS + "/" + DEFAULT
PREFIX = "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"


def database_identity():
    path = MOUNT["database"]
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest(), path.stat().st_mtime_ns


@pytest.fixture(scope="module", autouse=True)
def immutable_seed():
    before = database_identity()
    yield
    assert database_identity() == before


def test_gets_and_frozen_research_do_not_materialize(client, tmp_path):
    seed, = ok(client.get(PROJECTS))["projects"]
    assert seed["seed_backed"] and not seed["has_overlay"] and seed["management_version"]
    assert ok(client.get(SEED + "/parameters"))["expected_version"]
    assert set(ok(client.get(SEED + "/tables"))["roles"]) == SLOTS
    assert not ok(client.get(SEED + "/materials"))["items"]
    assert not ok(client.get(SEED + "/libraries"))["libraries"]
    profile = ok(client.get(SEED + "/knowledge_profile"))
    assert set(profile["readiness"]) == (SLOTS - {"inspection_append"}) | {"inspection"}
    assert profile["readiness"]["inspection"] and profile["seed_backed"] and not profile["has_overlay"]
    assert all(type(v) is bool for v in profile["readiness"].values())
    assert not profile["material_count"] and not profile["vector_indexed_count"]
    assert ok(client.get(BASE))["sessions"] == []
    sid = ok(client.post(BASE, json={"project_id": DEFAULT, "stack_profile": "research_v4"}))["session_id"]
    state = ok(client.get(BASE + "/" + sid))["state"]
    assert state["corpus_version"] == "v4_2" and state["forecast_version"] == "v3_3" and state["decision_version"] == "v4"
    assert not (tmp_path / "projects" / DEFAULT).exists()


def delegated_binding(client, sid, root):
    chat(client, sid, "委托审校当前证据")
    with sqlite3.connect(root / "state/v6_subagents.sqlite3") as db:
        return json.loads(db.execute("SELECT binding_json FROM subagent_runs ORDER BY created_at DESC LIMIT 1").fetchone()[0])


def test_8788_standard_session_v43_flags_persist_across_restart(client, tmp_path, monkeypatch):
    assert FeatureFlags().default_corpus_version == "v4_1"
    assert ContextManager().prefix_sha256 == PREFIX and len(export_openai_tools()) == 19
    sid = new_session(client)
    state = ok(client.get(BASE + "/" + sid))["state"]
    assert state["corpus_version"] == "v4_3" and state["enable_pcst_subgraph"]
    with sqlite3.connect(tmp_path / "state/v6_sessions.sqlite3") as db:
        binding = json.loads(db.execute("SELECT binding FROM sessions WHERE sid=?", (sid,)).fetchone()[0])
        assert binding["flags_sha256"] == FeatureFlags(default_corpus_version="v4_3").flags_sha256
    seen = []
    original = KnowledgeIndex.lookup_normative_clauses
    def observe(index, *args, **kwargs):
        seen.append((index.standards.corpus_version, index.flags.enable_pcst_subgraph))
        return original(index, *args, **kwargs)
    monkeypatch.setattr(KnowledgeIndex, "lookup_normative_clauses", observe)
    with TestClient(workbench(tmp_path)) as resumed:
        resumed.headers["X-V6-Host-Token"] = ok(resumed.get("/api/v6/health"))["host_token"]
        turn = chat(resumed, sid, "查询微表处规范条款")["turn"]
        assert any(r["ok"] and r["artifact_kind"] == "normative_refs" for r in turn["receipts"])
        delegated = delegated_binding(resumed, sid, tmp_path)
        assert delegated["corpus_version"] == "v4_3" and delegated["enable_pcst_subgraph"]
    assert seen and set(seen) == {("v4_3", True)}
    assert not (tmp_path / "projects" / DEFAULT).exists()


def test_concurrent_overlay_keeps_seed_grain_and_reopens(tmp_path):
    from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager
    manager = UnifiedProjectManager(WorkspaceManager(tmp_path / "projects"))
    original = manager.get_project(DEFAULT)
    assert original.data_source == "read_only_mount"
    root = manager.project_dir(DEFAULT)
    assert not root.exists()
    with ThreadPoolExecutor(max_workers=3) as pool:
        metas = list(pool.map(manager.ensure_overlay, [DEFAULT] * 3))
    assert len({m.data_version for m in metas}) == 1
    assert manager.has_overlay(DEFAULT) and manager.get_project(DEFAULT).data_source == "project_parquet"
    for name in ("metadata.json", "base_panel.parquet", "base_units.parquet", "initial_panel.parquet"):
        assert (root / name).is_file() or (root / "supplemental" / name).is_file()
    panel = manager.units(DEFAULT, history=True)
    assert panel.inspection_id.is_unique and set(panel.as_of_year) == set(original.years)
    assert len(manager.units(DEFAULT)) == panel.as_of_year.eq(max(original.years)).sum()
    adapter = DomainAdapter("workspace", manager.projects_root, DEFAULT)
    assert adapter.has_overlay and adapter.supports_decay_model
    sample = panel.loc[panel.pci_standard_t.notna() & panel.segment_id.notna()].iloc[0]
    row, = adapter.execute("query_measured_records", {}, {"segment_id": sample.segment_id, "year": int(sample.as_of_year)}).rows
    assert row["fact_id"] == sample.inspection_id and row["value"] == pytest.approx(sample.pci_standard_t)


def test_rename_and_parameters_bind_version_without_touching_the_mount(client, tmp_path):
    seed, = ok(client.get(PROJECTS))["projects"]
    params = ok(client.get(SEED + "/parameters"))
    old_session = new_session(client)
    change = {"expected_version": seed["management_version"], "display_name": "现场养护项目"}
    assert client.post(SEED + "/rename", json=change | {"expected_version": "stale"}).status_code == 409
    assert not (tmp_path / "projects" / DEFAULT).exists()
    renamed = ok(client.post(SEED + "/rename", json=change))
    assert renamed["display_name"] == "现场养护项目"
    body = {"expected_version": params["expected_version"], "parameters": params["parameters"] | {"width_m": 4.0}}
    updated = ok(client.post(SEED + "/parameters", json=body))
    assert updated["parameters"]["width_m"] == 4 and client.post(SEED + "/parameters", json=body).status_code == 409
    assert ok(client.get(BASE + "/" + old_session))["read_only"]
    reopened, = ok(client.get(PROJECTS))["projects"]
    assert reopened["has_overlay"] and reopened["seed_backed"] and reopened["display_name"] == renamed["display_name"]
    assert reopened["parameter_version"] == updated["parameter_version"]
    sid = ok(client.post(BASE, json={"project_id": DEFAULT, "stack_profile": "research_v4"}))["session_id"]
    state = ok(client.get(BASE + "/" + sid))["state"]
    assert state["has_overlay"] and state["forecast_version"] == "v3_3_regional"
    assert state["decision_version"] == "agent_v5_regional_library"
    delegated = delegated_binding(client, sid, tmp_path)
    assert delegated["forecast_version"] == state["forecast_version"]
    assert delegated["decision_version"] == state["decision_version"]


def test_seven_slots_end_to_end_and_scoped_diagnosis(tmp_path, client):
    manager = project(tmp_path, inspections(2022))
    project_url = PROJECTS + "/test"
    url = project_url + "/tables"
    files = {
        "inspection_append": inspections(2024),
        "distress_detail": [[*LOCATION, "检测年份", "龟裂", "修补痕迹"], [*HERE, 2024, 1, 2]],
        "section": [["路线编码", "起点桩号", "终点桩号", "通车年份"], ["S14", 587000, 587100, 2018]],
        "structure": [STRUCTURE, ["S14", "UP", 587000, 587100, "沥青", "路基", 12, 30, 8, 50, "AC", "基层", None]],
        "traffic": [TRAFFIC, ["S14", "UP", 587000, 587100, 2022, 2000, 200, 10, "甲乙"]],
        "environment": [ENV, ["S14", "UP", 587000, 587100, 2023, "多雨区", "季冻区", 2000, 1, -5, 35, "洪涝", "软土", 200]],
        "maintenance_history": [MAINTENANCE, [*HERE, 2023, "普通微表处", 1, "合同", 12345, "参考报价"]],
    }
    for role, rows in files.items():
        path = sheet(tmp_path, role, rows)
        staged = ok(client.post(url + "/upload", files={"file": (path.name, path.read_bytes())}))
        assert staged["role"] == role
        body = dict(staging_token=staged["staging_token"], expected_version=staged["data_version"],
                    role=role, mapping=staged["proposal"]["mapping"], unit_hints=staged["proposal"]["unit_hints"])
        ok(client.post(url + "/preview_join", json=body))
        result = ok(client.post(url + "/confirm", json=body))
    profile = ok(client.get(project_url + "/knowledge_profile"))
    assert not profile["seed_backed"] and not profile["has_overlay"]
    assert set(profile["readiness"]) == SLOTS - {"inspection_append"} | {"inspection"}
    assert all(profile["readiness"].values()) and profile["local_case_count"] == 1
    assert profile["conflict_count"] == result["summary"]["conflict_count"]
    adapter = DomainAdapter("workspace", manager.projects_root, "test")
    metrics = adapter.execute("inspect_project_inventory", {}, {}).metrics
    assert metrics["distress_diagnosis"]["requires_dual_point_coring"]
    assert "soft_subgrade" in metrics["environment_risk_tags"]
    early = adapter.execute("inspect_project_inventory", {}, {"as_of_year": 2022}).metrics
    assert not early.get("distress_diagnosis") and not early.get("environment_risk_tags")


def test_no_inline_style_or_html_injection_and_all_js_parse():
    for file in UI.rglob("*"):
        if file.suffix not in (".js", ".html"):
            continue
        text = file.read_text()
        assert "innerHTML" not in text and not re.search(r"""\bstyle\s*=|setAttribute\(\s*['"]style['"]|\.style\.""", text)
        if file.suffix == ".js":
            subprocess.run(["node", "--check", str(file)], check=True)
    files = " ".join(f.read_text() for f in UI.glob("*.js"))
    assert all(k in files for k in ("knowledge_profile", "summarize_vision", "vision_status", "chunk_count"))
    assert not any(k in files for k in ("默认路网只读基线保护", "只读示范数据"))


def test_parameter_first_write_and_image_profile_follow_active_materials(host, vlm, tmp_path):
    client, other_url, _ = host
    params = ok(client.get(SEED + "/parameters"))
    assert not (tmp_path / "projects" / DEFAULT).exists()
    body = dict(expected_version=params["expected_version"], parameters=params["parameters"] | {"width_m": 3.75})
    assert ok(client.post(SEED + "/parameters", json=body))["parameters"]["width_m"] == 3.75
    assert ok(client.get(SEED + "/knowledge_profile"))["has_overlay"]
    vlm["status"] = 400
    item = ok(upload_material(client, SEED + "/materials?allow_vision=true", "现场.jpg", photo(), route_id=None))
    url = SEED + "/materials/" + item["id"]
    assert ok(client.get(SEED + "/knowledge_profile"))["vision_summary_counts"] == {"endpoint_vision_disabled": 1}
    vlm["status"] = 200
    assert ok(client.post(url + "/summarize_vision"))["vision_status"] == "ok"
    profile = ok(client.get(SEED + "/knowledge_profile"))
    assert profile["vision_summary_counts"] == {"ok": 1}
    assert profile["material_count"] == profile["vector_indexed_count"] == 1
    assert not ok(client.get(other_url))["items"]
    ok(client.post(url + "/active", json={"active": False}))
    after = ok(client.get(SEED + "/knowledge_profile"))
    assert not after["vision_summary_counts"] and after["vector_indexed_count"] == after["material_count"] == 0


@pytest.mark.parametrize("requested", [1, 5])
def test_first_library_save_replays_the_original_sections_before_copying(tmp_path, client, requested):
    sid = new_session(client)
    turn = chat(client, sid, "五年养护规划" if requested == 5 else "生成方案和预算比较")["turn"]
    preview = next(r for r in turn["receipts"] if r.get("artifact_kind") == "plan")
    m = preview["metrics"]
    assert m["model"] == "SectionalMILP" and m["scheduled_sections"] > 0
    path = SEED + "/libraries"
    body = dict(session_id=sid, artifact_id=preview["artifact_id"], expected_data_version=m["data_version"],
                expected_parameter_version=m["parameter_version"])
    headers = {"origin": "http://testserver"}
    assert client.post(path + "/save_from_artifact", json=body | {"expected_parameter_version": "stale"},
                       headers=headers).status_code == 409
    assert not (tmp_path / "projects" / DEFAULT).exists()
    saved = ok(client.post(path + "/save_from_artifact", json=body, headers=headers))
    assert saved["summary"]["model"] == m["model"]
    assert saved["summary"]["horizon"] == 1 and m.get("requested_horizon", 1) == requested
    assert saved["summary"].get("requested_horizon", 1) == requested
    assert saved["summary"]["spend_yuan"] == m["spend_yuan"]
    entry, = ok(client.get(path))["libraries"]
    assert entry["id"] == saved["library_id"]
    page = ok(client.get(path + "/" + entry["id"], params={"year": m["as_of_year"] + 1}))
    assert page["count"] == m["scheduled_sections"]
    assert page["rows"][0]["section_id"] == preview["l2_preview"][0]["section_id"]
    assert page["rows"][0]["section_id"] in client.get(saved["export_url"]).content.decode("utf-8-sig")
    assert ok(client.get(SEED + "/knowledge_profile"))["has_overlay"]
    assert client.post(path + "/save_from_artifact", json=body, headers=headers).status_code == 409


def test_adaptive_panels_follow_evidence_and_keep_project_text_inert():
    index = KnowledgeIndex(flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False),
                           corpus_version="v4_3")
    result = index.lookup_normative_clauses("CLS_JTGT_5310_2026_0096_5_2_1")
    example = dict(artifact_kind="normative_refs", artifact_id="art_123", metrics=result.metrics,
                   l2_preview=result.rows, l2_rows=len(result.rows))
    run_panel("""
    const pcst = JSON.parse(readFileSync(0, 'utf-8'));
    const snapshot = {selected_turn:1, panels:['normative_docs','inventory_measured','historical_cases','screening_voi','plan_compare'],
      turns:[{turn:1,receipts:[pcst]}],session:{project_id:"road_kg_default",session_id:"wb_project"}};
    renderPanel(root,'normative_docs',snapshot,{});
    assert.match(root.text(), /PCST/);
    const links = root.all().filter(c => c.tag === "a" && c.href?.startsWith("#"));
    assert.ok(links.length>=3);
    assert.ok(links.every(c => root.all().some(t=>t.id===c.href.slice(1))));
    assert.ok(links.some(c=>c.text().includes("表3.5.2")));
    assert.ok(!root.text().includes("K4.2"));
    const testArtifact = (panel,kind,metrics,rows) => {
      const art = {artifact_id:'art_88',artifact_kind:kind,metrics,l2_preview:rows,l2_rows:rows.length};
      snapshot.turns[0].receipts=[art];
      renderPanel(root,panel,snapshot,{});
      return root.text();
    }
    let out = testArtifact('normative_docs','project_documents',{},[{
      doc_id:'x',filename:'私有资料',available_year:2025,locator:'第 5–12 行',chunk_kind:'table',
      section_path:['一级标题', '二级标题'], text:'<untrusted_source>危险测试 &lt;x&gt;</untrusted_source>',
      parent_excerpt:'<untrusted_source>原文 &lt;img src=x&gt;</untrusted_source>',vision_status:'ok'}]);
    for (const s of ['已摘要','一级标题','二级标题','表格','危险测试 <x>', '原文 <img src=x>']) assert.ok(out.includes(s), s);
    assert.ok(!root.all().some(n=>n.tag==='img'));
    out = testArtifact('historical_cases','historical_cases',{case_source:'project_local'},[{
      case_id:'X',case_origin:'project_local',before_eval_year:2022,reported_year:2023,after_eval_year:2024}]);
    for (const s of ['本地案例','2022','2023','2024']) assert.ok(out.includes(s), s);
    const cues = {distress_diagnosis:{has_alligator_crack:true,has_patch_trace:true,requires_dual_point_coring:true,requires_pretreatment:true},environment_risk_tags:['freeze_thaw','soft_subgrade','high_rainfall']};
    out = testArtifact('inventory_measured','inventory',{...cues,supplemental_tables:{active_table_count:3,conflict_count:2,distress_matched_rows:3,maintenance_history_matched_rows:5,environment_matched_rows:2,local_case_count:1}},[{file:'一',sheet:'二',role:'maintenance_history'}]);
    for (const s of ['龟裂','双点','修补痕迹','预处理','冻融','软土','高降雨','冲突 2','建养历史台账表']) assert.ok(out.includes(s), s);
    out = testArtifact('screening_voi','screening',{},[{...cues,segment_id:'S1',L1:'screenable'}]);
    assert.match(out, /冻融/);
    out = testArtifact('inventory_measured','inventory',{distress_diagnosis:{has_patch_trace:true}},[{file:'一',sheet:'二'}]);
    assert.ok(out.includes('修补痕迹')&&!out.includes('双点')&&!out.includes('预处理'));
    out=testArtifact('plan_compare','plan',{plan_level:'L2',scheduled_sections:2,parameter_version:'1',data_version:'2',years:[]},[]);
    assert.ok(out.includes('保存为项目库版本'));
    assert.ok(!out.includes('只读论文基线'));
""", example)


def test_rejected_uploads_never_publish_a_seed_overlay(client, tmp_path):
    root = tmp_path / "projects" / DEFAULT
    sid = new_session(client)
    initial = ok(client.get(SEED + "/parameters"))["expected_version"]
    uploads = [
        ("/materials", "wrong.exe", b"bad", {}),
        ("/materials", "wrong.txt", b"note", {"route_id": "other_route"}),
        ("/materials", "wrong.txt", b"note", {"segment_id": "missing"}),
        ("/materials", "empty.docx", b"invalid", {"note": ""}),
        ("/tables/upload", "wrong.txt", b"wrong", {}),
        ("/tables/upload", "broken.xlsx", b"not an xlsx", {}),
    ]
    for route, name, content, scope in uploads:
        if route == "/materials":
            response = upload_material(client, SEED + route, name, content, **({"route_id": None} | scope))
        else:
            response = client.post(SEED + route, files={"file": (name, content)})
        assert response.status_code == 422, response.text[:150]
        assert not root.exists(), name
        assert not ok(client.get(SEED + "/knowledge_profile"))["has_overlay"]
        assert ok(client.get(SEED + "/parameters"))["expected_version"] == initial
        assert not ok(client.get(BASE + "/" + sid))["read_only"]


def test_upload_dialog_discloses_and_sends_only_the_selected_vision_mode():
    run_panel("""
        import {openMaterialsDialog} from './app/agent_v6/project_dialogs.js';
        Object.assign(Element.prototype, {
          isConnected: true, remove() { this.isConnected = false; },
          showModal() { this.open = true; }, getAttribute(k) { return this.attrs[k]; },
        });
        Object.defineProperty(Element.prototype, "childElementCount", {get() { return this.children.length; }});
        const calls = [];
        const photo = {filename:"巡查.jpg", id:"b".repeat(64), kind:"inspection", active:true,
          vision_status:"ok", vision_last_attempt_status:"timeout", vision_summary:{summary_zh:"原摘要"}};
        globalThis.fetch = async (url, options) => {
          if (options.method === "POST") calls.push(url);
          return {ok:true, json:async () => options.method ? photo : {items:[photo]}};
        };
        for (const allowed of [false, true]) {
          const dialog = new Element("dialog");
          const contents = dialog.child("div");
          dialog.querySelector = () => contents;
          await openMaterialsDialog(dialog, "test", undefined, allowed);
          assert.ok(dialog.text().includes(allowed ? "图片可能离开本机" : "仅在本机处理图片"));
          assert.equal(dialog.text().includes("刷新视觉摘要"), allowed);
          assert.ok(dialog.text().includes("已保留此前的摘要") && dialog.text().includes("原摘要"));
          const form = dialog.all().find(e => e.tag === "form");
          form.all().find(e => e.type === "file").files = [new File(["sample"], "巡查.jpg")];
          await form.events.submit({preventDefault() {}});
          assert.equal(calls.at(-1), "/api/v6/projects/test/materials?allow_vision=" + allowed);
        }
    """)


def test_guangyun_append_without_id_keeps_same_unit_and_rejects_repeat_year(tmp_path):
    from pavement_knowledge.agent_v6 import supplemental_tables as tables
    from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager

    manager = UnifiedProjectManager(tmp_path / "projects")
    meta = manager.ensure_overlay(DEFAULT)
    panel = manager.units(DEFAULT, history=True)
    match = panel.loc[(panel.route_id == "G80_GUANGYUN") & (panel.direction_code == "DOWN")
                      & (panel.lane_code == "B") & (panel.start_m == 54376) & (panel.end_m == 54500)]
    assert match.segment_id.nunique() == 1
    sid = match.segment_id.iloc[0]
    header = ["路线编码", "路线方向", "车道", "起点桩号", "终点桩号", "评定年份", "PCI", "路面类型"]
    def source(year):
        return sheet(tmp_path, f"补测{year}", [header, ["G80_GUANGYUN", "DOWN", "B", 54376, 54500, year, 82, "沥青"]])
    with pytest.raises(ValueError, match="重复"):
        tables.preview_join(manager, meta, source(int(match.as_of_year.max())))
    tables.commit_table(manager, meta, source(2026))
    latest, = manager.units(DEFAULT).itertuples(index=False)
    assert latest.segment_id == sid and latest.as_of_year == 2026 and not latest.quality_blocked
