"""No production databases, live provider, workspace crossover or raw trace payloads."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from unittest.mock import Mock

import duckdb
import httpx
import pytest

from pavement_knowledge.agent_v5 import MOUNT
from pavement_knowledge.agent_v5.capability_gate import CapabilityViolationError
from pavement_knowledge.agent_v5.planning_inputs import ARCHIVE, FACTS, SCREEN, SEARCH, SOLVE
from pavement_knowledge.agent_v5 import CONFIG, EMPTY, ROAD, ROOT, WORKSPACE, tracing_v5
from pavement_knowledge.agent_v5.config_v5 import RuntimeCapabilities, local_db_path_v5
from pavement_knowledge.agent_v5.llm_client_v5 import (
    DeepSeekClientV5, LLMBudgetExceeded, LLMUsageLedgerV5, PrivacyError, _compact,
    compact_tool_contracts, sanitize_message,
)
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.state_v5 import SessionStoreV5
from scripts.agent_v5.evaluation_support import prepare_project, regional


def test_v4_and_frozen_paths_are_never_writable(tmp_path):
    old = ROOT/"databases/agent_v4"
    before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in old.rglob("*") if p.is_file()}
    (tmp_path/"alias").symlink_to(old, target_is_directory=True)
    for directory in (old, tmp_path/"alias", ROOT/"data", ROOT/"databases", tmp_path/"databases/agent_v4"):
        for ctor in (lambda d: LLMUsageLedgerV5(d/"other.sqlite3"), SessionStoreV5,
                     lambda d: AgentV5(db_dir=tmp_path, projects_root=d), lambda d: local_db_path_v5(d/"db")):
            with pytest.raises(ValueError):
                ctor(directory)
    with pytest.raises(ValueError):
        LLMUsageLedgerV5(ROOT/CONFIG["llm_usage"]["evaluation_database"])
    assert local_db_path_v5(WORKSPACE["checkpoints"]).parent == ROOT/"databases/agent_v5"
    assert not WORKSPACE["projects_root"].is_relative_to(old)
    assert before == {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in old.rglob("*") if p.is_file()}


def test_default_workspace_is_usable_without_touching_it(tmp_path):
    with closing(AgentV5(db_dir=tmp_path, projects_root=WORKSPACE["projects_root"])) as a:
        assert a.manager.projects_root == ROOT/"databases/agent_v5/projects"
        assert a.gate.manager.projects_root == a.manager.projects_root
        assert a.chat("查广云的工程事实", project_id=ROAD).receipts[0].project_id == ROAD
        assert a.client.ledger_path == tmp_path/"interactive_llm_usage_v5.sqlite3"
        assert not a.client.ledger_path.exists()
    assert DeepSeekClientV5().ledger_path == ROOT/CONFIG["llm_usage"]["database"]


def test_reservations_are_atomic_and_survive_restarts(tmp_path):
    path = tmp_path/"probe.sqlite3"
    usage = LLMUsageLedgerV5(path, max_calls=3)

    def reserve(idx):
        try:
            return usage.reserve("decide_turn", "model", "thread", idx)
        except LLMBudgetExceeded:
            return None

    with ThreadPoolExecutor(6) as pool:
        assert sorted(filter(None, pool.map(reserve, range(14)))) == [1, 2, 3]
    assert usage.complete(1, latency_ms=1, outcome="ok", usage={"prompt_tokens": 1, "completion_tokens": 2})["total_tokens"] == 3
    with pytest.raises(LLMBudgetExceeded):
        LLMUsageLedgerV5(path, 3).reserve("decide_turn", "model", "thread", 15)
    for cap in (0, -1, True, CONFIG["llm_usage"]["max_calls"] + 1):
        with pytest.raises(ValueError):
            LLMUsageLedgerV5(path, cap)


def test_profiles_and_empty_capability_filter(agent):
    assert RuntimeCapabilities().profiles == CONFIG["profiles"]
    for profile in CONFIG["profiles"]:
        assert DeepSeekClientV5(mode="live", profile=profile).profile == profile
    for bad in (dict(profile="made-up"), dict(mode="remote")):
        with pytest.raises(ValueError):
            DeepSeekClientV5(**bad)
    assert set(compact_tool_contracts(agent.registry, agent.manager.get_project(EMPTY))) == {SEARCH}
    with pytest.raises(CapabilityViolationError):
        agent.gate.validate("field_dispatch", {})
    with pytest.raises(CapabilityViolationError):
        agent.registry.execute(SOLVE, dict(project_id=EMPTY, budget_yuan=1))


@pytest.mark.parametrize(("project", "tier"), [("basin_short", "no_history"), ("basin_pci", "pci_only")])
def test_new_region_cannot_fall_through_to_mounted_network(agent, tmp_path, project, tier, monkeypatch):
    prepare_project(tmp_path, project)
    for key in MOUNT:
        monkeypatch.setitem(MOUNT, key, tmp_path/"missing"/key)
    monkeypatch.setattr(duckdb, "connect", lambda *a, **kw: pytest.fail("foreign project database read"))
    meta = agent.manager.get_project(project)
    assert ARCHIVE not in compact_tool_contracts(agent.registry, meta)
    sid = agent.create_session(project)
    for query in ("查工程事实", "预测路况", "做 L1 初筛并列出 VoI 补测"):
        t = agent.chat(query, session_id=sid)
        state = agent.get_session(sid)
        assert t.verification.ok and regional(agent, state, t.receipts, tier)
        if "预测" in query:
            rows = t.receipts[0].result["forecasts"]
            assert rows and all(r["ood_warning_level"] == "HIGH_UNSEEN_ROUTE_MODE" for r in rows)
            assert tier != "pci_only" or all(r["pqi"] is None for r in rows)
    assert "L1" in t.answer and "VoI" in t.answer
    if tier == "pci_only":
        assert t.receipts[0].result["partial_l1"] and len(t.receipts) == 1
    with pytest.raises(CapabilityViolationError):
        agent.registry.execute(ARCHIVE, {"project_id": project})


def test_project_and_version_isolation(agent, tmp_path):
    prepare_project(tmp_path, "basin_short")
    sid = agent.create_session("basin_short")
    t = agent.chat("查询单元 BS01 的工程事实", session_id=sid)
    assert t.receipts[0].params["segment_id"] == "BS01"
    with pytest.raises(ValueError):
        agent.chat("你好", session_id=sid, project_id=EMPTY)
    path = agent.manager.project_dir("basin_short")/"metadata.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"data_version": "other-release"}))
    with pytest.raises(ValueError):
        agent.chat("你好", session_id=sid)


@pytest.mark.parametrize("proposal", [
    {"tool": FACTS, "params": {"project_id": "another"}},
    {"tool": FACTS, "params": {"route_id": "UNREGISTERED"}},
    {"tool": FACTS, "params": {"projects_root": "/tmp/private"}},
    {"tool": FACTS, "params": {"sql": "DROP TABLE x"}},
    {"tool": SOLVE, "params": {"budget_yuan": 400000}},
    {"tool": "sign_off", "params": {}},
])
def test_bad_or_unauthorized_proposals_do_not_execute(mock_agent, proposal):
    a, requests = mock_agent(dict(action_kind="execute_tools", route_kind="analysis", actions=[proposal]))
    t = a.chat("讨论路面病害成因", project_id=ROAD)
    assert not t.tool_calls and not t.plan_events and a.get_session(t.session_id).budget_yuan is None
    assert t.execution_issues or t.proposal_vs_actual_diff
    assert len(requests) == 1


@pytest.mark.parametrize("raw", [
    "G80,K10+100,2024,98", "route_id,segment_id,pci\nAA,U1,87", "source_row: 48", "raw_text=private",
    "读 /Users/alice/notes.md", r"查看 C:\test\abc.txt", "file:///tmp/notes", "../data/private.txt",
    "<think>不要复述</think>问题", "规范原文：" + "严禁抄送" * 80, "sk-secret-key-0123456789",
    "私密内容 foo@example.com", "联系 13800138000", '{"route_id":"private","pci":90}',
])
def test_sensitive_input_never_reserved_or_replayed(mock_agent, raw):
    with pytest.raises(PrivacyError):
        sanitize_message(raw)
    a, requests = mock_agent(dict(action_kind="direct_reply", route_kind="chat", direct_answer="你好。"))
    blocked = a.chat(raw)
    assert not requests and not blocked.llm_usage and blocked.diagnostics
    assert raw not in a.get_session(blocked.session_id).memory.model_dump_json()
    a.chat("你好", session_id=blocked.session_id)
    assert len(requests) == 1 and raw not in json.dumps(requests, ensure_ascii=False)


def test_compact_projection_is_recursive_and_fails_closed():
    for data in ({"source_file": "secret"}, {"cards": [{"raw_text": "private"}]},
                 {"segment_id": "/tmp/a"}, {"path": ["secret"]}, {"v": "<think>secret</think>"}):
        with pytest.raises(PrivacyError):
            _compact(data)
    assert sanitize_message("JTG 5142-2019 微表处的适用条件？").startswith("JTG")


def test_tracing_parallel_tools_private_and_fault_isolated(mock_agent, monkeypatch):
    remote = Mock()
    monkeypatch.setattr(tracing_v5, "open_tracer", lambda **kw: dict(ls_client=remote, project_name="mock"))
    proposal = dict(action_kind="execute_tools", route_kind="analysis",
                    actions=[dict(tool=FACTS), dict(tool=SCREEN)])
    a, requests = mock_agent(proposal, {"answer": "PRIVATE-PROSE [E1] [E99]"},
                             enable_tracing=True, trace_tags=["mock-llm", "smoke-test"])
    t = a.chat("分析广云的养护需求", session_id="PRIVATE-SESSION", project_id=ROAD)
    assert t.verification.ok and len(requests) == 2
    runs = [c.kwargs for c in remote.update_run.call_args_list]
    root, = [r for r in runs if r["parent_run_id"] is None]
    tools = [r for r in runs if r["run_type"] == "tool"]
    execution, = [r for r in runs if r["name"] == "execute_tools"]
    assert {r["name"] for r in tools} == {FACTS, SCREEN}
    assert all(r["parent_run_id"] == execution["run_id"] for r in tools)
    assert all(r["trace_id"] == root["trace_id"] for r in runs)
    assert {"agent-v5", "smoke-test", "mock-llm"} <= set(root["tags"])
    for key in ("profile", "route_kind", "stop_reason", "stage_latencies_ms", "proposal_vs_actual_diff",
                "evidence_status", "draft_status", "draft_rejections", "repair_outcome", "repair_attempts", "final_source"):
        assert root["outputs"][key] == getattr(t, key)
    for secret in (t.message, t.session_id, ROAD, "PRIVATE-PROSE", "sk-test-secret", "G80_GUANGYUN", "E99"):
        assert secret not in str(remote.mock_calls)
    remote.update_run.side_effect = RuntimeError("private exception")
    assert a.chat("你是谁").verification.ok
    assert "private exception" not in str(remote.mock_calls)


def test_timeout_and_budget_stop_without_local_execution(mock_agent):
    def timeout(_):
        raise httpx.ReadTimeout("sensitive response")

    a, calls = mock_agent(timeout, max_calls=1)
    first = a.chat("查广云工程事实", project_id=ROAD)
    second = a.chat("介绍微表处的原理", session_id=first.session_id)
    assert not first.receipts and not first.verification.ok and first.final_source == "execution_failed"
    assert first.execution_issues[0].code == "timeout" and not first.tool_calls
    assert "sensitive response" not in first.model_dump_json()
    assert second.answer and not second.llm_usage and second.final_source == "execution_failed"
    assert second.execution_issues[0].code == "budget_exhausted" and not second.tool_calls
    assert len(calls) == 1 and a.client.ledger.calls == 1


def test_off_by_default_and_trace_startup_failure(tmp_path, monkeypatch):
    opening = Mock(side_effect=RuntimeError("sensitive startup cause"))
    monkeypatch.setattr(tracing_v5, "open_tracer", opening)
    with closing(AgentV5(db_dir=tmp_path, mode="live")) as off:
        assert off.chat("你是谁？").verification.ok and off.tracer is None
    opening.assert_not_called()
    with closing(AgentV5(db_dir=tmp_path, enable_tracing=True)) as on:
        assert on.chat("你是谁？").verification.ok and on.tracer is None
    opening.assert_called_once()


def test_cannot_leak_rejected_keys_or_freeform_telemetry(mock_agent, monkeypatch):
    remote = Mock()
    monkeypatch.setattr(tracing_v5, "open_tracer", lambda **kw: dict(ls_client=remote, project_name="mock"))
    decision = dict(action_kind="direct_reply", route_kind="PRIVATE-RAW", direct_answer="好的。")
    a, _ = mock_agent(decision, enable_tracing=True, trace_tags=["smoke-test", "/tmp/private", "sk-secret-123"])
    t = a.chat("你好")
    t.stop_reason = "/tmp/secret"
    t.repair_outcome = "private@example.invalid"
    t.evidence_status = "1215711"
    for value in ("/tmp", "sk-secret", "PRIVATE-RAW", "private@example.invalid", "1215711"):
        assert value not in str(remote.mock_calls) and value not in str(tracing_v5.turn_metrics(t))


def test_offline_profile_disables_even_explicit_live_transport(mock_agent):
    a, requests = mock_agent(profile="offline")
    t = a.chat("微表处的原理是什么？")
    assert t.profile == "offline" and t.answer and not requests and not t.llm_usage


def test_mixed_invalid_tool_batch_is_rejected_before_execution(mock_agent):
    proposal = dict(action_kind="execute_tools", route_kind="analysis", actions=[
        dict(tool=FACTS), dict(tool=SCREEN, params={"limit": "unbounded"})])
    a, _ = mock_agent(proposal)
    t = a.chat("分析广云的养护需求", project_id=ROAD)
    assert not t.tool_calls and not t.receipts and t.stop_reason == "invalid_parameters"
    assert not a.get_session(t.session_id).route_ids


def _import_rows(tmp_path, project, rows):
    from pavement_knowledge.agent_v5.data_onboarding import propose_schema_mapping
    from pavement_knowledge.agent_v5.workspace_v5 import confirm_and_ingest

    path = tmp_path/(project+".csv")
    rows.to_csv(path, index=False)
    return confirm_and_ingest(project, path, propose_schema_mapping(path).mapping, projects_root=tmp_path/"projects")


def test_mixed_project_capabilities_follow_route_and_preserve_voi(tmp_path, mock_agent):
    import pandas as pd
    from pavement_knowledge.agent_v5.planning_inputs import LCCA, SMAA, VOI

    prepare_project(tmp_path, "basin_short")
    full = pd.read_csv(tmp_path/"basin_short.csv").assign(route_id="R1")
    partial = full.assign(route_id="R2", segment_id=lambda d: "P"+d.segment_id, direction_code=None)
    _import_rows(tmp_path, "mixed", pd.concat([full, partial], ignore_index=True))
    select = lambda tool: dict(action_kind="execute_tools", route_kind="analysis", actions=[dict(tool=tool)])
    a, calls = mock_agent(select(SMAA), {"answer": "按候选池复核 [E1]。"},
                          select(VOI), {"answer": "按可用资料组包 [E1]。"})
    for route, question, expected in (("R1", "SMAA 排序", SMAA), ("R2", "VoI 补测", VOI)):
        t = a.chat(f"只做 {route} 的{question}", project_id="mixed")
        assert t.verification.ok and [r.tool_name for r in t.receipts] == [expected]
        assert t.receipts[0].params["route_ids"] == [route]
    first, second = calls[0][1], calls[2][1]
    assert {SCREEN, SMAA, LCCA, SOLVE, VOI} <= first["tools"].keys()
    assert "direction_code" not in first["project"]["missing_fields"]
    assert {SCREEN, VOI} <= second["tools"].keys() and not {SMAA, LCCA, SOLVE} & second["tools"].keys()
    assert "direction_code" in second["project"]["missing_fields"]
    with closing(AgentV5(db_dir=tmp_path)) as local:
        for route in ("R1", "R2"):
            turn = local.chat(f"只做 {route} 的 VoI 补测", project_id="mixed")
            assert turn.verification.ok and [r.tool_name for r in turn.receipts] == [VOI]
            assert turn.receipts[0].params["route_ids"] == [route]


def test_registered_generated_id_is_local_and_cannot_mask_a_path(tmp_path, mock_agent):
    import pandas as pd

    frame = pd.DataFrame([dict(route_id="R1", direction_code="UP", lane_code="A", start_m=100, end_m=200,
                               as_of_year=2025, pci_standard_t=88.)])
    _import_rows(tmp_path, "generated", frame)
    segment = "R1/UP/A/100.0/200.0"
    message = f"只查单元 {segment} 的工程事实。"
    with closing(AgentV5(db_dir=tmp_path)) as local:
        t = local.chat(message, project_id="generated")
        assert t.verification.ok and t.stop_reason != "privacy_blocked"
        assert t.receipts[0].result["units"][0]["segment_id"] == segment
    with pytest.raises(PrivacyError):
        sanitize_message(message)
    a, calls = mock_agent(dict(action_kind="execute_tools", route_kind="analysis", actions=[dict(tool=FACTS)]),
                          {"answer": "按检测年份核查 [E1]。"})
    t = a.chat(message, project_id="generated")
    assert t.verification.ok and t.receipts[0].params["segment_id"] == segment
    assert segment not in json.dumps(calls) and segment not in a.get_session(t.session_id).memory.model_dump_json()
    count = len(calls)
    for path in ("/tmp/"+segment, segment+"/private", "R1/UP/A/200.0/300.0", segment+" /Users/me/notes",
                 "../"+segment, "R1/UP/A/100.0/200.0.txt"):
        blocked = a.chat("查工程事实 "+path, project_id="generated")
        assert blocked.stop_reason == "privacy_blocked" and not blocked.tool_calls and len(calls) == count


def test_partial_route_voi_and_active_plan_have_independent_scopes(tmp_path, mock_agent):
    import pandas as pd
    from pavement_knowledge.agent_v5.planning_inputs import VOI

    prepare_project(tmp_path, "basin_short")
    full = pd.read_csv(tmp_path/"basin_short.csv").assign(route_id="R1")
    partial = full.assign(route_id="R2", segment_id=lambda d: "P"+d.segment_id)
    partial.loc[0, "highway_grade"] = None
    _import_rows(tmp_path, "mixed", pd.concat([full, partial], ignore_index=True))
    sid = "mixed-reads"
    with closing(AgentV5(db_dir=tmp_path)) as local:
        local.create_session("mixed", sid)
        local.solve_portfolio("mixed", {"route_ids": ["R1"], "budget_yuan": 420000}, session_id=sid)
        t = local.chat("对 R2 做 L1 初筛和 VoI 补测", session_id=sid)
        screen, testing = t.receipts
        assert screen.result["partial_l1"] and testing.tool_name == VOI and t.verification.ok
        # Keep the requested scope intact. Only package selection drops the incomplete row.
        assert testing.params["route_ids"] == ["R2"] and testing.params["segment_ids"] is None
        assert testing.result["omitted_units"] == 1 and t.diagnostics
        assert {o["segment_id"] for o in testing.result["workorders"]} <= set(partial.segment_id[1:])

    def propose(card):
        assert card["engineering_state"]["constraints"]["route_ids"] == ["R1"]
        assert card["query_scope"]["route_ids"] == ["R2"]
        assert {SOLVE, VOI, SCREEN} <= card["tools"].keys()
        return dict(action_kind="execute_tools", route_kind="portfolio", actions=[dict(tool=SOLVE)])

    a, _ = mock_agent(propose, {"answer": "沿用方案范围复核预算 [E1]。"})
    t = a.chat("只把预算降到38万元，其他条件不变", session_id=sid)
    assert t.verification.ok and t.plan_events
    assert t.receipts[0].params["route_ids"] == ["R1"] and t.receipts[0].params["budget_yuan"] == 380000
