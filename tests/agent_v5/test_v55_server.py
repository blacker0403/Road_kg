"""Local ASGI integration only. All workspaces are temporary; no actual LLM transport."""
import csv
from io import StringIO
import pytest
from fastapi.testclient import TestClient
from pavement_knowledge.agent_v5.orchestration_v5_5 import server
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant

BASE = "http://127.0.0.1:8785"
API = "/api/v5_5"
CSV = """行号,年份,管理段,路线,方向,车道,起点m,终点m,长度m,路面,PCI,RQI
摘1,2023,翠湖段,S801,上行,A,8100,8200,100,沥青,86,88
摘2,2023,翠湖段,S801,上行,A,8200,8300,100,沥青,88,87
""".encode()
FIELDS = dict(display_name="翠湖",stake_unit="m")


def local(agent):
    return TestClient(server.create_app(agent), base_url=BASE, client=("127.0.0.1",50001))


@pytest.fixture
def agent(tmp_path):
    return Assistant(tmp_path/"workspace")


def test_real_import_material_session_chat_download_and_isolation(agent):
    with local(agent) as api:
        assert "/v55-static/ui.js" in api.get("/").text
        for path in ("/v55-static/ui.js", "/v55-static/ui.css", API+"/health"):
            page = api.get(path)
            assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
        assert api.get(API+"/health").json()["mode"] == "offline"
        assert api.get(API+"/projects").json()["projects"][0]["project_id"] == "empty"
        project = api.post(API+"/projects", data=FIELDS, files={"file":("测评.csv",CSV)},headers={"Origin":BASE})
        assert project.status_code == 200, project.text
        pid = project.json()["project_id"]
        material = api.post(API+f"/projects/{pid}/materials", files={"file":("附件.md","分年度核算。".encode())})
        assert material.json()["materials"][0]["filename"] == "附件.md"
        sid, other = [api.post(API+"/sessions",json={"project_id":pid}).json()["session_id"] for _ in range(2)]
        query = API+f"/sessions/{sid}"
        result = api.post(query+"/chat",json={"message":"逐段列出PCI并求均值。"}).json()
        item = result["artifacts"][0]
        assert api.get(query).json()["turns"][0]["result"] == result
        assert len(api.get(API+"/sessions",params={"project_id":pid}).json()["sessions"]) == 2
        assert api.get(item["download_url"]).content.startswith(b"\xef\xbb\xbf")
        assert "<table" in api.get(item["preview_url"]).text
        assert api.get(item["download_url"].replace("format=csv", "format=json")).json()["rows"]
        for url in (item["preview_url"], item["download_url"]):
            assert api.get(url.replace(sid,other)).status_code == 404
            assert api.get(url+"&sid="+other).status_code == 400


def test_host_origin_and_client_boundary(agent):
    with local(agent) as api:
        for headers in [{"Host":"example.org"}, {"Host":"127.0.0.1:9999"}, {"Origin":"null"},
                        {"Origin":BASE+"0"}, {"X-Forwarded-Host":"127.0.0.1"},
                        {"Sec-Fetch-Site":"cross-site"}, {"Origin":"http://localhost:8785"}]:
            response = api.post(API+"/sessions", json={"project_id":"empty"}, headers=headers)
            assert response.status_code == 403, headers
            assert "access-control-allow-origin" not in response.headers
        assert agent.sessions("empty") == []
    with TestClient(server.create_app(agent),base_url=BASE,client=("192.0.2.2",30000)) as api:
        assert api.get("/").status_code == 403


def test_mixed_project_upload_explains_how_to_split_without_sharing_identifiers(agent):
    first, second = "PRIVATE-PROJ-A", "PRIVATE-PROJ-B"
    contents = b"\n".join(row+b","+v.encode() for row,v in
                          zip(CSV.splitlines(),["project_id",first,second],strict=True))
    with local(agent) as api:
        before=api.get(API+"/projects").json()
        resp=api.post(API+"/projects", data=FIELDS, files={"file":("mix.csv",contents)})
        assert resp.status_code==422 and "项目标识" in resp.json()["detail"] and "拆表" in resp.json()["detail"]
        assert first not in resp.text and second not in resp.text
        assert api.get(API+"/projects").json()==before


def test_upload_and_validation_errors_are_safe(agent,monkeypatch):
    with local(agent) as api:
        assert api.post(API+"/projects",content=b"bad").status_code == 415
        assert api.post(API+"/projects",data=FIELDS,files=[("file",("1.csv",CSV)),("file",("2.csv",CSV))]).status_code == 422
        assert api.post(API+"/projects",data=FIELDS,files={"file":("../bad.csv",CSV)}).status_code == 422
        assert api.post(API+"/projects",data=FIELDS,files={"file":("bad.xlsx",b"not an archive")}).status_code == 422
        assert api.post(API+"/sessions",content=b"x"*70000,headers={"Content-Type":"application/json","Content-Length":"1"}).status_code == 413
        over = str(100 * 1024**2 + 65536 + 1)
        assert api.post(API+"/projects",content=b"x",headers={"Content-Length":over,"Content-Type":"multipart/form-data; boundary=qq"}).status_code == 413
        secret = "private-testing-value"
        response = api.post(API+"/sessions",json={"project_id":"empty","secret":secret})
        assert response.status_code == 422 and secret not in response.text
        def fail():
            raise RuntimeError(secret)
        monkeypatch.setattr(agent,"projects",fail)
        response = api.get(API+"/projects")
        assert response.status_code == 500 and secret not in response.text


def test_export_formula_escape_html_and_pagination(agent,monkeypatch):
    sid, key = "a"*32, "b"*32
    data = [{"=header":"  @SUM(2,2)", "HTML":"<img src=x onerror=alert(1)>", "差值":-2.25,
             "备注":"\t=2+2", "缺项":None, "序号":i} for i in range(125)]
    monkeypatch.setattr(agent,"artifact",lambda k,s:{"rows":data})
    url = API+f"/artifacts/{key}?sid={sid}&format="
    with local(agent) as api:
        html = api.get(url+"html")
        assert "<img" not in html.text and "&lt;img" in html.text and "page=2" in html.text
        assert "frame-ancestors 'none'" in html.headers["content-security-policy"]
        assert "<td>124</td>" in api.get(url+"html&page=2").text and "<td>124</td>" not in html.text
        assert api.get(url+"html&page=9999").status_code == 404
        assert api.get(url+"html&page=0").status_code == 422
        rows = list(csv.reader(StringIO(api.get(url+"csv").content.decode("utf-8-sig"))))
        assert rows[0][0].startswith("'=") and rows[1][0].startswith("'")
        assert rows[1][2:5] == ["-2.25","'\t=2+2",""]
        assert api.get(url+"json").json()["rows"] == data


def test_preflight_and_qwen_ledger_without_inference(tmp_path,monkeypatch):
    called = []
    monkeypatch.setattr(server, "preflight", lambda: called.append("preflight"))
    monkeypatch.setattr(server.Endpoint, "load", lambda *,surge: called.append(surge) or object())
    root = tmp_path/"temporary"
    offline = server.build_agent(root)
    assert called == ["preflight"] and offline.client is None
    agent = server.build_agent(root,mode="qwen")
    assert called == ["preflight","preflight",True]
    assert agent.client.calls == 0 and agent.client.limit == 500
    with local(agent) as api:
        assert api.get(API+"/health").json()["remaining_calls"] == 500
    assert agent.client.calls == 0
    with pytest.raises(ValueError):
        server.build_agent(tmp_path,mode="external")


def test_multipart_size_and_no_implicit_project(agent,monkeypatch):
    captured = []
    def fake_import(name,content,**kwargs):
        captured.append((name, len(content), kwargs))
        return {"project_id":"temporary"}
    monkeypatch.setattr(agent,"import_project",fake_import)
    with local(agent) as api:
        assert api.get(API+"/health").json()["upload_limits_mib"] == {"project":100, "material":10}
        # Exercise the exact boundary without allocating a 100 MiB body on every test run.
        monkeypatch.setattr(server, "MIB", 1024)
        limit = 100 * server.MIB
        headers = {"Origin":BASE, "Sec-Fetch-Site":"same-origin"}
        response = api.post(API+"/projects", data={**FIELDS, "sheet_name":"年度检测"},
                            files={"file":("新表.csv", b"x"*limit)}, headers=headers)
        assert response.status_code == 200
        assert captured == [("新表.csv", limit, {**FIELDS,"sheet_name":"年度检测"})]
        response = api.post(API+"/projects", data=FIELDS, files={"file":("新表.csv", b"x"*(limit+1))})
        assert response.status_code == 413 and "100 MiB" in response.json()["detail"] and len(captured) == 1
        response = api.post(API+"/projects/example/materials",files={"file":("附件.md",b"x"*(10*server.MIB+1))})
        assert response.status_code == 413 and "10 MiB" in response.json()["detail"]
        response = api.post(API+"/projects/empty/materials",files={"file":("附件.md",b"text")})
        assert response.status_code == 422


def test_oversized_sheet_reports_structure_instead_of_file_limit(agent):
    from io import BytesIO
    from openpyxl import Workbook
    book = Workbook()
    book.active.cell(150002, 1, "不可回显的原始值")
    data = BytesIO()
    book.save(data)
    with local(agent) as api:
        result = api.post(API+"/projects",data=FIELDS,files={"file":("表.xlsx",data.getvalue())})
        assert result.status_code == 422
        assert "15 万行" in result.json()["detail"] and "不可回显" not in result.text
        assert len(agent.projects()) == 1


def test_cli_defaults_reject_external_bind_and_production_ports(tmp_path,monkeypatch):
    from scripts.agent_v5 import run_v5_5_server as cli
    launched = []
    monkeypatch.setattr(cli,"build_agent",lambda path,mode: (path,mode))
    monkeypatch.setattr(cli,"create_app",lambda agent: agent)
    monkeypatch.setattr(cli.uvicorn, "run", lambda app,**opts: launched.append((app,opts)))
    args = ["--state-dir", str(tmp_path)]
    cli.main(args)
    assert launched[0][0] == (tmp_path,"offline")
    opts = launched[0][1]
    assert opts["host"] == "127.0.0.1" and opts["port"] == 8785
    assert not opts["proxy_headers"] and not opts["access_log"]
    for command in ([], [*args,"--host","0.0.0.0"], [*args,"--port","8782"]):
        with pytest.raises(SystemExit):
            cli.main(command)
    assert len(launched) == 1
