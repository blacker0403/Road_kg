"""The S02 inventory adds only its source, fixtures, entry point, UI and tests."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.agent_v5 import ROOT
from pavement_knowledge.core import manifests


PREVIOUS = "configs/thesis_evaluation_v3/mainline_v5_5_sha256.json"
S02 = "configs/thesis_evaluation_v3/mainline_agent_s02_sha256.json"
PIN = "f9c93880d37ba34f8ef68ad7c16616aa12fae3259f247f14bd59583a053987c0"
ROOTS = ("src/pavement_knowledge/agent_s02/", "app/agent_s02/", "scripts/agent_s02/", "tests/agent_s02/")


def test_s02_inventory_pins_every_predecessor_without_changing_the_sealed_assets():
    old = json.loads((ROOT / PREVIOUS).read_text())
    active = manifests.mainline_lock(ROOT)
    if manifests.LOCK != S02:
        assert active["active"][S02] == manifests.sha256(ROOT / S02)
    current = json.loads((ROOT / S02).read_text())
    assert manifests.sha256(ROOT / PREVIOUS) == PIN == current["active"][PREVIOUS]
    assert old["active"].items() <= current["active"].items()
    assert {k: v for k, v in old.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    for name in (
        "app/agent_s02/index.html",
        "scripts/agent_s02/run_workbench.py",
        "src/pavement_knowledge/agent_s02/runtime.py",
        "tests/agent_s02/test_release.py",
    ):
        assert current["active"][name] == manifests.sha256(ROOT / name)
    added = current["active"].keys() - old["active"].keys() - {PREVIOUS}
    assert all(name.startswith(ROOTS) for name in added)


@pytest.mark.parametrize(
    "name",
    [
        PREVIOUS,
        "src/pavement_knowledge/agent_s02/fixtures/east.csv",
        "src/pavement_knowledge/agent_s02/fixtures/west.csv",
        "app/agent_s02/workbench.js",
        "src/pavement_knowledge/agent_s02/qwen.py",
    ],
)
def test_source_or_archival_drift_is_detected_before_use(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "drift" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
