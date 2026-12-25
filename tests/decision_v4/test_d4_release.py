"""Decision v4 extends the sealed Prediction v3.3 inventory with five V6 adapter changes."""
import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
P33_LOCK = "configs/thesis_evaluation_v3/mainline_prediction_v3_3_sha256.json"
P33_SHA256 = "f6bd9f4c6a34a64ac1d68c9311a63d88becab8e59f352921e1e6506093a59b6a"
D4_LOCK = "configs/thesis_evaluation_v3/mainline_decision_v4_sha256.json"
D4_ROOTS = (
    "configs/decision_v4/",
    "scripts/decision_v4/",
    "src/pavement_knowledge/decision_v4/",
    "tests/decision_v4/",
)
ALLOWED_AGENT_V6_CHANGES = {
    "src/pavement_knowledge/agent_v6/context_manager.py",
    "src/pavement_knowledge/agent_v6/domain_adapter.py",
    "src/pavement_knowledge/agent_v6/project_memory.py",
    "src/pavement_knowledge/agent_v6/schemas.py",
    "src/pavement_knowledge/agent_v6/transport.py",
}
RELEASE_ASSETS = {
    "configs/decision_v4/decision_v4.yaml",
    "configs/decision_v4/treatment_lcca_v4.yaml",
    "scripts/decision_v4/pinned_sources/dynamic_sectional_milp.py.snapshot",
    "scripts/decision_v4/pinned_sources/lcca_v4.py.snapshot",
    "scripts/decision_v4/run_decision_v4.py",
    "src/pavement_knowledge/decision_v4/__init__.py",
    "src/pavement_knowledge/decision_v4/copula_smaa_v4.py",
    "src/pavement_knowledge/decision_v4/dynamic_sectional_milp.py",
    "src/pavement_knowledge/decision_v4/figures_v4.py",
    "src/pavement_knowledge/decision_v4/lcca_v4.py",
    "src/pavement_knowledge/decision_v4/ledgers_v4.py",
    "src/pavement_knowledge/decision_v4/robust_and_voi.py",
    "src/pavement_knowledge/decision_v4/selector_v4.py",
    "src/pavement_knowledge/decision_v4/upstream_v4_adapter.py",
    "tests/decision_v4/test_d4_dynamic_milp.py",
    "tests/decision_v4/test_d4_lcca.py",
    "tests/decision_v4/test_d4_pipeline_and_v6_opt_in.py",
    "tests/decision_v4/test_d4_release.py",
    "tests/decision_v4/test_d4_review_fixes.py",
    "tests/decision_v4/test_d4_robust_voi.py",
    "tests/decision_v4/test_d4_upstream_and_smaa.py",
}


def test_d4_manifest_pins_p33_and_registers_only_scoped_changes():
    prev = json.loads((ROOT / P33_LOCK).read_text(encoding="utf-8"))
    current = json.loads((ROOT / D4_LOCK).read_text(encoding="utf-8"))
    pins = current["active"]
    assert manifests.sha256(ROOT / P33_LOCK) == P33_SHA256 == pins[P33_LOCK]
    assert {k: v for k, v in prev.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    assert not {D4_LOCK, "src/pavement_knowledge/core/manifests.py"} & pins.keys()
    assert prev["active"].keys() <= pins.keys()
    added = pins.keys() - prev["active"].keys() - {P33_LOCK}
    changed = {name for name, digest in prev["active"].items() if pins[name] != digest}
    assert all(name.startswith(D4_ROOTS) for name in added)
    assert added == RELEASE_ASSETS
    assert changed == ALLOWED_AGENT_V6_CHANGES
    if manifests.LOCK == D4_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        assert added == {
            str(path.relative_to(ROOT)) for folder in D4_ROOTS for path in (ROOT / folder).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store"
        }
        for name in added | changed:
            assert pins[name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize("name", [P33_LOCK, *sorted(RELEASE_ASSETS | ALLOWED_AGENT_V6_CHANGES)])
def test_d4_manifest_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
