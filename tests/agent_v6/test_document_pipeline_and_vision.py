"""Private project evidence. No test sends a photo or document to a real service."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
from stat import S_IMODE
from threading import Event

from docx import Document
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest

from pavement_knowledge.agent_v6 import document_pipeline as pipeline, knowledge_index as knowledge
from pavement_knowledge.agent_v6 import server_v6, vision_summarizer as vision
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.schemas import ToolReceipt
from pavement_knowledge.agent_v6.tools import export_openai_tools
from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress
from test_knowledge_index import material
from test_server_v6 import API, PROJECTS, import_regional, ok, upload_material


def test_docx_nested_headings_parent_windows_and_repeated_table_headers(tmp_path):
    doc = Document()
    doc.add_heading("第一章", 1)
    doc.add_heading("现场", 2)
    doc.add_paragraph("排水检查。" * 550)
    table = doc.add_table(rows=0, cols=2)
    for i in range(71):
        cells = table.add_row().cells
        cells[0].text, cells[1].text = ("桩号", "病害记录") if not i else (f"K{i:03d}", "纵向裂缝" * 8)
    doc.add_heading("第二章", 1)
    doc.add_paragraph("路面通车")
    source = tmp_path / "巡检.docx"
    doc.save(source)
    chunks = pipeline.chunk_document(source)
    paragraphs = [c for c in chunks if "排水检查" in c["text"]]
    assert len(paragraphs) >= 5 and 1 < len({c["parent_id"] for c in paragraphs}) < len(paragraphs)
    assert all(len(c["text"]) <= 550 and len(c["parent_excerpt"]) <= 1600 for c in paragraphs)
    assert any(len(c["parent_excerpt"]) > len(c["text"]) for c in paragraphs)
    tables = [c for c in chunks if c["chunk_kind"] == "table"]
    assert len(tables) >= 5 and all(c["section_path"] == ["第一章", "现场"] for c in tables)
    assert all(c["text"].startswith("桩号 | 病害记录") and "第 4 块 · 表格第 " in c["locator"] for c in tables)
    assert all(sum(f"K{i:03d}" in c["text"] for c in tables) == 1 for i in range(1, 71))
    assert chunks[-1]["section_path"] == ["第二章"]


@pytest.mark.parametrize("suffix", [".md", ".txt"])
def test_plain_headings_and_table_rows(tmp_path, suffix):
    source = tmp_path / ("交底" + suffix)
    source.write_text("# 道路\n## 支线\n路肩积水。\n\n| 工法 | 位置 |\n|---|---|\n" +
                      "".join(f"| 微表处 | K{i:04d} |\n" for i in range(100)))
    parts = pipeline.chunk_document(source)
    assert any("路肩积水" in c["text"] and c["section_path"] == ["道路", "支线"] for c in parts)
    tables = [c for c in parts if c["chunk_kind"] == "table"]
    assert len(tables) > 1 and all("工法" in c["text"].splitlines()[0] and "行" in c["locator"] for c in tables)
    assert sum(c["text"].count("微表处") for c in tables) == 100


def test_pdf_reuses_page_ocr_and_preserves_page_numbers(tmp_path):
    chunks = pipeline.chunk_document(tmp_path / "source.pdf", legacy_chunks=[
        dict(locator="第 2 页", text="排水\n\n右侧有车辙", ocr=True), dict(locator="第 6 页", text="隧道")])
    assert any(c["locator"].startswith("第 2 页 · 第 ") and c["ocr"] for c in chunks)
    assert any(c["locator"].startswith("第 6 页 · 第 ") and "隧道" in c["text"] for c in chunks)
    assert all("隧道" not in c["parent_excerpt"] for c in chunks if c["ocr"])


class Dense:
    fingerprint = "test-road-3"

    def __init__(self):
        self.calls = []

    def encode(self, texts):
        self.calls.extend(texts)
        return np.asarray([[float("裂缝" in s), float("车辙" in s), 1.] for s in texts], dtype=np.float32)


def db_path(root):
    return root / "materials_index/vec_store.sqlite3"


def test_private_incremental_vec_legacy_and_v2_withdraw_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("PK_V6_EMBED_CACHE_DIR", str(tmp_path / "public"))
    root, other, model = tmp_path / "甲", tmp_path / "乙", Dense()
    first = material(root, "第一份")
    second = material(root, "第二份")
    material(other, "第三份")
    stats = pipeline.sync_project_document_index(root, model)
    assert stats["chunk_count"] == stats["vector_count"] == 2 and stats["dimension"] == 3
    path = db_path(root)
    assert S_IMODE(path.stat().st_mode) == 0o600 and S_IMODE(path.parent.stat().st_mode) == 0o700
    with closing(sqlite3.connect(path)) as db:
        ddl = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"))
        assert {"doc_chunks", "doc_chunks_fts", "index_meta"} <= set(ddl)
        assert any("vec0" in d.lower() and "cosine" in d.lower() for d in ddl.values())
        assert {r[0] for r in db.execute("SELECT doc_id FROM doc_chunks")} == {first.name, second.name}
    model.calls.clear()
    pipeline.sync_project_document_index(root, model)
    assert not model.calls
    (second / "chunks_v2.json").write_text(json.dumps([dict(text="裂缝复核", locator="第 5–6 行",
        section_path=["保密支线"], parent_excerpt="内部原文", chunk_kind="paragraph")]))
    pipeline.sync_project_document_index(root, model)
    assert len(model.calls) == 1 and "裂缝复核" in model.calls[0]
    (first / "withdrawn").touch()
    assert pipeline.sync_project_document_index(root, model)["vector_count"] == 1
    assert first.name not in pipeline.index_stats(root)
    (first / "withdrawn").unlink()
    assert pipeline.sync_project_document_index(root, model)["vector_count"] == 2
    pipeline.sync_project_document_index(other, model)
    assert not path.samefile(db_path(other)) and not (tmp_path / "public").exists()
    assert set(pipeline.index_stats(root)).isdisjoint(pipeline.index_stats(other))


def test_rank_persistent_channels_filters_parent_egress_and_reranker(tmp_path, monkeypatch):
    folder = material(tmp_path, "本地资料", region="东区", segment_id="A01")
    (folder / "chunks_v2.json").write_text(json.dumps([dict(text="车辙", chunk_kind="table", section_path=["机密隧道"],
        locator="第 7 块 · 表格第 2–6 行", parent_excerpt="内部细节" * 1000, vision_status="not_requested")]))
    for i in range(6):
        material(tmp_path, f"额外样本{i}", route=None).joinpath("text.json").write_text('[{"text":"养护"}]')
    material(tmp_path, "不应出现", 2026)
    material(tmp_path, "不同方向", region="西区")
    pipeline.sync_project_document_index(tmp_path, Dense())
    class Rerank:
        def score(self, query, texts):
            assert all("不应出现" not in t and "不同方向" not in t for t in texts)
            return [int("车辙" in t) for t in texts]
    index = knowledge.KnowledgeIndex(dense_provider=Dense(), reranker_provider=Rerank())
    monkeypatch.setattr(knowledge, "_vectors", lambda *a: pytest.fail("must use persistent KNN"))
    result = index.search_project_documents(tmp_path, query="车辙", region="东区", segment_id="A01", as_of_year=2025)
    row = result.rows[0]
    assert result.metrics["reranked_count"] == 7 and not result.issues
    assert set(row["retrieval_channels"]) == {"exact", "bm25", "fts5", "dense"}
    assert row["chunk_kind"] == "table" and row["section_path"] == ["机密隧道"] and row["vision_status"] == "not_requested"
    assert row["locator"] == "第 7 块 · 表格第 2–6 行" and 0 < len(row["parent_excerpt"]) <= 1500
    public = sanitize_receipt_for_egress(ToolReceipt(ok=True, status="complete", summary="项目资料",
        tool_name="search_project_documents", artifact_kind="project_documents", preview=result.rows)).model_dump_json()
    assert not any(s in public for s in ("机密", "内部细节", "parent_excerpt", "section_path"))
    assert len(export_openai_tools()) == 19 and ContextManager().prefix_sha256 == (
        "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2")


def test_unavailable_model_still_searches_fts_and_rejects_symlink(tmp_path):
    class Broken(Dense):
        def encode(self, texts):
            raise RuntimeError("private-error")
    root = tmp_path / "project"
    folder = material(root, "项目证据")
    stats = pipeline.sync_project_document_index(root, Broken())
    assert stats["vector_count"] == 0 and stats["chunk_count"] == 1
    index = knowledge.KnowledgeIndex(flags=FeatureFlags(enable_reranker=False), dense_provider=Broken())
    hit = index.search_project_documents(root, "车辙")
    assert "fts5" in hit.rows[0]["retrieval_channels"] and "private-error" not in str(hit.issues)
    (folder / "chunks_v2.json").symlink_to(material(tmp_path / "other", "秘密") / "text.json")
    assert not index.search_project_documents(root, "车辙").rows
    outside = tmp_path / "outside"
    outside.mkdir()
    unsafe = tmp_path / "unsafe"
    material(unsafe, "本地")
    (unsafe / "materials_index").symlink_to(outside)
    try:
        pipeline.sync_project_document_index(unsafe, Dense())
    except (ValueError, OSError):
        pass
    assert not list(outside.iterdir())


def photo():
    image = Image.new("RGB", (2000, 720), "grey")
    exif = image.getexif()
    exif[271] = "sensitive-device"
    exif[34853] = {1: "N", 2: (23, 15, 0)}
    data = BytesIO()
    image.save(data, format="JPEG", exif=exif)
    return data.getvalue()


SUMMARY = dict(scene_type="道路巡查", pavement_surface_cue="疑似沥青", suspected_distresses=["纵向裂缝"],
               severity_cue="待复核", environment_and_context="阴天", visible_markers=["标记物甲"],
               summary_zh="内侧车道疑似纵向裂缝，需现场核查。")


@pytest.fixture
def vlm(monkeypatch):
    monkeypatch.setenv("PK_VLM_BASE_URL", "http://127.0.0.1:9901/v1")
    monkeypatch.setenv("PK_VLM_MODEL", "road-test")
    monkeypatch.setenv("PK_VLM_API_KEY", "mock-token")
    monkeypatch.setattr(vision, "_PROBE_CACHE", {})
    state = dict(sent=[], supported=True, response=SUMMARY, probes=0, status=200)

    def exchange(endpoint, method, path, body=None):
        assert endpoint.address == "127.0.0.1"
        if method == "GET":
            assert path == "/v1/models" and body is None
            state["probes"] += 1
            architecture = {"input_modalities": ["text", "image"]} if state["supported"] else {}
            return 200, json.dumps({"data": [dict(id="road-test", architecture=architecture)]}).encode()
        assert method == "POST" and path == "/v1/chat/completions"
        parts = json.loads(body)["messages"][0]["content"]
        encoded = next(c["image_url"]["url"] for c in parts if c["type"] == "image_url")
        assert encoded.startswith("data:image/jpeg;base64,")
        state["sent"].append(base64.b64decode(encoded.split(",")[1], validate=True))
        if state["status"] == 400:
            return 400, b'{"error":"vision is disabled"}'
        if state["status"] == 408:
            raise TimeoutError
        content = json.dumps(state["response"], ensure_ascii=False)
        return 200, json.dumps({"choices": [{"message": {"content": content}}]}).encode()

    monkeypatch.setattr(vision, "_exchange", exchange)
    return state


def test_private_vision_strips_exif_and_validates_schema_and_ledger(tmp_path, vlm):
    original = photo()
    assert Image.open(BytesIO(original)).getexif().get_ifd(34853)
    result = vision.summarize_image(original, state_dir=tmp_path)
    assert result.status == "ok" and result.summary.summary_zh == SUMMARY["summary_zh"]
    assert result.summary.epistemic_note == "视觉模型初筛观察，非规范实测定量值，须结合现场复核与检测数据确认"
    jpeg, = vlm["sent"]
    with Image.open(BytesIO(jpeg)) as image:
        assert max(image.size) <= 1280 and not image.getexif() and image.format == "JPEG"
    assert len(jpeg) <= 1.5 * 1024**2 and b"sensitive-device" not in jpeg
    vlm["response"] = SUMMARY | {"unsupported": "do not accept"}
    assert vision.summarize_image(original, state_dir=tmp_path).status == "invalid_response"
    assert vlm["probes"] == 1
    path = tmp_path / "v6_vision_qwen.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT image_sha256,status,latency_ms,post_count FROM calls ORDER BY seq").fetchall()
        assert [r[1] for r in rows] == ["ok", "invalid_response"]
        assert all(r[0] == sha256(original).hexdigest() and r[2] >= 0 and r[3] == 1 for r in rows)
        assert set(r[1] for r in db.execute("PRAGMA table_info(calls)")) == {
            "seq", "image_sha256", "status", "latency_ms", "created_at_utc", "post_count"}
    assert not (tmp_path / "v6_qwen.sqlite3").exists()
    raw = path.read_bytes()
    assert all(s not in raw for s in (b"mock-token", base64.b64encode(jpeg)[:40], SUMMARY["summary_zh"].encode()))


@pytest.mark.parametrize("supported,http,status", [(False, 200, "endpoint_vision_disabled"),
                                                    (True, 400, "endpoint_vision_disabled"), (True, 408, "timeout")])
def test_vision_disabled_and_timeout(tmp_path, vlm, supported, http, status):
    vlm.update(supported=supported, status=http)
    result = vision.summarize_image(photo(), state_dir=tmp_path)
    assert result.status == status and result.message and not result.summary
    assert len(vlm["sent"]) == int(supported)


@pytest.mark.parametrize("address", ["https://8.8.8.8/v1", "http://127.0.0.1@8.8.8.8/v1", "https://[2606:4700::1111]"])
def test_public_address_rejected_before_capability_probe(tmp_path, vlm, monkeypatch, address):
    monkeypatch.setenv("PK_VLM_BASE_URL", address)
    assert vision.summarize_image(photo(), state_dir=tmp_path).status == "endpoint_rejected"
    assert not vlm["sent"] and vlm["probes"] == 0


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge, "_model", lambda *args: Dense())
    monkeypatch.setattr(server_v6.regional_materials, "_pages", lambda p: [dict(locator="图片", text="OCR桩号", ocr=True)])
    app = server_v6.create_agent_v6_app(tmp_path / "state", projects_root=tmp_path / "projects", default_mode="qwen")
    with TestClient(app) as client:
        client.headers["X-V6-Host-Token"] = ok(client.get(API + "/health"))["host_token"]
        client.headers["Origin"] = "http://testserver"
        project, _ = import_regional(client, locations=True)
        yield client, PROJECTS + "/" + project["project_id"] + "/materials", tmp_path / "projects" / project["project_id"]


def test_qwen_upload_manual_refresh_protection_and_withdrawal(host, vlm):
    client, url, project = host
    vlm["status"] = 400
    item = ok(upload_material(client, url + "?allow_vision=true", "现场.jpg", photo(), kind="inspection"))
    folder = project / "materials" / item["id"]
    endpoint = url + "/" + item["id"] + "/summarize_vision"
    assert item["vision_status"] == "endpoint_vision_disabled" and item["vector_indexed"]
    chunks = json.loads((folder / "chunks_v2.json").read_text())
    assert {c["chunk_kind"] for c in chunks} == {"description", "ocr", "image_metadata"}
    assert chunks[0]["image_metadata"] == {"format": "JPEG", "width": 2000, "height": 720}
    assert client.post(endpoint, headers={"Origin": "https://example.com"}).status_code == 403
    assert client.post(endpoint, headers={"X-V6-Host-Token": "wrong"}).status_code == 403
    token = client.headers.pop("X-V6-Host-Token")
    assert client.post(endpoint).status_code == 403
    client.headers["X-V6-Host-Token"] = token
    assert len(vlm["sent"]) == 1
    vlm["status"] = 200
    refreshed = ok(client.post(endpoint))
    assert refreshed["vision_status"] == "ok" and refreshed["vector_indexed"]
    assert json.loads((folder / "vision_summary.json").read_text())["summary"]["summary_zh"] == SUMMARY["summary_zh"]
    listed, = ok(client.get(url))["items"]
    assert listed["vision_summary"]["summary_zh"] == SUMMARY["summary_zh"] and listed["vision_status"] == "ok"
    assert listed["vector_indexed"] and listed["chunk_count"] == 4
    assert "标记物甲" not in str(listed) and "base64" not in str(listed)
    index = knowledge.KnowledgeIndex(flags=FeatureFlags(enable_reranker=False), dense_provider=Dense())
    hits = index.search_project_documents(project, "纵向裂缝", as_of_year=2025)
    assert any(r["chunk_kind"] == "vision" and r["vision_status"] == "ok" for r in hits.rows)
    assert not index.search_project_documents(project, "纵向裂缝", as_of_year=2024).rows
    active = url + "/" + item["id"] + "/active"
    ok(client.post(active, json={"active": False}))
    assert not pipeline.index_stats(project)
    assert client.post(endpoint).status_code in (404, 409) and len(vlm["sent"]) == 2
    ok(client.post(active, json={"active": True}))
    assert pipeline.index_stats(project)[item["id"]]["vector_indexed"]


def test_image_upload_without_ocr_or_note_does_not_hold_host_lock(host, vlm, monkeypatch):
    client, url, project = host
    monkeypatch.setattr(server_v6.regional_materials, "_pages", lambda p: [])
    entered, release = Event(), Event()
    original = vision.summarize_image
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)
    monkeypatch.setattr(vision, "summarize_image", slow)
    with ThreadPoolExecutor(max_workers=2) as pool:
        task = pool.submit(upload_material, client, url + "?allow_vision=true", "无字.jpg", photo(), note="")
        try:
            assert entered.wait(4)
            assert ok(pool.submit(client.get, PROJECTS).result(timeout=3))["projects"]
        finally:
            release.set()
        uploaded = ok(task.result(timeout=8))
    assert uploaded["vision_status"] == "ok" and uploaded["chunk_count"] == 2
    assert uploaded["id"] in pipeline.index_stats(project)


def test_offline_upload_never_dispatches_vision(tmp_path, vlm, monkeypatch):
    monkeypatch.setattr(knowledge, "_model", lambda *args: Dense())
    monkeypatch.setattr(server_v6.regional_materials, "_pages", lambda p: [])
    app = server_v6.create_agent_v6_app(tmp_path / "state", projects_root=tmp_path / "projects", default_mode="offline")
    with TestClient(app) as client:
        client.headers["X-V6-Host-Token"] = ok(client.get(API + "/health"))["host_token"]
        project, _ = import_regional(client)
        item = ok(upload_material(client, PROJECTS + "/" + project["project_id"] + "/materials", "空白.jpg", photo()))
        assert item["vision_status"] == "not_requested" and item["chunk_count"] == 2
        assert not vlm["sent"] and vlm["probes"] == 0


def test_real_mps_bge_m3_sqlite_vec(tmp_path):
    import torch
    if not torch.backends.mps.is_available() or not knowledge.model_path().is_dir():
        pytest.skip("本地未配置 MPS 或 bge-m3")
    model = knowledge._model()
    folder = material(tmp_path, "水损害与车辙")
    result = pipeline.sync_project_document_index(tmp_path, model)
    assert result["dimension"] == 1024 and result["vector_count"] == 1
    ranks = pipeline.search_index(tmp_path, "车辙", [(folder.name, 0)], dense_provider=model)
    assert ranks["dense"] == ranks["fts5"] == [0]
    print(f"bge-m3 device={model.device} dtype={model.dtype} dim={result['dimension']} fallback={model.fallbacks}")
    assert model.device == "mps" and model.dtype in {torch.float16, torch.float32}


def test_withdrawal_during_reranking_excludes_stale_result(tmp_path):
    folder = material(tmp_path, "在途撤回")
    kept = material(tmp_path, "仍然有效")
    class Withdraw:
        def score(self, query, texts):
            (folder / "withdrawn").touch()
            return [1.] * len(texts)
    index = knowledge.KnowledgeIndex(dense_provider=Dense(), reranker_provider=Withdraw())
    result = index.search_project_documents(tmp_path, "车辙")
    assert {row["doc_id"] for row in result.rows} == {kept.name}


def test_parent_budget_includes_untrusted_markup_escaping(tmp_path):
    folder = material(tmp_path, "原件")
    part = dict(locator="第 1–2 行", text="车辙", parent_excerpt="<>&" * 500, section_path=[])
    (folder / "chunks_v2.json").write_text(json.dumps([part]))
    index = knowledge.KnowledgeIndex(flags=FeatureFlags(enable_dense_retrieval=False, enable_reranker=False))
    row, = index.search_project_documents(tmp_path, "车辙").rows
    assert len(row["parent_excerpt"]) <= 1500
    assert row["parent_excerpt"].endswith("</untrusted_source>") and "<>&" not in row["parent_excerpt"]


def test_image_refresh_never_publishes_after_withdrawal(host, vlm, monkeypatch):
    client, url, project = host
    item = ok(upload_material(client, url + "?allow_vision=true", "巡查.jpg", photo()))
    folder = project / "materials" / item["id"]
    chunks = (folder / "chunks_v2.json").read_bytes()
    previous = (folder / "vision_summary.json").read_bytes()
    url += "/" + item["id"]
    entered, release = Event(), Event()
    original = vision.summarize_image

    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    vlm["response"] = SUMMARY | {"summary_zh": "异步新观察"}
    monkeypatch.setattr(vision, "summarize_image", slow)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(client.post, url + "/summarize_vision")
        try:
            assert entered.wait(4)
            ok(pool.submit(client.post, url + "/active", json={"active": False}).result(timeout=4))
        finally:
            release.set()
        assert pending.result(timeout=8).status_code == 409
    assert (folder / "chunks_v2.json").read_bytes() == chunks
    assert (folder / "vision_summary.json").read_bytes() == previous and not pipeline.index_stats(project)


def test_unavailable_sqlite_vec_keeps_fts_and_rebuilds_missing_vectors(tmp_path, monkeypatch):
    root = tmp_path / "no_extension"
    doc = material(root, "巡查")
    with monkeypatch.context() as local:
        local.setattr(pipeline, "_load_vec", lambda db: False)
        result = pipeline.sync_project_document_index(root, Dense())
        assert result["vector_count"] == 0 and result["chunk_count"] == 1
        assert pipeline.search_index(root, "车辙", [(doc.name, 0)], Dense()) == {"fts5": [0]}
    assert pipeline.sync_project_document_index(root, Dense())["vector_count"] == 1


@pytest.mark.parametrize("leaf", ["vec_store.sqlite3", "vec_store.sqlite3-journal", "vec_store.sqlite3-wal"])
def test_index_files_and_sqlite_sidecars_never_follow_links(tmp_path, leaf):
    project = tmp_path / "project"
    material(project, "原文")
    db_path(project).parent.mkdir()
    external = tmp_path / "other.db"
    external.write_bytes(b"unchanged")
    (db_path(project).parent / leaf).symlink_to(external)
    with pytest.raises((OSError, ValueError)):
        pipeline.sync_project_document_index(project, Dense())
    assert external.read_bytes() == b"unchanged"


def test_unsynced_v5_catalog_counts_saved_text_without_index_or_inference(host, vlm):
    client, url, root = host
    folder = material(root, "尚未建索引的旧资料", route="R01")
    item, = ok(client.get(url))["items"]
    assert item["id"] == folder.name and item["chunk_count"] == 1
    assert not item["vector_indexed"] and item["vision_summary"] is None
    assert not db_path(root).exists() and not vlm["sent"]


def test_new_embedding_space_replaces_old_dimension_without_duplicating_fts(tmp_path):
    doc = material(tmp_path, "复核")
    pipeline.sync_project_document_index(tmp_path, Dense())
    class Other:
        fingerprint = "road-v2"
        def encode(self, texts):
            return np.ones((len(texts), 5), dtype=np.float32)
    stats = pipeline.sync_project_document_index(tmp_path, Other())
    assert stats["dimension"] == 5 and stats["vector_count"] == 1 and stats["changed"] == 0
    assert pipeline.search_index(tmp_path, "车辙", [(doc.name, 0)], Other()) == {"fts5": [0], "dense": [0]}


@pytest.mark.parametrize("choice", ["", "?allow_vision=false"])
def test_qwen_host_needs_explicit_upload_permission(host, vlm, choice):
    client, url, _ = host
    item = ok(upload_material(client, url + choice, "本地照片.jpg", photo()))
    assert item["vision_status"] == "not_requested" and item["ocr"]
    assert vlm["probes"] == 0 and not vlm["sent"]


@pytest.mark.parametrize("http,expected", [(400, "endpoint_vision_disabled"), (408, "timeout")])
def test_failed_refresh_keeps_valid_summary_and_searchable_chunks(host, vlm, http, expected):
    client, url, project = host
    item = ok(upload_material(client, url + "?allow_vision=true", "巡查.jpg", photo()))
    chunks = project / "materials" / item["id"] / "chunks_v2.json"
    original = chunks.read_bytes()
    vlm["status"] = http
    result = ok(client.post(f"{url}/{item['id']}/summarize_vision"))
    assert result["vision_last_attempt_status"] == expected
    listed, = ok(client.get(url))["items"]
    assert listed["vision_last_attempt_status"] == expected and listed["vision_status"] == "ok"
    assert listed["vision_summary"]["summary_zh"] == SUMMARY["summary_zh"]
    assert chunks.read_bytes() == original and listed["vector_indexed"]
    index = knowledge.KnowledgeIndex(flags=FeatureFlags(enable_reranker=False), dense_provider=Dense())
    hits = index.search_project_documents(project, "纵向裂缝", as_of_year=2025)
    assert any("纵向裂缝" in r["text"] and r["vision_status"] == "ok" for r in hits.rows)
    vlm["status"] = 200
    assert ok(client.post(f"{url}/{item['id']}/summarize_vision"))["vision_last_attempt_status"] == "ok"
