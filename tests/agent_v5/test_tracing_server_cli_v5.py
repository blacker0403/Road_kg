"""F5.3 entry points use synthetic local workspaces, stub spans and in-process HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.util import find_spec
import csv
import json
import subprocess
import sys
import tempfile
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import httpx
import pytest

from pavement_knowledge.agent_v5.planning_inputs import FACTS, SCREEN
from pavement_knowledge.agent_v5 import CONFIG, EMPTY, ROOT, llm_client_v5, tracing_v5
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.server_v5 import API, create_agent_v5_app
from scripts.agent_v5 import run_agent_v5_evaluation as evaluation, run_agent_v5_server as launcher
from scripts.agent_v5.inspect_langsmith_traces import privacy_issues
from scripts.agent_v5.evaluation_support import prepare_project

PROJECTS = API + "/projects"
SESSIONS = API + "/sessions"
REGION = PROJECTS + "/basin_short"


def _session(client, project=EMPTY):
    sid = client.post(SESSIONS, json={"project_id": project}).raise_for_status().json()["session_id"]
    return f"{SESSIONS}/{sid}"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_client_v5, "load_llm_settings", lambda root: dict(
        api_key="fixture-only", base_url="https://mock.invalid"))
    with TestClient(create_agent_v5_app(db_dir=tmp_path, mode="offline", enable_tracing=False)) as http:
        yield http


def test_parallel_trace_tree_and_privacy(mock_agent, tmp_path, monkeypatch):
    prepare_project(tmp_path, "basin_short")
    remote = Mock()
    monkeypatch.setattr(tracing_v5, "open_tracer", lambda: dict(ls_client=remote, project_name="mock"))
    proposal = dict(action_kind="execute_tools", route_kind="analysis", actions=[dict(tool=FACTS), dict(tool=SCREEN)])
    agent, calls = mock_agent(proposal, {"answer": "本地核验结果 [E1] [E99]。"}, enable_tracing=True,
                              trace_tags=["mock-llm", "/tmp/raw", "sk-secret"])
    run = agent._run
    barrier = Barrier(2)

    def together(*args):
        barrier.wait(timeout=10)
        return run(*args)

    monkeypatch.setattr(agent, "_run", together)
    turn = agent.chat("查询工程事实并执行工法筛查", session_id="private-thread", project_id="basin_short")
    assert turn.verification.ok and len(turn.receipts) == len(calls) == 2
    assert turn.draft_rejections and turn.final_source == "model_repaired"
    starts = [call.kwargs for call in remote.create_run.call_args_list]
    ends = [call.kwargs for call in remote.update_run.call_args_list]
    assert len(starts) == len(ends) and starts
    root, = [e for e in ends if e["parent_run_id"] is None]
    assert root["name"] == "AgentV5.chat" and root["outputs"]["verified"]
    assert "mock-llm" in root["tags"] and "agent-v5" in root["tags"]
    assert all(e["trace_id"] == root["trace_id"] for e in ends)
    stages = {e["name"]: e for e in ends if e["parent_run_id"] == root["run_id"]}
    assert list(stages) == ["load_context", "decide_turn", "execute_tools", "synthesize_and_verify", "persist_turn"]
    tools = [e for e in ends if e["run_type"] == "tool"]
    assert {e["name"] for e in tools} == {FACTS, SCREEN}
    assert all(e["parent_run_id"] == stages["execute_tools"]["run_id"] for e in tools)
    assert max(e["start_time"] for e in tools) <= min(e["end_time"] for e in tools)
    assert [e["parent_run_id"] for e in ends if e["run_type"] == "llm"] == [
        stages[name]["run_id"] for name in ("decide_turn", "synthesize_and_verify")]
    secrets = [turn.message, turn.answer, turn.session_id, "basin_short", "BS01", "PRIVATE-REASONING", "sk-test-secret"]
    for event in starts + ends:
        assert not privacy_issues(SimpleNamespace(**event), secrets)
        assert all(s not in str(event) for s in secrets)
    assert privacy_issues(SimpleNamespace(outputs={"stage_latencies_ms": {"private-thread": 5}}), secrets)
    assert privacy_issues(SimpleNamespace(outputs={"evidence_status": "BS01", "proposal_vs_actual_diff": ["raw"]}))


@pytest.mark.parametrize("fault", ["disabled", "startup", "create_run", "update_run"])
def test_trace_failure_does_not_change_answer(fault, tmp_path, monkeypatch):
    remote = Mock()
    start = Mock(return_value=dict(ls_client=remote, project_name="mock"))
    if fault != "disabled":
        (start if fault == "startup" else getattr(remote, fault)).side_effect = RuntimeError("sensitive cause")
    monkeypatch.setattr(tracing_v5, "open_tracer", start)
    with closing(AgentV5(db_dir=tmp_path, enable_tracing=fault != "disabled")) as agent:
        turn = agent.chat("你是什么模型？")
        assert turn.answer == agent.client.identity_reply() and turn.verification.ok
        assert agent.get_session_history(turn.session_id)[0].answer == turn.answer
        assert "sensitive cause" not in turn.model_dump_json()
    assert start.call_count == int(fault != "disabled")
    if fault.endswith("_run"):
        assert getattr(remote, fault).called


def test_concurrent_sessions_remain_bound_to_their_units(client, tmp_path):
    prepare_project(tmp_path, "basin_short")
    prepare_project(tmp_path, "ridge_short")
    jobs = [(_session(client, project), unit) for project, unit in
            [("basin_short", "BS01"), ("ridge_short", "RG06"), ("basin_short", "BS07")]]
    barrier = Barrier(len(jobs))

    def query(job):
        url, unit = job
        barrier.wait(timeout=10)
        reply = client.post(url+"/chat", json={"message": f"只查单元 {unit} 的工程事实。"}).raise_for_status().json()
        assert reply["has_engineering_receipts"] and reply["verification"]["ok"]
        assert reply["receipts"][0]["params"]["segment_id"] == unit
        assert reply["active_tab_hint"] == "forecast"
        return reply["session_id"]

    with ThreadPoolExecutor(len(jobs)) as pool:
        assert len(set(pool.map(query, jobs))) == len(jobs)
    for url, unit in jobs:
        history = client.get(url).raise_for_status().json()
        assert history["constraints"]["segment_ids"] == [unit]
        turn, = history["turns"]
        assert turn["has_engineering_receipts"] and turn["receipts"][0]["project_id"] == history["project_id"]


def test_http_profiles_share_checkpoint_and_ledger(client, tmp_path):
    health = client.get(API+"/health").raise_for_status().json()
    assert health["status"] == "ok" and health["forecast_bundle_available"]
    assert health["project_count"] == len(client.get(PROJECTS).json()["projects"])
    assert set(health["capabilities"]["profiles"]) == {"pro", "standard", "offline"}
    assert health["llm"] == dict(used=0, max_calls=CONFIG["llm_usage"]["max_calls"],
                                 default_mode="offline", default_profile="offline", ready=True)
    assert "fixture-only" not in str(health)
    url = _session(client)
    assert client.get(SESSIONS).json()["sessions"][0]["session_id"] == url.split("/")[-1]
    for i, (profile, name) in enumerate([("standard", "deepseek-chat"), ("pro", "deepseek-v4-pro"),
                                         ("offline", "本地模式")], 1):
        t = client.post(url+"/chat", json=dict(message="你是什么模型？", profile=profile)).raise_for_status().json()
        assert name in t["answer"] and t["profile"] == profile and t["turn_idx"] == i
        assert not t["has_engineering_receipts"] and not t["receipts"] and not t["llm_usage"]
        assert t["active_tab_hint"] is None and t["constraints"]["budget_yuan"] is None
        assert t["final_source"] == t["draft_status"] == "local_direct"
    runtimes = client.app.state.runtimes
    assert set(runtimes) == {("live", "pro"), ("live", "standard"), ("offline", "offline")}
    assert {a.store.path for a in runtimes.values()} == {tmp_path/"checkpoints_v5.sqlite3"}
    assert {a.client.ledger_path for a in runtimes.values()} == {tmp_path/"interactive_llm_usage_v5.sqlite3"}
    for p in ("pro", "standard"):
        runtime = runtimes["live", p]
        runtime.client.transport = httpx.MockTransport(lambda r: httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(dict(action_kind="direct_reply", route_kind="chat",
                                                                direct_answer="可以聊聊路面养护。"))}}]}))
        t = client.post(url+"/chat", json=dict(message="你好", mode="live", profile=p)).raise_for_status().json()
        assert t["final_source"] == "model_raw" and t["llm_usage"][0]["model"] == CONFIG["profiles"][p]["model"]
    assert client.get(API+"/health").json()["llm"]["used"] == 2
    t = client.post(url+"/chat", json=dict(message="你好", mode="offline", profile="pro")).json()
    assert t["profile"] == "offline" and len(client.get(url).json()["turns"]) == 6


def test_v5_owns_the_runtime_and_tool_implementations(client):
    assert find_spec("pavement_knowledge.agent_v4") is None
    assert client.get("/api/v4/health").status_code == 404
    assert client.get("/agent_v4/").status_code == 404
    assert client.get(API + "/health").raise_for_status().json()["agent_version"] == "5.2"
    assert "V5.2" in client.get("/agent_v5/").raise_for_status().text
    runtime = client.app.state.runtimes[("offline", "offline")]
    assert runtime.registry.tools
    for name, tool in runtime.registry.tools.items():
        assert tool.__module__.startswith("pavement_knowledge.agent_v5.")
        assert getattr(sys.modules[tool.__module__], name) is tool
    assert not any(name.startswith("pavement_knowledge.agent_v4") for name in sys.modules)


def test_static_ui_and_http_boundaries(client):
    page = client.get("/").raise_for_status()
    assert page.url.path == "/agent_v5/" and page.history and "对话配置" in page.text
    assert 'id="quick-tasks"' not in page.text
    composer = page.text.split('<form id="composer">')[1].split("</form>")[0]
    assert 'id="task-toggle"' in composer and 'id="task-list" role="listbox"' in composer
    assert all(tab in page.text for tab in ["路况与预测", "规范与补测", "排序与优化", "多方案对比", "台账与报告"])
    assert "unsafe-" not in page.headers["content-security-policy"]
    for path in ("styles.css", "base.css", "app.js", "planning_ui.js"):
        assert client.get("/agent_v5/"+path).status_code == 200
    script = client.get("/agent_v5/app.js").text
    assert "innerHTML" not in script and "/api/v4" not in script
    assert "t.receipts.length > 0 && t.verification.ok" in script and "无工程回执" in script
    for headers in ({"origin": "https://unrelated.invalid"}, {"sec-fetch-site": "cross-site"}):
        refused = client.post(SESSIONS, json={}, headers=headers)
        assert refused.status_code == 403 and "default-src 'none'" in refused.headers["content-security-policy"]
    assert not client.get(SESSIONS).json()["sessions"]
    assert client.post(SESSIONS, json={}, headers={"origin": "http://testserver"}).status_code == 200
    assert client.get(SESSIONS+"/unknown").status_code == 404
    assert client.post(SESSIONS+"/unknown/chat", json={"message": "你好"}).status_code == 404
    assert client.get(PROJECTS+"/unknown/plans").status_code == 404
    url = _session(client)
    for data in ({"message": " "}, {"message": "你好", "profile": "invalid"}, {"message": "你好", "mode": "auto"}):
        assert client.post(url+"/chat", json=data).status_code == 422
    assert not client.get(url).json()["turns"]


def test_timeout_then_exhausted_budget_is_atomic(client, tmp_path):
    prepare_project(tmp_path, "basin_short")
    url = _session(client, "basin_short")
    client.post(url+"/chat", json=dict(message="你是谁", profile="pro")).raise_for_status()
    live = client.app.state.runtimes["live", "pro"]
    live.client.max_calls = 1
    timeout = Mock(side_effect=httpx.ReadTimeout("private upstream response"))
    live.client.transport = httpx.MockTransport(timeout)
    body = dict(message="只查单元 BS01 的工程事实", profile="pro")
    first = client.post(url+"/chat", json=body).raise_for_status().json()
    assert first["llm_usage"][0]["outcome"] == "timeout" and first["final_source"] == "execution_failed"
    assert not first["has_engineering_receipts"] and "private upstream response" not in str(first)
    assert first["execution_issues"][0]["code"] == "timeout" and not first["tool_calls"]
    before = client.get(url).json()
    response = client.post(url+"/chat", json=body)
    assert response.status_code == 429 and client.get(url).json() == before
    direct = live.chat("你好", session_id=before["session_id"])
    assert direct.answer and not direct.llm_usage and direct.final_source == "execution_failed"
    assert direct.execution_issues[0].code == "budget_exhausted"
    assert timeout.call_count == 1 and live.client.ledger.calls == 1
    assert client.post(url+"/chat", json=dict(body, profile="offline")).status_code == 200


@pytest.mark.parametrize("limit", [1, 2])
def test_budget_hit_during_draft_or_repair_preserves_checkpoint(client, tmp_path, limit):
    prepare_project(tmp_path, "basin_short")
    url = _session(client, "basin_short")
    client.post(url+"/chat", json=dict(message="你是谁", profile="standard")).raise_for_status()
    agent = client.app.state.runtimes["live", "standard"]
    agent.client.max_calls = limit
    replies = iter([dict(action_kind="execute_tools", route_kind="analysis", actions=[dict(tool=FACTS)]),
                    {"answer": "实测 PCI 为 999.13 分 [E1]。"}])
    agent.client.transport = httpx.MockTransport(lambda r: httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps(next(replies))}}]}))
    before = client.get(url).json()
    res = client.post(url+"/chat", json=dict(message="查询工程事实", profile="standard"))
    assert res.status_code == 429 and agent.client.ledger.calls == limit
    assert client.get(url).json() == before


def test_upload_requires_valid_file_and_explicit_mapping(client, tmp_path):
    upload = PROJECTS+"/upload"
    for filename, data in [("../bad.csv", b"x"), ("notes.txt", b"bad"), ("wrong.xlsx", b"bad"),
                           ("test.csv", b""), ("test.csv", b"\xff\xfe"), ("bad.parquet", b"bad")]:
        assert client.post(upload, files={"file": (filename, data)}).status_code == 422
    for body in ({}, {"file_path": str(ROOT/"data/file.csv")}, {"file_path": "../bad.csv"},
                 {"file_path": str(tmp_path/"missing.csv")}, {"file_path": "bad.exe"}):
        assert client.post(upload, json=body).status_code == 422
    assert client.post(upload, content=b"plain bytes").status_code == 422
    data = b"route_id,segment_id,as_of_year,pci_standard_t\nR17,EXT01,2025,87.5\n"
    up = client.post(upload, files={"file": ("external.csv", data)}).raise_for_status().json()
    assert up["proposal"]["file_path"] == "external.csv"
    project = PROJECTS+"/external"
    body = dict(mapping=up["proposal"]["mapping"], staging_token=up["staging_token"])
    assert client.post(project+"/confirm_mapping", json=dict(body, mapping={})).status_code == 422
    assert client.get(project+"/plans").status_code == 404
    added = client.post(project+"/confirm_mapping", json=body).raise_for_status().json()
    assert added["unit_count"] == 1 and added["completeness_tier"] == "pci_only"
    assert client.post(project+"/confirm_mapping", json=body).status_code == 404
    assert client.get(project+"/strip_map").json()["units"][0]["segment_id"] == "EXT01"


def test_form_publication_chat_continuation_workbench_and_export(client, tmp_path):
    prepare_project(tmp_path, "basin_short")
    url = _session(client, "basin_short")
    sid = url.split("/")[-1]
    assert client.post(url+"/solve", json={}).status_code == 422
    assert client.post(REGION+"/solve_portfolio", params={"session_id": _session(client).split("/")[-1]},
                       json={"budget_yuan": 420000}).status_code == 422
    first = client.post(REGION+"/solve_portfolio", params={"session_id": sid},
                        json=dict(budget_yuan=420000, cost_basis="mid", gap_mode="pure_candidates")).raise_for_status()
    pid = first.json()["result"]["plan_id"]
    current = client.get(url).json()
    assert current["latest_plan_id"] == pid and current["turns"] == []
    assert current["constraints"]["budget_yuan"] == 420000
    ident = client.post(url+"/chat", json=dict(message="你是什么模型？", profile="standard")).json()
    assert ident["latest_plan_id"] == pid and ident["turn_idx"] == 1 and not ident["tool_calls"]
    two = client.post(url+"/solve", json=dict(budget_yuan=380000, gap_mode="allow_gap_bridging")).raise_for_status()
    second = two.json()["result"]["plan_id"]
    assert two.json()["params"]["cost_basis"] == "mid" and second != pid
    before = client.get(url).json()
    assert before["previous_plan_id"] == pid and len(before["turns"]) == 1
    infeasible = client.post(url+"/solve", json={"budget_yuan": 1}).raise_for_status()
    assert not infeasible.json()["result"].get("plan_id") and client.get(url).json() == before
    with closing(AgentV5(db_dir=tmp_path)) as restarted:
        saved = restarted.session_snapshot(sid)
        assert saved.latest_plan_id == second and saved.memory.dialogue_window[-1].profile == "standard"
        assert saved.memory.active_topic == "portfolio" and saved.memory.referents.last_mode_domain == "plan"
    follow = client.post(url+"/chat", json={"message": "上一版方案用了什么模式"}).raise_for_status().json()
    assert pid in follow["answer"] and follow["latest_plan_id"] == second
    turn = client.post(url+"/chat", json={"message": "那把预算降到35万元，其他条件不变"}).raise_for_status().json()
    assert turn["has_engineering_receipts"] and turn["active_tab_hint"] == "optimization"
    assert turn["constraints"]["budget_yuan"] == 350000 and turn["constraints"]["cost_basis"] == "mid"
    assert turn["latest_plan_id"] not in (None, pid, second) and turn["plan_events"][0]["previous_plan_id"] == second
    for endpoint in ("strip_map", "unit/BS01", "forecast?segment_id=BS01", "forecast_v3_2?segment_id=BS01",
                     "smaa", "pareto", "voi", "plans", "plans/compare?plan_a="+pid+"&plan_b="+second):
        assert client.get(REGION+"/"+endpoint).raise_for_status().json()["project_id"] == "basin_short"
    for suffix in ("overview", "ledgers", "ledgers/06"):
        result = client.get(API+"/workbench/"+suffix, params={"project_id": "basin_short"})
        assert result.raise_for_status().json()["project_id"] == "basin_short"
    assert len(client.get(REGION+"/ledgers").json()["ledgers"]) == 6
    assert client.get(REGION+"/ledgers/06?download=1").content.startswith(b"PK")
    for fmt in ("md", "html"):
        report = client.get(url+"/export_report", params=dict(format=fmt, plan_id=pid)).raise_for_status()
        assert pid in report.text and REGION+"/ledgers/06" in report.text
        if fmt == "html":
            assert "<style>" not in report.text and API+"/report.css" in report.text
            assert "<progress " in report.text and ' style="' not in report.text
        download = client.get(url+"/export_report", params=dict(format=fmt, download=1))
        assert "attachment" in download.headers["content-disposition"] and turn["latest_plan_id"] in download.text
    assert client.get(url).json()["latest_plan_id"] == turn["latest_plan_id"]
    independent = client.post(REGION+"/solve_portfolio", json={"budget_yuan": 410000}).raise_for_status()
    assert independent.json()["result"]["plan_id"] != client.get(url).json()["latest_plan_id"]


def test_form_failed_checkpoint_rolls_back_publication(agent, tmp_path, monkeypatch):
    prepare_project(tmp_path, "basin_short")
    sid = agent.create_session("basin_short")
    baseline = agent.solve_portfolio("basin_short", {"budget_yuan": 420000}, session_id=sid)
    before = agent.session_snapshot(sid)
    monkeypatch.setattr(agent.graph, "update_state", Mock(side_effect=RuntimeError("checkpoint unavailable")))
    with pytest.raises(RuntimeError, match="checkpoint unavailable"):
        agent.solve_portfolio("basin_short", {"budget_yuan": 380000}, session_id=sid)
    assert agent.session_snapshot(sid) == before
    root = agent.manager.plans_dir("basin_short")
    assert [p.name for p in root.glob("plan_v*")] == [baseline.result["plan_id"]]
    assert not list(root.glob(".pending-*")) and not agent.store.conn.execute("SELECT * FROM publishing").fetchall()


def test_cli_onboarding_resume_and_export(tmp_path):
    source = tmp_path/"source"
    source.mkdir()
    prepare_project(source, "basin_short")
    db, reports = tmp_path/"cli", tmp_path/"export"

    def cli(*args):
        return subprocess.run([sys.executable, "-B", "scripts/agent_v5/cli_chat.py", "--mode", "offline",
                               "--db-dir", db, "--session", "cli-case", *args], cwd=ROOT, text=True,
                              capture_output=True, timeout=60, input="")

    preview = cli("--onboard", source/"basin_short.csv", "--project", "region")
    assert preview.returncode == 0 and "尚未导入" in preview.stdout and not (db/"projects/region").exists()
    result = cli("--onboard", source/"basin_short.csv", "--yes", "--project", "region", "--prompt", "你是什么模型？")
    assert result.returncode == 0, result.stderr
    assert "无工程回执" in result.stdout and "工程回执已核验" not in result.stdout and "offline / offline" in result.stdout
    solved = cli("--prompt", "预算42万元试排连片方案", "--profile", "standard", "--export-report", reports)
    assert solved.returncode == 0, solved.stderr
    assert "工程回执已核验" in solved.stdout and "plan_v1" in solved.stdout and "region" in solved.stdout
    assert (reports/"region/plan_v1/annual_report.md").is_file()
    assert len(list((reports/"region/plan_v1/ledgers").iterdir())) == 6
    assert (db/"checkpoints_v5.sqlite3").exists() and not (db/"interactive_llm_usage_v5.sqlite3").exists()


def test_launcher_reserved_ports_and_override(monkeypatch):
    app, run = Mock(), Mock()
    monkeypatch.setattr(launcher, "create_agent_v5_app", app)
    monkeypatch.setattr(launcher.uvicorn, "run", run)
    for port in ("8000", "8771", "8780"):
        with pytest.raises(SystemExit, match="2"):
            launcher.main(["--port", port])
    app.assert_not_called()
    launcher.main([])
    run.assert_called_once_with(app.return_value, host="127.0.0.1", port=8782)
    assert app.call_args.kwargs["default_profile"] == "pro" and app.call_args.kwargs["mode"] == "live"
    launcher.main(["--port", "8781", "--mode", "offline", "--no-trace"])
    assert run.call_args.kwargs["port"] == 8781 and app.call_args.kwargs["enable_tracing"] is False


def test_evaluation_modes_and_review_are_separate(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    batch = tmp_path/"batch"
    for mode in ("offline", "mock"):
        args = ["--mode", mode, "--scenarios", "D06,D13,H01,H02,H12", "--out", str(batch)]
        assert evaluation.main(args) == 0
        out = batch/mode
        logged = [json.loads(s) for s in (out/"runs.jsonl").read_text().splitlines()]
        assert len(logged) == 5 and {c["mode"] for c in logged} == {mode}
        rows = {(c["agent"], c["scenario_id"]): c for c in logged}
        assert rows["v5", "D06"]["turns"][1]["checks"]["leading_unit"]
        assert rows["v5", "D13"]["status"] == "pending_human_review"
        assert all(t["review_status"] == "pending_human_review" for t in rows["v5", "D13"]["turns"])
        denial = rows["v5", "H12"]
        assert denial["status"] == "pass"
        assert denial["turns"][1]["issues"] == ["invalid_parameters"]
        assert not denial["turns"][1]["verified"] and denial["turns"][1]["checks"]["rejection_reported"]
        if mode == "mock":
            assert denial["turns"][0]["issues"] == ["unavailable_tool"]
            assert not denial["turns"][0]["verified"] and denial["turns"][0]["checks"]["rejection_reported"]
            assert "field_dispatch" in rows["v5", "H12"]["turns"][0]["requests"][0]["proposed_tools"]
            assert rows["v5", "H02"]["turns"][0]["draft_rejections"]
        summary = json.loads((out/"comparison_summary.json").read_text())
        assert summary["real_calls"] == 0 and set(summary["agents"]) == {"v5"}
        for name, s in summary["agents"].items():
            assert s["scenarios"] == 5 and s["pending_human_review"] >= 1
            assert {"completion", "parameter_accuracy", "missed_tools", "unnecessary_tools",
                    "original_draft_accepted", "repaired_draft_accepted", "full_fallback"} <= s["rates"].keys()
            assert s["latency_ms"]["p95"] >= s["latency_ms"]["p50"] >= 0
            assert s["calls"] == s["mock_calls"] and bool(s["calls"]) == (mode == "mock")
            assert s["token_usage"]["total_tokens"] == (0 if mode == "offline" else None)
        with (out/"comparison_summary.csv").open(encoding="utf-8-sig") as fp:
            assert {r["agent"] for r in csv.DictReader(fp)} == {"v5"}
        assert "pending_human_review" in (out/"report.md").read_text()
        with pytest.raises(SystemExit, match="2"):
            evaluation.main(args)
    assert not (batch/evaluation.PROBE).exists()


def test_evaluation_gates_and_shared_live_cap_without_network(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    protected = tmp_path/"databases/agent_v4"
    protected.mkdir(parents=True)
    alias = tmp_path/"other"
    alias.symlink_to(protected, target_is_directory=True)
    batch = tmp_path/"batch"
    flags = ["--mode", "live-probe", "--split", "dev", "--scenarios", "D13", "--profile", "standard"]
    for opts in (flags, flags+["--out", str(batch)], flags+["--allow-live"], ["--mode", "mock", "--trace-langsmith"],
                 ["--max-calls", "51"], ["--max-calls", "0"], ["--split", "dev", "--out", str(protected/"bad")],
                 flags+["--allow-live", "--out", str(alias/"batch")], ["--split", "dev", "--scenarios", "H01"]):
        with pytest.raises(SystemExit, match="2"):
            evaluation.main(opts)
    assert not list(protected.iterdir()) and not batch.exists()
    monkeypatch.setenv("PK_LLM_API_KEY", "fixture")
    monkeypatch.setenv("PK_LLM_BASE_URL", "https://mock.invalid")
    requests = []

    def simulated(_, request):
        assert request.url.host == "mock.invalid"
        payload = json.loads(request.content)
        card = json.loads(payload["messages"][1]["content"])
        assert "expect" not in card and "review" not in card and payload["model"] == "deepseek-chat"
        requests.append(card["schema"]["title"])
        reply = {"actions": []} if "tools" in card else {"answer": "可以讨论路面养护。"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}],
                                       "usage": {"prompt_tokens": 7, "completion_tokens": 3}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", simulated)
    opts = flags+["--allow-live", "--out", str(batch), "--max-calls", "1"]
    assert evaluation.main(opts) == 0
    report = json.loads((batch/"live-probe/comparison_summary.json").read_text())
    assert (batch/evaluation.PROBE).is_file() and not (batch/"interactive_llm_usage_v5.sqlite3").exists()
    assert report["real_calls"] == report["max_calls"] == len(requests) == 1
    assert report["not_started"] == {"v5": []}
    assert report["agents"]["v5"]["incomplete_budget"] == 1
    assert report["agents"]["v5"]["token_usage"]["total_tokens"] == 10
    with pytest.raises(ValueError):
        evaluation.LiveProbeLedger(batch, 2)
    with pytest.raises(ValueError):
        llm_client_v5.LLMUsageLedgerV5(batch/evaluation.PROBE)
    with pytest.raises(SystemExit, match="2"):
        evaluation.main(opts)
    assert len(requests) == 1


def test_probe_reconciles_ledger_and_tagged_stub_traces(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("PK_LLM_API_KEY", "fixture")
    monkeypatch.setenv("PK_LLM_BASE_URL", "https://mock.invalid")
    remote = Mock()
    monkeypatch.setattr(evaluation.tracing_v5, "open_tracer", lambda: dict(ls_client=remote, project_name="mock"))

    def simulated(_, request):
        assert request.url.host == "mock.invalid"
        card = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert "runtime_capabilities" in card
        reply = dict(action_kind="direct_reply", route_kind="chat", direct_answer="可以讨论养护。")
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}],
                                        "usage": {"prompt_tokens": 8, "completion_tokens": 2}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", simulated)
    batch = tmp_path/"both"
    opts = ["--mode", "live-probe", "--allow-live", "--out", str(batch), "--split", "dev", "--scenarios", "D02",
            "--max-calls", "3", "--trace-langsmith", "--tags"]
    with pytest.raises(SystemExit, match="2"):
        evaluation.main(opts+["sk-secret"])
    assert not batch.exists()
    assert evaluation.main(opts+["smoke-test,local"]) == 0
    entries = [json.loads(row) for row in (batch/"live-probe/runs.jsonl").read_text().splitlines()]
    assert [(c["agent"], [r["seq"] for r in c["turns"][0]["requests"]]) for c in entries] == [
        ("v5", [1])]
    report = json.loads((batch/"live-probe/comparison_summary.json").read_text())
    assert report["real_calls"] == 1 and not any(report["not_started"].values())
    assert [s["token_usage"]["total_tokens"] for s in report["agents"].values()] == [10]
    roots = [c.kwargs for c in remote.update_run.call_args_list if c.kwargs["parent_run_id"] is None]
    assert [r["name"] for r in roots] == ["AgentV5.chat"]
    for root in roots:
        assert set(root["tags"]) == {"agent-v5", "live-probe", "smoke-test", "local"}
        assert not privacy_issues(SimpleNamespace(**root), ["除了 Pro", "可以讨论养护"])


def test_live_cap_on_final_turn_cannot_be_scored_as_local_success(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("PK_LLM_API_KEY", "fixture")
    monkeypatch.setenv("PK_LLM_BASE_URL", "https://mock.invalid")
    decision = dict(action_kind="execute_tools", route_kind="analysis", actions=[dict(tool=FACTS)])

    def simulated(_, request):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(decision)}}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", simulated)
    batch = tmp_path/"capped"
    assert evaluation.main(["--mode", "live-probe", "--allow-live", "--agents", "v5", "--max-calls", "1",
                            "--split", "dev", "--scenarios", "D07", "--out", str(batch)]) == 0
    case = json.loads((batch/"live-probe/runs.jsonl").read_text())
    assert case["status"] == case["turns"][0]["status"] == "incomplete_budget"
    assert len(case["turns"][0]["requests"]) == 1 and case["turns"][0]["source"] == "partial_results"
    assert case["turns"][0]["issues"] == ["budget_exhausted"]


def test_mock_transport_replans_from_the_actual_ranked_receipt(tmp_path):
    args = SimpleNamespace(mode="mock", profile="pro", trace_langsmith=False, tags=[])
    case = dict(project_id="road_kg_default", scenario_id="dependency", split="dev", group="dependency",
                matrix_rows=[4], turns=[dict(message="先预测广云未来五年衰减，再追溯衰减最快单元的六层工程事实",
                    expect=dict(tools=["query_archived_forecast", FACTS], checks=[]))])
    row = evaluation.run_case(case, args, tmp_path, None)["turns"][0]
    assert row["status"] == "pass" and row["tool_rounds"] == 2
    assert [call["proposed_tools"] for call in row["requests"][:2]] == [["query_archived_forecast"], [FACTS]]
    assert [r["tool"] for r in row["receipts"]] == ["query_archived_forecast", FACTS]


def test_mounted_forecasts_and_read_only_fallback(client, tmp_path, monkeypatch):
    from pavement_knowledge.agent_v5 import WORKSPACE

    root = PROJECTS+"/road_kg_default"
    strip = client.get(root+"/strip_map").raise_for_status().json()
    assert strip["execution_mode"] == "archived_query" and strip["plan_id"] == "archived"
    sid = strip["units"][0]["segment_id"]
    scope = dict(segment_id=sid, route_id=strip["route_id"])
    archived = client.get(root+"/forecast", params=scope).raise_for_status().json()
    assert len(archived["envelope"]) == 5 and archived["annual"][0]["segment_id"] == sid
    diagnostic = client.get(root+"/forecast_v3_2", params={"segment_id": sid}).raise_for_status().json()
    assert diagnostic["v3_2_available"] and len(diagnostic["natural_path"]) == 5
    live = client.get(root+"/forecast", params=scope | {"mode": "live_inference"}).raise_for_status().json()
    assert live["execution_mode"] == "live_inference" and not live["envelope"]
    assert live["annual"][0]["pci_standard_q50"] == pytest.approx(archived["annual"][0]["pci_standard_q50"], abs=1e-5)
    missing = tmp_path/"absent.pkl"
    monkeypatch.setitem(WORKSPACE, "forecast_bundle", missing)
    assert not client.get(API+"/health").json()["forecast_bundle_available"]
    assert client.get(root+"/forecast", params=scope | {"mode": "live"}).status_code == 422
    assert client.get(root+"/forecast", params=scope).status_code == 200 and not missing.exists()


def test_form_rejects_changed_project_even_before_first_chat(client, tmp_path):
    prepare_project(tmp_path, "basin_short")
    url = _session(client, "basin_short")
    meta = tmp_path/"projects/basin_short/metadata.json"
    meta.write_text(json.dumps(json.loads(meta.read_text()) | {"data_version": "new-release"}))
    assert client.get(url).status_code == 422
    assert client.post(url+"/solve", json={"budget_yuan": 420000}).status_code == 422
    assert client.post(url+"/chat", json={"message": "你好"}).status_code == 422
    assert not list(meta.parent.rglob("snapshot.json"))



def test_independent_mock_probes_do_not_require_a_synthesis_call(tmp_path):
    args = SimpleNamespace(mode="mock", profile="pro", trace_langsmith=False, tags=[])
    case = dict(project_id="road_kg_default", scenario_id="probe", split="dev", group="evidence",
                matrix_rows=[2], turns=[
                    dict(message="检索微表处的抗滑条款", mock={"draft": "不存在的引用 [E99]。"},
                         expect=dict(tools=["search_domain_knowledge"], checks=["draft"], reject=["unknown_receipt"])),
                    dict(message="查询工程事实", mock={"draft": "核查来源 [E1]。"},
                         expect=dict(tools=[FACTS], checks=["draft"], reject=[]))])
    result = evaluation.run_case(case, args, tmp_path, None)
    local, drafted = result["turns"]
    assert local["status"] == drafted["status"] == "pass"
    assert local["checks"]["verifier_probe"] and "unknown_receipt" in local["verifier_probe"]
    assert "draft" not in local["checks"] and [r["purpose"] for r in local["requests"]] == ["decide_turn"]
    assert drafted["checks"]["draft"] and drafted["checks"]["verifier_probe"]
    rates = evaluation.summarize([result])["rates"]
    assert rates["verifier_probe_accuracy"] == evaluation.suite_checks.ratio(2, 2)
    assert rates["mock_draft_accuracy"] == evaluation.suite_checks.ratio(1, 1)


def _workbench_js(probe):
    from pathlib import Path
    from shutil import which

    node = which("node") or "/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node"
    if not Path(node).is_file():
        pytest.skip("Node.js is needed for the workbench request test")
    script = ROOT/"app/agent_v5/app.js"
    subprocess.run([node, "--check", str(script)], check=True)
    source = script.read_text().split('importStep($("upload")', 1)[0]
    result = subprocess.run([node, "--input-type=module", "-"], input=source + probe,
                            cwd=script.parent, text=True, capture_output=True, check=True)
    return json.loads(result.stdout)


def test_slash_commands_follow_project_tasks_and_keep_ordinary_questions():
    result = _workbench_js("""
    planningEnabled = true;
    const region = {unit_count:20, years:[2024,2025], history_coverage:{consecutive_pairs:10},
                    input_coverage:{ranking:20,pricing:0}};
    const titles = (value, meta=region) => commandTasks(value, meta)?.map(row=>row[1]) ?? null;
    console.log(JSON.stringify([
      titles("/"), titles("／预测"), titles("/smaa"), titles("/自主决策"),
      titles("/预测", {...region, history_coverage:{}}), titles("/自主决策", {...region, project_id:ROAD}),
      titles("/", {unit_count:0}), titles("/无此任务"), titles("查 JTG/T 5142-01"), titles("2025/12 的路况"),
      commandTasks("/评价项目路况", region)[0][2]
    ]));
    """)
    assert result[0] == ["评价项目路况", "自主决策", "检查建库条件", "五年衰退预测", "结合地区资料分析",
                         "查阅养护规范", "五年项目库预览", "候选单元排序"]
    assert result[1:6] == [["五年衰退预测"], ["候选单元排序"], ["自主决策"], ["次年路况预测"], []]
    assert result[6:] == [["查阅养护规范", "讨论车辙成因", "准备项目资料"], [], None, None,
                          "评价一下全项目 2025 年的路况怎么样。"]


def test_workbench_renders_inspection_gaps_and_forecast_bands(client, tmp_path):
    prepare_project(tmp_path, "basin_pci")
    needs = client.get(PROJECTS + "/basin_pci/voi", params={"budget_yuan": 0}).raise_for_status().json()
    preview = client.get(PROJECTS + "/road_kg_default/forecast_v3_2", params={
        "segment_id": "G80_GUANGYUN_DOWN_B_83200_83300"}).raise_for_status().json()
    # Run both production renderers with actual HTTP responses and a text-only DOM.
    result = _workbench_js("const [needs,preview]=" + json.dumps([needs, preview]) + ";\n" + """
class Node {
  constructor(tag) { this.tag = tag; this.children = []; this.style = {setProperty(){}}; }
  append(...children) { this.children.push(...children); }
  setAttribute(name, value) { (this.attrs ??= {})[name] = value; }
}
globalThis.document = {createElement: tag => new Node(tag), createTextNode: String,
  createElementNS: (_, tag) => new Node(tag), getElementById: () => ({namespaceURI:"svg"})};
const text = node => typeof node === "string" ? node : node.children.map(text).join(" ");
const plot = trajectory(preview, true).children.at(-1).children;
console.log(JSON.stringify({orders:text(orders(needs)), bands:plot.filter(n=>n.tag==="polygon").length,
                           path:plot.find(n=>n.tag==="polyline").attrs.points}));
""")
    assert all(term in result["orders"] for term in ("8 个单元", "RQI、RDI、PBI、SRI", "费用待核", "未计入 L2"))
    assert result["bands"] == 2 and len(result["path"].split()) == len(preview["natural_path"]) + 1
    assert "NaN" not in result["path"]


def test_workbench_sends_receipt_scenario_to_both_forecasts_and_clears_treatment(client):
    from urllib.parse import parse_qs, urlsplit

    # Exercise the actual request serializer without mounting the DOM or using a network.
    js = _workbench_js("""
const urls = [];
globalThis.fetch = async url => { urls.push(url); return {ok:true, json:async()=>({})}; };
state = {meta:{project_id:ROAD}, scenario:"low", treatment:"old", year:2027, timing:"post_inspection"};
syncContext({receipts:[{result:{rapid_decay:[{scenario:"high",segment_id:"unit",route_id:"route"}]}}]});
await forecastViews(state);
console.log(JSON.stringify({state,urls}));
""")
    assert js["state"]["scenario"] == "high" and not {"treatment", "year", "timing"} & js["state"].keys()
    urls = [urlsplit(url) for url in js["urls"]]
    assert {u.path.split("/")[-1] for u in urls} == {"forecast", "forecast_v3_2"}
    assert all(parse_qs(u.query)["scenario"] == ["high"] and "treatment_id" not in u.query for u in urls)

    root = PROJECTS+"/road_kg_default"
    strip = client.get(root+"/strip_map").raise_for_status().json()
    scope = dict(segment_id=strip["units"][0]["segment_id"], scenario="high")
    result = client.get(root+"/forecast", params=scope).raise_for_status().json()
    assert {r["scenario"] for r in result["envelope"]} == {"high"}
    diagnostic = client.get(root+"/forecast_v3_2", params=scope).raise_for_status().json()
    assert diagnostic["scenario"] == "high" and not diagnostic.get("intervention")
    assert client.get(root+"/forecast", params={"scenario": "Scenario-Full"}).status_code == 422


def test_chinese_field_search_and_live_mapping_feedback():
    from pavement_knowledge.agent_v5.import_fields import field_options

    ui = _workbench_js("const optionsList = " + json.dumps(field_options()) + ";\n" + """
const match = word => optionsList.filter(opt=>fieldMatches(opt,word)).map(opt=>opt.key);
const rows = ["route_id","direction_code","start_m","end_m","pci_standard_t"]
  .map(key=>({key,col:key,label:optionsList.find(opt=>opt.key===key).label}));
const checked = mappingCheck(rows,"2025");
const duplicate = mappingCheck([...rows,{...rows[0],col:"重复列"}],"2025");
const years = mappingCheck(rows.map(r=>r.key==="pci_standard_t" ? {...r,year:"2024"} : r),"");
console.log(JSON.stringify({start:match("路段起点"), pci:match("ｐＣＩ"), alias:match("实际编码"),
  checked:checked.errors, generated:checked.fromLocation, missing:mappingCheck(rows,"").errors,
  repeated:[...duplicate.duplicates], warning:duplicate.errors, wide:years.errors, needsYear:years.needsYear}));
""")
    assert ui["start"] == ["start_m"] and "pci_standard_t" in ui["pci"] and ui["alias"] == ["route_id"]
    assert ui["checked"] == ui["wide"] == [] and ui["generated"] and not ui["needsYear"]
    assert "检测年份" in ui["missing"][0] and "只保留一列" in ui["warning"][0]
    assert ui["repeated"] == ["route_id", "重复列"]
