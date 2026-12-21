from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient


def test_loopback_and_empty_state(tmp_path):
    from pavement_knowledge.agent_s03.server import build_agent, create_app

    agent = build_agent(tmp_path)
    try:
        with TestClient(
            create_app(agent), base_url="http://127.0.0.1:8787", client=("127.0.0.1", 12000)
        ) as c:
            boot = c.get("/api/s03/bootstrap").json()
            assert boot["token"] and boot["projects"] == []
            assert c.post("/api/s03/drafts", json={"name": "演练"}).status_code == 403
    finally:
        agent.close()


@contextmanager
def opened(path, mode="offline"):
    from pavement_knowledge.agent_s03.server import build_agent, create_app

    agent = build_agent(path, mode)
    try:
        with TestClient(
            create_app(agent), base_url="http://127.0.0.1:8787", client=("127.0.0.1", 12000)
        ) as client:
            client.headers["X-S03-Token"] = client.get("/api/s03/bootstrap").json()["token"]
            yield client
    finally:
        agent.close()


@pytest.mark.parametrize(
    "header",
    [
        {"Host": "localhost"},
        {"Origin": "https://other.example"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Forwarded": "for=127.0.0.1"},
    ],
)
def test_boot_rejects_untrusted_headers(tmp_path, header):
    with opened(tmp_path) as c:
        response = c.get("/api/s03/bootstrap", headers=header)
        assert response.status_code == 403
        assert "token" not in response.json()
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_rejects_duplicate_or_unknown_fields_and_redacts_body(tmp_path):
    with opened(tmp_path) as c:
        path = "/api/s03/drafts"
        for response in (
            c.post(path, json={"name": "私密", "publish": True}),
            c.post(
                path, content='{"name":"私密","name":"演练"}', headers={"Content-Type": "application/json"}
            ),
            c.post(path, json={"name": "私密"}, params={"extra": 1}),
            c.post(path, json={"name": "私密"}, headers={"Content-Length": "2"}),
        ):
            assert response.status_code in {400, 422}
            assert "私密" not in response.text


def test_launch_external_offline_local_only(tmp_path, monkeypatch):
    import uvicorn
    from scripts.agent_s03.run_workbench import main

    seen = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.append(options))
    main(["--state-dir", str(tmp_path)])
    assert len(seen) == 1
    (options,) = seen
    assert (options["host"], options["port"]) == ("127.0.0.1", 8787)
    assert not options["access_log"] and not options["proxy_headers"]
    assert (tmp_path / "s03.sqlite3").is_file()


def test_upload_has_independent_size_budget_and_no_path_escape(work, tmp_path):
    from .support import ROW

    d = work.create()
    path = work.path(d) + "/files"
    content = (ROW * 100).encode()
    headers = {"Content-Type": "application/octet-stream"}
    for name, extra, code in (
        ("../outside.csv", {}, 422),
        ("a.xlsx", {}, 422),
        ("a.csv", {"Content-Length": "1"}, 400),
        ("a.csv", {"Content-Length": str(100 * 1024**2 + 1)}, 413),
        ("a.csv", {"Content-Type": "application/json"}, 415),
    ):
        response = work.c.post(
            path, params={"revision": 0, "name": name}, headers=headers | extra, content=content
        )
        assert (
            response.status_code == code and ROW not in response.text and str(tmp_path) not in response.text
        )
    assert not list(tmp_path.rglob("*.csv"))
    result = work.upload(d, *([ROW] * 2000))
    assert result["sheets"][0]["rows"] == 2000
    assert not work.boot()["projects"]


def test_empty_extras_wrong_types_and_malformed_path_cannot_bypass_review(work):
    from .support import ROW

    d = work.upload(work.create(), ROW)
    assert work.post(d, "preview", revision=True).status_code == 422
    for edits in ({"selected": 1}, {"facts": []}, {"materials": {"2": 42}}):
        assert work.post(d, "edit", sheet_id=d["sheets"][0]["id"], edits=edits).status_code == 422
    assert (
        work.c.post(work.path(d) + "/preview", json={"revision": d["revision"], "verified": True}).status_code
        == 422
    )
    assert work.c.get("/api/s03/projects/other/versions/0").status_code == 422
