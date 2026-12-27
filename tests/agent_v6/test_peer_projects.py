"""Exercise interactive 8788 bindings against a temporary workspace and a local Qwen wire stub."""
from hashlib import file_digest
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from pavement_knowledge.agent_v5 import MOUNT, ROAD
from pavement_knowledge.agent_v6 import server_v6
from pavement_knowledge.agent_v6.session_store import verify_trace
from pavement_knowledge.agent_v6.subagents import _offline_specialist
from pavement_knowledge.agent_v6.transport import Endpoint, MODEL, qwen, wire_bytes
from pavement_knowledge.agent_v6_4.stack_unification import load_research_stack_summary
from pavement_knowledge.core import manifests
from pavement_knowledge.decision_v4.selector_v4 import load_snapshot
from test_s01_replay_loop import calls
from test_server_v6 import API, BASE, PROJECTS, chat, client, import_regional, ok, workbench

ROOT = Path(__file__).resolve().parents[2]
PARENT = "configs/thesis_evaluation_v3/mainline_agent_v6_prompt_polish_sha256.json"
PARENT_SHA256 = "f727ac5cc7fab2fd70cb6b3e1917a257df48321e4c7f20f60206c5136a990033"
LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_peer_projects_sha256.json"
SEED = f"{PROJECTS}/{ROAD}"


def _source_identity():
    path = MOUNT["database"]
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest(), path.stat().st_mtime_ns


@pytest.fixture(autouse=True, scope="module")
def _immutable_source():
    before = _source_identity()
    yield
    assert _source_identity() == before


def test_last_project_delete_restart_restore_and_name_conflicts(client, tmp_path):
    root = tmp_path / "projects" / ROAD
    original, = ok(client.get(PROJECTS))["projects"]
    name = original["display_name"]
    assert name == "高速公路养护项目"
    assert client.post(SEED + "/delete", json={"expected_version": "stale"}).status_code == 409
    assert not root.exists()
    deleted = ok(client.post(SEED + "/delete", json={"expected_version": original["management_version"]}))
    assert deleted["deleted_at"] and deleted["management_version"] != original["management_version"]
    assert (root / "metadata.json").is_file()
    assert ok(client.get(API + "/health"))["project_count"] == 0
    assert client.post(BASE, json={"project_id": ROAD, "mode": "qwen"}).status_code == 404
    assert client.get(SEED + "/forecast_model").status_code == 404
    with TestClient(workbench(tmp_path)) as restarted:
        restarted.headers["X-V6-Host-Token"] = ok(restarted.get(API + "/health"))["host_token"]
        inventory = ok(restarted.get(PROJECTS))
        assert not inventory["projects"]
        trashed, = inventory["trash"]
        assert trashed["has_overlay"] and trashed["project_id"] == ROAD
        assert trashed["deleted_at"] == deleted["deleted_at"]
        restore = dict(display_name=name, expected_version=deleted["management_version"])
        assert restarted.post(SEED + "/restore", json=restore | {"expected_version": "old"}).status_code == 409
        restored = ok(restarted.post(SEED + "/restore", json=restore))
        assert restored["deleted_at"] is None and restored["display_name"] == name
        assert restored["management_version"] != deleted["management_version"]
        assert restarted.post(SEED + "/restore", json=restore).status_code == 409
        assert restarted.post(SEED + "/delete", json={"expected_version": original["management_version"]}).status_code == 409
        active, = ok(restarted.get(PROJECTS))["projects"]
        assert active["has_overlay"] and active["display_name"] == name and not ok(restarted.get(PROJECTS))["trash"]
        assert active["parameter_version"] == ok(restarted.get(SEED + "/parameters"))["expected_version"]
        other, _ = import_regional(restarted)
        rename = dict(display_name=name, expected_version=other["management_version"])
        assert restarted.post(PROJECTS + "/regional/rename", json=rename).status_code == 409
        again = ok(restarted.post(SEED + "/delete", json={"expected_version": restored["management_version"]}))
        ok(restarted.post(PROJECTS + "/regional/rename", json=rename))
        restore["expected_version"] = again["management_version"]
        assert restarted.post(SEED + "/restore", json=restore).status_code == 409
        ok(restarted.post(SEED + "/restore", json=restore | {"display_name": "高速公路项目二"}))
        assert [p["project_id"] for p in ok(restarted.get(PROJECTS))["projects"]] == [ROAD, "regional"]


def test_named_import_cannot_shadow_mount_and_confirm_mapping_stays_guarded(client, tmp_path):
    stage = ok(client.post(PROJECTS + "/upload", files={"file": ("new.csv", "路线编码,单元编号,PCI\nR1,A,80\n".encode())}))
    body = dict(staging_token=stage["staging_token"], mapping=stage["proposal"]["mapping"],
                metadata_overrides={"as_of_year": 2025})
    assert client.post(SEED + "/confirm_mapping", json=body).status_code == 422
    assert client.post(PROJECTS + "/confirm_mapping", json=body | {"display_name": "高速公路养护项目"}).status_code == 409
    assert not (tmp_path / "projects" / ROAD).exists()


def test_optional_mount_unavailable_does_not_hide_imports(tmp_path, monkeypatch):
    monkeypatch.setenv("PK_DUCKDB_PATH", str(tmp_path / "absent.duckdb"))
    with TestClient(workbench(tmp_path)) as client:
        client.headers["X-V6-Host-Token"] = ok(client.get(API + "/health"))["host_token"]
        assert ok(client.get(PROJECTS)) == {"projects": [], "trash": []}
        import_regional(client)
        project, = ok(client.get(PROJECTS))["projects"]
        assert project["project_id"] == "regional"


@pytest.mark.parametrize("years", [1, 5])
def test_v4_budget_mismatch_lists_exact_points_for_selected_horizon(years):
    points = load_research_stack_summary()["decision"]["available_budgets_yuan"][str(years)]
    with pytest.raises(ValueError, match="预算不在所选年限的决策快照内") as exc:
        load_snapshot(years, 12_345_678)
    assert "、".join(str(int(v)) for v in points) + " 元" in str(exc.value)


@pytest.mark.parametrize("years,budget", [(1, 20_000_000), (5, 20_123_456)])
def test_qwen_native_plan_is_regional_and_savable(tmp_path, monkeypatch, years, budget):
    period = {1: "一年期", 5: "五年期"}[years]

    def exchange(endpoint, body):
        request = json.loads(body)
        messages = request["messages"]
        if "delivery_reviewer" in messages[1]["content"]:
            reply = _offline_specialist(messages, request["tools"])
        elif messages[-1]["role"] == "tool":
            receipt, _ = json.JSONDecoder().raw_decode(messages[-1]["content"])
            assert receipt["ok"], receipt.get("error")
            reply = {"content": json.dumps(dict(answer=f"{period}养护试排，按参考价估算，施工条件待核。",
                deliverables=["plan"], artifact_ids=[receipt["artifact_id"]], horizon_years=years,
                budget_yuan=budget, plan_level=receipt["metrics"]["plan_level"]), ensure_ascii=False)}
        else:
            assert str(budget) in messages[-1]["content"]
            reply = calls(("p", "generate_maintenance_plan", {"library_years": years, "budget_yuan": budget}))
        finish = "tool_calls" if "tool_calls" in reply else "stop"
        return 200, wire_bytes(dict(model=MODEL, choices=[dict(finish_reason=finish, message={"role": "assistant", **reply})]))

    monkeypatch.setattr(Endpoint, "load", lambda **kw: Endpoint("offline.invalid", 443, "127.0.0.1", "fixture-only"))
    monkeypatch.setattr(qwen, "_exchange", exchange)
    with TestClient(server_v6.create_agent_v6_app(tmp_path / "state", projects_root=tmp_path / "projects")) as client:
        client.headers.update({"Origin": "http://testserver",
                               "X-V6-Host-Token": ok(client.get(API + "/health"))["host_token"]})
        options = dict(project_id=ROAD, stack_profile="research_v4", mode="qwen")
        frozen = ok(client.post(BASE, json=options | {"decision_version": "v4"}))["session_id"]
        assert ok(client.get(f"{BASE}/{frozen}"))["state"]["decision_version"] == "v4"
        assert not (tmp_path / "projects" / ROAD).exists()
        sid = ok(client.post(BASE, json=options))["session_id"]
        state = ok(client.get(f"{BASE}/{sid}"))["state"]
        assert state["has_overlay"] and state["decision_version"] == "agent_v5_regional_library"
        assert state["forecast_version"] == "v3_3_regional" and state["parameter_version"] != "not_provided"
        assert ok(client.get(f"{BASE}/{frozen}"))["read_only"]
        if years == 5:
            settings = ok(client.get(SEED + "/parameters"))
            rate = dict(price_lo=11, price_mid=12, price_hi=13, setup_yuan=100, source="本地试算")
            params = settings["parameters"] | dict(width_m=4, rates={key: rate for key in settings["catalog"]})
            params["planning"]["cost_basis"] = "mid"
            saved = ok(client.post(SEED + "/parameters", json=dict(
                expected_version=settings["expected_version"], parameters=params)))
            assert ok(client.get(SEED + "/parameters"))["parameters"]["width_m"] == 4
            assert ok(client.get(f"{BASE}/{sid}"))["read_only"]
            sid = ok(client.post(BASE, json=options))["session_id"]
            state = ok(client.get(f"{BASE}/{sid}"))["state"]
            assert state["parameter_version"] == saved["parameter_version"]
        turn = chat(client, sid, f"按 {budget} 元预算生成{period}养护规划。")["turn"]
        assert turn["delivery_status"] in {"complete", "partial"} and not turn["failure_reason"]
        plan, = [r for r in turn["receipts"] if r["artifact_kind"] == "plan"]
        metrics = plan["metrics"]
        assert plan["ok"] and metrics["horizon_years"] == years and metrics["effective_budget_yuan"] == budget
        assert metrics["model"] == "regional_library_v2" and metrics["plan_level"] == "L2"
        assert metrics["scheduled_sections"] > 0 and 0 < metrics["spend_yuan"] <= budget
        assert metrics["data_version"] == state["data_version"]
        assert metrics["parameter_version"] == state["parameter_version"]
        trace = ok(client.get(f"{BASE}/{sid}/export_trace"))
        verify_trace(trace)
        assert not trace["turns"][0]["gate_codes"]
        saved = ok(client.post(SEED + "/libraries/save_from_artifact", json=dict(session_id=sid,
            artifact_id=plan["artifact_id"], expected_data_version=metrics["data_version"],
            expected_parameter_version=metrics["parameter_version"])))
        assert saved["summary"]["spend_yuan"] == metrics["spend_yuan"]
        assert ok(client.get(SEED + "/libraries"))["saved_libraries"] == 1
        if years == 5:
            page = ok(client.get(SEED + "/libraries/" + saved["library_id"], params={"status": "拟安排", "limit": 5}))
            assert page["rows"] and all(row["unit_price"] == rate["price_mid"] for row in page["rows"])
            # The project width fills gaps only. Measured areas and shared section
            # setup charges must not be overwritten with per-row defaults.
            for row in page["rows"]:
                assert row["setup_yuan"] in (0, rate["setup_yuan"])
                if row["estimate_level"] == "网级估算":
                    assert row["area_m2"] == pytest.approx((row["end_m"] - row["start_m"]) * params["width_m"])


def test_peer_projects_release_chains_only_the_reviewed_delta():
    parent = json.loads((ROOT / PARENT).read_text(encoding="utf-8"))
    current = json.loads((ROOT / LOCK).read_text(encoding="utf-8"))
    before, after = parent["active"], current["active"]
    assert current["previous_lock"] == PARENT
    assert current["previous_lock_sha256"] == after[PARENT] == manifests.sha256(ROOT / PARENT) == PARENT_SHA256
    assert current["directories"] == parent["directories"] and current["artifacts"] == parent["artifacts"]
    additions = {
        PARENT,
        "tests/agent_v6/test_peer_projects.py",
        "tests/agent_v6/test_peer_workbench_ui.py",
        "tests/agent_v6/test_workbench_delivery.py",
    }
    changed = {
        "app/agent_v6/app.js",
        "app/agent_v6/artifact_views.js",
        "app/agent_v6/index.html",
        "app/agent_v6/project_dialogs.js",
        "configs/agent_v6/prompts/workbench.md",
        "src/pavement_knowledge/agent_v5/project_management.py",
        "src/pavement_knowledge/decision_v4/selector_v4.py",
        "tests/agent_v6/test_context_manager.py",
        "tests/agent_v6/test_project_memory.py",
        "tests/agent_v6/test_server_v6.py",
        "tests/prediction_v3_4/test_v3_4_v6_integration.py",
    } | {
        f"src/pavement_knowledge/agent_v6/{name}.py"
        for name in (
            "context_manager", "domain_adapter", "feature_flags", "guardrails",
            "loop", "server_v6", "tools", "transport", "unified_project", "verifiers",
        )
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
