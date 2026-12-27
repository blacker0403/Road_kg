"""Prediction v3.4 chains strictly over knowledge_eval v1 with scoped V6/workbench integration."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
PARENT_LOCK = "configs/thesis_evaluation_v3/mainline_knowledge_eval_v1_sha256.json"
PARENT_SHA256 = "b3d2e9e40caa9ea55d63e9e10b69583e443024b7f08f4b4e6619471895a5aff9"
P34_LOCK = "configs/thesis_evaluation_v3/mainline_prediction_v3_4_sha256.json"
P34_ROOTS = (
    "configs/prediction_v3_4/",
    "scripts/prediction_v3_4/",
    "src/pavement_knowledge/prediction_v3_4/",
    "tests/prediction_v3_4/",
)
RELEASE_ADDITIONS = {
    "configs/prediction_v3_4/prediction_v3_4.yaml",
    "scripts/prediction_v3_4/run_prediction_v3_4_benchmark.py",
    "src/pavement_knowledge/prediction_v3_4/__init__.py",
    "src/pavement_knowledge/prediction_v3_4/adaptive_long_term.py",
    "src/pavement_knowledge/prediction_v3_4/adaptive_short_term.py",
    "src/pavement_knowledge/prediction_v3_4/dynamic_features.py",
    "src/pavement_knowledge/prediction_v3_4/model_cache.py",
    "src/pavement_knowledge/prediction_v3_4/universal_selector.py",
    "tests/prediction_v3_4/test_prediction_v3_4_core.py",
    "tests/prediction_v3_4/test_v3_4_benchmark.py",
    "tests/prediction_v3_4/test_v3_4_v6_integration.py",
    "tests/prediction_v3_4/test_v3_4_release.py",
}
ALLOWED_CHANGED = {
    "app/agent_v6/app.js",
    "app/agent_v6/artifact_views.js",
    "app/agent_v6/index.html",
    "app/agent_v6/styles.css",
    "src/pavement_knowledge/agent_v6/domain_adapter.py",
    "src/pavement_knowledge/agent_v6/feature_flags.py",
    "src/pavement_knowledge/agent_v6/server_v6.py",
    "src/pavement_knowledge/agent_v6/subagents.py",
    "src/pavement_knowledge/agent_v6/transport.py",
    "src/pavement_knowledge/agent_v6/unified_project.py",
}


def test_v3_4_chains_cleanly_over_knowledge_eval_v1():
    previous = json.loads((ROOT / PARENT_LOCK).read_text(encoding="utf-8"))
    current = json.loads((ROOT / P34_LOCK).read_text(encoding="utf-8"))
    before, after = previous["active"], current["active"]

    assert len(before) == 834
    assert manifests.sha256(ROOT / PARENT_LOCK) == PARENT_SHA256 == after[PARENT_LOCK]
    assert current["previous_lock"] == PARENT_LOCK
    assert current["previous_lock_sha256"] == PARENT_SHA256
    assert current["directories"] == previous["directories"]
    assert current["artifacts"] == previous["artifacts"]
    assert not {P34_LOCK, "src/pavement_knowledge/core/manifests.py"} & after.keys()
    assert before.keys() <= after.keys()

    added = after.keys() - before.keys()
    changed = {name for name, digest in before.items() if after[name] != digest}
    assert added == RELEASE_ADDITIONS | {PARENT_LOCK}
    assert changed == ALLOWED_CHANGED
    assert all(name.startswith(P34_ROOTS) for name in RELEASE_ADDITIONS)

    if manifests.LOCK == P34_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        for name in RELEASE_ADDITIONS | ALLOWED_CHANGED:
            assert after[name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize("name", [PARENT_LOCK, *sorted(RELEASE_ADDITIONS | ALLOWED_CHANGED)])
def test_v3_4_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
