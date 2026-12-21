"""S03 is additive. Every file pinned by S02 stays pinned at precisely the same digest."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.agent_v5 import ROOT
from pavement_knowledge.core import manifests

S02 = "configs/thesis_evaluation_v3/mainline_agent_s02_sha256.json"
S03 = "configs/thesis_evaluation_v3/mainline_agent_s03_sha256.json"
PREVIOUS_SHA256 = "6fd9aacfaad6bf7108621661cf83254d6cecd8d869810956959cdf772f18ae4c"
FOLDERS = ("src/pavement_knowledge/agent_s03", "scripts/agent_s03", "app/agent_s03", "tests/agent_s03")


def test_published_snapshot_is_an_addition_to_the_reviewed_s02_inventory():
    previous = json.loads((ROOT / S02).read_text())
    active = manifests.mainline_lock(ROOT)
    if manifests.LOCK != S03:
        assert active["active"][S03] == manifests.sha256(ROOT / S03)
    current = json.loads((ROOT / S03).read_text())
    assert manifests.sha256(ROOT / S02) == PREVIOUS_SHA256 == current["active"][S02]
    assert previous["active"].items() <= current["active"].items()
    assert {k: v for k, v in previous.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    added = current["active"].keys() - previous["active"].keys() - {S02}
    assert {
        "src/pavement_knowledge/agent_s03/cleaning.py",
        "src/pavement_knowledge/agent_s03/server.py",
        "scripts/agent_s03/run_workbench.py",
        "app/agent_s03/index.html",
        "tests/agent_s03/test_release.py",
    } <= added
    for name in added:
        assert any(Path(name).is_relative_to(folder) for folder in FOLDERS)
        assert current["active"][name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize(
    "name",
    [
        S02,
        "src/pavement_knowledge/agent_s03/cleaning.py",
        "src/pavement_knowledge/agent_s03/server.py",
        "app/agent_s03/index.html",
        "scripts/agent_s03/run_workbench.py",
    ],
)
def test_inventory_check_rejects_one_changed_asset(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
