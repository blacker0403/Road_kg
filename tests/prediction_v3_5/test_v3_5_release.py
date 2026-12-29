"""Pin the previous seal even in a worktree awaiting publication by the main repository."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
PARENT = "configs/agent_v6/releases/workbench_planning_availability_20261229_sha256.json"
PIN = "e1941d2fdc1822d50b079a546de1b74b157ce0b3a2e68a60af9d79cf6e956fd8"
CHILD = "configs/agent_v6/releases/workbench_prediction_v3_5_20261229_sha256.json"


def test_parent_is_intact():
    assert manifests.sha256(ROOT / PARENT) == PIN


def test_triad_strict_successor():
    if (ROOT / ".git").is_file() and not (ROOT / CHILD).exists() and manifests.LOCK == PARENT:
        pytest.skip(
            "Isolated worktree. Seal after authorized integration in the asset-bearing main repository."
        )
    parent, child = (json.loads((ROOT / name).read_text()) for name in (PARENT, CHILD))
    assert child["previous_lock"] == PARENT
    assert child["previous_lock_sha256"] == child["active"][PARENT] == PIN
    for key in ("artifacts", "directories"):
        assert child[key] == parent[key]
    before, after = parent["active"], child["active"]
    assert before.keys() <= after.keys()
    changed = {k for k in after if after[k] != before.get(k)} - {PARENT}
    expected = {
        *(f"app/agent_v6/{name}" for name in ("app.js", "artifact_views.js", "index.html")),
        *(
            f"src/pavement_knowledge/agent_v6/{name}.py"
            for name in (
                "domain_adapter",
                "feature_flags",
                "schemas",
                "tools",
                "unified_project",
                "subagents",
                "decision_template",
                "transport",
                "server_v6",
                "context_manager",
            )
        ),
        *(
            f"src/pavement_knowledge/prediction_v3_5/{name}.py"
            for name in (
                "__init__",
                "panel_builder",
                "neural_hybrid",
                "baselines_b3_b4",
                "model_cache",
                "selector",
            )
        ),
        *(
            f"tests/prediction_v3_5/{name}.py"
            for name in ("test_prediction_v3_5_core", "test_v3_5_agent_integration", "test_v3_5_release")
        ),
        "configs/prediction_v3_5/prediction_v3_5.yaml",
    }
    assert changed == expected
    latest = manifests.mainline_lock(ROOT)
    if manifests.LOCK == CHILD:
        assert latest == child
    else:
        assert latest["active"][CHILD] == manifests.sha256(ROOT / CHILD)
    assert manifests.verify_mainline(ROOT)["drift"] == []
