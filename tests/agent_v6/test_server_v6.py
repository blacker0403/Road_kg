"""Isolated HTTP and browser-module regressions using the real read-only workspace."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest, sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from threading import Event
from time import monotonic, sleep, time
from urllib.parse import unquote
import warnings
from xml.etree import ElementTree

from docx import Document
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook
import pytest

from pavement_knowledge.agent_v5.config_v5 import MOUNT
from pavement_knowledge.agent_v6 import server_v6
from pavement_knowledge.agent_v6.async_jobs import AsyncJobManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter, DomainResult
from pavement_knowledge.agent_v6.server_v6 import create_agent_v6_app, resolve_turn_panels
from pavement_knowledge.agent_v6.session_store import verify_trace
from pavement_knowledge.agent_v6.subagents import SubagentManager
from pavement_knowledge.agent_v6.transport import DeepSeekTransport, IntranetQwenTransport
from scripts.agent_v6.run_server import main as launch

API = "/api/v6"
BASE = API + "/sessions"
PROJECTS = API + "/projects"
UI = Path("app/agent_v6")
DEFAULT = "road_kg_default"


def workbench(tmp_path):
    return create_agent_v6_app(tmp_path / "state", projects_root=tmp_path / "projects", default_mode="offline")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("workbench verification must never dispatch a network model call")

    monkeypatch.setattr(IntranetQwenTransport, "complete", forbidden)
    with TestClient(workbench(tmp_path)) as test_client:
        health = ok(test_client.get(API + "/health"))
        test_client.headers["X-V6-Host-Token"] = health["host_token"]
        yield test_client


def ok(response):
    assert response.status_code == 200, response.text[:500]
    return response.json()


def new_session(client, mode="offline", project=DEFAULT):
    return ok(client.post(BASE, json={"project_id": project, "mode": mode}))["session_id"]


def chat(client, sid, prompt):
    return ok(client.post(f"{BASE}/{sid}/chat", json={"message": prompt}))


def receipt_of(turn, kind):
    return next(r for r in turn["receipts"] if r.get("artifact_kind") == kind)


def import_regional(client, *, xlsx=False, retry=False, count=2, locations=False):
    rows = [["路线编码", "单元编号", "PCI", "RQI", "PQI"]]
    rows.extend(["R01", f"A{i:02d}", 90 if i == 1 else 74, 85, 92] for i in range(1, count + 1))
    if locations:
        rows[0].extend(["政区名称", "方向"])
        for i, row in enumerate(rows[1:]):
            row.extend(["北区", "上行" if i % 2 else "下行"])
    if xlsx:
        name = "地区原表.xlsx"
        book = Workbook()
        book.active.title = "年度检测"
        for row in rows:
            book.active.append(row)
        data = BytesIO()
        book.save(data)
        content = data.getvalue()
    else:
        name = "地区原表.csv"
        content = "".join(",".join(map(str, row)) + "\n" for row in rows).encode("utf-8-sig")
    stage = ok(client.post(PROJECTS + "/upload", files={"file": (name, content)}))
    body = {"staging_token": stage["staging_token"], "mapping": stage["proposal"]["mapping"],
            "metadata_overrides": {"as_of_year": 2025, "highway_grade": "expressway", "pavement_type": "asphalt"}}
    if xlsx:
        body["display_name"] = "地区样本"
    path = PROJECTS + ("" if xlsx else "/regional") + "/confirm_mapping"
    if retry:
        assert client.post(path, json=body | {"mapping": {}}).status_code == 422
    return ok(client.post(path, json=body)), content


def set_budget(client, pid, annual, total):
    url = f"{PROJECTS}/{pid}/parameters"
    settings = ok(client.get(url))
    params = settings["parameters"]
    params["budget_yuan"] = annual
    params["planning"]["total_yuan"] = total
    return ok(client.post(url, json={"expected_version": settings["expected_version"], "parameters": params}))


def run_node(script, payload=b""):
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    return subprocess.run([node, "--input-type=module", "-e", script], check=True,
                          input=payload, stdout=subprocess.PIPE, timeout=15).stdout


def test_loopback_only_launcher_and_reserved_ports(tmp_path, monkeypatch):
    import uvicorn

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    args = ["--mode", "offline", "--state-dir", str(tmp_path / "state"), "--projects-root", str(tmp_path / "projects")]
    for host in ("0.0.0.0", "::", "192.0.2.1", "localhost.example", "127.0.0.2"):
        with pytest.raises(SystemExit) as rejected:
            launch(args + ["--host", host])
        assert rejected.value.code == 2
    for port in (8000, 8771, 8780, 8782, 8785, 8786, 8787):
        with pytest.raises(SystemExit):
            launch(args + ["--port", str(port)])
    assert not calls
    for host in ("127.0.0.1", "localhost", "::1"):
        launch(args + ["--host", host])
        assert calls[-1] == {"host": host, "port": 8788, "proxy_headers": False}


def test_local_peer_authority_and_per_app_host_token(tmp_path):
    app = workbench(tmp_path)
    with TestClient(app, client=("192.0.2.2", 3000), base_url="http://localhost:8788") as remote:
        for url in (API + "/health", "/agent_v6/", PROJECTS):
            denied = remote.get(url, headers={"X-Forwarded-For": "127.0.0.1"})
            assert denied.status_code == 403 and "set-cookie" not in denied.headers
        assert remote.post(BASE, json={"project_id": DEFAULT}).status_code == 403
    with TestClient(app) as local:
        assert local.get(API + "/health", headers={"host": "outside.invalid"}).status_code == 403
        paths = [BASE, PROJECTS + "/upload", PROJECTS + "/confirm_mapping", BASE + "/unknown/chat",
                 BASE + "/unknown/memory/rollback", BASE + "/unknown/subagents/x/cancel"]
        for path in paths:
            assert local.post(path, json={}).status_code == 403
        page = local.get("/agent_v6/")
        cookie = page.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        new_session(local)  # Cookie issued by static HTML.
        local.cookies.clear()
        health = local.get(API + "/health")
        token = ok(health)["host_token"]
        assert token and health.cookies["v6_host_token"] == token
        new_session(local)
        local.cookies.clear()
        for supplied in ("", "incorrect"):
            response = local.post(BASE, headers={"X-V6-Host-Token": supplied}, json={"project_id": DEFAULT})
            assert response.status_code == 403 and token not in response.text
        local.headers["X-V6-Host-Token"] = token
        new_session(local)
        assert local.post(BASE, json={}, headers={"origin": "https://outside.invalid"}).status_code == 403
    with TestClient(workbench(tmp_path)) as restarted:
        assert restarted.post(BASE, json={}, headers={"X-V6-Host-Token": token}).status_code == 403
        assert ok(restarted.get(API + "/health"))["host_token"] != token


@pytest.mark.parametrize("host,authority", [("127.0.0.1", "127.0.0.1"), ("localhost", "localhost"), ("::1", "[::1]")])
def test_valid_loopback_clients(tmp_path, host, authority):
    with TestClient(workbench(tmp_path), client=(host, 8001), base_url=f"http://{authority}:8788") as local:
        ok(local.get(API + "/health"))
        new_session(local)


def test_health_static_headers_and_no_s03(client):
    response = client.get(API + "/health")
    data = ok(response)
    assert data["agent_version"] == "6.0" and data["status"] == "ok"
    assert data["tools_count"] == 19 and data["skills"] and data["default_mode"] == "offline"
    assert data["llm_usage"] == {"used": 0, "max_calls": 120}
    assert "s03" not in response.text.lower()
    assert client.get("/", follow_redirects=False).headers["location"] == "/agent_v6/"
    page = client.get("/agent_v6/")
    assert page.status_code == 200 and "公路养护决策助手 V6" in page.text
    assert "研究工作台" not in page.text and "s03" not in page.text.lower()
    assert 'id="workspace-pane"' in page.text and 'aria-hidden="true"' in page.text
    icon = page.text.split('<link rel="icon"', 1)[1].split('href="', 1)[1].split('"', 1)[0]
    assert icon.startswith("data:image/svg+xml,")
    svg = ElementTree.fromstring(unquote(icon.split(",", 1)[1]))
    assert svg.tag == "{http://www.w3.org/2000/svg}svg" and svg.find("{*}path") is not None
    for path in UI.iterdir():
        if path.is_file():
            assert client.get("/agent_v6/" + path.name).status_code == 200
            assert "s03" not in path.read_text().lower()
    for path in ("/docs", "/redoc", "/openapi.json", API + "/s03", "/api/s03/sessions"):
        assert client.get(path).status_code == 404
    for headers in ({"origin": "https://outside.invalid"}, {"sec-fetch-site": "cross-site"},
                    {"sec-fetch-site": "same-site"}):
        refusal = client.post(BASE, json={"project_id": DEFAULT}, headers=headers)
        assert refusal.status_code == 403
    for item in (page, response, refusal):
        assert item.headers["content-security-policy"] == (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'self'")
        assert item.headers["cache-control"] == "no-store"
        assert item.headers["referrer-policy"] == "no-referrer"
        assert item.headers["x-content-type-options"] == "nosniff"
    assert client.post(BASE, json={"project_id": DEFAULT, "backend": "s03"}).status_code == 422
    for pid in ("empty", "_staging", "..", "../escape", "a/b"):
        assert client.post(BASE, json={"project_id": pid}).status_code == 422
    assert ok(client.post(BASE, json={"project_id": DEFAULT}, headers={"origin": "http://testserver"}))["mode"] == "offline"


def test_ledger_reads_existing_cap_without_creating_or_changing_it(client, tmp_path):
    path = tmp_path / "state/v6_qwen.sqlite3"
    assert not path.exists()
    with sqlite3.connect(path) as db:
        db.executescript("CREATE TABLE calls(seq INTEGER PRIMARY KEY); INSERT INTO calls VALUES (1),(2);"
                         "CREATE TABLE budget(id INTEGER PRIMARY KEY,cap INTEGER); INSERT INTO budget VALUES (1,75);")
    before = path.read_bytes()
    assert ok(client.get(API + "/health"))["llm_usage"] == {"used": 2, "max_calls": 75}
    assert path.read_bytes() == before


def test_source_isolation_before_creating_state(tmp_path):
    with pytest.raises(ValueError):
        create_agent_v6_app(tmp_path / "projects/state", projects_root=tmp_path / "projects")
    assert not (tmp_path / "projects/state").exists()
    with pytest.raises(ValueError):
        create_agent_v6_app(Path.cwd() / "app/agent_v6", projects_root=tmp_path / "projects")


def test_projects_multisheet_parameters_and_management(client):
    projects = ok(client.get(PROJECTS))
    assert [p["project_id"] for p in projects["projects"]] == [DEFAULT] and not projects["trash"]
    assert ok(client.get(API + "/project_parameters"))["catalog"]
    assert client.post(PROJECTS + "/" + DEFAULT + "/delete", json={"expected_version": ""}).status_code == 409
    book = Workbook()
    for i, year in enumerate((2024, 2025)):
        sheet = book.active if i == 0 else book.create_sheet()
        sheet.title = f"{year}年检测"
        sheet.append(["路线编码", "单元编号", "PCI", "另附备注"])
        sheet.append(["R01", "A01", 91 - i, "待核"])
    data = BytesIO()
    book.save(data)
    stage = ok(client.post(PROJECTS + "/upload", files={"file": ("测试数据.xlsx", data.getvalue())}))
    token = {"staging_token": stage["staging_token"]}
    first = stage["proposal"]
    assert "另附备注" in first["unmapped_columns"]
    assert first["profile"]["sheet_names"] == ["2024年检测", "2025年检测"]
    assert all(x["label"] for x in stage["field_options"])
    second = ok(client.post(PROJECTS + "/preview_sheet", json=token | {"sheet_name": "2025年检测"}))
    sheets = [{"sheet_name": p["profile"]["sheet_name"], "mapping": p["mapping"],
               "unit_hints": p["unit_hints"], "as_of_year": p["profile"]["suggested_year"]} for p in (first, second)]
    meta = ok(client.post(PROJECTS + "/confirm_mapping", json=token | {"display_name": "测试地区", "sheets": sheets}))
    assert meta["years"] == [2024, 2025]
    pid = meta["project_id"]
    url = PROJECTS + "/" + pid
    settings = ok(client.get(url + "/parameters"))
    params = settings["parameters"]
    params.update(width_m=3.6, budget_yuan=200000, voi_budget_yuan=4000)
    params["planning"].update(annual_yuan=[40000] * 5, total_yuan=200000)
    tid = next(iter(settings["catalog"]))
    params["rates"][tid] = dict(price_lo=10, price_mid=12, price_hi=14, setup_yuan=100, source="测试报价")
    update = {"expected_version": settings["expected_version"], "parameters": params}
    saved = ok(client.post(url + "/parameters", json=update))
    assert saved["parameter_version"] != update["expected_version"]
    assert client.post(url + "/parameters", json=update).status_code == 409
    assert ok(client.get(url + "/parameters"))["parameters"] == params
    sid = new_session(client, project=pid)
    live = chat(client, sid, "盘点实测")["session"]
    assert live["state"]["parameter_version"] == saved["parameter_version"]
    assert live["turns"][0]["receipts"][-1]["l2_rows"] == 2
    assert ok(client.get(BASE, params={"project_id": pid}))["sessions"][0]["session_id"] == sid
    edit = {"expected_version": saved["management_version"], "display_name": "新地区"}
    renamed = ok(client.post(url + "/rename", json=edit))
    assert client.post(url + "/rename", json=edit).status_code == 409
    deleted = ok(client.post(url + "/delete", json={"expected_version": renamed["management_version"]}))
    assert ok(client.get(PROJECTS))["trash"][0]["project_id"] == pid
    assert client.post(BASE, json={"project_id": pid}).status_code == 404
    ok(client.post(url + "/restore", json=edit | {"expected_version": deleted["management_version"]}))
    assert not ok(client.get(PROJECTS))["trash"]
    assert ok(client.get(f"{BASE}/{sid}"))["project"]["display_name"] == "新地区"


@pytest.fixture
def material_url(client):
    meta, _ = import_regional(client, locations=True)
    return f"{PROJECTS}/{meta['project_id']}/materials"


def upload_material(client, url, name="现场记录.md", content=b"site visit", *, headers=None, **scope):
    spec = dict(kind="maintenance", source_year=2025, available_year=2025, route_id="R01", note="现场复核") | scope
    return client.post(url, files={"file": (name, content)}, headers=headers,
                       data={"scope": json.dumps(spec, ensure_ascii=False)})


@pytest.fixture
def cost_docx():
    doc = Document()
    doc.add_paragraph("北区春季养护记录，桥面完成复查。")
    doc.add_paragraph("以下单价按平方米计。")
    table = doc.add_table(rows=0, cols=2)
    for method, rate in [("工法", "参考单价"), ("微表处", "25 元"), ("薄层罩面", "48 元")]:
        cells = table.add_row().cells
        cells[0].text, cells[1].text = method, rate
    data = BytesIO()
    doc.save(data)
    return data.getvalue()


def test_materials_docx_and_markdown_search_download_and_scope(client, material_url, cost_docx, tmp_path):
    url = material_url
    assert ok(client.get(url))["items"] == []
    report = ok(upload_material(client, url, "养护费用.docx", cost_docx))
    notes = ok(upload_material(client, url, "巡查.md", "路肩排水\n局部积水".encode()))
    assert report["sha256"] == sha256(cost_docx).hexdigest() and report["blocks"] == 5
    assert notes["blocks"] == 2 and report["active"] is notes["active"] is True
    response = client.get(url)
    catalog = ok(response)
    assert catalog["routes"] == ["R01"] and catalog["regions"] == ["北区"]
    assert set(catalog["directions"]) == {"上行", "下行"} and catalog["topics"]["maintenance"] == "历年养护"
    for path in (str(tmp_path), "/private/", "/Users/", "source.docx", "text.json", "item.json"):
        assert path not in response.text
    items = {i["id"]: i for i in catalog["items"]}
    assert set(items) == {report["id"], notes["id"]}
    for item in (report, notes):
        assert items[item["id"]] == item | {"hits": items[item["id"]]["hits"]}
        assert item["route_id"] == "R01" and item["kind"] == "maintenance"
        assert item["source_year"] == item["available_year"] == 2025
    for q, expected, locator, excerpt in [
        ("桥面", report, "第 1 段", "桥面完成复查"),
        ("微表处", report, "表格第 2 行", "微表处 | 25 元"),
        ("48 元", report, "表格第 3 行", "薄层罩面 | 48 元"),
        ("积水", notes, "第 2 行", "局部积水"),
    ]:
        match, = ok(client.get(url, params={"q": q}))["items"]
        hit, = match["hits"]
        assert match["id"] == expected["id"] and locator in hit["locator"] and excerpt in hit["excerpt"]
    assert not ok(client.get(url, params={"q": "无此工法"}))["items"]
    assert client.get(url, params={"q": "查" * 161}).status_code == 422
    download = client.get(f"{url}/{report['id']}")
    assert download.status_code == 200 and download.content == cost_docx
    assert download.headers["content-type"] == "application/octet-stream"
    disposition = unquote(download.headers["content-disposition"])
    assert "attachment" in disposition and "养护费用.docx" in disposition and str(tmp_path) not in disposition
    assert download.headers["x-content-type-options"] == "nosniff" and download.headers["cache-control"] == "no-store"


def test_materials_activation_updates_live_document_search_and_chat(client, material_url, cost_docx, tmp_path):
    pid = material_url.split("/")[-2]
    adapter = DomainAdapter("workspace", tmp_path / "projects", pid)
    sid = new_session(client, project=pid)
    report = ok(upload_material(client, material_url, "工法价格.docx", cost_docx))
    notes = ok(upload_material(client, material_url))
    key = report["id"]

    def documents(year=2025):
        return adapter.execute("search_project_documents", {"kind": "maintenance", "top_k": 15},
                               {"route": "R01", "as_of_year": year}).rows

    def check_visible(active):
        expected = {key, notes["id"]} if active else {notes["id"]}
        items = ok(client.get(material_url))["items"]
        assert {r["id"]: r["active"] for r in items} == {key: active, notes["id"]: True}
        rows = documents()
        assert {r["doc_id"] for r in rows} == expected
        assert any("微表处 | 25 元" in r["text"] for r in rows) is active
        turn = chat(client, sid, "查看项目资料。")["turn"]
        receipt, = turn["receipts"]
        assert receipt["ok"] and receipt["tool_name"] == "search_project_documents"
        assert receipt["artifact_kind"] == "project_documents" and turn["deliverables"] == [receipt["artifact_id"]]
        assert turn["active_panel_hint"] == receipt["panel_id"] == "normative_docs"
        assert {r["doc_id"] for r in receipt["l2_preview"]} == expected
        assert not turn["failure_reason"] and turn["delivery_status"] == "complete"

    assert not documents(2024)
    check_visible(True)
    for active in (False, False, True, True):
        assert ok(client.post(f"{material_url}/{key}/active", json={"active": active})) == {"id": key, "active": active}
        check_visible(active)
    trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
    verify_trace(trace)
    assert len(server_v6._REGISTRY) == 19
    assert trace["prefix_sha256"] == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"
    assert not (tmp_path / "state/v6_qwen.sqlite3").exists()


def _seed_stamp():
    path = MOUNT["database"]
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest(), path.stat().st_mtime_ns


def test_seed_material_upload_is_private_and_does_not_modify_database(client, tmp_path):
    before = _seed_stamp()
    url = f"{PROJECTS}/{DEFAULT}/materials"
    assert not ok(client.get(url))["items"]
    item = ok(upload_material(client, url, route_id=None))
    assert item["active"] and (tmp_path / "projects" / DEFAULT / "metadata.json").is_file()
    assert client.get(f"{url}/{item['id']}").content == b"site visit"
    profile = ok(client.get(f"{PROJECTS}/{DEFAULT}/knowledge_profile"))
    assert profile["has_overlay"] and profile["material_count"] == 1
    assert profile["vector_indexed_count"] == int(item["vector_indexed"])
    assert _seed_stamp() == before


@pytest.mark.parametrize("project,status", [("unknown", 404), ("trashed", 404)])
def test_materials_reject_unavailable_projects(client, project, status):
    if project == "trashed":
        meta, _ = import_regional(client)
        project = meta["project_id"]
        ok(client.post(f"{PROJECTS}/{project}/delete", json={"expected_version": meta["management_version"]}))
    url = f"{PROJECTS}/{project}/materials"
    source = f"{url}/{'a' * 64}"
    # Project rejection precedes reading an oversize or malformed upload.
    for response in (client.get(url), upload_material(client, url, headers={"content-length": "200000000"}),
                     client.get(source), client.post(source + "/active", json={"active": False})):
        assert response.status_code == status
        if status == 404:
            assert response.json()["detail"] == "项目不存在或已移至回收站。"


def test_materials_keys_are_local_to_one_project(client, material_url):
    key = ok(upload_material(client, material_url))["id"]
    other, _ = import_regional(client, xlsx=True)
    other_url = f"{PROJECTS}/{other['project_id']}/materials"
    assert not ok(client.get(other_url))["items"]
    for url, invalid in [(other_url, key), (material_url, "bad"), (material_url, "f" * 64),
                         (material_url, "%2e%2e%2fmetadata.json"), (material_url, "..%5cmetadata.json")]:
        assert client.get(f"{url}/{invalid}").status_code == 404
        assert client.post(f"{url}/{invalid}/active", json={"active": False}).status_code == 404
    assert ok(client.get(material_url))["items"][0]["active"]


@pytest.mark.parametrize("name,content", [("file.exe", b"bad"), ("table.xlsx", b"bad"), ("empty.txt", b"")])
def test_materials_unsupported_upload_preserves_only_the_safe_message(client, material_url, name, content):
    response = upload_material(client, material_url, name, content)
    message = "请上传非空 PDF、DOCX、TXT、Markdown 或图片文件。"
    assert response.status_code == 422 and response.json()["detail"] == message
    assert message not in server_v6._safe_error(ValueError(message + " /private/secret"))
    assert not ok(client.get(material_url))["items"]


def test_materials_multipart_scope_duplicate_and_strict_activation(client, material_url):
    url = material_url
    response = client.post(url, json={"file_path": "/private/other.txt"})
    assert response.status_code == 422 and response.json()["detail"] == "请选择需要上传的地区资料。"
    assert client.post(url, files={"file": ("a.txt", b"note")}).status_code == 422
    assert upload_material(client, url, kind="unknown").status_code == 422
    assert upload_material(client, url, route_id="R02").status_code == 422
    bad = upload_material(client, url, available_year=2024)
    assert bad.status_code == 422 and bad.json()["detail"] == "资料可用年份不得早于成文年份。"
    item = ok(upload_material(client, url))
    duplicate = upload_material(client, url, name="副本.txt")
    assert duplicate.status_code == 409 and duplicate.json()["detail"].startswith("相同资料和适用范围已登记")
    assert ok(upload_material(client, url, available_year=2026))["id"] != item["id"]
    for payload in ({}, {"active": "false"}, {"active": 1}, {"active": True, "extra": "ignored"}):
        assert client.post(f"{url}/{item['id']}/active", json=payload).status_code == 422
    assert all(i["active"] for i in ok(client.get(url))["items"])


def test_materials_accept_exact_multipart_size_limit(client, material_url, monkeypatch):
    assert server_v6.MAX_MATERIAL_BYTES == 100 * 1024 * 1024
    request = client.build_request("POST", material_url, files={"file": ("note.txt", b"boundary")},
                                   data={"scope": json.dumps({"kind": "other"})})
    monkeypatch.setattr(server_v6, "MAX_MATERIAL_BYTES", len(request.read()))
    assert ok(client.send(request))["blocks"] == 1


@pytest.mark.parametrize("length,status", [("bad", 422), ("-1", 422), ("1_0", 422), ("1025", 413)])
def test_materials_validate_content_length_before_parsing(client, material_url, monkeypatch, length, status):
    monkeypatch.setattr(server_v6, "MAX_MATERIAL_BYTES", 1024)
    response = upload_material(client, material_url, headers={"content-length": length})
    assert response.status_code == status
    if status == 413:
        assert response.json()["detail"] == "上传文件超过大小上限（100 MB）。"
    assert not ok(client.get(material_url))["items"]


@pytest.mark.parametrize("declared", [None, "12"])
def test_materials_limit_actual_stream_even_without_reliable_length(client, material_url, monkeypatch, declared):
    monkeypatch.setattr(server_v6, "MAX_MATERIAL_BYTES", 1024)
    headers = {"content-type": "multipart/form-data; boundary=upload", "X-V6-Host-Token": client.headers["X-V6-Host-Token"]}
    if declared:
        headers["content-length"] = declared

    async def chunks():
        yield b"a" * 512
        yield b"b" * 512
        yield b"c"
        pytest.fail("The server kept reading after the first byte over the limit")

    async def post():
        # TestClient coalesces synchronous chunks. Exercise the ASGI receive loop directly.
        async with AsyncClient(transport=ASGITransport(app=client.app), base_url="http://localhost") as http:
            return await http.post(material_url, headers=headers, content=chunks())

    response = asyncio.run(post())
    assert response.status_code == 413 and response.json()["detail"] == "上传文件超过大小上限（100 MB）。"
    assert not ok(client.get(material_url))["items"]


@pytest.mark.parametrize("auth", ["missing", "wrong", "cross-origin"])
def test_materials_post_requires_same_origin_and_explicit_host_token(client, material_url, auth):
    key = ok(upload_material(client, material_url))["id"]
    if auth == "missing":
        del client.headers["X-V6-Host-Token"]  # The health cookie is still present.
    elif auth == "wrong":
        client.headers["X-V6-Host-Token"] = "wrong"
    else:
        client.headers["Origin"] = "https://outside.invalid"
    assert upload_material(client, material_url, content=b"other").status_code == 403
    assert client.post(f"{material_url}/{key}/active", json={"active": False}).status_code == 403
    only, = ok(client.get(material_url))["items"]
    assert only["id"] == key and only["active"]


@pytest.mark.parametrize("dangling", [False, True])
def test_materials_reject_symlink_withdrawal_flag(client, material_url, tmp_path, dangling):
    key = ok(upload_material(client, material_url))["id"]
    target = tmp_path / "external"
    if not dangling:
        target.write_bytes(b"unrelated")
    flag = tmp_path / "projects" / "regional" / "materials" / key / "withdrawn"
    flag.symlink_to(target)
    for response in [client.get(material_url), *[
            client.post(f"{material_url}/{key}/active", json={"active": active}) for active in (False, True)]]:
        assert response.status_code == 422 and response.json()["detail"] == "资料状态标记必须位于项目内。"
    assert flag.is_symlink() and (not target.exists() if dangling else target.read_bytes() == b"unrelated")


@pytest.mark.parametrize("phase,change", [
    ("parsing", "delete"), ("parsing", "delete_and_restore"), ("extraction", None), ("extraction", "rename"),
    ("extraction", "delete"), ("extraction", "delete_and_restore"),
])
def test_materials_slow_parse_rechecks_project_and_extraction_does_not_lock_workbench(
        client, material_url, monkeypatch, phase, change):
    from pavement_knowledge.agent_v5 import regional_materials, server_uploads

    kept = ok(upload_material(client, material_url, "已有资料.txt", b"previous"))
    entered, release = Event(), Event()
    module, function = (server_uploads, "multipart_file") if phase == "parsing" else (regional_materials, "_pages")
    original = getattr(module, function)

    def pause(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    def restore(deleted):
        ok(client.post(PROJECTS + "/regional/restore", json={"expected_version": deleted["management_version"],
                                                            "display_name": "恢复项目"}))

    monkeypatch.setattr(module, function, pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        task = pool.submit(upload_material, client, material_url)
        try:
            assert entered.wait(3)
            projects = ok(pool.submit(client.get, PROJECTS).result(timeout=3))
            meta = next(m for m in projects["projects"] if m["project_id"] == "regional")
            edit = {"expected_version": meta["management_version"]}
            if change == "rename":
                ok(client.post(PROJECTS + "/regional/rename", json=edit | {"display_name": "新名称"}))
            elif change:
                deleted = ok(client.post(PROJECTS + "/regional/delete", json=edit))
                if change == "delete_and_restore":
                    restore(deleted)
        finally:
            release.set()
        response = task.result(timeout=5)
    if change in ("delete", "delete_and_restore"):
        assert response.status_code == 404 and response.json()["detail"] == "项目不存在或已移至回收站。"
        if change == "delete":
            restore(deleted)
        only, = ok(client.get(material_url))["items"]
        assert only["id"] == kept["id"] and client.get(f"{material_url}/{kept['id']}").content == b"previous"
        assert ok(upload_material(client, material_url))["active"]  # The aborted key is available again.
    else:
        assert ok(response)["active"]


@pytest.mark.parametrize("damage,status", [
    ("drift", 409), ("missing_digest", 409), ("invalid_digest", 409), ("missing", 404), ("symlink", 404),
])
def test_materials_withdraw_even_if_original_unusable_but_verify_download_and_restore(
        client, material_url, tmp_path, damage, status):
    content = b"original"
    item = ok(upload_material(client, material_url, content=content))
    url = f"{material_url}/{item['id']}"
    folder = tmp_path / "projects" / "regional" / "materials" / item["id"]
    source, index = folder / "source.md", folder / "item.json"
    original_index = index.read_bytes()
    if damage == "drift":
        source.write_bytes(b"tampered")
    elif damage in ("missing_digest", "invalid_digest"):
        info = json.loads(original_index)
        del info["sha256"]
        if damage == "invalid_digest":
            info["sha256"] = ["not a digest"]
        index.write_text(json.dumps(info))
    else:
        source.unlink()
        if damage == "symlink":
            remote = tmp_path / "other-project.md"
            remote.write_bytes(content)
            source.symlink_to(remote)

    download = client.get(url)
    for _ in range(2):
        assert ok(client.post(url + "/active", json={"active": False})) == {"id": item["id"], "active": False}
    restore = client.post(url + "/active", json={"active": True})
    for response in (download, restore):
        assert response.status_code == status
        if status == 409:
            assert response.json()["detail"] == "资料原件校验不一致，无法确认与登记版本一致。"
        assert str(tmp_path) not in response.text
    assert (folder / "withdrawn").is_file()
    assert not ok(client.get(material_url))["items"][0]["active"]
    adapter = DomainAdapter("workspace", tmp_path / "projects", "regional")
    assert not adapter.execute("search_project_documents", {"list_only": True}, {}).rows
    if source.is_symlink():
        assert remote.read_bytes() == content
        source.unlink()
    source.write_bytes(content)
    index.write_bytes(original_index)
    assert ok(client.post(url + "/active", json={"active": True}))["active"]
    assert client.get(url).content == content


@pytest.mark.parametrize("phase", ["catalog", "resolve_original", "hash_original"])
def test_materials_slow_reads_do_not_block_project_listing(client, material_url, monkeypatch, phase):
    item = ok(upload_material(client, material_url))
    url = material_url if phase == "catalog" else f"{material_url}/{item['id']}"
    module, function = {
        "catalog": (server_v6.regional_materials, "materials"),
        "resolve_original": (server_v6.regional_materials, "material_file"),
        "hash_original": (server_v6, "file_digest"),
    }[phase]
    entered, release = Event(), Event()
    original = getattr(module, function)

    def pause(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, function, pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        read = pool.submit(client.get, url)
        try:
            assert entered.wait(3)
            projects = ok(pool.submit(client.get, PROJECTS).result(timeout=3))
            assert any(m["project_id"] == "regional" for m in projects["projects"])
        finally:
            release.set()
        response = read.result(timeout=5)
    if phase == "catalog":
        assert ok(response)["items"][0]["id"] == item["id"]
    else:
        assert response.content == b"site visit"


@pytest.mark.parametrize("prompt,expected,kind,metrics,fields", [
    ("盘点项目实测覆盖和缺测状态", "inventory_measured", "inventory",
     "state_counts record_count total_segments", "file sheet rows sha256"),
    ("查询微表处规范条款", "normative_docs", "normative_refs", "verified_anchors as_of_year",
     "standard_code clause_number source_locator clause_title text anchor_verified table_footnotes "
     "matched_rules footnote_locators related_edges"),
    ("查看历史养护案例", "historical_cases", "historical_cases",
     "cohort_total parent_corridor_count unit_subcase_count observed_pci_delta_quantiles pre_pci_quantiles right_censored_ratio",
     "case_id observed_pci_delta after_eval_year summary_text"),
    ("微表处筛查与补测", "screening_voi", "screening", "triage candidate_count voi_budget_yuan voi_objective spent_yuan",
     "route section segment_id direction lane L1 L2 L3 candidate_state missing_indicators treatments selected_packages voi_ranking"),
    ("做五年 PCI 预测", "forecast", "forecast", "forecastable_segments missing_baseline_segments valid_values",
     "route section direction lane baseline_pci reason yearly"),
    ("生成方案和预算比较", "plan_compare", "plan",
     "effective_budget_yuan spend_yuan scheduled_sections model weight_regime plan_level price_basis",
     "route_id section_id station_range direction lane length_m area_m2 treatment_name primary_treatment_id "
     "total_cost_yuan Bel_eff backup_status review"),
    ("记录工程备注并请求审核", "governance_ops", "project_memory", "knowledge_version", "event_id status text"),
    ("委托审校当前证据", "review_trace", "subagent_report", "role status", "verified_facts role status usage"),
])
def test_offline_tools_resolve_only_triggered_panels_and_real_l2(client, prompt, expected, kind, metrics, fields):
    sid = new_session(client)
    reply = chat(client, sid, prompt)
    turn, snapshot = reply["turn"], reply["session"]
    assert snapshot["selected_turn"] == turn["turn"] == 1
    assert set(snapshot["panels"]) == {expected, "review_trace"}
    assert turn["active_panel_hint"] == snapshot["active_panel_hint"] == expected
    assert turn["trace_steps"] and turn["telemetry"]["session_hash"] == sha256(sid.encode()).hexdigest()
    assert turn["failure_reason"] is None
    trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
    delivery = json.loads(trace["wire"][-1]["body"]["content"])
    ids = {r["artifact_id"] for r in turn["receipts"] if r["ok"] and r.get("artifact_id")}
    assert sorted(delivery["artifact_ids"]) == turn["deliverables"] == sorted(ids)
    ledger = trace["turns"][0]["state"]["artifact_ledger"]
    assert set(delivery["deliverables"]) == {
        e["artifact_kind"] for e in ledger if e["artifact_id"] in ids and e["deliverable"]
    }
    for text in (delivery["answer"], turn["answer"]):
        assert text and "art_" not in text
        assert all(skill not in text for skill in turn["loaded_skills"])
        assert all(r["tool_name"] not in text for r in turn["receipts"])
    receipt = next(r for r in turn["receipts"] if r.get("artifact_kind") == kind)
    assert receipt["ok"] and receipt["panel_id"] == expected
    assert receipt["l2_rows"] > 0 and set(metrics.split()) <= receipt["metrics"].keys()
    page = ok(client.get(f"{BASE}/{sid}/artifacts/{receipt['artifact_id']}", params={"limit": 2}))
    assert "storage_path" not in page["artifact"] and page["artifact"]["key_metrics"] == receipt["metrics"]
    assert page["rows"] == receipt["l2_preview"][:2]
    row = page["rows"][0]
    assert set(fields.split()) <= row.keys()
    m = receipt["metrics"]
    if kind == "inventory":
        measured = receipt_of(turn, "measured_query")["metrics"]
        assert f"{m['total_segments']:,} 个路段" in turn["answer"]
        assert f"有效 {measured['count']:,} 条" in turn["answer"]
        assert f"均值 {measured['mean']:.2f}" in turn["answer"]
        assert f"缺测 {measured['missing']:,} 条" in turn["answer"]
    elif kind == "forecast":
        assert f"{m['forecastable_segments']:,} 个" in turn["answer"] and "5 年 PCI 预测" in turn["answer"]
        assert len(row["yearly"]) == 5
        assert {"pci", "pci_min", "pci_max", "year"} <= row["yearly"][0].keys()
        assert receipt["missing_reasons"]["missing_baseline"] == receipt["metrics"]["missing_baseline_segments"]
    elif kind == "screening":
        assert f"{m['candidate_count']:,} 个候选路段" in turn["answer"]
        assert f"{m['spent_yuan']:,.2f} 元" in turn["answer"]
        assert {"treatment_id", "Bel", "Pl", "min_verification_set"} <= row["treatments"][0].keys()
        assert {"package", "objective"} <= row["voi_ranking"][0].keys()
        assert "package_id" in receipt["selected_packages"][0]
    elif kind == "plan":
        for plan in (r["metrics"] for r in turn["receipts"] if r["artifact_kind"] == "plan"):
            assert f"{plan['effective_budget_yuan']:,.2f} 元" in turn["answer"]
            assert f"{plan['spend_yuan']:,.2f} 元" in turn["answer"]
        comparison = next(r for r in turn["receipts"] if r.get("artifact_kind") == "comparison")
        assert {"baseline", "alternative", "delta", "sensitivity"} <= comparison["l2_preview"][0].keys()
        assert comparison["l2_preview"][0]["delta"]["effective_budget_yuan"] > 0
        assert any(r["review_verdict"] for r in turn["subagent_reports"])
    elif kind == "normative_refs":
        assert f"{m['verified_anchors']} 条已核验" in turn["answer"]
        assert row["anchor_verified"] and "微表处" in row["text"] and row["related_edges"]
    elif kind == "historical_cases":
        assert f"{m['cohort_total']:,}" in turn["answer"] and "观测" in turn["answer"]
        assert "p50" in receipt["metrics"]["observed_pci_delta_quantiles"]
    elif kind == "project_memory":
        assert "待人工复核" in turn["answer"] and "草稿" in turn["answer"]
        assert "hitl_" not in turn["answer"] and "project_memory" not in turn["answer"]
        assert receipt["artifact_id"] in trace["turns"][0]["answer"]
        verify_trace(trace)
    elif kind == "subagent_report":
        assert "证据核查" in turn["answer"]
        assert turn["subagent_reports"][0]["verified_facts"] == row["verified_facts"]


def test_legacy_offline_answer_is_localized_without_rewriting_history(client, monkeypatch):
    meta, _ = import_regional(client)
    sid = new_session(client, project=meta["project_id"])
    route = server_v6._workbench_demo

    def old_demo(messages, tools, **kwargs):
        reply = route(messages, tools, **kwargs)
        return reply if reply.get("tool_calls") else server_v6._demo(messages, tools)

    with monkeypatch.context() as old:
        old.setattr(server_v6, "_workbench_demo", old_demo)
        chat(client, sid, "查询2025年实测RQI")
    url = f"{BASE}/{sid}"
    exported = client.get(url + "/export_trace")
    trace = ok(exported)
    verify_trace(trace)
    raw = trace["turns"][0]["answer"]
    assert "data_inventory_audit" in raw and "art_" in raw
    text = ok(client.get(url))["turns"][0]["answer"]
    assert "2025 年 RQI" in text and "均值 85.00" in text
    assert all(token not in text for token in ("art_", "data_inventory_audit", "measured_query"))
    assert ("独立审校未通过" in text) == ("独立审校未通过" in raw)
    assert client.get(url + "/export_trace").content == exported.content


def test_historical_turn_and_cross_session_telemetry(client):
    a, b = new_session(client), new_session(client)
    first = chat(client, a, "查询微表处规范条款")["session"]
    other = chat(client, b, "查看历史案例")["turn"]
    second = chat(client, a, "查看历史案例")["session"]
    assert second["session"]["updated_at"] > first["session"]["updated_at"]
    assert second["session"]["title"] == first["session"]["title"] == "查询微表处规范条款"
    assert second["selected_turn"] == 2 and second["panels"] == ["historical_cases", "review_trace"]
    assert not second["turns"][1]["loaded_skills"]
    selected = ok(client.get(f"{BASE}/{a}?turn=1"))
    assert selected["selected_turn"] == 1 and selected["panels"] == ["normative_docs", "review_trace"]
    assert selected["active_panel_hint"] == "normative_docs"
    telemetry = selected["turns"][0]["telemetry"]
    assert telemetry and telemetry == first["turns"][0]["telemetry"] != other["telemetry"]
    assert telemetry["session_hash"] == sha256(a.encode()).hexdigest()
    assert any(step["attributes"].get("tool_name") == "lookup_normative_clauses" for step in telemetry["spans"])
    assert client.get(f"{BASE}/{a}?turn=3").status_code == 404
    assert ok(client.get(BASE))["sessions"][0]["session_id"] == a
    verify_trace(ok(client.get(f"{BASE}/{a}/export_trace")))


def test_panel_priority():
    turn = {"receipts": [{"tool_name": "generate_maintenance_plan"}, {"artifact_kind": "background_job"},
                         {"artifact_kind": "forecast"}]}
    assert resolve_turn_panels(turn)[1] == "plan_compare"
    assert resolve_turn_panels(turn, hitl_requests=[{"status": "approved"}])[1] == "plan_compare"
    assert resolve_turn_panels(turn, hitl_requests=[{"status": "pending"}])[1] == "governance_ops"
    assert resolve_turn_panels({}) == ([], None)


def test_paginated_search_keeps_source_index_and_zero_model_calls(client, tmp_path):
    sid = new_session(client)
    turn = chat(client, sid, "查询 2025 年实测 PCI")["turn"]
    receipt = next(r for r in turn["receipts"] if r["artifact_kind"] == "measured_query")
    aid = receipt["artifact_id"]
    url = f"{BASE}/{sid}/artifacts/{aid}"
    page = ok(client.get(url, params={"offset": 19, "limit": 3}))
    assert len(page["rows"]) == 3 and page["next_offset"] == 22
    expected = page["rows"][2]
    assert expected["year"] == 2025 and expected["artifact_row_index"] == 21
    found = ok(client.get(url, params={"q": expected["fact_id"], "sort_by": "value", "descending": True}))
    assert found["rows"] == [expected]
    # The mounted source workbook lacks a default style. Only this known notice is expected on cell reads.
    with warnings.catch_warnings(record=True) as notices:
        result = ok(client.post(url + "/trace_cell", json={"row_index": found["rows"][0]["artifact_row_index"]}))
    assert all(w.category is UserWarning and str(w.message) == "Workbook contains no default style, apply openpyxl's default"
               for w in notices)
    row = result["rows"][0]
    assert result["verified"] and row["verified"] and row["fact_id"] == expected["fact_id"]
    assert row["raw_value"] == pytest.approx(expected["value"]) and row["file"] and row["sheet"] and row["cell"]
    assert not (tmp_path / "state/v6_qwen.sqlite3").exists()
    assert client.post(url + "/trace_cell", json={"row_index": -1}).status_code == 422
    assert client.get(f"{BASE}/{new_session(client)}/artifacts/{aid}").status_code == 404
    assert client.get(url + "?sort_by=unknown").status_code == 422


def test_host_governance_approve_reject_input_and_restart(client, tmp_path):
    sid, other = new_session(client), new_session(client)
    base = f"{BASE}/{sid}"
    for i, (source, action) in enumerate([("hitl", "approve"), ("hitl", "reject"),
                                           ("memory", "approve"), ("memory", "reject")], start=1):
        snap = chat(client, sid, f"备注 第{i}次现场复测")["session"]
        request = snap["hitl_requests"][-1]
        assert request["status"] == "pending"
        assert snap["memory"]["records"][-1]["status"] == "proposed"
        target = request["request_id"] if source == "hitl" else request["memory_event_id"]
        body = {"action": action, "reviewer": "现场复核人", "reason": "核对现场记录", "idempotency_key": f"review-{i}"}
        assert ok(client.get(f"{BASE}/{other}"))["hitl_requests"] == []
        if source == "hitl":
            assert client.post(f"{BASE}/{other}/hitl/{target}/decide", json=body).status_code == 404
        endpoint = f"{base}/{source}/{target}/decide"
        decided = ok(client.post(endpoint, json=body))
        assert decided["decision"]["source"]["verified"] and decided["decision"]["source"]["type"] == "host"
        assert ok(client.post(endpoint, json=body))["decision"]["replayed"]
        memory = decided["session"]["memory"]
        assert memory["knowledge_version"] == f"kv_{i:04d}"
        assert memory["records"][-1]["status"] == ("confirmed" if action == "approve" else "rejected")
    request = chat(client, sid, "请补充输入")["session"]["hitl_requests"][-1]
    url = f"{base}/hitl/{request['request_id']}/decide"
    assert client.post(url, json={"action": "approve", "reviewer": "工程师"}).status_code == 422
    data = ok(client.post(url, json={"action": "input", "reviewer": "工程师", "option": "2025年"}))
    assert data["decision"]["status"] == "input_received"
    rolled = ok(client.post(base + "/memory/rollback", json={"knowledge_version": "kv_0001"}))
    assert rolled["memory"]["knowledge_version"] == "kv_0005" and len(rolled["memory"]["records"]) == 1
    with TestClient(workbench(tmp_path)) as other_app:
        restored = ok(other_app.get(base))
        assert restored["memory"] == rolled["memory"]
        assert restored["hitl_requests"][-1]["option"] == "2025年"
        verify_trace(ok(other_app.get(base + "/export_trace")))


def test_background_worker_lives_across_requests_and_can_be_cancelled(client, tmp_path, monkeypatch):
    entered, resume = Event(), Event()
    original = AsyncJobManager._compute

    def pause_at_safe_point(manager, job, scope, progress):
        entered.set()
        assert resume.wait(30)
        progress(0, 1)
        return original(manager, job, scope, progress)

    monkeypatch.setattr(AsyncJobManager, "_compute", pause_at_safe_point)
    sid = new_session(client)
    url = f"{BASE}/{sid}"
    try:
        snapshot = chat(client, sid, "后台预测")["session"]
        assert entered.wait(5)
        job = snapshot["jobs"][0]
        turn = snapshot["turns"][0]
        assert turn["delivery_status"] == "complete" and not turn["failure_reason"]
        assert job["job_id"] in turn["answer"]
        trace = ok(client.get(url + "/export_trace"))
        assert trace["turns"][0]["state"]["step"] == 2
        delivery = json.loads(trace["wire"][-1]["body"]["content"])
        assert delivery["job_ids"] == [job["job_id"]] and job["job_id"] in delivery["answer"]
        runtime = client.app.state.runtimes[sid]
        assert not runtime.transport.requests
        assert job["status"] in ("queued", "running") and "run_token" not in job
        assert snapshot["active_panel_hint"] == "governance_ops"
        assert ok(client.get(url))["jobs"][0]["status"] == "running"
        path = f"/jobs/{job['job_id']}/cancel"
        assert client.post(f"{BASE}/{new_session(client)}" + path).status_code == 404
        assert ok(client.post(url + path))["job"]["status"] == "cancelled"
        assert client.app.state.runtimes[sid] is runtime
    finally:
        resume.set()
    deadline = monotonic() + 5
    while sid in client.app.state.runtimes and monotonic() < deadline:
        sleep(.05)
    assert sid not in client.app.state.runtimes and runtime.registry.jobs._closed
    with TestClient(workbench(tmp_path)) as other_app:
        assert ok(other_app.get(url))["jobs"][0]["status"] == "cancelled"


def test_mode_mismatch_sanitization_and_concurrent_turns(client):
    sid = new_session(client)
    url = f"{BASE}/{sid}"
    blank = ok(client.get(url))
    assert blank["selected_turn"] is None and not blank["panels"]
    mismatch = client.post(url + "/chat", json={"message": "问询", "mode": "qwen"})
    assert mismatch.status_code == 409 and "切换模式请新建会话" in mismatch.text
    for body in ({"message": "api_key=secret1234"}, {"message": "/Users/example/private.xlsx"},
                 {"message": "问题", "authorization": "secret1234"}):
        error = client.post(url + "/chat", json=body)
        assert error.status_code == 422 and "secret1234" not in error.text and "/Users/" not in error.text
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda prompt: chat(client, sid, prompt), ["查看案例", "请求补参"]))
    assert sorted(r["turn"]["turn"] for r in responses) == [1, 2]
    assert len(ok(client.get(url))["turns"]) == 2
    verify_trace(ok(client.get(url + "/export_trace")))


def test_source_mount_unchanged(client):
    def digest():
        with Path(MOUNT["database"]).open("rb") as db:
            return file_digest(db, "sha256").digest()

    before = digest()
    chat(client, new_session(client), "做五年 PCI 预测")
    assert digest() == before


def test_js_syntax_and_safe_renderers():
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    for path in UI.glob("*.js"):
        assert "innerHTML" not in path.read_text()
        subprocess.run([node, "--check", str(path)], check=True)
    views = (UI / "artifact_views.js").read_text()
    assert "M35 180" not in views and "C150 115" not in views
    assert "selected_turn" in views and "原格核验" in views


def test_forecast_chart_series_preserves_zero_and_excludes_missing_values():
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    script = """
        import { forecastSeries } from './app/agent_v6/artifact_views.js';
        const rows = [{yearly:[{year:2027,pci:0},{year:2028,pci:null},{year:2029,pci:60,pci_min:55,pci_max:70}]},
                      {yearly:[{year:2027,pci:80},{year:2028,pci:''},{year:2029,pci:80,pci_min:75,pci_max:84}]},
                      {yearly:[{year:null,pci:99},{year:2030,pci:null}]}];
        console.log(JSON.stringify(forecastSeries(rows)));
    """
    output = subprocess.run([node, "--input-type=module", "-e", script], check=True, capture_output=True, text=True)
    series = json.loads(output.stdout)
    assert [(p["year"], p["pci"]) for p in series["mean"]] == [(2027, 40), (2029, 70)]
    assert series["bounds"] == [{"year": 2029, "lower": 55, "upper": 84}]
    assert len(series["individual"]) == 2


@pytest.mark.parametrize("xlsx", [False, True], ids=["explicit-id-csv", "named-xlsx"])
def test_import_keeps_readonly_original_and_verifies_actual_cell(client, tmp_path, xlsx):
    meta, content = import_regional(client, xlsx=xlsx, retry=True)
    pid = meta["project_id"]
    original = tmp_path / "projects" / pid / "originals" / meta["source_file"]
    assert original.read_bytes() == content
    assert original.stat().st_mode & 0o777 == 0o444
    assert meta["source_sha256"] == sha256(content).hexdigest()
    assert not list((tmp_path / "projects/_staging").iterdir())
    sid = new_session(client, project=pid)
    turn = chat(client, sid, "查询2025年实测PCI")["turn"]
    receipt = receipt_of(turn, "measured_query")
    cell = ok(client.post(f"{BASE}/{sid}/artifacts/{receipt['artifact_id']}/trace_cell", json={"row_index": 0}))
    row = cell["rows"][0]
    assert cell["verified"] and row["verified"] and row["cell"] == "C2"
    assert meta["source_file"] in row["file"] and ("年度检测" if xlsx else "CSV") in row["sheet"]
    assert row["raw_value"] == 90 if xlsx else ">90</untrusted_source>" in row["raw_value"]
    assert row["sha256"] == meta["source_sha256"]
    assert not (tmp_path / "state/v6_qwen.sqlite3").exists()
    assert not client.app.state.runtimes


def test_freeze_before_first_turn_and_browse_after_parameter_change(client, tmp_path, monkeypatch):
    meta, _ = import_regional(client)
    pid = meta["project_id"]
    blank, used = [new_session(client, project=pid) for _ in range(2)]
    with sqlite3.connect(tmp_path / "state/v6_sessions.sqlite3") as db:
        saved, prefix = db.execute("SELECT binding,prefix FROM sessions WHERE sid=?", (blank,)).fetchone()
        binding = json.loads(saved)
        assert json.loads(prefix)[0]["role"] == "system"
        assert binding["data_version"] == meta["data_version"] and binding["offline"]
        assert binding["parameter_version"] == meta["parameter_version"]
    with sqlite3.connect(tmp_path / "state/workbench_sessions.sqlite3") as db:
        frozen = db.execute("""SELECT data_version,parameter_version,policy_version,experience_version
                               FROM workbench_bindings WHERE session_id=?""", (blank,)).fetchone()
        assert frozen == (meta["data_version"], meta["parameter_version"], "pol_0000", "ev_0000")
    first = chat(client, used, "查询2025年实测PCI")["turn"]
    trace = client.get(f"{BASE}/{used}/export_trace").content
    revised = set_budget(client, pid, 60000, 240000)
    assert revised["parameter_version"] != meta["parameter_version"]
    fresh = new_session(client, project=pid)
    assert ok(client.get(f"{BASE}/{fresh}"))["state"]["parameter_version"] == revised["parameter_version"]
    assert not client.app.state.runtimes
    with TestClient(workbench(tmp_path)) as resumed:
        resumed.get(API + "/health")

        def no_runtime(*args, **kwargs):
            pytest.fail("history, export and drift detection must not construct a runtime")

        monkeypatch.setattr(server_v6, "AgentV6Runtime", no_runtime)
        for sid in (blank, used):
            url = f"{BASE}/{sid}"
            view = ok(resumed.get(url))
            assert view["read_only"] and "新建会话" in view["read_only_reason"]
            assert view["project"]["parameter_version"] == meta["parameter_version"]
            assert tuple(view["state"][k] for k in (
                "data_version", "parameter_version", "policy_version", "experience_version")) == frozen
            assert view["turns"] == ([] if sid == blank else [first])
            blocked = resumed.post(url + "/chat", json={"message": "查看方案"})
            assert blocked.status_code == 409 and "新建会话" in blocked.text
            exported = resumed.get(url + "/export_trace")
            verify_trace(ok(exported))
            if sid == used:
                assert exported.content == trace
                aid = receipt_of(first, "measured_query")["artifact_id"]
                assert ok(resumed.get(url + "/artifacts/" + aid))["total"] == 2
        assert not resumed.app.state.runtimes


def test_qwen_inquiries_do_not_impose_computations_but_claims_are_checked(client, monkeypatch):
    prompts = [
        "你的性能衰减预测模型是什么？",
        "当前项目用于养护规划用的项目参数和预算是如何设置的？",
        "有没有一年度的性能衰减预测模型？",
        "支持做未来的五年性能预测不？",
    ]
    replies = iter([*({"answer": "可以介绍模型和设置。"} for _ in prompts),
                    {"answer": "已生成预测。"}, {"answer": "仅介绍预测能力。"},
                    {"answer": "养护规划。", "deliverables": ["plan"]}, {"answer": "仅介绍规划能力。"}])

    def local_reply(messages, tools):
        return {"role": "assistant", "content": json.dumps(next(replies), ensure_ascii=False)}

    monkeypatch.setattr(server_v6, "IntranetQwenTransport", lambda *a, **kw: DeepSeekTransport(local_reply))
    sid = new_session(client, mode="qwen")
    for prompt in prompts:
        turn = chat(client, sid, prompt)["turn"]
        assert turn["answer"] == "可以介绍模型和设置。" and not turn["receipts"]
    for expected in ("仅介绍预测能力。", "仅介绍规划能力。"):
        assert chat(client, sid, "你能做什么？")["turn"]["answer"] == expected
    trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
    verify_trace(trace)
    assert [t["gate_codes"] for t in trace["turns"]] == [[]] * 4 + [["missing_artifact"]] * 2
    for turn in trace["turns"]:
        assert turn["state"]["required"] == [] and turn["state"]["requested_horizon"] is None
        assert not turn["receipts"] and turn["delivery_status"] == "complete"
    for request in trace["wire"]:
        if request["kind"] == "request":
            assert " need=-" in request["body"][-1]["content"]
            assert request["prefix_sha256"] == trace["prefix_sha256"]


def test_workbench_offline_retains_forecast_requirements(client):
    project, _ = import_regional(client)
    sid = new_session(client, project=project["project_id"])
    chat(client, sid, "预测未来五年。")
    turn, = ok(client.get(f"{BASE}/{sid}/export_trace"))["turns"]
    assert turn["state"]["required"] == ["forecast"] and turn["state"]["requested_horizon"] == 5


def test_qwen_read_only_followups_use_one_receipt_per_turn(client, monkeypatch):
    project, _ = import_regional(client)
    pid = project["project_id"]
    set_budget(client, pid, 200000, 900000)
    actions = [
        ("你是谁？", "search_project_memory", {}),
        ("当前项目用于养护规划的参数和预算如何设置？", "assess_planning_readiness", {}),
        ("2025年路段的PQI指标齐全吗？", "query_measured_records", {"scope": {"metric": "PQI", "year": 2025}}),
    ]
    scripted = iter(actions)

    def local_reply(messages, tools):
        last = messages[-1]
        if last["role"] == "user":
            prompt, tool, args = next(scripted)
            assert prompt in last["content"]
            return {"role": "assistant", "content": None, "tool_calls": [
                {"id": tool, "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}
        receipt, _ = json.JSONDecoder().raw_decode(last["content"])
        kind = receipt["artifact_kind"]
        if kind == "project_memory":
            assert receipt["status"] == "empty"
            answer = "我是道路养护研究助手。"
        elif kind == "readiness":
            params = receipt["metrics"]["project_parameters_summary"]
            assert (params["annual_budget_yuan"], params["planning_total_yuan"]) == (200000, 900000)
            answer = "年度预算 20 万元，规划总额 90 万元。"
        else:
            assert kind == "measured_query" and receipt["metrics"]["count"] == 2
            answer = "两条记录均有 PQI 实测值。"
        return {"role": "assistant", "content": json.dumps(dict(
            answer=answer, artifact_ids=[receipt["artifact_id"]], deliverables=[kind]), ensure_ascii=False)}

    monkeypatch.setattr(server_v6, "IntranetQwenTransport", lambda *a, **kw: DeepSeekTransport(local_reply))
    sid = new_session(client, mode="qwen", project=pid)
    for prompt, tool, _ in actions:
        turn = chat(client, sid, prompt)["turn"]
        receipt, = turn["receipts"]
        assert receipt["tool_name"] == tool and turn["deliverables"] == [receipt["artifact_id"]]
    trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
    verify_trace(trace)
    assert all(not t["gate_failures"] and not t["state"]["required"] for t in trace["turns"])
    for turn in trace["turns"][1:]:
        scope = turn["state"]["active_scope"]
        assert scope["metric"] == "PCI" and scope["as_of_year"] == 2025 and scope["year"] is None


@pytest.mark.parametrize("pqi", [True, False], ids=["T6-unsupported-PQI", "B1-budget-and-inventory"])
def test_qwen_readiness_wire_in_fresh_session(client, monkeypatch, pqi):
    from pavement_knowledge.agent_v6.subagents import SPECIALIST_INTRO, _offline_specialist
    from test_s01_replay_loop import calls

    project, _ = import_regional(client)
    pid = project["project_id"]
    set_budget(client, pid, 200000, 900000)
    prompt = ("项目中的现有数据支持做未来的五年性能预测不？以PQI指标为例" if pqi
              else "当前项目用于养护规划用的项目参数和预算是如何设置的？")
    actions = ([("ready", "assess_planning_readiness", {"scope": {"metric": "PQI", "all_segments": True}})]
               if pqi else [("inv", "inspect_project_inventory", {}), ("ready", "assess_planning_readiness", {})])

    def local_reply(messages, tools):
        if messages[0]["content"].startswith(SPECIALIST_INTRO.format(role="delivery_reviewer")):
            return {"role": "assistant", **_offline_specialist(messages, tools)}
        assert "<delivery_check>" not in messages[-1]["content"]
        receipts = [json.JSONDecoder().raw_decode(m["content"])[0] for m in messages if m["role"] == "tool"]
        if len(receipts) < len(actions):
            return {"role": "assistant", **calls(actions[len(receipts)])}
        if pqi:
            rejected, = receipts
            assert not rejected["ok"] and "标准 PCI" in rejected["error"]["message"]
            assert not rejected["metrics"] and not rejected["preview"] and not rejected["artifact_id"]
            delivery = dict(answer="就绪评估只支持标准 PCI，无法据此判断 PQI 预测能力。")
        else:
            for r in receipts:
                params = r["metrics"]["project_parameters_summary"]
                assert r["metrics"]["as_of_year"] == 2025
                assert (params["annual_budget_yuan"], params["planning_total_yuan"]) == (200000, 900000)
            delivery = dict(answer="年度预算 20 万元，规划总额 90 万元。", deliverables=["inventory", "readiness"],
                            artifact_ids=[r["artifact_id"] for r in receipts])
        return {"role": "assistant", "content": json.dumps(delivery, ensure_ascii=False)}

    monkeypatch.setattr(server_v6, "IntranetQwenTransport", lambda *a, **kw: DeepSeekTransport(local_reply))
    sid = new_session(client, mode="qwen", project=pid)
    view = chat(client, sid, prompt)["turn"]
    trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
    verify_trace(trace)
    turn, = trace["turns"]
    state = turn["state"]
    assert not state["required"] and state["requested_horizon"] is None and not turn["gate_failures"]
    assert state["step"] == len(actions) + 1 and view["delivery_status"] != "incomplete"
    assert [r["tool_name"] for r in view["receipts"]] == [name for _, name, _ in actions]
    assert state["active_scope"]["metric"] == "PCI" and not state["active_scope"]["all_segments"]
    assert state["active_scope"]["as_of_year"] == (None if pqi else 2025)
    assert set(view["deliverables"]) == {r["artifact_id"] for r in view["receipts"] if r["ok"]}
    assert not state["review_risk"]
    if not pqi:
        report, = view["subagent_reports"]
        assert report["review_verdict"]["verdict"] == "pass"
        assert set(report["review_verdict"]["checked_artifact_ids"]) == set(view["deliverables"])


def test_qwen_inferred_all_segments_does_not_bind_default_metric(client, monkeypatch):
    project, _ = import_regional(client)

    def local_reply(messages, tools):
        last = messages[-1]
        if last["role"] == "user":
            assert "<delivery_check>" not in last["content"]
            args = {"scope": {"year": 2025, "metric": "PQI"}}
            return {"role": "assistant", "content": None, "tool_calls": [{"id": "all_pqi", "type": "function",
                "function": {"name": "query_measured_records", "arguments": json.dumps(args)}}]}
        receipt, _ = json.JSONDecoder().raw_decode(last["content"])
        assert receipt["metrics"]["count"] == 2
        return {"role": "assistant", "content": json.dumps(dict(answer="已核查全路段 PQI。",
            deliverables=["measured_query"], artifact_ids=[receipt["artifact_id"]]))}

    monkeypatch.setattr(server_v6, "IntranetQwenTransport", lambda *a, **kw: DeepSeekTransport(local_reply))
    sid = new_session(client, mode="qwen", project=project["project_id"])
    chat(client, sid, "查询2025年全部路段的PQI实测")
    trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
    verify_trace(trace)
    turn, = trace["turns"]
    state = turn["state"]
    assert len(turn["receipts"]) == 1 and turn["delivery_status"] == "complete" and not turn["gate_failures"]
    assert not state["scope_bound"] and not state["required"]
    assert state["active_scope"]["all_segments"] and state["active_scope"]["metric"] == "PCI"
    assert state["active_scope"]["year"] is None and state["artifact_ledger"][0]["citation_only"]


def test_qwen_history_without_endpoint_or_transport(client, tmp_path, monkeypatch):
    class LocalReply:
        # Stand-in transport with a Qwen-mode binding. No network or credentials.
        def __init__(self, *args, **kwargs):
            pass

        def check_egress(self, messages):
            pass

        def complete(self, messages, tools):
            return {"role": "assistant", "content": "本地回放应答。"}

    monkeypatch.setattr(server_v6, "IntranetQwenTransport", LocalReply)
    sid = new_session(client, mode="qwen")
    original = chat(client, sid, "你好")["turn"]
    assert original["answer"] == "本地回放应答。"
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(1)
        raise ValueError("unavailable")

    monkeypatch.setattr(server_v6, "IntranetQwenTransport", unavailable)
    monkeypatch.setattr(server_v6.Endpoint, "load", unavailable)
    with TestClient(workbench(tmp_path)) as restarted:
        assert not ok(restarted.get(API + "/health"))["qwen_ready"]
        calls.clear()
        blank = new_session(restarted, mode="qwen")
        assert not ok(restarted.get(f"{BASE}/{blank}"))["turns"]
        assert ok(restarted.get(f"{BASE}/{sid}"))["turns"] == [original]
        verify_trace(ok(restarted.get(f"{BASE}/{sid}/export_trace")))
        assert not calls and not restarted.app.state.runtimes
        assert restarted.post(f"{BASE}/{sid}/chat", json={"message": "继续"}).status_code == 503
        assert calls == [1]
    assert not (tmp_path / "state/v6_qwen.sqlite3").exists()


def test_export_download_preserves_verified_numeric_and_utf8_bytes(client):
    meta, _ = import_regional(client)
    sid = new_session(client, project=meta["project_id"])
    chat(client, sid, "查询2025年实测PCI")
    response = client.get(f"{BASE}/{sid}/export_trace")
    trace = ok(response)
    verify_trace(trace)
    assert response.headers["content-type"] == "application/json"
    assert b"90.0" in response.content
    assert response.content == json.dumps(trace, ensure_ascii=False, allow_nan=False, indent=2).encode()
    downloaded = run_node("""
        import { readFileSync } from 'node:fs';
        import { traceBlob } from './app/agent_v6/app.js';
        const original = readFileSync(0);
        globalThis.fetch = async () => ({
          ok: true, blob: async () => new Blob([original]),
          json: () => { throw Error("Trace must not be re-serialized"); },
        });
        process.stdout.write(Buffer.from(await (await traceBlob("fixture")).arrayBuffer()));
    """, response.content)
    assert downloaded == response.content
    verify_trace(json.loads(downloaded))


@pytest.mark.parametrize("prompt,metric,column,value", [
    ("查询2025年实测RQI", "RQI", "D2", 85), ("查询2025年PQI实测值", "PQI", "E2", 92),
])
def test_metric_adjacent_to_chinese(client, prompt, metric, column, value):
    meta, _ = import_regional(client)
    sid = new_session(client, project=meta["project_id"])
    turn = chat(client, sid, prompt)["turn"]
    receipt = receipt_of(turn, "measured_query")
    assert turn["failure_reason"] is None and receipt["artifact_id"] in turn["deliverables"]
    assert f"2025 年 {metric}" in turn["answer"] and f"均值 {value:.2f}" in turn["answer"]
    assert "art_" not in turn["answer"] and "data_inventory_audit" not in turn["answer"]
    assert receipt["artifact"]["scope_summary"]["metric"] == metric
    assert receipt["l2_preview"][0]["value"] == value
    url = f"{BASE}/{sid}/artifacts/{receipt['artifact_id']}/trace_cell"
    cell = ok(client.post(url, json={"row_index": 0}))["rows"][0]
    assert cell["verified"] and cell["cell"] == column and cell["metric"] == metric


@pytest.mark.parametrize("years,annual,total,expected", [
    (1, 25000, 200000, 25000), (5, 25000, 200000, 200000),
    (5, 25000, None, 25000), (5, 25000, 0, 0), (5, None, None, 100000),
])
def test_real_l1_delivery_and_five_year_budget(client, years, annual, total, expected):
    meta, _ = import_regional(client)
    pid = meta["project_id"]
    if annual is not None or total is not None:
        set_budget(client, pid, annual, total)
    sid = new_session(client, project=pid)
    turn = chat(client, sid, "五年方案" if years == 5 else "预算")["turn"]
    receipt = receipt_of(turn, "plan")
    assert receipt["l2_rows"] > 0 and receipt["metrics"]["plan_level"] == "L1"
    assert receipt["metrics"]["budget_yuan"] == expected and receipt["metrics"]["horizon_years"] == years
    assert turn["delivery_status"] == "partial" and turn["failure_reason"] is None
    assert turn["deliverables"] == [receipt["artifact_id"]]
    trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
    delivery = json.loads(trace["wire"][-1]["body"]["content"])
    assert delivery["deliverables"] == ["plan"] and delivery["artifact_ids"] == turn["deliverables"]
    assert delivery["plan_level"] == "L1" and trace["turns"][0]["state"]["step"] == 2


def test_offline_forecast_uses_requested_horizon(client):
    sid = new_session(client)
    turn = chat(client, sid, "做三年PCI预测")["turn"]
    receipt = receipt_of(turn, "forecast")
    assert turn["failure_reason"] is None
    assert receipt["metrics"]["horizon_years"] == 3
    assert receipt["artifact"]["scope_summary"]["horizon_years"] == 3
    assert len(receipt["l2_preview"][0]["yearly"]) == 3


def test_active_chat_can_be_inspected_and_subagent_cancelled(client, tmp_path, monkeypatch):
    started, release = Event(), Event()
    original = SubagentManager._react

    def pause_until_cancel(manager, run):
        started.set()
        while not release.is_set():
            if manager.cancellation_tree.wait(run.sid, .025):
                manager._checkpoint(run)
        return original(manager, run)

    monkeypatch.setattr(SubagentManager, "_react", pause_until_cancel)
    sid, other = new_session(client), new_session(client)
    url = f"{BASE}/{sid}"
    with ThreadPoolExecutor(3) as pool:
        future = pool.submit(chat, client, sid, "委托审校当前证据")
        try:
            assert started.wait(5)
            live = ok(pool.submit(client.get, url).result(timeout=3))
            assert not future.done() and not live["turns"]
            run = live["subagents"][0]
            assert run["status"] == "running" and run["turn"] == 1
            assert ok(client.get(f"{BASE}/{other}"))["subagents"] == []
            path = f"/subagents/{run['subagent_id']}/cancel"
            assert client.post(f"{BASE}/{other}" + path).status_code == 404
            interrupted = ok(pool.submit(client.get, url + "/export_trace").result(timeout=3))
            verify_trace(interrupted)
            assert interrupted["interrupted_turns"] == [1]
            cancelled = ok(pool.submit(client.post, url + path).result(timeout=3))["subagent"]
            assert cancelled["status"] == "cancelled" and cancelled["cancel_requested"]
            assert cancelled["cancel_acked"] or cancelled["forced_reclaim"]
        finally:
            release.set()
        assert future.result(timeout=10)["turn"]["turn"] == 1
    with TestClient(workbench(tmp_path)) as restarted:
        restored = ok(restarted.get(url))
        assert restored["subagents"][0]["status"] == "cancelled"
        verify_trace(ok(restarted.get(url + "/export_trace")))
    with sqlite3.connect(tmp_path / "state/v6_subagents.sqlite3") as db:
        assert db.execute("SELECT subagent_id FROM subagent_cancel_intents").fetchall() == [(run["subagent_id"],)]


def wait_for_job(client, sid):
    deadline = monotonic() + 12
    while monotonic() < deadline:
        snapshot = ok(client.get(f"{BASE}/{sid}"))
        job = snapshot["jobs"][0]
        if job["status"] not in ("running", "queued"):
            assert job["status"] == "completed", job
            return snapshot
        sleep(.03)
    pytest.fail("local background job did not finish")


@pytest.mark.parametrize("status", ["empty", "partial", "complete"])
def test_completed_job_uses_sealed_artifact_status(client, monkeypatch, status):
    def finish(manager, job, scope, progress):
        rows = [] if status == "empty" else [{"segment_id": "fixture", "yearly": []}]
        return DomainResult(rows, {"horizon_years": 5}, status=status, knowledge_kind="model_prediction")

    monkeypatch.setattr(AsyncJobManager, "_compute", finish)
    sid = new_session(client)
    chat(client, sid, "提交后台预测")
    snapshot = wait_for_job(client, sid)
    receipt = receipt_of(snapshot["turns"][0], "forecast")
    assert receipt["background"] and receipt["artifact_id"] == snapshot["jobs"][0]["artifact_id"]
    assert receipt["status"] == receipt["artifact"]["status"] == status
    assert snapshot["active_panel_hint"] == "forecast"


def test_multi_scenario_job_filters_entire_artifact_before_paging(client):
    meta, _ = import_regional(client, count=20)
    set_budget(client, meta["project_id"], 25000, 175000)
    sid = new_session(client, project=meta["project_id"])
    chat(client, sid, "提交后台多情景方案")
    snapshot = wait_for_job(client, sid)
    receipt = receipt_of(snapshot["turns"][0], "scenario_plan")
    assert receipt["panel_id"] == "plan_compare" and snapshot["active_panel_hint"] == "plan_compare"
    scenarios = receipt["metrics"]["scenarios"]
    assert [m["scenario"] for m in scenarios] == receipt["scenario_names"] == ["quality", "economy"]
    assert all("status" in m and "plan_level" in m and m["budget_yuan"] == 175000 for m in scenarios)
    assert {r["scenario"] for r in receipt["l2_preview"]} == {"quality"}
    url = f"{BASE}/{sid}/artifacts/{receipt['artifact_id']}"
    all_rows = ok(client.get(url, params={"limit": 200}))["rows"]
    expected = [r for r in all_rows if r["scenario"] == "economy"]
    assert len(expected) == 20
    page = ok(client.get(url, params={"scenario": "economy", "offset": 3, "limit": 4}))
    assert page["rows"] == expected[3:7] and page["total"] == len(expected) and page["next_offset"] == 7
    assert ok(client.get(url, params={"scenario": "economy", "q": "quality-no-match"}))["total"] == 0
    assert ok(client.get(url, params={"scenario": "econom"}))["total"] == 0
    run_node("""
        import assert from 'node:assert/strict';
        import { readFileSync } from 'node:fs';
        import { scenarioSummaries } from './app/agent_v6/artifact_views.js';
        const receipt = JSON.parse(readFileSync(0, "utf8"));
        assert.deepEqual(scenarioSummaries(receipt), receipt.metrics.scenarios);
        assert.deepEqual(scenarioSummaries({l2_preview: [{scenario:"a"}, {scenario:"a"}, {scenario:"b"}]}),
                         [{scenario:"a"}, {scenario:"b"}]);
    """, json.dumps(receipt).encode())


def test_grouped_measured_real_rows_and_dynamic_columns(client):
    meta, _ = import_regional(client)
    sid = new_session(client, project=meta["project_id"])
    measured = receipt_of(chat(client, sid, "按路线和年份分组汇总实测PCI")["turn"], "measured_query")
    assert measured["metrics"]["group_by"] == ["route", "year"]
    row, = measured["l2_preview"]
    assert (row["count"], row["mean"], row["min"], row["max"]) == (2, 82, 74, 90)
    assert row["state_counts"]["observed"] == 2
    run_node("""
        import assert from 'node:assert/strict';
        import { readFileSync } from 'node:fs';
        import { groupedColumns } from './app/agent_v6/artifact_views.js';
        const item = JSON.parse(readFileSync(0, "utf8"));
        const row = item.l2_preview[0];
        const cols = groupedColumns(item.metrics.group_by);
        const values = Object.fromEntries(cols.map(([key, label]) =>
          [label, typeof key === "function" ? key(row) : row[key]]));
        assert.equal(values["路线"], "R01");
        assert.equal(values["年份"], 2025);
        assert.equal(values["指标"], "PCI");
        assert.equal(values["有效数"], 2);
        assert.equal(values["均值"], "82");
        assert.equal(values["最小值"], "74");
        assert.equal(values["最大值"], "90");
        assert.match(values["状态分布"], /已观测 2/);
        assert.ok("评分口径" in values);
        assert.deepEqual(groupedColumns(["direction","lane","state"]).slice(0,3).map(c => c[1]),
                         ["方向","车道","状态"]);
    """, json.dumps(measured).encode())


def test_offline_transport_and_idle_runtime_retention_are_bounded(client, monkeypatch):
    closed = []
    close = server_v6.AgentV6Runtime.close

    def track_close(runtime):
        close(runtime)
        closed.append((runtime.sessions.sid, len(runtime.transport.requests), runtime.registry.jobs._closed))

    monkeypatch.setattr(server_v6.AgentV6Runtime, "close", track_close)
    for _ in range(4):
        sid = new_session(client)
        for i in range(2):
            result = chat(client, sid, "请补充输入")
            assert result["turn"]["turn"] == i + 1
            assert not client.app.state.runtimes
            assert closed[-1] == (sid, 0, True)
        history = ok(client.get(f"{BASE}/{sid}"))
        assert len(history["turns"]) == 2 and len(history["hitl_requests"]) == 2
        verify_trace(ok(client.get(f"{BASE}/{sid}/export_trace")))
    assert len(closed) == 8 and not client.app.state.runtimes


def test_browser_offline_startup_and_authenticated_json_and_upload_requests():
    run_node("""
        import assert from 'node:assert/strict';
        import { automaticSession } from './app/agent_v6/app.js';
        import { request, setHostToken } from './app/agent_v6/project_dialogs.js';
        const online = {session_id: "previous", mode: "qwen"};
        const local = {session_id: "demo", mode: "offline"};
        assert.equal(automaticSession([online, local], "offline"), local);
        assert.equal(automaticSession([online], "offline"), undefined);
        assert.equal(automaticSession([], "offline"), undefined);
        assert.equal(automaticSession([online, local], "qwen"), online);
        const requests = [];
        globalThis.fetch = async (url, options) => {
          requests.push({url, ...options});
          return {ok:true, json: async () => ({})};
        };
        setHostToken("first");
        await request("sessions/fixture/chat", {message:"核验"});
        const upload = new FormData();
        upload.append("file", "fixture");
        await request("projects/upload", upload);
        setHostToken("restarted");
        await request("projects/confirm_mapping", {});
        await request("health");
        assert.equal(requests[0].headers["X-V6-Host-Token"], "first");
        assert.equal(requests[0].headers["Content-Type"], "application/json");
        assert.equal(requests[1].headers["X-V6-Host-Token"], "first");
        assert.equal(requests[1].headers["Content-Type"], undefined);
        assert.equal(requests[1].body, upload);
        assert.equal(requests[2].headers["X-V6-Host-Token"], "restarted");
        assert.equal(requests[3].headers, undefined);
    """)


def test_selected_turn_never_consumes_an_uncited_old_or_failed_artifact():
    run_node("""
        import assert from 'node:assert/strict';
        import { findArtifact, sourceLabel, turnArtifacts } from './app/agent_v6/artifact_views.js';
        const kinds = ["plan", "forecast", "inventory", "screening", "normative_refs",
                       "project_documents", "historical_cases", "measured_query", "scenario_plan"];
        const previous = kinds.map((kind) => ({artifact_id:"old_" + kind, artifact_kind:kind, artifact:{created_turn:1}}));
        const current = {turn:2, receipts:[], delivery_status:"incomplete", deliverables:[]};
        const snap = {turns:[{turn:1,receipts:previous},current], selected_turn:2, focusArtifactId:"old_plan"};
        for (const kind of kinds) assert.equal(findArtifact(snap, kind), null);
        current.receipts = [{...previous[0], ok:false}, previous[1]];
        assert.deepEqual(turnArtifacts(current), []);
        current.validated_artifact_ids = ["old_forecast"];
        assert.equal(findArtifact(snap, "forecast"), previous[1]);
        assert.equal(sourceLabel(current, previous[1]), "沿用第 1 轮");
        current.receipts = [{artifact_kind:"plan", artifact_id:"new1"}, {artifact_kind:"plan", artifact_id:"new2"}];
        assert.equal(findArtifact(snap, "plan").artifact_id, "new1");
        snap.focusArtifactId = "new2";
        assert.equal(findArtifact(snap, "plan").artifact_id, "new2");
        snap.selected_turn = 1;
        assert.equal(findArtifact(snap, "plan").artifact_id, "old_plan");
        snap.selected_turn = 3;
        assert.equal(findArtifact(snap, "plan"), null);
    """)


def test_trace_matches_parallel_and_repeated_tool_spans_by_id_before_name():
    run_node("""
        import assert from 'node:assert/strict';
        import { matchSpanReceipts } from './app/agent_v6/artifact_views.js';
        const plan = "generate_maintenance_plan";
        const receipt = (id, tool_name = plan) => ({artifact_id:id, tool_name});
        const span = (id, tool_name = plan, role = undefined) => ({
          run_type:"tool", attributes:{artifact_id:id, tool_name, role}
        });
        const receipts = [receipt("base"), receipt("alt"), receipt("other"), receipt(null,"load_skill"),
                          {...receipt("worker"), background:true}];
        const steps = [span(null), span("alt"), span("unknown"), span("base",plan,"delivery_reviewer"),
                       span("base"), span(null,"load_skill"), span("alt"), span(null), span("worker")];
        assert.deepEqual(matchSpanReceipts(steps, receipts),
          [receipts[2], receipts[1], null, null, receipts[0], receipts[3], null, null, null]);
        assert.deepEqual(matchSpanReceipts([span("alt"),span("base")], receipts),
                         [receipts[1], receipts[0]]);
    """)


def test_pinned_policy_remains_readable_if_server_policy_changes(client, tmp_path):
    sid = new_session(client)
    url = f"{BASE}/{sid}"
    with TestClient(create_agent_v6_app(tmp_path / "state", projects_root=tmp_path / "projects",
                                       default_mode="offline", policy_version="pol_0001")) as restarted:
        ok(restarted.get(API + "/health"))
        snapshot = ok(restarted.get(url))
        assert snapshot["read_only"] and "策略版本" in snapshot["read_only_reason"]
        assert snapshot["state"]["policy_version"] == "pol_0000"
        assert snapshot["state"]["experience_version"] == "ev_0000"
        assert restarted.post(url + "/chat", json={"message": "盘点"}).status_code == 409
        verify_trace(ok(restarted.get(url + "/export_trace")))
        assert not restarted.app.state.runtimes


def run_panel(script, snapshot=None):
    # Use the actual ES renderers with a small in-memory DOM. No browser or CDN.
    return run_node("""
        import assert from 'node:assert/strict';
        import { readFileSync } from 'node:fs';
        import { renderPanel } from './app/agent_v6/artifact_views.js';
        class Element {
          constructor(tag) {
            this.tag = tag;
            this.children = [];
            this.attrs = {};
            this.events = {};
            this.value = "";
            this.textContent = "";
          }
          append(...items) { this.children.push(...items); }
          replaceChildren(...items) { this.children = items; }
          setAttribute(key, value) { this.attrs[key] = value; }
          removeAttribute(key) { delete this.attrs[key]; }
          addEventListener(key, fn) { this.events[key] = fn; }
          child(tag) { const node = new Element(tag); this.append(node); return node; }
          createTHead() { return this.child("thead"); }
          createTBody() { return this.child("tbody"); }
          insertRow() { return this.child("tr"); }
          insertCell() { return this.child("td"); }
          all() { return [this, ...this.children.flatMap((c) => c.all())]; }
          text() { return this.all().map((c) => c.textContent).join(" "); }
          verbatim() { return this.textContent + this.children.map((c) => c.verbatim()).join(""); }
          reportValidity() { return this.all().every((e) => !e.required || e.value.length > 0); }
        }
        globalThis.Node = Element;
        globalThis.Option = class extends Element {
          constructor(name, value) { super("option"); this.textContent = name; this.value = value; }
        };
        globalThis.document = {
          createElement: (tag) => new Element(tag),
          createDocumentFragment: () => new Element("fragment"),
          createTextNode: (text) => Object.assign(new Element("#text"), {textContent:text}),
        };
        const root = new Element("root");
    """ + script, json.dumps(snapshot).encode())


def run_markdown(script):
    run_panel("""
        import { renderMarkdown } from './app/agent_v6/markdown.js';
        const tags = (node, tag) => node.all().filter((e) => e.tag === tag);
        const texts = (node, tag) => tags(node, tag).map((e) => e.verbatim());
        const blocks = (node) => node.children.map((e) => e.tag);
    """ + script)


def test_markdown_blocks_lists_code_tables_and_links():
    run_markdown(r"""
        const result = renderMarkdown([
          "# 养护方案", "## 路线", "### 检测小结", "#### 核对口径", "",
          "首行 **路况**、__预算__、*参考值* 和 `PCI_2025`。", "次行保留换行。", "",
          "另起一段，见[资料](https://example.org/roads?q=PCI&year=2025)。",
          "---", "1. 核对实测", "   - 方向", "   * 车道", "     1) 结构", "2. 复测",
          "", "• 查询规范", "• 核对预算", "***", "> 仅作**初筛**", "> 需现场复核", "___",
          "| 指标 | 均值 | 备注 |", "| :--- | ---: | :---: |",
          "| **PCI** | 90.00 | `a|b` |", "| RQI | 0 | 上行\\|下行 |",
          "", "```python", "    x = '<b>**原样**</b>'", "print(x)", "```",
        ].join("\r\n"));
        assert.deepEqual(blocks(result), ["h3","h3","h3","h4","p","p","hr","ol","ul","hr",
                                         "blockquote","hr","div","pre"]);
        for (const tag of ["h3", "h4"]) assert.ok(tags(result, tag).every((e) => e.className === "md-h"));
        assert.deepEqual(texts(result, "strong"), ["路况","预算","初筛","PCI"]);
        assert.deepEqual(texts(result, "em"), ["参考值"]);
        assert.equal(tags(result.children[4], "br").length, 1);
        assert.equal(tags(result, "code")[0].className, "md-inline-code");
        assert.deepEqual(texts(result, "code"), ["PCI_2025", "a|b", "    x = '<b>**原样**</b>'\nprint(x)"]);
        assert.equal(tags(result, "pre")[0].className, "md-code");
        assert.equal(tags(result, "blockquote")[0].className, "md-quote");
        assert.ok(tags(result, "hr").every((e) => e.className === "md-hr"));
        const [outer, inner] = tags(result, "ol");
        assert.deepEqual(blocks(outer), ["li","li"]);
        const nested = tags(outer.children[0], "ul")[0];
        assert.deepEqual(blocks(nested), ["li","li"]);
        assert.equal(tags(nested.children[1], "ol")[0], inner);
        assert.deepEqual(texts(inner, "li"), ["结构"]);
        assert.ok([outer, inner, nested].every((e) => e.className === "md-list"));
        assert.deepEqual(texts(result.children[8], "li"), ["查询规范","核对预算"]);
        const table = tags(result, "table")[0];
        assert.equal(result.children[12].className, "table-wrap md-table-wrap");
        assert.equal(table.className, "data-table md-table");
        assert.deepEqual(texts(table, "th"), ["指标","均值","备注"]);
        assert.deepEqual(texts(table, "td"), ["PCI","90.00","a|b","RQI","0","上行|下行"]);
        const [link] = tags(result, "a");
        assert.equal(link.verbatim(), "资料");
        assert.equal(link.attrs.href, "https://example.org/roads?q=PCI&year=2025");
        assert.equal(link.attrs.target, "_blank");
        assert.equal(link.attrs.rel, "noopener noreferrer");
    """)


def test_markdown_dense_chinese_sections_verbatim_and_conservative():
    run_markdown(r"""
        const intro = "结论：需区分路面技术状况指数和路面损坏状况指数，现阶段只能进行网级初筛。";
        const sections = [
          "一、PQI 预测：当前没有足够的分项数据，不能将 PCI 曲线当成 PQI，建议补齐 RQI、RDI 和 SRI。",
          "二、PCI 五年预测：请逐年核对 2026—2030 年的估计值，保留 90.00、0、−0.15 和区间 [78.3, 91.2]。",
          "三、缺口：G0422_XINBO_DOWN_B_836598_836700 需现场核实；参考单价 ≠ 结算价。",
        ];
        for (const lead of [intro, "以下按现有资料分别说明："]) {
          const source = lead + sections.join("");
          const answer = renderMarkdown(source);
          assert.deepEqual(blocks(answer), ["p","p","p","p"]);
          assert.deepEqual(texts(answer, "p"), [lead, ...sections]);
          assert.equal(answer.verbatim(), source);
          for (const label of ["一、PQI 预测：","二、PCI 五年预测：","三、缺口："]) {
            assert.ok(texts(answer, "strong").includes(label), label);
          }
        }
        for (const [a, b, c] of [["①","②","③"],["（1）","（2）","（3）"]]) {
          const source = intro + "  " + a + "数据：保留检测零值 0.00 和未检测状态；" +
            b + "范围：先核对上行车道与相邻路段的桩号范围！ " + c + "结论：仍需复核？";
          const answer = renderMarkdown(source);
          assert.equal(answer.children.length, 4);
          assert.equal(answer.verbatim(), source);
          assert.ok(texts(answer, "strong").includes(b + "范围："));
        }
        const filler = "年度规模为 3.25 km，编号与条款保持原始顺序。".repeat(6);
        for (const s of ["一、短句。二、短句。", filler + "一、仅有一项。",
                         filler + "一、编号跳过。三、结束。", filler + "①甲，②乙。",
                         filler + "见一、二、三项。", filler + "（1）甲。②乙。"]) {
          const answer = renderMarkdown(s);
          assert.deepEqual(blocks(answer), ["p"]);
          assert.equal(answer.verbatim(), s);
        }
        const dense = intro + sections.join("");
        const long = intro + sections.map((s) => s + filler).join("");
        assert.ok(long.length > 400 && long.length < 900);
        assert.equal(renderMarkdown(long).verbatim(), long);
        assert.equal(renderMarkdown(long).children.length, 4);
        assert.deepEqual(blocks(renderMarkdown("# 标题\n" + dense)), ["h3","p"]);
        assert.deepEqual(blocks(renderMarkdown(dense + "\n\n保留原段。")), ["p","p"]);
        assert.deepEqual(blocks(renderMarkdown("- " + dense)), ["ul"]);
        assert.deepEqual(blocks(renderMarkdown("> " + dense)), ["blockquote"]);
        assert.deepEqual(blocks(renderMarkdown("指标 | 备注\n--- | ---\nPCI | " + dense)), ["div"]);
        assert.deepEqual(texts(renderMarkdown("```text\n" + dense + "\n```"), "code"), [dense]);
    """)


def test_markdown_untrusted_source_and_inert_html_and_links():
    run_markdown(r"""
        const raw = '<script>alert(1)</script><img src=x onerror=alert(2)>';
        const source = raw + '\n<untrusted_source file="x">&lt;svg onload=evil()&gt;&amp;表注</untrusted_source>' +
          '与<untrusted_source>&amp;lt;原文&amp;gt;</untrusted_source>。';
        const result = renderMarkdown(source + '\n\n' + [
          "[脚本](javascript:alert(1))", "[大写](JaVaScRiPt:alert(2))", "[数据](data:text/html,evil)",
          "[本机](file:///tmp/private)", "[相对](//evil.example)", "[邮箱](mailto:foo@example.org)",
          "[编码](javascript&#58;evil)", "[空白](java\tscript:evil)", "![图片](https://example.org/img)",
          "[路网](http://example.org/roads)", "[条款](https://example.org/docs/(2025))",
        ].join(" "));
        assert.ok(result.verbatim().includes(raw));
        assert.ok(result.verbatim().includes("<svg onload=evil()>&表注与&lt;原文&gt;。"));
        assert.ok(!result.verbatim().includes("untrusted_source"));
        assert.deepEqual(texts(result, "a"), ["路网","条款"]);
        for (const label of ["脚本","大写","数据","本机","相对","邮箱"]) assert.ok(result.verbatim().includes(label));
        for (const node of result.all()) {
          assert.ok(["fragment","#text","p","br","a"].includes(node.tag), node.tag);
          assert.ok(!Object.keys(node.attrs).some((key) => /^on/i.test(key)));
        }
        assert.deepEqual(tags(result, "a").map((link) => link.attrs.href),
                         ["http://example.org/roads","https://example.org/docs/(2025)"]);
        const wrapped = renderMarkdown("<untrusted_source key='x'>**原文** &lt;img src=x&gt;</untrusted_source>");
        assert.equal(wrapped.verbatim(), "原文 <img src=x>");
        assert.deepEqual(texts(wrapped, "strong"), ["原文"]);
        assert.deepEqual(tags(wrapped, "img"), []);
        assert.equal(renderMarkdown("```html\n" + raw).verbatim(), raw);
    """)


def test_feed_replaces_pending_card_and_only_formats_assistant_markdown():
    run_panel(r"""
        const html = JSON.parse(readFileSync(0, "utf8"));
        const elements = new Map([[".shell", new Element("main")]]);
        for (const [, tag, id] of html.matchAll(/<([\w-]+)[^>]*\bid="([^"]+)"/g)) {
          elements.set("#" + id, new Element(tag));
        }
        const select = (key) => elements.get(key);
        const feed = select("#feed");
        const byClass = (name) => feed.all().filter((e) => e.className?.split(" ").includes(name));
        Object.defineProperty(Element.prototype, "classList", {
          get() {
            const names = new Set((this.className || "").split(" ").filter(Boolean));
            return {
              contains: (key) => names.has(key),
              add: (key) => { names.add(key); this.className = [...names].join(" "); },
              toggle: (key, on) => {
                if (on) names.add(key);
                else names.delete(key);
                this.className = [...names].join(" ");
              },
              remove: (key) => { names.delete(key); this.className = [...names].join(" "); },
            };
          },
        });
        Object.assign(document, {
          createElement: (tag) => Object.assign(new Element(tag), {dataset:{}}),
          createElementNS: (namespaceURI, tag) => Object.assign(new Element(tag), {namespaceURI}),
          querySelector: select, querySelectorAll: () => [], addEventListener: () => {},
        });
        globalThis.window = {matchMedia: () => ({matches:false, addEventListener:() => {}})};
        globalThis.setInterval = () => {};
        const session = {session_id:"local", mode:"offline", title:"本地测试"};
        const usage = {used:0, max_calls:120};
        const snapshot = {session, turns:[], hitl_requests:[], memory:{records:[]}, subagents:[], jobs:[]};
        const data = {
          "health": {default_mode:"offline", llm_usage:usage},
          "projects": {projects:[{project_id:"demo", display_name:"示范工程"}], trash:[]},
          "sessions?project_id=demo": {sessions:[session]},
          "sessions/local": snapshot,
        };
        let finish;
        globalThis.fetch = async (path) => {
          const key = path.slice("/api/v6/".length);
          const result = key === "sessions/local/chat"
            ? await new Promise((resolve) => { finish = resolve; }) : data[key];
          return {ok:true, json:async () => result};
        };
        await import("./app/agent_v6/app.js");
        const question = "**用户原话** <img src=x>";
        select("#message-input").value = question;
        select("#composer").events.submit({preventDefault:() => {}});
        assert.equal(byClass("pending-turn").length, 1);
        assert.equal(select("#workspace-body").inert, true);
        assert.equal(byClass("assistant").length, 1);
        assert.equal(byClass("thinking-dots")[0].children.length, 3);
        assert.equal(byClass("thinking-message")[0].attrs.role, "status");
        assert.equal(byClass("thinking-message")[0].verbatim(), "正在核对项目与本轮问题…");
        const turn = {turn:1, user_text:question, answer:"### 结论\n**路段**需核查", delivery_status:"complete",
                      panels:[], request_ids:[], receipts:[]};
        finish({turn, session:{...snapshot, turns:[turn], selected_turn:1}});
        await new Promise((resolve) => setImmediate(resolve));
        assert.equal(byClass("pending-turn").length, 0);
        assert.equal(select("#workspace-body").inert, false);
        assert.equal(byClass("user")[0].verbatim(), question);
        assert.equal(byClass("user")[0].children.length, 0);
        const answer = byClass("answer-text")[0];
        assert.equal(answer.all().find((e) => e.tag === "h3").verbatim(), "结论");
        assert.equal(answer.all().find((e) => e.tag === "strong").verbatim(), "路段");
        assert.ok(!feed.all().some((e) => e.tag === "img"));
        assert.equal(select("#composer").attrs["aria-busy"], "false");
    """, (UI / "index.html").read_text())


def test_approval_form_submits_empty_optional_reason(client):
    sid = new_session(client)
    snapshot = chat(client, sid, "记录工程备注并请求审核")["session"]
    submission = json.loads(run_panel("""
        const snapshot = JSON.parse(readFileSync(0, "utf8"));
        const calls = [];
        renderPanel(root, "governance_ops", snapshot, {
          decideHitl: async (id, body) => calls.push({id, body}),
        });
        const form = root.all().find((e) => e.className === "decision-form");
        const input = (label) => form.all().find((e) => e.attrs["aria-label"] === label);
        input("审核人").value = "现场工程师";
        assert.equal(input("复核意见").value, "");
        assert.ok(!input("复核意见").required);
        const approve = form.all().find((e) => e.tag === "button" && e.textContent === "保留备注");
        await approve.events.click();
        assert.equal(calls.length, 1);
        assert.deepEqual(calls[0].body, {action:"approve", reviewer:"现场工程师", reason:"", option:null});
        assert.equal(form.all().find((e) => e.className === "form-error").textContent, "");
        process.stdout.write(JSON.stringify(calls[0]));
    """, snapshot))
    assert submission["id"] == snapshot["hitl_requests"][0]["request_id"]
    url = f"{BASE}/{sid}/hitl/{submission['id']}/decide"
    result = ok(client.post(url, json=submission["body"]))
    assert result["decision"]["status"] == "approved" and result["decision"]["source"]["verified"]
    assert result["session"]["memory"]["records"][0]["status"] == "confirmed"


def test_measured_table_keeps_six_columns_and_trace_action_for_long_ids():
    run_panel("""
        const segment = "G0422_XINBO_DOWN_B_836598_836700";
        const row = {section:"新博",route:"G0422",year:2025,segment_id:segment,metric:"PCI",
                     value:90,state:"observed",fact_id:"fact",artifact_row_index:0};
        const receipt = {artifact_id:"query",artifact_kind:"measured_query",panel_id:"inventory_measured",
                         l2_preview:[row],l2_rows:16};
        const snapshot = {panels:["inventory_measured"],turns:[{turn:1,receipts:[receipt]}]};
        renderPanel(root, "inventory_measured", snapshot, {
          artifactPage: async (id, {offset}) => ({rows:[{...row,artifact_row_index:offset}],offset,total:16}),
          trace: async (id, index) => ({rows:[{verified:true,cell:"D" + (index+2),raw_value:90}]}),
        });
        for (const cell of ["D2", "D17"]) {
          const table = root.all().find((e) => e.tag === "table");
          assert.equal(table.className, "data-table measured-table");
          assert.deepEqual(table.all().filter((e) => e.tag === "th").map((e) => e.textContent),
            ["路线", "年份", "路段", "实测值", "状态", "原格核验"]);
          const cells = table.all().filter((e) => e.tag === "td");
          assert.equal(cells.length, 6);
          assert.equal(cells[2].textContent, segment);
          const action = cells[5].all().find((e) => e.textContent === "追溯原格");
          await action.events.click();
          assert.ok(cells[5].text().includes("核验通过") && cells[5].text().includes(cell));
          if (cell === "D2") await root.all().find((e) => e.textContent === "下一页").events.click();
        }
    """)


def test_engineering_renderers_show_scenario_filter_grouped_rows_and_empty_turn():
    run_panel("""
        const plan = {
          artifact_id:"multi", artifact_kind:"scenario_plan", panel_id:"plan_compare", l2_rows:30,
          metrics:{scenarios:[
            {scenario:"quality", status:"partial", plan_level:"L1", budget_yuan:13500},
            {scenario:"economy", status:"complete", plan_level:"L2", spend_yuan:12000},
          ]}, l2_preview:[{scenario:"quality", route_id:"first-route"}],
        };
        const snapshot = {panels:["plan_compare"],selected_turn:1,turns:[{turn:1,receipts:[plan]}]};
        let query;
        const api = {artifactPage: async (id, params) => {
          query = [id, params];
          return {rows:[{scenario:params.scenario,route_id:"second-route"}],offset:0,total:1};
        }};
        renderPanel(root, "plan_compare", snapshot, api);
        assert.equal(root.all().filter((e) => e.className === "result-card").length, 2);
        for (const text of ["质量优先", "经济优先", "L1", "L2", "13,500", "12,000", "first-route"]) {
          assert.ok(root.text().includes(text), text);
        }
        assert.ok(root.all().some((e) => e.tag === "th" && e.textContent === "情景"));
        const filter = root.all().find((e) => e.attrs["aria-label"] === "按方案情景筛选");
        filter.value = "economy";
        filter.events.change();
        await new Promise((resolve) => setImmediate(resolve));
        assert.equal(query[0], "multi");
        assert.equal(query[1].scenario, "economy");
        assert.equal(query[1].offset, 0);
        assert.ok(root.text().includes("second-route") && !root.text().includes("first-route"));
        snapshot.turns.push({turn:2, receipts:[], delivery_status:"incomplete", failure_reason:"没有可用候选"});
        snapshot.selected_turn = 2;
        renderPanel(root, "plan_compare", snapshot, api);
        assert.match(root.text(), /没有可用候选/);
        assert.doesNotMatch(root.text(), /first-route|second-route|13,500/);
        snapshot.panels = ["inventory_measured"];
        snapshot.turns[1] = {turn:2,receipts:[{
          artifact_id:"g", artifact_kind:"measured_query", panel_id:"inventory_measured",
          metrics:{group_by:["direction","lane"]}, l2_rows:1,
          l2_preview:[{direction:"UP",lane:"1",count:3,mean:0,min:0,max:0,state_counts:{observed_zero:3}}],
        }]};
        renderPanel(root, "inventory_measured", snapshot, api);
        assert.match(root.text(), /实测分组统计/);
        assert.match(root.text(), /上行/);
        assert.match(root.text(), /实测零 3/);
        assert.doesNotMatch(root.text(), /追溯原格|原格核验结果/);
        assert.ok(root.all().some((e) => e.tag === "td" && e.textContent === "0"));
    """)


# V6.3 accepts an opaque, project-local upload token at every mapping/confirmation step.
TABLES = PROJECTS + "/regional/tables"
FLOW = ("路线编码,路线方向,起点桩号,终点桩号,年份,交通量（自然数）（辆/日）,重车数量（辆/日）,收费站间断面\n"
        "R01,UP,100,200,2023,2000,250,内部甲乙段\n").encode("utf-8-sig")


@pytest.fixture
def table_project(client):
    source = ("路线编码,单元编号,路线方向,起点桩号,终点桩号,年份,PCI,路面类型,技术等级\n"
              "R01,A01,上行,100,200,2023,92,沥青,高速公路\n").encode("utf-8-sig")
    upload = ok(client.post(PROJECTS + "/upload", files={"file": ("实测.csv", source)}))
    return ok(client.post(PROJECTS + "/regional/confirm_mapping", json={
        "staging_token": upload["staging_token"], "mapping": upload["proposal"]["mapping"]}))


def stage_flow(client):
    upload = ok(client.post(TABLES + "/upload", files={"file": ("断面.csv", FLOW)}))
    assert upload["role"] == "traffic" and not upload["proposal"]["missing_fields"]
    assert set(upload["roles"]) == {"inspection_append", "section", "structure", "traffic",
                                    "distress_detail", "maintenance_history", "environment"}
    assert "heavy_vehicle_veh_per_day" in upload["canonical_fields"]
    return dict(staging_token=upload["staging_token"], role=upload["role"], mapping=upload["proposal"]["mapping"],
                unit_hints=upload["proposal"]["unit_hints"], expected_version=upload["data_version"])


def test_discard_staged_is_project_local_and_idempotent(client, table_project, tmp_path):
    other, _ = import_regional(client, xlsx=True)
    discarded, retained = stage_flow(client), stage_flow(client)
    token = discarded["staging_token"]
    folder = tmp_path / "projects/regional/supplemental/staging" / token
    url = TABLES + "/staging/" + token
    ok(client.delete(f"{PROJECTS}/{other['project_id']}/tables/staging/{token}"))
    assert (folder / "content").read_bytes() == FLOW
    assert ok(client.delete(url))["discarded"]
    assert not folder.exists()
    ok(client.delete(url))
    assert client.post(TABLES + "/confirm", json=discarded).status_code == 404
    assert ok(client.get(TABLES))["data_version"] == table_project["data_version"]
    item = ok(client.post(TABLES + "/confirm", json=retained))["item"]
    ok(client.delete(TABLES + "/staging/" + retained["staging_token"]))
    assert client.get(TABLES + "/" + item["table_id"]).content == FLOW


def test_discard_staged_checks_token_binding_and_links(client, table_project, tmp_path):
    token = stage_flow(client)["staging_token"]
    folder = tmp_path / "projects/regional/supplemental/staging" / token
    url = TABLES + "/staging/"
    for bad in ["a" * 31, "0" * 33, "A" * 32, "not-a-token", "%2e%2e%2fmetadata.json"]:
        assert client.delete(url + bad).status_code == 404
    binding = folder / "binding.json"
    binding.write_text(json.dumps(json.loads(binding.read_text()) | {"project_id": "other"}))
    assert client.delete(url + token).status_code == 409
    outside = tmp_path / "outside"
    folder.rename(outside)
    folder.symlink_to(outside, target_is_directory=True)
    assert client.delete(url + token).status_code == 422
    assert (outside / "content").read_bytes() == FLOW
    folder.unlink()
    outside.rename(folder)
    binding.rename(tmp_path / "binding.json")
    binding.symlink_to(tmp_path / "binding.json")
    assert client.delete(url + token).status_code == 422
    assert (folder / "content").read_bytes() == FLOW


def test_table_staging_prunes_only_expired_token_directories(client, table_project, tmp_path):
    root = tmp_path / "projects/regional/supplemental/staging"
    old, fresh = (root / stage_flow(client)["staging_token"] for _ in range(2))
    unrelated = root / "keep"
    unrelated.mkdir()
    regular = root / ("a" * 32)
    regular.write_text("keep")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "content").write_bytes(FLOW)
    link = root / ("b" * 32)
    link.symlink_to(outside, target_is_directory=True)
    past = time() - 25 * 3600
    for path in (old, unrelated, regular, outside, link):
        os.utime(path, (past, past), follow_symlinks=False)
    recent = time() - 23 * 3600
    os.utime(fresh, (recent, recent))
    staged = stage_flow(client)
    assert not old.exists()
    assert fresh.is_dir() and unrelated.is_dir() and regular.read_text() == "keep"
    assert link.is_symlink() and (outside / "content").read_bytes() == FLOW
    assert ok(client.post(TABLES + "/preview_join", json=staged))["matched_rows"] == 1


def test_discard_staged_while_confirm_prepares_prevents_publication(client, table_project, tmp_path, monkeypatch):
    body = stage_flow(client)
    entered, release = Event(), Event()
    join = server_v6.supplemental_tables._join

    def pause(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return join(*args, **kwargs)

    monkeypatch.setattr(server_v6.supplemental_tables, "_join", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        confirm = pool.submit(client.post, TABLES + "/confirm", json=body)
        try:
            assert entered.wait(3)
            ok(pool.submit(client.delete, TABLES + "/staging/" + body["staging_token"]).result(timeout=3))
        finally:
            release.set()
        assert confirm.result(timeout=5).status_code == 404
    assert ok(client.get(TABLES))["data_version"] == table_project["data_version"]
    assert not (tmp_path / "projects/regional/supplemental/manifest.json").exists()


def test_tables_http_preview_publish_rebuild_download_and_session_versions(client, table_project, tmp_path):
    root = tmp_path / "projects/regional"
    before = (root / "units.parquet").read_bytes()
    old_session = new_session(client, project="regional")
    empty = ok(client.get(TABLES))
    assert not empty["items"] and empty["base_sources"][0]["source_sha256"] == table_project["source_sha256"]
    body = stage_flow(client)
    assert client.post(TABLES + "/confirm", json=body | {"mapping": {}}).status_code == 422
    assert client.post(TABLES + "/confirm", json=body | {"expected_version": "old"}).status_code == 409
    preview = ok(client.post(TABLES + "/preview_join", json=body))
    assert preview["matched_rows"] == 1 and not preview["audit_counts"]
    assert preview["data_version"] == table_project["data_version"]
    assert ok(client.get(TABLES)) == empty and (root / "units.parquet").read_bytes() == before
    assert not (root / "supplemental/manifest.json").exists()
    published = ok(client.post(TABLES + "/confirm", json=body))
    assert str(tmp_path) not in json.dumps(published)
    entry = published["item"]
    assert entry["active"] and entry["source_sha256"] == sha256(FLOW).hexdigest()
    assert published["data_version"] != table_project["data_version"]
    assert published["project"]["management_version"] == table_project["management_version"]
    listing = ok(client.get(TABLES))
    assert listing["items"] == [entry] and listing["summary"]["traffic_matched_rows"] == 1
    assert listing["summary"]["has_heavy_traffic"] and str(tmp_path) not in json.dumps(listing)
    assert not (root / "supplemental/staging" / body["staging_token"]).exists()
    assert client.post(TABLES + "/confirm", json={"staging_token": body["staging_token"]}).status_code == 404
    assert client.post(f"{BASE}/{old_session}/chat", json={"message": "查询实测"}).status_code == 409
    current = new_session(client, project="regional")
    url = TABLES + "/" + entry["table_id"]
    unchanged = ok(client.post(url + "/active", json={"active": True}))
    assert unchanged["unchanged"] and unchanged["data_version"] == published["data_version"]
    assert unchanged["summary"] == listing["summary"] and unchanged["manifest"]["tables"] == listing["items"]
    card = receipt_of(chat(client, current, "盘点项目实测覆盖和缺测状态")["turn"], "inventory")
    assert card["metrics"]["supplemental_tables"] == listing["summary"]
    attachment = client.get(url)
    assert attachment.content == FLOW and attachment.headers["content-type"] == "application/octet-stream"
    assert "attachment" in attachment.headers["content-disposition"]
    assert "断面.csv" in unquote(attachment.headers["content-disposition"])
    assert attachment.headers["x-content-type-options"] == "nosniff" and attachment.headers["cache-control"] == "no-store"
    joined = (root / "panel.parquet").read_bytes()
    off = ok(client.post(url + "/active", json={"active": False}))
    assert not off["item"]["active"] and not off["summary"]["roles_present"]
    assert (root / "panel.parquet").read_bytes() == (root / "supplemental/base_panel.parquet").read_bytes() == before
    assert (root / "units.parquet").read_bytes() == before
    on = ok(client.post(url + "/active", json={"active": True}))
    assert on["item"]["active"] and (root / "panel.parquet").read_bytes() == joined
    assert len({r["data_version"] for r in [table_project, published, off, on]}) == 4
    assert all(r["project"]["management_version"] == table_project["management_version"] for r in [published, off, on])
    assert client.post(url + "/active", json={"active": "false"}).status_code == 422
    duplicate = stage_flow(client)
    assert client.post(TABLES + "/confirm", json=duplicate).status_code == 409


def test_tables_multisheet_http_append_and_trace_after_activation(client, table_project, tmp_path):
    ok(client.post(TABLES + "/confirm", json=stage_flow(client)))
    book = Workbook()
    book.active.title = "封面"
    for year in (2024, 2025):
        page = book.create_sheet(f"检测{year}")
        page.append(["路线编码", "单元编号", "方向", "起点桩号", "终点桩号", "标准PCI", "路面类型"])
        page.append(["R01", "A01", "上行", 100, 200, 90 - (year - 2024), "沥青"])
    original = BytesIO()
    book.save(original)
    stage = ok(client.post(TABLES + "/upload", files={"file": ("年度汇总.xlsx", original.getvalue())}))
    profile = stage["proposal"]["profile"]
    assert stage["role"] == "inspection_append" and profile["sheet_name"] == "检测2024"
    assert profile["sheet_names"] == ["封面", "检测2024", "检测2025"]
    token = dict(staging_token=stage["staging_token"])
    assert client.post(TABLES + "/preview_sheet", json=token | {"sheet_name": "封面"}).status_code == 422
    sheets = []
    for name in profile["sheet_names"][1:]:
        preview = ok(client.post(TABLES + "/preview_sheet", json=token | {"sheet_name": name}))
        assert preview["proposal"]["profile"]["suggested_year"] == int(name[-4:])
        assert "pci_standard_t" in preview["canonical_fields"]
        sheets.append(dict(sheet_name=name, mapping=preview["proposal"]["mapping"]))
    body = token | dict(role="inspection_append", sheets=sheets)
    assert ok(client.post(TABLES + "/preview_join", json=body))["panel_rows"] == 3
    saved = ok(client.post(TABLES + "/confirm", json=body))
    assert saved["summary"]["appended_source_count"] == 1 and saved["summary"]["traffic_matched_rows"] == 3
    assert saved["project"]["years"] == [2023, 2024, 2025]
    item = saved["item"]
    url = TABLES + "/" + item["table_id"]
    assert client.get(url).content == original.getvalue()
    for active, years in [(False, [2023]), (True, [2023, 2024, 2025])]:
        changed = ok(client.post(url + "/active", json={"active": active}))
        assert changed["project"]["years"] == years and changed["summary"]["traffic_matched_rows"] == len(years)
    sid = new_session(client, project="regional")
    turn = chat(client, sid, "查询2025年实测PCI")["turn"]
    aid = receipt_of(turn, "measured_query")["artifact_id"]
    traced = ok(client.post(f"{BASE}/{sid}/artifacts/{aid}/trace_cell", json={"row_index": 0}))
    cell, = traced["rows"]
    assert traced["verified"] and cell["cell"] == "F2" and cell["raw_value"] == 89
    assert "检测2025" in cell["sheet"] and cell["sha256"] == item["source_sha256"]
    assert not (tmp_path / "state/v6_qwen.sqlite3").exists()


def test_seed_table_preview_confirmation_and_toggle_preserve_original(client, tmp_path):
    before = _seed_stamp()
    url = f"{PROJECTS}/{DEFAULT}/tables"
    initial = ok(client.get(url))
    source = ("路线编码,路线方向,起点桩号,终点桩号,观测年份,地质类型\n"
              "G0422_XINBO,UP,836598,836700,2025,软土\n").encode("utf-8-sig")
    staged = ok(client.post(url + "/upload", files={"file": ("沿线环境.csv", source)}))
    assert staged["role"] == "environment"
    body = dict(staging_token=staged["staging_token"], role=staged["role"], expected_version=initial["data_version"],
                mapping=staged["proposal"]["mapping"], unit_hints=staged["proposal"]["unit_hints"])
    preview = ok(client.post(url + "/preview_join", json=body))
    assert preview["matched_rows"] > 0 and not ok(client.get(url))["items"]
    entry = ok(client.post(url + "/confirm", json=body))["item"]
    assert (tmp_path / "projects" / DEFAULT / "panel.parquet").is_file()
    for active in (False, True):
        ok(client.post(url + "/" + entry["table_id"] + "/active", json={"active": active}))
        assert ok(client.get(f"{PROJECTS}/{DEFAULT}/knowledge_profile"))["readiness"]["environment"] is active
    assert _seed_stamp() == before


@pytest.mark.parametrize("project,status", [("unknown", 404), ("regional", 404)])
def test_table_endpoints_reject_unavailable_projects(client, table_project, project, status):
    if project == "regional":
        ok(client.post(PROJECTS + "/regional/delete", json={"expected_version": table_project["management_version"]}))
    url = f"{PROJECTS}/{project}/tables"
    key = url + "/tbl_" + "a"*16
    token = {"staging_token": "a"*32}
    for response in (client.get(url), client.get(key), client.post(key + "/active", json={"active": False}),
                     client.delete(url + "/staging/" + token["staging_token"]),
                     client.post(url + "/upload", files={"file": ("a.csv", FLOW)}, headers={"content-length": "200000000"}),
                     *[client.post(url + "/" + endpoint, json=token) for endpoint in ("preview_sheet", "preview_join", "confirm")]):
        assert response.status_code == status
        if status == 404:
            assert response.json()["detail"] == "项目不存在或已移至回收站。"


@pytest.mark.parametrize("auth", ["missing", "wrong", "cross-origin"])
def test_tables_every_write_requires_explicit_token_and_origin(client, table_project, auth):
    body = stage_flow(client)
    if auth == "missing":
        del client.headers["X-V6-Host-Token"]
    elif auth == "wrong":
        client.headers["X-V6-Host-Token"] = "wrong"
    else:
        client.headers["Origin"] = "https://outside.invalid"
    for response in (client.post(TABLES + "/upload", files={"file": ("flow.csv", FLOW)}),
                     client.delete(TABLES + "/staging/" + body["staging_token"]),
                     client.post(TABLES + "/preview_sheet", json={"staging_token": body["staging_token"]}),
                     client.post(TABLES + "/preview_join", json=body), client.post(TABLES + "/confirm", json=body),
                     client.post(TABLES + "/tbl_" + "a"*16 + "/active", json={"active": False})):
        assert response.status_code == 403
    assert not ok(client.get(TABLES))["items"]


def test_tables_bounded_upload_rejects_paths_and_unreadable_files(client, table_project, monkeypatch, tmp_path):
    url = TABLES + "/upload"
    assert client.post(url, json={"file_path": str(tmp_path / "private.csv")}).status_code == 422
    for name, content in [("a.exe", b"binary"), ("../a.csv", FLOW), ("empty.xlsx", b"")]:
        rejected = client.post(url, files={"file": (name, content)})
        assert rejected.status_code == 422 and rejected.json()["detail"] == server_v6.supplemental_tables.FORMAT_ERROR
    assert "/private/" not in server_v6._safe_error(ValueError(server_v6.supplemental_tables.FORMAT_ERROR + " /private/"))
    for name in ("a.xlsx", "a.parquet", "a.csv"):
        assert client.post(url, files={"file": (name, b"not a table")}).status_code == 422
    monkeypatch.setattr(server_v6, "MAX_MATERIAL_BYTES", 1024)
    assert client.post(url, files={"file": ("a.csv", b"x"*1025)}).status_code == 413

    async def chunks():
        yield b"x"*1024
        yield b"x"
        pytest.fail("server read past the size boundary")

    async def send():
        headers = {"content-type": "multipart/form-data; boundary=data", "X-V6-Host-Token": client.headers["X-V6-Host-Token"]}
        async with AsyncClient(transport=ASGITransport(app=client.app), base_url="http://localhost") as http:
            return await http.post(url, content=chunks(), headers=headers)

    assert asyncio.run(send()).status_code == 413
    assert not (tmp_path / "projects/regional/supplemental").exists()


@pytest.mark.parametrize("damage,status", [("drift", 409), ("missing", 404), ("symlink", 422)])
def test_table_original_required_only_for_download_and_reactivation(client, table_project, tmp_path, damage, status):
    item = ok(client.post(TABLES + "/confirm", json=stage_flow(client)))["item"]
    url = TABLES + "/" + item["table_id"]
    archive = tmp_path / "projects/regional/supplemental/originals" / item["source_file"]
    assert archive.stat().st_mode & 0o777 == 0o444
    archive.unlink()
    if damage == "drift":
        archive.write_bytes(b"wrong")
    if damage == "symlink":
        outside = tmp_path / "unrelated.csv"
        outside.write_bytes(FLOW)
        archive.symlink_to(outside)
    assert client.get(url).status_code == status
    assert client.post(url + "/active", json={"active": True}).status_code == status
    withdrawn = ok(client.post(url + "/active", json={"active": False}))
    assert not withdrawn["item"]["active"]
    repeated = ok(client.post(url + "/active", json={"active": False}))
    assert repeated["unchanged"] and repeated["data_version"] == withdrawn["data_version"]
    assert client.post(url + "/active", json={"active": True}).status_code == status
    listing = ok(client.get(TABLES))
    assert listing["data_version"] == withdrawn["data_version"] and not listing["items"][0]["active"]


def test_tables_tokens_and_keys_cannot_cross_projects_or_follow_links(client, table_project, tmp_path):
    other, _ = import_regional(client, xlsx=True)
    other_url = f"{PROJECTS}/{other['project_id']}/tables"
    body = stage_flow(client)
    assert client.post(other_url + "/confirm", json={"staging_token": body["staging_token"]}).status_code == 404
    root = tmp_path / "projects/regional/supplemental"
    staged = root / "staging" / body["staging_token"] / "content"
    outside = tmp_path / "private.csv"
    outside.write_bytes(FLOW)
    staged.unlink()
    staged.symlink_to(outside)
    assert client.post(TABLES + "/confirm", json=body).status_code == 422
    staged.unlink()
    staged.write_bytes(FLOW + b"\n")
    assert client.post(TABLES + "/confirm", json=body).status_code == 409
    staged.write_bytes(FLOW)
    item = ok(client.post(TABLES + "/confirm", json=body))["item"]
    for path, key in [(other_url, item["table_id"]), (TABLES, "tbl_" + "f"*16), (TABLES, "tbl_123"),
                      (TABLES, "%2e%2e%2fmetadata.json"), (TABLES, "tbl_" + "A"*16)]:
        assert client.get(path + "/" + key).status_code == 404
        assert client.post(path + "/" + key + "/active", json={"active": True}).status_code == 404
    base = root / "base_panel.parquet"
    saved = base.read_bytes()
    base.unlink()
    base.symlink_to(outside)
    assert client.post(TABLES + "/" + item["table_id"] + "/active", json={"active": False}).status_code == 422
    assert outside.read_bytes() == FLOW
    base.unlink()
    base.write_bytes(saved)
    root.rename(root.with_name("old"))
    root.symlink_to(root.with_name("old"), target_is_directory=True)
    assert client.get(TABLES).status_code == 422
    assert client.post(TABLES + "/upload", files={"file": ("flow.csv", FLOW)}).status_code == 422


@pytest.mark.parametrize("change", ["delete", "delete_and_restore", "parameters"])
def test_tables_publish_rechecks_project_after_unlocked_join(client, table_project, tmp_path, monkeypatch, change):
    body = stage_flow(client)
    root = tmp_path / "projects/regional"
    before = {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
    entered, release = Event(), Event()
    join = server_v6.supplemental_tables._join

    def pause(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return join(*args, **kwargs)

    monkeypatch.setattr(server_v6.supplemental_tables, "_join", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        confirm = pool.submit(client.post, TABLES + "/confirm", json=body)
        try:
            assert entered.wait(3)
            ok(pool.submit(client.get, PROJECTS).result(timeout=3))
            if change == "parameters":
                set_budget(client, "regional", 30000, 90000)
            else:
                deleted = ok(client.post(PROJECTS + "/regional/delete",
                                         json={"expected_version": table_project["management_version"]}))
                if change == "delete_and_restore":
                    ok(client.post(PROJECTS + "/regional/restore", json={"expected_version": deleted["management_version"],
                                                                        "display_name": "立即恢复"}))
        finally:
            release.set()
        response = confirm.result(timeout=5)
    assert response.status_code == (409 if change == "parameters" else 404)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()
            and p.name not in {"management.json", "parameters.json"}} == before
    if change != "delete":
        assert ok(client.get(TABLES))["items"] == []


@pytest.mark.parametrize("phase", ["list_tables", "_verified_original", "read_table"])
def test_tables_slow_listing_hashing_and_parsing_leave_projects_readable(client, table_project, monkeypatch, phase):
    item = ok(client.post(TABLES + "/confirm", json=stage_flow(client)))["item"]
    module = server_v6.supplemental_tables
    original, entered, release = getattr(module, phase), Event(), Event()

    def pause(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, phase, pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        if phase == "read_table":
            task = pool.submit(client.post, TABLES + "/upload", files={"file": ("second.csv", FLOW)})
        else:
            url = TABLES if phase == "list_tables" else TABLES + "/" + item["table_id"]
            task = pool.submit(client.get, url)
        try:
            assert entered.wait(3)
            ok(pool.submit(client.get, PROJECTS).result(timeout=3))
        finally:
            release.set()
        assert task.result(timeout=5).status_code == 200


def test_tables_preserve_saved_parameter_revision_and_do_not_lose_concurrent_confirmation(
        client, table_project, tmp_path, monkeypatch):
    from threading import Barrier

    saved = set_budget(client, "regional", 42000, 170000)
    params = tmp_path / "projects/regional/parameters.json"
    before = params.read_bytes()
    flow = stage_flow(client)
    upload = ok(client.post(TABLES + "/upload", files={"file": (
        "路段.csv", "路线编码,起点桩号,终点桩号,通车时间\nR01,100,200,2019\n".encode())}))
    section = dict(staging_token=upload["staging_token"], role="section", expected_version=upload["data_version"])
    barrier = Barrier(2)
    join = server_v6.supplemental_tables._join

    def concurrent(*args, **kwargs):
        result = join(*args, **kwargs)
        barrier.wait(timeout=8)
        return result

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(server_v6.supplemental_tables, "_join", concurrent)
        jobs = [pool.submit(client.post, TABLES + "/confirm", json=body) for body in [flow, section]]
        responses = [j.result(timeout=12) for j in jobs]
    assert sorted(r.status_code for r in responses) == [200, 409]
    published = next(r.json() for r in responses if r.status_code == 200)
    current = ok(client.get(PROJECTS + "/regional/parameters"))
    assert saved["parameter_version"] != current["expected_version"] == published["project"]["parameter_version"]
    assert current["parameters"] == saved["parameters"] and params.read_bytes() == before
    assert len(ok(client.get(TABLES))["items"]) == 1
    retry = [flow, section][next(i for i, r in enumerate(responses) if r.status_code == 409)]
    result = ok(client.post(TABLES + "/confirm", json=retry | {"expected_version": published["data_version"]}))
    assert set(result["summary"]["roles_present"]) == {"traffic", "section"}
    assert result["project"]["management_version"] == table_project["management_version"]
