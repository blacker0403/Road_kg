"""The new runtime is additive. Old release entries remain independently pinned."""
import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests
from pavement_knowledge.agent_v5 import ROOT

BASE = "configs/thesis_evaluation_v3/mainline_sha256.json"
BASE_DIGEST = "98a574200a409e6bdacc9a1605e845e51ccc8c995d5fb00339c865e58b312fa5"


def test_active_inventory_preserves_every_registered_predecessor():
    old = json.loads((ROOT/BASE).read_text())
    new = manifests.mainline_lock(ROOT)
    assert manifests.LOCK != BASE
    assert new["active"][BASE] == BASE_DIGEST == manifests.sha256(ROOT/BASE)
    assert old["active"].items() <= new["active"].items()
    assert {k:v for k,v in old.items() if k!="active"} == {k:v for k,v in new.items() if k!="active"}
    for name in ("app/agent_v5_5/index.html", "scripts/agent_v5/run_v5_5_server.py",
                 "src/pavement_knowledge/agent_v5/orchestration_v5_5/runtime.py",
                 "src/pavement_knowledge/agent_v5/orchestration_v5_4/protocol.py"):
        assert new["active"][name] == manifests.sha256(ROOT/name)


@pytest.mark.parametrize("path", [BASE, "app/agent_v5_5/ui.js",
                                  "src/pavement_knowledge/agent_v5/orchestration_v5_5/briefing.py"])
def test_neither_baseline_nor_new_code_can_drift(monkeypatch,path):
    original=manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda p: "changed" if p == ROOT/path else original(p))
    with pytest.raises(RuntimeError, match=Path(path).name):
        manifests.verify_mainline(ROOT)
