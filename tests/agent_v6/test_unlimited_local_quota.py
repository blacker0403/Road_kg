"""Unlimited local-model mode keeps bounded ledgers untouched and chains over the UI polish lock."""
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as qwen
from pavement_knowledge.agent_v5.orchestration_v5_5.private_qwen import Endpoint, InferenceError, MODEL
from pavement_knowledge.agent_v6.server_v6 import create_agent_v6_app
from pavement_knowledge.agent_v6.transport import IntranetQwenTransport
from pavement_knowledge.core import manifests
from scripts.agent_v6 import run_server

ROOT = Path(__file__).resolve().parents[2]
UI_LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_ui_polish_sha256.json"
UI_SHA256 = "7e2f9107fa473b99f076ae48bdf8ad82c657f33105699397e9d6129e35136f01"
UNLIM_LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_unlimited_local_sha256.json"
CHANGED_FILES = {
    "app/agent_v6/app.js",
    "scripts/agent_v6/run_cli.py",
    "scripts/agent_v6/run_server.py",
    "src/pavement_knowledge/agent_v6/server_v6.py",
    "src/pavement_knowledge/agent_v6/transport.py",
}
ADDED_FILES = {
    "tests/agent_v6/test_unlimited_local_quota.py",
}


def _fake_endpoint():
    return Endpoint("local.invalid", 443, "10.0.0.1", "fixture-secret-key")


def _fake_reply():
    payload = {
        "model": MODEL,
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
    }
    return 200, json.dumps(payload).encode("utf-8")


def test_unlimited_transport_preserves_bounded_ledger_and_never_hits_quota(tmp_path, monkeypatch):
    monkeypatch.setattr(qwen, "_exchange", lambda endpoint, body: _fake_reply())
    state = tmp_path / "state"
    bounded = IntranetQwenTransport(state, max_calls=2, endpoint=_fake_endpoint(), ledger_scope="agent-v6-workbench")
    for _ in range(2):
        bounded.complete([{"role": "user", "content": "hi"}], [])
    with pytest.raises(InferenceError, match="quota"):
        bounded.complete([{"role": "user", "content": "hi"}], [])
    bounded_path = state / "v6_qwen.sqlite3"
    before = bounded_path.read_bytes()

    unlimited = IntranetQwenTransport(state, max_calls=None, endpoint=_fake_endpoint(), ledger_scope="agent-v6-workbench")
    assert unlimited.path == (state / "v6_qwen_unlimited.sqlite3").resolve()
    for _ in range(5):
        msg = unlimited.complete([{"role": "user", "content": "hi"}], [])
        assert msg["content"] == "ok"
    assert unlimited.calls == 5
    assert bounded_path.read_bytes() == before

    with sqlite3.connect(unlimited.path) as db:
        assert db.execute("SELECT scope, cap FROM budget WHERE id=1").fetchone() == ("agent-v6-workbench", None)


def test_server_unlimited_mode_health_and_validation(tmp_path):
    state = tmp_path / "state"
    projects = tmp_path / "projects"
    state.mkdir()
    bounded_path = state / "v6_qwen.sqlite3"
    with sqlite3.connect(bounded_path) as db:
        db.executescript(
            "CREATE TABLE budget(id INTEGER PRIMARY KEY, scope TEXT, cap INTEGER);"
            "INSERT INTO budget VALUES (1, 'agent-v6-workbench', 120);"
            "CREATE TABLE calls(seq INTEGER PRIMARY KEY);"
            "INSERT INTO calls VALUES (1),(2);"
        )
    before = bounded_path.read_bytes()

    app = create_agent_v6_app(state, default_mode="offline", max_calls=None, projects_root=projects)
    with TestClient(app) as client:
        resp = client.get("/api/v6/health")
        assert resp.status_code == 200
        assert resp.json()["llm_usage"] == {"used": 0, "max_calls": None}
    assert bounded_path.read_bytes() == before

    for bad in (0, -1, 501, True):
        with pytest.raises(ValueError):
            create_agent_v6_app(tmp_path / f"bad_{bad}", default_mode="offline", max_calls=bad, projects_root=projects)


def test_run_server_defaults_to_unlimited_and_validates_bounds(tmp_path, monkeypatch):
    import uvicorn
    import pavement_knowledge.agent_v6.server_v6 as server_v6

    seen = []
    monkeypatch.setattr(server_v6, "create_agent_v6_app", lambda *a, **kw: seen.append(kw["max_calls"]) or object())
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: None)
    base = ["--mode", "offline", "--state-dir", str(tmp_path / "state"), "--projects-root", str(tmp_path / "projects")]
    run_server.main(base)
    run_server.main(base + ["--max-calls", "200"])
    assert seen == [None, 200]
    for bad in ("-1", "501"):
        with pytest.raises(SystemExit) as exc:
            run_server.main(base + ["--max-calls", bad])
        assert exc.value.code == 2


def test_app_js_formats_unlimited_usage_without_null():
    source = (ROOT / "app/agent_v6/app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source
    assert "const unlimited = usage.max_calls == null;" in source
    assert "已用 ${usage.used ?? 0} 次" in source
    assert "本地部署模型，不限调用次数（仅本地审计计数）" in source


def test_unlimited_local_lock_chains_strictly_over_ui_polish():
    previous = json.loads((ROOT / UI_LOCK).read_bytes())
    current = json.loads((ROOT / UNLIM_LOCK).read_bytes())
    before, after = previous["active"], current["active"]
    assert len(before) == 810
    assert len(after) == 812
    assert manifests.sha256(ROOT / UI_LOCK) == UI_SHA256 == after[UI_LOCK]
    assert before.keys() <= after.keys()
    assert {k: v for k, v in previous.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    assert not {UNLIM_LOCK, "src/pavement_knowledge/core/manifests.py"} & after.keys()
    changed = {name for name, pin in before.items() if after[name] != pin}
    assert changed == CHANGED_FILES
    assert after.keys() - before.keys() == ADDED_FILES | {UI_LOCK}
    if manifests.LOCK == UNLIM_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        for name in CHANGED_FILES | ADDED_FILES:
            assert manifests.sha256(ROOT / name) == after[name]


@pytest.mark.parametrize("name", [UI_LOCK, *sorted(CHANGED_FILES | ADDED_FILES)])
def test_unlimited_local_lock_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
