"""The engineering follow-up retains the prior workbench and its complete experimental history."""
from hashlib import sha256
import json
from pathlib import Path

from pavement_knowledge.core import manifests


ROOT = Path(__file__).resolve().parents[2]
PARENT = "configs/agent_v6/releases/workbench_phase1_20261228_sha256.json"
PIN = "cda12b1d9dced841593c4c2b32b00743dec2a2f782e0843d80457b48761586ea"
INVENTORY = "configs/agent_v6/releases/workbench_engineering_20261228_sha256.json"
# Sorted paths reviewed against the on-disk Phase 1 tree. The child lock pins their bytes.
SCOPE_SHA256 = "b9ce1f2c7ade8e99575fdd6568062b4419fcb98aa06e250f4c886edd973e2f80"


def test_engineering_inventory_is_a_strict_successor():
    assert manifests.sha256(ROOT / PARENT) == PIN
    parent = json.loads((ROOT / PARENT).read_text())
    child = json.loads((ROOT / INVENTORY).read_text())
    latest = manifests.mainline_lock(ROOT)
    if manifests.LOCK == INVENTORY:
        assert latest == child
    else:
        assert latest["active"][INVENTORY] == manifests.sha256(ROOT / INVENTORY)
    assert child["previous_lock"] == PARENT
    assert child["previous_lock_sha256"] == PIN
    assert child["directories"] == parent["directories"]
    assert child["artifacts"] == parent["artifacts"]
    before, after = parent["active"], child["active"]
    assert before.keys() <= after.keys() and after[PARENT] == PIN
    changed = {name for name, digest in after.items() if before.get(name) != digest} - {PARENT}
    assert child["engineering_paths"] == sorted(changed)
    assert all(name.startswith(("app/agent_v6/", "src/pavement_knowledge/", "tests/")) for name in changed)
    assert sha256("\n".join(sorted(changed)).encode()).hexdigest() == SCOPE_SHA256
    assert manifests.verify_mainline(ROOT)["drift"] == []
