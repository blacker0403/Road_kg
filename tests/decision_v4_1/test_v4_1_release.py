"""Decision v4.1 chains strictly over Prediction v3.4 with scoped Agent V6/workbench integration."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
PARENT_LOCK = "configs/thesis_evaluation_v3/mainline_prediction_v3_4_sha256.json"
PARENT_SHA256 = "d3396c4c99319328984c5c1bb0a7fcc67742c770e8ef981935be965794efead7"
D41_LOCK = "configs/thesis_evaluation_v3/mainline_decision_v4_1_sha256.json"
D41_ROOTS = (
    "configs/decision_v4_1/",
    "src/pavement_knowledge/decision_v4_1/",
    "src/pavement_knowledge/agent_v6/decision_template.py",
    "src/pavement_knowledge/agent_v6/planning_text.py",
    "tests/decision_v4_1/",
)
RELEASE_ADDITIONS = {
    "configs/decision_v4_1/decision_v4_1.yaml",
    "src/pavement_knowledge/agent_v6/decision_template.py",
    "src/pavement_knowledge/agent_v6/planning_text.py",
    "src/pavement_knowledge/decision_v4_1/__init__.py",
    "src/pavement_knowledge/decision_v4_1/_section_milp.py",
    "src/pavement_knowledge/decision_v4_1/admin_summary.py",
    "src/pavement_knowledge/decision_v4_1/network_loader.py",
    "src/pavement_knowledge/decision_v4_1/rolling_unified_planner.py",
    "src/pavement_knowledge/decision_v4_1/template_exporter.py",
    "tests/decision_v4_1/test_decision_v4_1.py",
    "tests/decision_v4_1/test_v4_1_agent_v6_integration.py",
    "tests/decision_v4_1/test_v4_1_release.py",
}
ALLOWED_CHANGED = {
    "app/agent_v6/app.js",
    "app/agent_v6/artifact_views.js",
    "app/agent_v6/index.html",
    "app/agent_v6/project_dialogs.js",
    "app/agent_v6/styles.css",
    "src/pavement_knowledge/agent_v6/context_manager.py",
    "src/pavement_knowledge/agent_v6/domain_adapter.py",
    "src/pavement_knowledge/agent_v6/feature_flags.py",
    "src/pavement_knowledge/agent_v6/guardrails.py",
    "src/pavement_knowledge/agent_v6/loop.py",
    "src/pavement_knowledge/agent_v6/schemas.py",
    "src/pavement_knowledge/agent_v6/server_v6.py",
    "src/pavement_knowledge/agent_v6/status_bar.py",
    "src/pavement_knowledge/agent_v6/subagents.py",
    "src/pavement_knowledge/agent_v6/tools.py",
    "src/pavement_knowledge/agent_v6/transport.py",
    "src/pavement_knowledge/agent_v6/unified_project.py",
    "src/pavement_knowledge/agent_v6/verifiers.py",
}


def test_v4_1_chains_cleanly_over_prediction_v3_4():
    previous = json.loads((ROOT / PARENT_LOCK).read_text(encoding="utf-8"))
    current = json.loads((ROOT / D41_LOCK).read_text(encoding="utf-8"))
    before, after = previous["active"], current["active"]

    assert len(before) == 847
    assert manifests.sha256(ROOT / PARENT_LOCK) == PARENT_SHA256 == after[PARENT_LOCK]
    assert current["previous_lock"] == PARENT_LOCK
    assert current["previous_lock_sha256"] == PARENT_SHA256
    assert current["directories"] == previous["directories"]
    assert current["artifacts"] == previous["artifacts"]
    assert not {D41_LOCK, "src/pavement_knowledge/core/manifests.py"} & after.keys()
    assert before.keys() <= after.keys()

    added = after.keys() - before.keys()
    changed = {name for name, digest in before.items() if after[name] != digest}
    assert added == RELEASE_ADDITIONS | {PARENT_LOCK}
    assert changed == ALLOWED_CHANGED
    assert all(name.startswith(D41_ROOTS) for name in RELEASE_ADDITIONS)

    if manifests.LOCK == D41_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        for name in RELEASE_ADDITIONS | ALLOWED_CHANGED:
            assert after[name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize("name", [PARENT_LOCK, *sorted(RELEASE_ADDITIONS | ALLOWED_CHANGED)])
def test_v4_1_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
