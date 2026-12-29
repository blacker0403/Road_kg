"""The local Phase 1 inventory is a successor, never a rewrite of a released experiment."""
from hashlib import sha256
import json
from pathlib import Path

from pavement_knowledge.core import manifests


ROOT = Path(__file__).resolve().parents[2]
PARENT = "configs/thesis_evaluation_v3/mainline_agent_v6_peer_projects_sha256.json"
PARENT_SHA256 = "4780fa0a7a87f5c870c9180a2f823afd96c0b960a51c260e2c5ca412c0723e3f"
INVENTORY = "configs/agent_v6/releases/workbench_phase1_20261228_sha256.json"
# SHA-256 of sorted path -> original digest entries recorded before the first Phase 1 edit.
START_SHA256 = "974d1849c721c4f61712c42ea434d2be6460c984d8aa477f0d4ac0d7dfdd555f"


def phase1_files():
    paths = {f"app/agent_v6/{name}" for name in (
        "app.js", "artifact_views.js", "batch_import_dialog.js", "index.html", "project_dialogs.js", "styles.css",
    )}
    for package, modules in {
        "agent_v5": ("data_onboarding", "highway_grades", "project_parameters", "schemas", "workspace_manager"),
        "agent_v6": (
            "batch_import", "context_manager", "decision_template", "domain_adapter", "feature_flags", "guardrails",
            "planning_premises", "planning_text", "project_memory", "rolling_library", "server_v6", "source_reviews",
            "supplemental_tables", "tools", "transport", "unified_project",
        ),
        "decision_v4_1": ("grade_assumptions", "network_loader", "review_inventory", "rolling_unified_planner",
                          "template_exporter"),
    }.items():
        paths.update(f"src/pavement_knowledge/{package}/{name}.py" for name in modules)
    paths.update(f"tests/agent_v6/test_phase1_{key}.py" for key in ("budget", "grade_import", "release", "ui", "workbench"))
    paths.update(f"tests/decision_v4_1/test_phase1_{key}.py" for key in ("inventory", "planner"))
    paths.add("tests/decision_v4_1/test_v4_1_agent_v6_integration.py")
    return paths


def test_phase1_inventory_pins_parent_and_separates_preexisting_edits():
    parent = json.loads((ROOT / PARENT).read_text())
    child = json.loads((ROOT / INVENTORY).read_text())
    active = manifests.mainline_lock(ROOT)
    if manifests.LOCK == INVENTORY:
        assert active == child
    else:
        assert active["active"][INVENTORY] == manifests.sha256(ROOT / INVENTORY)
    assert child["previous_lock"] == PARENT
    assert child["previous_lock_sha256"] == PARENT_SHA256 == manifests.sha256(ROOT / PARENT)
    assert child["artifacts"] == parent["artifacts"]
    assert child["directories"] == parent["directories"]
    before, after = parent["active"], child["active"]
    assert after[PARENT] == PARENT_SHA256 and before.keys() <= after.keys()
    original = child["preexisting_worktree_sha256"]
    assert sha256(json.dumps(original, sort_keys=True).encode()).hexdigest() == START_SHA256
    assert all(before.get(name) != digest for name, digest in original.items())
    phase = phase1_files()
    assert child["phase1_paths"] == sorted(phase)
    assert {name for name in after if before.get(name) != after[name]} == phase | original.keys() | {PARENT}
    start = before | original
    assert {name for name in after if start.get(name) != after[name]} == phase | {PARENT}
    assert manifests.verify_mainline(ROOT)["drift"] == []
