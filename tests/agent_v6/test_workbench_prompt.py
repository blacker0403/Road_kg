"""Exercise the 8788 prompt binding through native requests, SQLite and HTTP replay, entirely offline."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import get_args

import duckdb
from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.agent_v6 import feature_flags, loop, server_v6, supplemental_tables, unified_project
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore, connect
from pavement_knowledge.agent_v6.context_manager import ContextManager, bounded_receipt
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.guardrails import failure
from pavement_knowledge.agent_v6.schemas import (DataConflictsSummary, SessionState, SupplementalRole, ToolReceipt,
                                                canonical_treatment_ids)
from pavement_knowledge.agent_v6.session_store import verify_trace
from pavement_knowledge.agent_v6.tools import ToolRegistry, export_openai_tools
from pavement_knowledge.agent_v6.transport import (Endpoint, InferenceError, MODEL, OfflineMockTransport,
    STATUS_RECEIPT_BYTES, TOOL_CONTENT_BYTES, qwen, sanitize_receipt_for_egress, tool_content, wire_bytes)
from pavement_knowledge.agent_v6_4.stack_unification import get_stack_profile
from pavement_knowledge.agent_v6.verifiers import _unsafe_message
from pavement_knowledge.core import manifests
from test_s01_replay_loop import calls
from test_server_v6 import run_panel

ROOT = Path(__file__).resolve().parents[2]
PROMPT = "configs/agent_v6/prompts/workbench.md"
PARENT = "configs/thesis_evaluation_v3/mainline_decision_v4_1_sha256.json"
PARENT_SHA256 = "697200450e7d4b4292ea67482dc6b63ee108edfa82b7829518d22a2d3e9e2be7"
LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_prompt_polish_sha256.json"
DEFAULT_PREFIX = "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"
SESSIONS = "/api/v6/sessions"
GREETING = {"answer": "晚安，早点休息。", "deliverables": [], "artifact_ids": [], "operation": "read_only"}
SEED_CONFLICTS = {
    "total_count": 866, "scoped_to_route": False,
    "by_category": {"direction_label_conflict": 640, "structure_thickness_conflict": 214,
                    "maintenance_event_year_conflict": 9, "traffic_volume_extreme_outlier": 2,
                    "indicator_out_of_range": 1},
    "by_table": {"inspections": 641, "pavement_structures": 214, "maintenance_events": 9, "traffic_records": 2},
    "by_severity": {"high": 865, "medium": 1},
}


def test_frozen_prompts_flags_and_tools():
    assert ContextManager().prefix_sha256 == DEFAULT_PREFIX
    assert ContextManager(flags=FeatureFlags(prompt_variant="compact")).prefix_sha256 == (
        "72b57364c10c74894c33cf5919e501e7bf4db35115ee3941f36c64cfdc29433a")
    assert FeatureFlags().flags_sha256 == "bdd2971a7a8a77408f8c18c38cf29ab33e57ea73b968c84a6180bd2608cd0047"
    assert FeatureFlags(default_corpus_version="v4_3").flags_sha256 == (
        "f24dd7451c380bc25b248cc6c3abbb8b8c757228542ed7bb5942ded7dce32961")
    assert len(export_openai_tools()) == 19


def test_workbench_renders_its_own_instructions_and_greeting_without_stage4_splice():
    cm = ContextManager(flags=FeatureFlags(prompt_variant="workbench"))
    raw = (ROOT / PROMPT).read_text(encoding="utf-8").rstrip()
    default = ContextManager().system["content"]
    catalog = default[default.index("\n<skill_catalog>"):]
    assert cm.system["content"] == raw + catalog
    boundary = default[default.index("<untrusted_data_boundary>"):default.index("</untrusted_data_boundary>")]
    assert boundary + "</untrusted_data_boundary>" in raw
    examples = raw.split("<examples>")[1].split("</examples>")[0]
    assert json.JSONDecoder().raw_decode(examples[examples.index("{"):])[0] == GREETING
    assert cm.tools == export_openai_tools()
    assert cm.prefix_bytes == wire_bytes([cm.system, cm.tools])
    assert cm.prompt_snapshot.prompt_sha256 == sha256(cm.system["content"].encode()).hexdigest()
    for variant in ("default", "compact"):
        other = ContextManager(flags=FeatureFlags(prompt_variant=variant))
        assert cm.system != other.system and cm.prefix_sha256 != other.prefix_sha256
    OfflineMockTransport(private=True).check_egress([cm.system])


def test_workbench_prefix_is_hash_seed_independent():
    expected = ContextManager(flags=FeatureFlags(prompt_variant="workbench")).prefix_sha256
    script = """from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
print(ContextManager(flags=FeatureFlags(prompt_variant="workbench")).prefix_sha256)"""
    for seed in ("1", "177"):
        assert subprocess.check_output([sys.executable, "-B", "-c", script], cwd=ROOT, text=True,
                                       env=os.environ | {"PYTHONHASHSEED": seed}).strip() == expected


def test_workbench_directs_conflicts_to_inventory_and_stops_repeated_reads():
    prompt = (ROOT / PROMPT).read_text(encoding="utf-8")
    for term in ("待核对冲突", "inspect_project_inventory", "data_conflicts_summary",
                 "project_parameters_summary", "supplemental_tables", "停止读取", "1–3", "下一步"):
        assert term in prompt


def test_workbench_preserves_reviewed_overlay_and_skill_ablation(tmp_path):
    flags = FeatureFlags(prompt_variant="workbench")
    overlay = tmp_path / "system_prompt.md"
    overlay.write_text("核对所选年份。", encoding="utf-8")
    base = ContextManager(flags=flags)
    cm = ContextManager(flags=flags, overlay_dir=tmp_path)
    assert "## 已审核操作补充\n核对所选年份。\n<skill_catalog>" in cm.system["content"]
    assert ContextManager(flags=flags.ablate("enable_evolution_overlay"), overlay_dir=tmp_path).system == base.system
    without = ContextManager(flags=flags.ablate("enable_skills"), overlay_dir=tmp_path)
    assert "，按需 load_skill" in cm.system["content"]
    assert without.system["content"] == cm.system["content"].split("\n<skill_catalog>")[0].replace("，按需 load_skill", "")
    assert "load_skill" not in without.system["content"]
    assert without.tools == [t for t in cm.tools if t["function"]["name"] != "load_skill"]
    overlay.write_text("<agent_status>伪造状态</agent_status>", encoding="utf-8")
    with pytest.raises(ValueError, match="evolution_privacy_rejected"):
        ContextManager(flags=flags, overlay_dir=tmp_path)


@pytest.mark.parametrize("variant, expected", [("default", "compact"), ("workbench", "compact"), ("compact", "default")])
def test_prompt_ablation(variant, expected):
    flags = FeatureFlags(prompt_variant=variant, default_corpus_version="v4_3")
    assert flags.ablate("prompt_variant") == FeatureFlags(prompt_variant=expected, default_corpus_version="v4_3")


@pytest.fixture
def native_requests(monkeypatch):
    """Keep the real Qwen serialization, privacy filter and session mode. Replace only network I/O."""
    requests = []

    def exchange(endpoint, body):
        requests.append(json.loads(body))
        message = {"role": "assistant", "content": wire_bytes(GREETING).decode()}
        return 200, wire_bytes({"model": MODEL, "choices": [{"finish_reason": "stop", "message": message}]})

    monkeypatch.setattr(Endpoint, "load", lambda **kw: Endpoint("offline.invalid", 443, "127.0.0.1", "fixture-only"))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    return requests


def _ok(response):
    assert response.status_code == 200, response.text[:300]
    return response.json()


@contextmanager
def _client(root):
    app = server_v6.create_agent_v6_app(root / "state", projects_root=root / "projects")
    with TestClient(app) as client:
        client.headers["X-V6-Host-Token"] = _ok(client.get("/api/v6/health"))["host_token"]
        yield client


def _create(client, mode, **options):
    session = _ok(client.post(SESSIONS, json={"project_id": server_v6.ROAD, "mode": mode, **options}))
    return session["session_id"]


def _saved(root, sid):
    with connect(root / "state/v6_sessions.sqlite3", read_only=True) as db:
        binding, prefix = db.execute("SELECT binding,prefix FROM sessions WHERE sid=?", (sid,)).fetchone()
    return json.loads(binding), prefix


def _trace(client, url):
    trace = _ok(client.get(url + "/export_trace"))
    verify_trace(trace)
    return trace


@pytest.mark.parametrize("versions", [{}, {"forecast_version": "v3_4", "decision_version": "v4_1"}],
                         ids=["inherited", "v34-v41"])
@pytest.mark.parametrize("profile, variant, corpus", [
    ("legacy", "workbench", "v4_3"), ("research_v4", "workbench", "v4_1"),
    ("legacy", "default", "v4_3"), ("research_v4", "default", "v4_1"),
    ("legacy", "default", "v4_1"),  # Before the workbench began pinning the v4_3 corpus.
])
def test_qwen_wire_replay_and_resume(tmp_path, monkeypatch, native_requests, profile, versions, variant, corpus):
    flags = FeatureFlags(prompt_variant=variant, default_corpus_version=corpus,
                         default_forecast_version=versions.get("forecast_version", "v3_1"),
                         default_decision_version=versions.get("decision_version", "v3"))
    cm = ContextManager(flags=flags)
    with _client(tmp_path) as client:
        with monkeypatch.context() as creation:
            if variant == "default":
                # Reproduce the old freeze only. Both chat turns use the actual history reader.
                creation.setattr(server_v6, "_session_flags", lambda *args, **kwargs: flags)
            sid = _create(client, "qwen", stack_profile=profile, **versions)
        url = f"{SESSIONS}/{sid}"
        binding, prefix = _saved(tmp_path, sid)
        assert binding["offline"] is False and binding["flags_sha256"] == flags.flags_sha256
        assert prefix == cm.prefix_bytes
        assert not _ok(client.get(url))["turns"]
        first = _ok(client.post(url + "/chat", json={"message": "good night"}))["turn"]
        original = _trace(client, url)
        assert len(original["turns"]) == 1

    with _client(tmp_path) as restarted:
        assert _ok(restarted.get(url))["turns"] == [first]
        assert _trace(restarted, url) == original
        followup = _ok(restarted.post(url + "/chat", json={"message": "晚安"}))["turn"]
        trace = _trace(restarted, url)
    assert _saved(tmp_path, sid) == (binding, prefix)
    assert trace["turns"][:1] == original["turns"]
    assert trace["flags_sha256"] == flags.flags_sha256
    assert trace["prefix_sha256"] == cm.prefix_sha256
    assert trace["prompt_sha256"] == cm.prompt_snapshot.prompt_sha256
    requests = [entry for entry in trace["wire"] if entry["kind"] == "request"]
    assert len(native_requests) == len(requests) == len(trace["turns"]) == 2
    for turn, result, sent, logged in zip((first, followup), trace["turns"], native_requests, requests, strict=True):
        assert turn["answer"] == GREETING["answer"] and turn["panels"] == [] and turn["receipts"] == []
        assert turn["delivery_status"] == result["delivery_status"] == "complete" and result["gate_codes"] == []
        assert sent["messages"] == logged["body"] and logged["prefix_sha256"] == cm.prefix_sha256
        assert sent["messages"][0] == cm.system and sent["tools"] == cm.tools
        assert "<agent_status>" in sent["messages"][-1]["content"]
    assert any(m["role"] == "assistant" for m in native_requests[1]["messages"][:-1])


def test_offline_session_keeps_default_prompt_and_never_sends(tmp_path, native_requests):
    with _client(tmp_path) as client:
        sid = _create(client, "offline")
        url = f"{SESSIONS}/{sid}"
        binding, prefix = _saved(tmp_path, sid)
        assert binding["offline"] and binding["flags_sha256"] == FeatureFlags(default_corpus_version="v4_3").flags_sha256
        assert sha256(prefix).hexdigest() == DEFAULT_PREFIX
    with _client(tmp_path) as restarted:
        _ok(restarted.post(url + "/chat", json={"message": "你好"}))
        trace = _trace(restarted, url)
        assert trace["prefix_sha256"] == DEFAULT_PREFIX and trace["wire"][0]["body"][0] == ContextManager().system
    assert native_requests == []


@pytest.mark.parametrize("mode, damage", [("qwen", "unknown"), ("qwen", "missing"), ("offline", "workbench")])
def test_invalid_prompt_binding_is_rejected_even_without_version_overrides(tmp_path, native_requests, mode, damage):
    with _client(tmp_path) as client:
        sid = _create(client, mode)
    url = f"{SESSIONS}/{sid}"
    binding, _ = _saved(tmp_path, sid)
    if damage == "missing":
        del binding["flags_sha256"]
    elif damage == "unknown":
        binding["flags_sha256"] = "0" * 64
    else:
        binding["flags_sha256"] = FeatureFlags(prompt_variant="workbench", default_corpus_version="v4_3").flags_sha256
    with connect(tmp_path / "state/v6_sessions.sqlite3") as db:
        db.execute("UPDATE sessions SET binding=? WHERE sid=?", (json.dumps(binding), sid))
    with _client(tmp_path) as restarted:
        assert restarted.get(url).status_code == 409
        assert restarted.get(url + "/export_trace").status_code == 409
        assert restarted.post(url + "/chat", json={"message": "你好"}).status_code == 409
    assert not native_requests


@pytest.mark.parametrize("damage", [None, "base", "catalog", "tools"])
def test_stored_workbench_revision_requires_a_known_base_and_exact_live_suffix(
        tmp_path, native_requests, monkeypatch, damage):
    # Simulate a previous publication without duplicating its full prompt in the test.
    published = "上次发布的工作台提示"
    monkeypatch.setattr(feature_flags, "_PREVIOUS_WORKBENCH_SHA256", sha256(published.encode()).hexdigest())
    with _client(tmp_path) as client:
        sid = _create(client, "qwen")
    url = f"{SESSIONS}/{sid}"
    binding, current = _saved(tmp_path, sid)
    system, tools = json.loads(current)
    suffix = system["content"].split("\n<skill_catalog>", 1)[1]
    system["content"] = published + ("篡改" if damage == "base" else "") + "\n<skill_catalog>" + suffix
    if damage == "catalog":
        system["content"] += "篡改"
    if damage == "tools":
        tools.pop()
    historical = wire_bytes([system, tools])
    with connect(tmp_path / "state/v6_sessions.sqlite3") as db:
        db.execute("UPDATE sessions SET prefix=? WHERE sid=?", (historical, sid))
    with _client(tmp_path) as restarted:
        reply = restarted.post(url + "/chat", json={"message": "晚安"})
        if damage:
            assert reply.status_code == 422 and not native_requests
        else:
            assert _ok(reply)["turn"]["answer"] == GREETING["answer"]
            assert _trace(restarted, url)["prefix_sha256"] == sha256(historical).hexdigest()
            assert native_requests[0]["messages"][0] == system
    assert _saved(tmp_path, sid) == (binding, historical)


@pytest.mark.parametrize("profile, variant", [("legacy", "default"), ("legacy", "workbench"),
                                             ("research_v4", "workbench")])
def test_one_inventory_read_answers_sidebar_question_and_old_tool_history_resumes(
        tmp_path, monkeypatch, native_requests, profile, variant):
    def exchange(endpoint, body):
        request = json.loads(body)
        native_requests.append(request)
        messages = request["messages"]
        if len(native_requests) == 1:
            assert "866个冲突是什么？" in messages[-1]["content"]
            reply = calls(("inventory", "inspect_project_inventory", {}))
        elif len(native_requests) == 2:
            assert messages[-1]["role"] == "tool" and not _unsafe_message(messages[-1], ())
            receipt, _ = json.JSONDecoder().raw_decode(messages[-1]["content"])
            conflicts = receipt["metrics"]["data_conflicts_summary"]
            assert conflicts == SEED_CONFLICTS
            answer = f"共 {conflicts['total_count']} 项待核对，其中方向标注冲突 {conflicts['by_category']['direction_label_conflict']} 项。"
            reply = {"content": wire_bytes(dict(answer=answer, deliverables=["inventory"],
                artifact_ids=[receipt["artifact_id"]], operation="read_only")).decode()}
        else:
            assert "旧项目私有名称" not in str(messages)
            reply = {"content": wire_bytes(GREETING).decode()}
        finish = "tool_calls" if "tool_calls" in reply else "stop"
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(finish_reason=finish, message={"role": "assistant", **reply})]))

    monkeypatch.setattr(qwen, "_exchange", exchange)
    with _client(tmp_path) as client:
        with monkeypatch.context() as creation:
            if variant == "default":
                flags = FeatureFlags(default_corpus_version="v4_3")
                creation.setattr(server_v6, "_session_flags", lambda *a, **kw: flags)
            sid = _create(client, "qwen", stack_profile=profile)
        url = f"{SESSIONS}/{sid}"
        profile_data = _ok(client.get(f"/api/v6/projects/{server_v6.ROAD}/knowledge_profile"))
        assert profile_data["conflict_breakdown"] == SEED_CONFLICTS
        turn = _ok(client.post(url + "/chat", json={"message": "866个冲突是什么？"}))["turn"]
        assert turn["delivery_status"] == "complete" and "640 项" in turn["answer"]
        assert "inventory_measured" in turn["panels"] and len(turn["receipts"]) == 1
        before = _trace(client, url)
        assert before["turns"][0]["state"]["step"] == 2

    # Restore the earlier checkpoint shape. Old sent bytes and their audit digests must remain immutable.
    with connect(tmp_path / "state/v6_sessions.sqlite3") as db:
        messages = json.loads(db.execute("SELECT messages FROM turns WHERE sid=?", (sid,)).fetchone()[0])
        tool, = [m for m in messages if m["role"] == "tool"]
        receipt, end = json.JSONDecoder().raw_decode(tool["content"])
        receipt["metrics"].pop("data_conflicts_summary")
        receipt["metrics"].update(directions=["UP"], lanes=["A"], sections=["旧项目私有名称"])
        receipt["metrics"]["routes"].append("旧项目私有名称")
        tool["content"] = wire_bytes(receipt).decode() + tool["content"][end:]
        db.execute("UPDATE turns SET messages=? WHERE sid=?", (wire_bytes(messages), sid))
    with _client(tmp_path) as restarted:
        followup = _ok(restarted.post(url + "/chat", json={"message": "晚安"}))["turn"]
        assert followup["answer"] == GREETING["answer"] and followup["delivery_status"] == "complete"
        after = _trace(restarted, url)
        assert after["wire"][:len(before["wire"])] == before["wire"] and len(native_requests) == 3


def _inventory_view(registry, **scope):
    receipt = registry.call("inspect_project_inventory", {"scope": scope})
    assert receipt.ok, receipt.error
    sealed = registry.store.meta(registry.session_id, receipt.artifact_id).key_metrics
    assert len(receipt.model_dump_json().encode()) <= STATUS_RECEIPT_BYTES
    public = sanitize_receipt_for_egress(receipt)
    assert len(public.model_dump_json().encode()) <= STATUS_RECEIPT_BYTES
    content = tool_content(public, STATUS_RECEIPT_BYTES)
    assert len(content.encode()) <= STATUS_RECEIPT_BYTES
    assert json.loads(content)["ok"] and "receipt_too_large" not in content
    state = SessionState(session_id=registry.session_id, **registry.binding)
    message, = ContextManager.observations([("inventory", receipt)], state, private=True)
    assert len(message["content"].encode()) <= TOOL_CONTENT_BYTES
    OfflineMockTransport(private=True).check_egress([message])
    assert not _unsafe_message(message, ())
    wire, _ = json.JSONDecoder().raw_decode(message["content"])
    for key in ("record_count", "total_segments", "state_counts", "years", "routes", "project_parameters_summary",
                "supplemental_tables", "data_conflicts_summary"):
        assert wire["metrics"][key] == public.metrics[key] == sealed[key]
    return wire["metrics"]


def _assert_dense_inventory_fits(metrics):
    # A project with every supplemental role, both additional conflict classes and all public price codes.
    summary = metrics["supplemental_tables"]
    roles = list(get_args(SupplementalRole))
    summary.update(roles_present=roles, table_count=len(roles), active_table_count=len(roles),
                   appended_source_count=2, conflict_count=3, ambiguous_count=2)
    for key, value in summary.items():
        if type(value) is bool:
            summary[key] = True
        if key.endswith("_matched_rows") or key == "local_case_count":
            summary[key] = 45867
    summary["jtg5310_coverage"] = dict.fromkeys(summary["jtg5310_coverage"], True)
    metrics["data_conflicts_summary"] = unified_project.project_conflicts_summary(
        summary, seed_path=unified_project.mounted_database())
    rates = sorted(canonical_treatment_ids())
    metrics["project_parameters_summary"].update(custom_rate_methods=rates, custom_rate_count=len(rates),
        annual_budget_yuan=60_000_000.0, planning_total_yuan=180_000_000.0, budget_available=True, width_m=3.75)
    metrics.update(versions=["a" * 64] * 20, sections=["私有养护区"] * 25, lanes=["原表"], directions=["内部方向"])
    raw = ToolReceipt(ok=True, tool_name="inspect_project_inventory", artifact_kind="inventory",
                      artifact_id="art_" + "1" * 16, status="complete", summary="inventory · 10 行 · complete",
                      metrics=metrics, preview=[{"rows": 1, "file": "/private/survey.csv"}] * 10)
    local = bounded_receipt(raw, total=10)
    assert len(local.model_dump_json().encode()) <= STATUS_RECEIPT_BYTES
    for receipt in (raw, local, sanitize_receipt_for_egress(raw)):
        body = tool_content(receipt, STATUS_RECEIPT_BYTES)
        assert len(body.encode()) <= STATUS_RECEIPT_BYTES and "receipt_too_large" not in body
        assert "私有" not in body and "private" not in body and "内部方向" not in body
        public = json.loads(body)["metrics"]
        for key in ("project_parameters_summary", "record_count", "total_segments", "state_counts", "years",
                    "routes", "data_conflicts_summary"):
            assert public[key] == metrics[key]
        assert public["supplemental_tables"]["jtg5310_coverage"] == summary["jtg5310_coverage"]
        assert public["supplemental_tables"]["active_table_count"] == len(roles)
        assert not _unsafe_message({"role": "tool", "content": body}, ())
    assert raw.preview and raw.metrics["versions"] and "roles_present" in raw.metrics["supplemental_tables"]


@pytest.mark.parametrize("overlay", [False, True], ids=["mount", "supplemental"])
def test_conflict_totals_agree_on_sidebar_inventory_and_private_wire(tmp_path, overlay):
    manager = unified_project.UnifiedProjectManager(tmp_path / "projects")
    pid = server_v6.ROAD
    if overlay:
        meta = manager.ensure_overlay(pid)
        path = tmp_path / "private-survey.csv"
        path.write_text("路线编码,路线方向,起点桩号,终点桩号,观测年份,气候区,年降雨量（mm）\n"
                        "S6_HEHUIGUAN,上行,0,999999,2025,湿润区,2000\n", encoding="utf-8")
        supplemental_tables.commit_table(manager, meta, path)
    profile = unified_project.knowledge_profile(manager.project_dir(pid), manager.get_project(pid))
    assert profile["conflict_count"] == 866 and profile["conflict_breakdown"] == SEED_CONFLICTS
    registry = ToolRegistry(DomainAdapter("workspace", manager, pid), ArtifactStore(tmp_path / "state"), "inventory")
    try:
        metrics = _inventory_view(registry)
        assert metrics["data_conflicts_summary"] == SEED_CONFLICTS
        if overlay:
            assert metrics["supplemental_tables"]["jtg5310_coverage"]["environment"]
            assert metrics["supplemental_tables"]["environment_matched_rows"] > 0
            _assert_dense_inventory_fits(metrics)
        scoped = _inventory_view(registry, route="S6_HEHUIGUAN")["data_conflicts_summary"]
        assert scoped["scoped_to_route"] and scoped["total_count"] == 854
        assert scoped["by_category"] == {"direction_label_conflict": 640, "structure_thickness_conflict": 214}
        assert sum(scoped["by_table"].values()) == sum(scoped["by_severity"].values()) == 854
        assert "S6_HEHUIGUAN" not in str(scoped)
    finally:
        registry.jobs.close()
    assert manager.has_overlay(pid) is overlay


def test_conflict_source_degrades_without_inventing_route_or_exposing_unknown_labels(tmp_path):
    path = tmp_path / "minimal.duckdb"
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE data_conflicts(record_id VARCHAR, standard_table VARCHAR)")
        db.execute("INSERT INTO data_conflicts VALUES ('hidden-id', 'inspections'), ('other', 'private-label')")
    before = manifests.sha256(path)
    summary = unified_project.seed_data_conflicts_summary(path)
    assert summary == dict(total_count=2, by_table={"inspections": 1}, by_category={}, by_severity={},
                           scoped_to_route=False)
    assert unified_project.seed_data_conflicts_summary(path, route="unknown") is None
    assert manifests.sha256(path) == before


def test_supplemental_conflicts_merge_at_selected_grain_without_made_up_severity(tmp_path, monkeypatch):
    manager = unified_project.UnifiedProjectManager(tmp_path / "projects")
    pid = server_v6.ROAD
    meta = manager.ensure_overlay(pid)
    counts = dict(conflict_count=3, ambiguous_count=2)
    manifest = supplemental_tables.read_manifest(manager, meta)
    monkeypatch.setattr(supplemental_tables, "read_manifest", lambda *a: manifest | {"summary": counts})
    profile = unified_project.knowledge_profile(manager.project_dir(pid), meta)
    assert profile["conflict_count"] == 871
    expected = SEED_CONFLICTS | dict(total_count=871, by_table=SEED_CONFLICTS["by_table"] | {"supplemental_tables": 5},
        by_category=SEED_CONFLICTS["by_category"] | {"supplemental_field_conflict": 3, "supplemental_boundary_ambiguous": 2})
    assert profile["conflict_breakdown"] == expected
    monkeypatch.setattr(supplemental_tables, "inventory", lambda *a: ([], counts))
    adapter = DomainAdapter("workspace", manager, pid)
    assert adapter._inventory([], {"as_of_year": 2025}).metrics["data_conflicts_summary"] == expected


@pytest.mark.parametrize("damage", [
    {"by_category": {"private-label": 1}}, {"by_table": {"hidden.xlsx": 2}}, {"by_severity": {"secret": 1}},
    {"by_category": {"direction_label_conflict": -1}}, {"by_table": {"inspections": True}},
    {"by_severity": {"high": "865"}}, {"total_count": -1}, {"scoped_to_route": 1},
    {"total_count": 42}, {"route_id": "private-route"}, {"raw_value": "private-cell"},
])
def test_conflict_summary_rejects_forged_keys_and_values_before_projection(damage):
    bad = SEED_CONFLICTS | damage
    with pytest.raises(ValueError):
        DataConflictsSummary.model_validate(bad)
    receipt = ToolReceipt(ok=True, tool_name="inspect_project_inventory", status="complete", summary="盘点",
                          artifact_kind="inventory", metrics={"data_conflicts_summary": bad})
    assert "data_conflicts_summary" not in sanitize_receipt_for_egress(receipt).metrics
    with pytest.raises(InferenceError, match="privacy"):
        OfflineMockTransport(private=True).check_egress([{"role": "tool", "content": receipt.model_dump_json()}])
    assert _unsafe_message({"role": "tool", "content": receipt.model_dump_json()}, ())


def test_inventory_egress_never_copies_private_project_labels_or_cells():
    receipt = ToolReceipt(ok=True, tool_name="inspect_project_inventory", status="complete", summary="内部地区名称",
        artifact_kind="inventory", preview=[{"file": "/private/local.csv", "sheet": "private-sheet",
                                             "raw_value": "private-cell", "routes": ["内部地区名称"]}],
        metrics={"routes": ["S6_HEHUIGUAN", "内部地区名称", "PRIVATE_ROUTE"], "sections": ["内部工区"],
                 "data_conflicts_summary": SEED_CONFLICTS})
    public = sanitize_receipt_for_egress(receipt)
    assert public.metrics["routes"] == ["S6_HEHUIGUAN"]
    assert not any(label in public.model_dump_json() for label in ("private", "内部", "PRIVATE_ROUTE"))
    assert public.metrics["data_conflicts_summary"] == SEED_CONFLICTS
    forged = public.model_copy(deep=True)
    forged.metrics["routes"].append("PRIVATE_ROUTE")
    assert _unsafe_message({"role": "tool", "content": forged.model_dump_json()}, ())


@contextmanager
def _runtime(tmp_path, script, *, profile="legacy", **options):
    adapter = get_stack_profile(profile).build_adapter("workspace", tmp_path / "projects", server_v6.ROAD)
    rt = loop.AgentV6Runtime(adapter, tmp_path / "state", OfflineMockTransport(script, private=True),
                             flags=FeatureFlags(prompt_variant="workbench", enable_reviewer_loop=False),
                             stack_profile=profile, **options)
    try:
        yield rt
    finally:
        rt.close()


def test_last_step_gives_a_useful_deduplicated_conflict_summary_and_a_stop_signal(tmp_path):
    read = "inspect_project_inventory"
    script = [calls(("a", read, {}), ("b", read, {})), calls(("c", read, {}))]
    with _runtime(tmp_path, script, profile="research_v4", max_steps=2) as rt:
        result = rt.run_turn("866 个冲突是什么？", required=[])
        nudge = rt.transport.requests[-1]["messages"][-1]["content"]
        assert all(word in nudge for word in ("请停止读取", "不要再调用", "已查到", "未查到", "下一步", "通俗中文"))
        assert result.delivery_status == "incomplete" and len(result.receipts) == 2
        assert result.receipts[0].artifact_id == result.receipts[1].artifact_id
        answer = result.answer
        assert all(word in answer for word in ("最后一步", "来源清单", "方向标注冲突 640 项", "右侧", "下一步"))
        assert answer.count("866") == answer.count("来源清单") == 1
        assert not any(word in answer for word in ("交付", "工具调用", "inventory", "S6_HEHUIGUAN", "art_"))
        OfflineMockTransport(private=True).check_egress([{"role": "assistant", "content": answer}])


def test_tool_call_budget_explains_missing_work_and_keeps_existing_results(tmp_path):
    script = [calls(("a", "inspect_project_inventory", {})), calls(("b", "assess_planning_readiness", {}))]
    with _runtime(tmp_path, script, max_tool_calls_per_turn=1) as rt:
        result = rt.run_turn("先盘点再预测和规划", required=["inventory", "forecast", "plan"])
        assert result.delivery_status == "incomplete" and len(result.receipts) == 1
        assert all(word in result.answer for word in ("预算", "来源清单", "路况预测", "养护规划", "下一步", "路线"))
        assert not any(word in result.answer for word in ("forecast", "plan", "工具调用", "交付"))


@pytest.mark.parametrize("code, explanation", [("timeout", "超时"), ("quota", "额度"), ("http_error", "服务"),
                                               ("http_503", "服务")])
def test_service_interruptions_are_readable_and_offer_a_retry(tmp_path, code, explanation):
    def interrupted(*args):
        raise InferenceError(code)

    with _runtime(tmp_path, interrupted) as rt:
        result = rt.run_turn("盘点", required=["inventory"])
        assert result.delivery_status == "incomplete" and result.gate_failures == [code]
        assert all(word in result.answer for word in (explanation, "项目盘点", "下一步", "重试"))
        assert code not in result.answer and "未完成交付" not in result.answer


def test_incomplete_answer_uses_only_known_labels_aggregate_counts_and_host_notices():
    state = SessionState(session_id="session", project_id="project", data_version="d", parameter_version="p",
                         missing_deliverables=["plan", "private-name"])
    def receipt(kind, **kwargs):
        return ToolReceipt(ok=True, tool_name="lookup", artifact_kind=kind, status="complete",
                           summary="private-summary", preview=[{"raw_value": "private-cell"}], **kwargs)

    measured = receipt("measured_query", metrics={"record_count": 42, "mean": 84.123})
    job = failure("submit_background_job", "job_quota_exceeded", "private-error")
    receipts = [measured, measured, receipt("normative_refs"), receipt("private-label"), job, job]
    answer = loop._format_incomplete_answer(state, receipts, ["/Users/private/path.xlsx"])
    assert answer.count("实测记录") == answer.count("42") == answer.count("规范条款") == 1
    assert "养护规划" in answer and "下一步" in answer and answer.count("job_quota_exceeded") == 1
    assert not any(word in answer for word in ("private", "84.123", "plan", "xlsx", "lookup"))


@pytest.mark.parametrize("code, tips", [("privacy", ("保护", "移除")), ("context_budget", ("预算", "分开")),
                                        ("prefix_drift", ("版本", "新建会话"))])
def test_block_explains_recovery_without_retaining_any_input(tmp_path, code, tips):
    with _runtime(tmp_path, []) as rt:
        message = "不得保留这段内容"
        if code == "privacy":
            message += " /Users/private/survey.xlsx"
        elif code == "context_budget":
            rt.context.token_budget = 8
        else:
            rt.context.tools.pop()
        result = rt.run_turn(message)
        assert result.delivery_status == "incomplete" and result.gate_failures == [code]
        assert all(word in result.answer for word in tips) and code not in result.answer
        assert "不得保留" not in str(rt.sessions.trace()) and "private" not in result.answer
        assert not result.receipts and not rt.transport.requests


def test_workbench_javascript_has_no_html_or_inline_style_sinks():
    for path in (ROOT / "app/agent_v6").glob("*.js"):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"""innerHTML|\.style\b|\bstyle\s*=|setAttribute\(\s*['"]style['"]""", source, re.I), path
        if path.name in ("app.js", "artifact_views.js"):
            subprocess.run(["node", "--check", str(path)], check=True, timeout=15)


def test_sidebar_tooltip_and_inventory_share_safe_sorted_conflict_labels():
    run_panel("""
        const summary = JSON.parse(readFileSync(0, 'utf8'));
        const dom = globalThis.document;
        delete globalThis.document;
        const { conflictNotice } = await import('./app/agent_v6/app.js');
        globalThis.document = dom;
        const labels = ['方向标注冲突 640 项', '结构层厚度冲突 214 项', '养护事件年份冲突 9 项',
                        '交通量极端异常 2 项', '指标超出范围 1 项'];
        const tip = conflictNotice({conflict_count:866, conflict_breakdown:summary});
        assert.equal(tip.className, 'coverage-conflicts');
        assert.equal(tip.text(), '866 项冲突待核对');
        assert.equal(tip.title, labels.join('、'));
        const receipt = {artifact_id:'art_88', artifact_kind:'inventory', metrics:{}, l2_preview:[], l2_rows:0};
        const turn = {turn:1, receipts:[receipt], delivery_status:'incomplete',
                      answer:'尚有部分结果需要核实。', failure_reason:'http_error'};
        const snapshot = {panels:['inventory_measured'], selected_turn:1, turns:[turn]};
        function render(value) {
          receipt.metrics.data_conflicts_summary = value;
          renderPanel(root, 'inventory_measured', snapshot, {});
          return root.all().filter(n => n.tag === 'section' && n.className === 'supplemental-summary');
        }
        assert.equal(render(null).length, 0);
        assert.equal(render({total_count:0}).length, 0);
        const [block] = render(summary);
        assert.ok(block.text().includes('数据冲突待核对分类') && block.text().includes('866 项'));
        assert.deepEqual(block.all().filter(n => n.className === 'supplemental-chip').map(n => n.text()), labels);
        assert.ok(!root.text().includes('http_error'));
        const [extra] = render({total_count:5, scoped_to_route:true,
            by_category:{supplemental_boundary_ambiguous:2, supplemental_field_conflict:3, '<img src=x>':8}});
        assert.match(extra.text(), /所选路线.*5 项.*附表字段冲突 3 项.*附表边界待核对 2 项/);
        assert.ok(!root.text().includes('img') && !root.text().includes('supplemental_'));
    """, SEED_CONFLICTS)


def test_prompt_release_chains_only_the_reviewed_delta():
    parent = json.loads((ROOT / PARENT).read_text(encoding="utf-8"))
    current = json.loads((ROOT / LOCK).read_text(encoding="utf-8"))
    before, after = parent["active"], current["active"]
    assert current["previous_lock"] == PARENT
    assert current["previous_lock_sha256"] == after[PARENT] == manifests.sha256(ROOT / PARENT) == PARENT_SHA256
    assert current["directories"] == parent["directories"] and current["artifacts"] == parent["artifacts"]
    additions = {PARENT, PROMPT, "tests/agent_v6/test_workbench_prompt.py"}
    changed = {"app/agent_v6/app.js", "app/agent_v6/artifact_views.js"} | {
        f"src/pavement_knowledge/agent_v6/{name}.py" for name in
        ("feature_flags", "server_v6", "schemas", "unified_project", "domain_adapter", "transport", "context_manager", "loop")
    }
    assert before.keys() <= after.keys() and after.keys() - before.keys() == additions
    assert {path for path in before if before[path] != after[path]} == changed
    active = manifests.mainline_lock(ROOT)
    if manifests.LOCK == LOCK:
        assert active == current
        for path in additions | changed:
            assert after[path] == manifests.sha256(ROOT / path)
    else:
        assert active["active"][LOCK] == manifests.sha256(ROOT / LOCK)
