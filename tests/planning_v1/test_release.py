"""The Guangdong planning extension retains the previous workbench and its evidence."""
from hashlib import sha256
import json
from pathlib import Path

from pavement_knowledge.core import manifests


ROOT = Path(__file__).resolve().parents[2]
PARENT = "configs/agent_v6/releases/workbench_budget_review_20261228_sha256.json"
PIN = "571f349bcf66e6969856eb61541f446fc97357fbe586dc9ee0a53b6550b1ed81"
INVENTORY = "configs/agent_v6/releases/workbench_planning_v1_20261229_sha256.json"
# Sorted paths reviewed against the on-disk budget review tree. The child lock pins their bytes.
SCOPE_SHA256 = "504d99f18c5a30a219171bd1ae04f794b0a4a6f4a190f5416cf3e972f71b61b0"


def test_planning_inventory_is_a_strict_successor():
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
    assert child["planning_paths"] == sorted(changed)
    permitted = ("app/agent_v6/", "scripts/planning_v1/", "tests/planning_v1/",
                 "src/pavement_knowledge/agent_v5/", "src/pavement_knowledge/agent_v6/",
                 "src/pavement_knowledge/decision_v4_1/", "src/pavement_knowledge/prediction_v3_4/")
    assert all(name.startswith(permitted) for name in changed)
    assert sha256("\n".join(sorted(changed)).encode()).hexdigest() == SCOPE_SHA256
    assert manifests.verify_mainline(ROOT)["drift"] == []
