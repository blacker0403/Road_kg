"""Only a loopback TestClient, independent journal, synthetic CSVs, and no model network."""

from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

API = "/api/s02"
HOME = "http://127.0.0.1:8786"


@pytest.fixture
def client(tmp_path):
    from pavement_knowledge.agent_s02.runtime import Workbench
    from pavement_knowledge.agent_s02.server import create_app

    with Workbench(tmp_path) as service:
        with TestClient(create_app(service), base_url=HOME, client=("127.0.0.1", 41123)) as browser:
            yield browser


def auth(client):
    config = client.get(API + "/bootstrap")
    assert config.status_code == 200
    client.headers["X-S02-Token"] = config.json()["token"]


def body(**kw):
    return (
        dict(
            project_id="west",
            version="V1",
            question="查 PCI",
            unit_id="up-12",
            year=2025,
            request_id=uuid4().hex,
            intent="fact",
        )
        | kw
    )


def wait_for(client, rid, project="west"):
    end = monotonic() + 5
    while monotonic() < end:
        response = client.get(f"{API}/runs/{rid}", params=dict(project_id=project))
        assert response.status_code == 200
        data = response.json()
        if data["run"]["status"] == "completed":
            return data
        sleep(0.01)
    raise AssertionError(data)


def test_entry_and_read_receipt_share_the_same_project(client):
    page = client.get("/")
    assert page.status_code == 200 and "路况查询" in page.text
    assert "no-store" in page.headers["cache-control"]
    assert client.get("/agent_s02/workbench.js").status_code == 200
    assert client.get("/agent_s02/fixtures/west.csv").status_code == 404
    assert client.get(API + "/history?project_id=west").status_code == 403
    auth(client)
    payload = body(intent="ask", question="这段去年的 PCI 是多少？原表在哪？刚才做过哪些操作？")
    receipt = client.post(API + "/runs", json=payload)
    assert receipt.status_code == 200
    rid = receipt.json()["run_id"]
    replay = client.post(API + "/runs", json=payload)
    assert replay.json() == {"run_id": rid, "created": False}
    assert client.post(API + "/runs", json=payload | {"year": 2024}).status_code == 409
    response = wait_for(client, rid)
    assert "94.1" in response["run"]["answer"] and "J2" in response["run"]["answer"]
    assert response["run"]["tool_count"] == 3 and response["run"]["requests"] == 0
    assert "raw_value" not in str(response["events"]) and "94.1" not in str(response["events"])
    assert client.get(API + "/history?project_id=west").json()["runs"] == [response["run"]]
    assert client.get(API + "/history?project_id=east").json()["runs"] == []
    url = f"{API}/runs/{rid}"
    assert client.get(url + "?project_id=east").status_code == 404
    assert client.get(url + "?project_id=west&after=3").json()["events"] == response["events"][3:]
    assert client.get(url + "?project_id=west&after=-1").status_code == 422
    assert client.post(url + "/cancel", json={"project_id": "east"}).status_code == 404
    assert client.post(url + "/cancel", json={"project_id": "west"}).json() == {"status": "completed"}


def test_pagination_and_row_location_do_not_start_new_runs(client):
    auth(client)
    rid = client.post(API + "/runs", json=body(unit_id="all")).json()["run_id"]
    result = wait_for(client, rid)
    url = API + "/artifacts/" + result["artifact"]["id"]
    resp = client.get(url + "?project_id=west&direction=下行&sort=asc&size=2")
    assert resp.status_code == 200
    doc = resp.json()
    assert doc["matched"] == 6
    first = doc["artifact"]["payload"]["rows"][0]
    assert first["value"] == 0
    path = url + "/sources/" + first["source_id"]
    src = client.get(path + "?project_id=west").json()["source"]
    assert src["raw_value"] == "0.0" and src["year"] == 2025
    assert client.get(path + "?project_id=east").status_code == 404
    assert client.get(url + "?project_id=east").status_code == 404
    assert client.get(url + "?project_id=west&sort=other").status_code == 422
    assert client.get(url + "?project_id=west&size=4000").status_code == 422
    assert len(client.get(API + "/history?project_id=west").json()["runs"]) == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": ["B1"]},
        {"rights": "admin"},
        {"version": "old"},
        {"year": "2025"},
        {"intent": "import"},
        {"project_id": "other"},
        {"unit_id": "unknown"},
        {"question": "  "},
        {"request_id": "#"},
    ],
)
def test_invalid_inputs_are_not_accepted_or_recorded(client, extra):
    auth(client)
    response = client.post(API + "/runs", json=body(**extra))
    assert response.status_code in (403, 409, 422)
    assert isinstance(response.json()["detail"], str)
    assert not client.get(API + "/history?project_id=west").json()["runs"]


def test_local_origin_and_sensitive_bodies(client):
    for headers in (
        {"Origin": "https://example.org"},
        {"Host": "example.org"},
        {"X-Forwarded-For": "127.0.0.1"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        assert client.get(API + "/bootstrap", headers=headers).status_code == 403
    auth(client)
    assert client.post(API + "/runs", json=body(), headers={"X-S02-Token": "other"}).status_code == 403
    assert (
        client.post(
            API + "/runs", content=b"x" * 66000, headers={"Content-Type": "application/json"}
        ).status_code
        == 413
    )
    response = client.post(API + "/runs", json=body(question="token: synthetic-sensitive-12345"))
    assert response.status_code == 422 and "synthetic-sensitive" not in response.text
    assert client.get(API + "/history?project_id=west").json()["runs"] == []


def test_application_refuses_a_repository_or_linked_journal(tmp_path):
    from pavement_knowledge.agent_s02.runtime import Workbench
    from pavement_knowledge.agent_v5 import ROOT

    with pytest.raises(ValueError):
        Workbench(ROOT / "docs")
    target = tmp_path / "not-the-journal"
    target.write_text("intact")
    (tmp_path / "s02-runs.sqlite3").symlink_to(target)
    with pytest.raises(ValueError):
        Workbench(tmp_path)
    assert target.read_text() == "intact"


def test_launcher_default_offline_and_unavailable_model_still_reads_existing_results(tmp_path, monkeypatch):
    from pavement_knowledge.agent_s02 import server

    def offline(*args, **kwargs):
        raise OSError("test transport unavailable")

    monkeypatch.setattr(server, "make_model", offline)
    with server.build_agent(tmp_path) as agent:
        assert agent.model is None
        with TestClient(server.create_app(agent), base_url=HOME, client=("127.0.0.1", 41124)) as cli:
            auth(cli)
            rid = cli.post(API + "/runs", json=body()).json()["run_id"]
            wait_for(cli, rid)
    with server.build_agent(tmp_path, mode="qwen") as agent:
        assert agent.model is None
        assert agent.read("west", rid)["artifact"]["payload"]["rows"][0]["value"] == 94.1


def test_launcher_rejects_reserved_ports_and_state_in_repository(tmp_path):
    import subprocess
    import sys
    from pavement_knowledge.agent_v5 import ROOT

    script = ROOT / "scripts/agent_s02/run_workbench.py"
    for args in (["--port", "8785", "--state-dir", str(tmp_path)], ["--state-dir", str(ROOT / "app")]):
        check = subprocess.run(
            [sys.executable, "-B", str(script), *args], cwd=ROOT, capture_output=True, text=True, timeout=12
        )
        assert check.returncode == 2 and "Traceback" not in check.stderr
        assert "端口" in check.stderr or "目录" in check.stderr


def test_read_only_trial_database_keeps_local_workbench_available(tmp_path, monkeypatch):
    import sqlite3
    from pavement_knowledge.agent_s02 import server

    def unwritable(*args, **kwargs):
        raise sqlite3.OperationalError("read-only")

    monkeypatch.setattr(server, "make_model", unwritable)
    with server.build_agent(tmp_path, mode="qwen") as agent:
        assert agent.model is None and agent.projects()
