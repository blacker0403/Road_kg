"""Project labels are editable. Data, sessions and library versions stay pinned."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from shutil import which
import subprocess

from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.agent_v5 import EMPTY, ROAD, ROOT
from pavement_knowledge.agent_v5.server_v5 import API, create_agent_v5_app

PROJECTS = API + "/projects"
SESSIONS = API + "/sessions"
CSV = "路线编码,方向,路段起点,路段终点,检测年,PCI,PQI,技术等级,路面类型\nR01,上行,0,1,2024,88,90,二级公路,沥青路面\nR01,上行,0,1,2025,78,82,二级公路,沥青路面\n".encode()


def app(tmp_path):
    return create_agent_v5_app(db_dir=tmp_path, mode="offline", enable_tracing=False)


@pytest.fixture
def client(tmp_path):
    with TestClient(app(tmp_path)) as http:
        yield http


def stage(client, name):
    data = client.post(PROJECTS+"/upload", files={"file": ("年度表.csv", CSV)}).raise_for_status().json()
    return dict(staging_token=data["staging_token"], mapping=data["proposal"]["mapping"], display_name=name)


def create(client, body):
    return client.post(PROJECTS+"/confirm_mapping", json=body).raise_for_status().json()


def change(client, meta, action, name=None):
    body = {"expected_version": meta["management_version"]}
    if name is not None:
        body["display_name"] = name
    return client.post(f"{PROJECTS}/{meta['project_id']}/{action}", json=body)


def test_repeated_import_with_name_conflict_keeps_upload_and_mapping(client, tmp_path):
    original = create(client, stage(client, "  内蒙古 R01（初稿） "))
    assert original["display_name"] == "内蒙古 R01（初稿）"
    body = stage(client, "内蒙古 ｒ０１(初稿)")
    assert client.post(PROJECTS+"/confirm_mapping", json=body).status_code == 409
    assert not (tmp_path/"projects"/original["display_name"]).exists()
    for invalid in [" ", "a"*97, "项目\x00名", "a\u202eb"]:
        assert client.post(PROJECTS+"/confirm_mapping", json=body | dict(display_name=invalid)).status_code == 422
    copy = create(client, body | dict(display_name="内蒙古 2024/2025 · 复核"))
    assert copy["project_id"] != original["project_id"] and copy["data_version"] != original["data_version"]
    assert copy["years"] == [2024, 2025] and copy["source_sha256"] == original["source_sha256"]
    assert client.post(PROJECTS+"/confirm_mapping", json=body).status_code == 404
    assert change(client, copy, "rename", original["display_name"]).status_code == 409


def test_legacy_project_rename_delete_reimport_restore_preserves_bindings(tmp_path):
    with TestClient(app(tmp_path)) as client:
        body = stage(client, "旧项目")
        name = body.pop("display_name")
        url = PROJECTS+"/"+name
        old = client.post(url+"/confirm_mapping", json=body).raise_for_status().json()
        root = tmp_path/"projects"/name
        raw = json.loads((root/"metadata.json").read_text())
        for field in ["display_name", "management_version", "deleted_at"]:
            del raw[field]
        (root/"metadata.json").write_text(json.dumps(raw))
        legacy = next(p for p in client.get(PROJECTS).json()["projects"] if p["project_id"] == name)
        assert legacy["display_name"] == name
        sid = client.post(SESSIONS, json={"project_id": name}).json()["session_id"]
        session_url = SESSIONS+"/"+sid
        client.post(session_url+"/chat", json={"message":"你是什么模型？"}).raise_for_status()
        history = client.get(session_url).raise_for_status().json()
        params = client.get(url+"/parameters").json()
        params["parameters"]["width_m"] = 4.25
        saved = client.post(url+"/parameters", json={k: params[k] for k in ("parameters","expected_version")}).json()
        preview = client.post(url+"/libraries/preview", json={"expected_version":saved["parameter_version"]})
        summary = preview.raise_for_status().json()["summary"]
        assert summary["counts"] == {"待核": 1} and summary["spend_yuan"] == 0
        draft = summary["id"]
        lib = client.post(url+"/libraries/"+draft+"/save", json={}).raise_for_status().json()["summary"]["id"]
        original_files = {f:f.read_bytes() for f in root.rglob("*") if f.is_file()}
        rename = change(client, legacy, "rename", "北区").raise_for_status().json()
        assert rename["project_id"] == name and rename["data_version"] == old["data_version"]
        assert change(client, legacy, "delete").status_code == 409
        assert client.get(session_url).json() == history
        deleted = change(client, rename, "delete").raise_for_status().json()
        data = client.get(PROJECTS).json()
        assert data["trash"][0]["display_name"] == "北区" and all(p["project_id"]!=name for p in data["projects"])
        assert not client.get(SESSIONS).json()["sessions"]
        for endpoint in (session_url, url+"/parameters", url+"/libraries/"+lib, url+"/materials", url+"/plans"):
            assert client.get(endpoint).status_code == 404
        assert client.post(session_url+"/chat", json={"message":"查询项目"}).status_code == 404
        assert client.post(SESSIONS, json={"project_id":name}).status_code == 404
        assert change(client, deleted, "rename", "改名").status_code == 409
        new = create(client, stage(client, "北区"))
        assert new["project_id"] != name and new["parameters"]["width_m"] == 3.75
        assert not client.get(PROJECTS+"/"+new["project_id"]+"/libraries").json()["libraries"]
        assert change(client, deleted, "restore", "北区").status_code == 409
    with TestClient(app(tmp_path)) as client:
        trashed = client.get(PROJECTS).json()["trash"][0]
        restored = change(client, trashed, "restore", "北区（原版）").raise_for_status().json()
        assert restored["project_id"] == name and not restored["deleted_at"]
        assert not client.get(PROJECTS).json()["trash"]
        assert client.get(SESSIONS).json()["sessions"][0]["session_id"] == sid
        assert client.get(session_url).json() == history
        assert client.get(url+"/parameters").json()["parameters"]["width_m"] == 4.25
        assert client.get(url+"/libraries/"+lib).raise_for_status().json()["summary"]["id"] == lib
        assert all(f.read_bytes()==content for f,content in original_files.items())


def test_reject_builtin_project_external_post_and_linked_management_file(client, tmp_path):
    for project in (ROAD, EMPTY, "_staging"):
        meta = dict(project_id=project, management_version="v")
        for op in ("delete", "rename", "restore"):
            assert change(client, meta, op, None if op=="delete" else "改名").status_code == 422
    p = create(client, stage(client, "安全验证"))
    url = PROJECTS+"/"+p["project_id"]+"/delete"
    version = {"expected_version":p["management_version"]}
    assert client.post(url,json=version,headers={"Origin":"https://example.org"}).status_code == 403
    assert client.post(url,json={}).status_code == 422
    target = tmp_path/"untouched"
    target.write_text("original")
    (tmp_path/"projects"/p["project_id"]/"management.json").symlink_to(target)
    assert client.post(url,json=version).status_code == 422
    assert target.read_text()=="original"


def test_concurrent_same_name_confirm_publishes_once(client):
    requests = [stage(client, "同名") for _ in range(2)]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda data: client.post(PROJECTS+"/confirm_mapping",json=data), requests))
    assert sorted(r.status_code for r in results)==[200,409]
    failed = next(i for i,r in enumerate(results) if r.status_code==409)
    assert create(client, requests[failed] | dict(display_name="同名（2）"))["display_name"]=="同名（2）"


def test_workbench_suggests_readable_names_without_overwriting_user_names():
    node = which("node") or "/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node"
    if not Path(node).is_file():
        pytest.skip("Node.js is needed to exercise the workbench")
    probe = """
import {suggestName} from "./project_ui.js";
const active = [{project_id:"底表"},{project_id:"p_2",display_name:"底表(2)"}];
const full="年".repeat(96);
console.log(JSON.stringify([suggestName("底表",active),suggestName("底表",active,"底表"),
  suggestName(full,[{project_id:full}]),suggestName("默认路网",[])]));
"""
    out = subprocess.run([node,"--input-type=module","-"],input=probe, text=True,check=True,
                         capture_output=True, cwd=ROOT/"app/agent_v5")
    assert json.loads(out.stdout)==["底表（3）","底表","年"*93+"（2）","默认路网（2）"]
