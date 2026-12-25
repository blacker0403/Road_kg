"""Prediction v3.3 extends Knowledge v4.2 with a scoped Agent V6 opt-in."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
BASE = "configs/thesis_evaluation_v3/mainline_sha256.json"
V6_3_1 = "configs/thesis_evaluation_v3/mainline_agent_v6_3_1_sha256.json"
K42_LOCK = "configs/thesis_evaluation_v3/mainline_knowledge_v4_2_sha256.json"
K42_SHA256 = "6cf5662646f8b1ca9ccaa5442474ea1ce715d484e81492dc4f3d82e90b6a7db3"
P33_LOCK = "configs/thesis_evaluation_v3/mainline_prediction_v3_3_sha256.json"
P33_ROOTS = (
    "configs/prediction_v3_3/",
    "scripts/prediction_v3_3/",
    "src/pavement_knowledge/prediction_v3_3/",
    "tests/prediction_v3_3/",
)
K42_AGENT_V6_CHANGES = {
    "src/pavement_knowledge/agent_v6/knowledge_index.py",
    "src/pavement_knowledge/agent_v6/transport.py",
    "src/pavement_knowledge/agent_v6/verifiers.py",
}
ALLOWED_AGENT_V6_CHANGES = {
    "src/pavement_knowledge/agent_v6/domain_adapter.py",
    "src/pavement_knowledge/agent_v6/schemas.py",
    "src/pavement_knowledge/agent_v6/transport.py",
}
RELEASE_ASSETS = {
    "configs/prediction_v3_3/prediction_v3_3.yaml",
    "scripts/prediction_v3_3/run_prediction_v3_3.py",
    "src/pavement_knowledge/prediction_v3_3/__init__.py",
    "src/pavement_knowledge/prediction_v3_3/feature_enrichment.py",
    "src/pavement_knowledge/prediction_v3_3/annual_model_v3_3.py",
    "src/pavement_knowledge/prediction_v3_3/engineering_metrics.py",
    "src/pavement_knowledge/prediction_v3_3/mechanistic_decay.py",
    "src/pavement_knowledge/prediction_v3_3/appendix_c_benchmark.py",
    "src/pavement_knowledge/prediction_v3_3/regime_copula.py",
    "src/pavement_knowledge/prediction_v3_3/model_selector.py",
    "src/pavement_knowledge/prediction_v3_3/figures_v3_3.py",
    "tests/prediction_v3_3/test_v3_3_release.py",
}


def test_v3_3_manifest_pins_k42_and_registers_only_scoped_changes():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    v631 = json.loads((ROOT / V6_3_1).read_text(encoding="utf-8"))
    prev = json.loads((ROOT / K42_LOCK).read_text(encoding="utf-8"))
    current = json.loads((ROOT / P33_LOCK).read_text(encoding="utf-8"))
    pins = current["active"]

    assert manifests.sha256(ROOT / K42_LOCK) == K42_SHA256 == pins[K42_LOCK]
    assert {k: v for k, v in prev.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    for name in (BASE, V6_3_1):
        assert manifests.sha256(ROOT / name) == pins[name]
    for release in (v631, prev, current):
        assert base["active"].items() <= release["active"].items()
    for name, digest in v631["active"].items():
        if name not in K42_AGENT_V6_CHANGES | ALLOWED_AGENT_V6_CHANGES:
            assert pins[name] == digest

    assert prev["active"].keys() <= pins.keys()
    added = pins.keys() - prev["active"].keys() - {K42_LOCK}
    changed = {name for name, digest in prev["active"].items() if pins[name] != digest}
    assert all(name.startswith(P33_ROOTS) for name in added)
    assert RELEASE_ASSETS <= added
    assert changed == ALLOWED_AGENT_V6_CHANGES
    if manifests.LOCK == P33_LOCK:
        active = manifests.mainline_lock(ROOT)
        assert active == current
        assert added == {
            str(path.relative_to(ROOT)) for folder in P33_ROOTS for path in (ROOT / folder).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store"
        }
        for name in added | changed:
            assert pins[name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize("name", [K42_LOCK, *sorted(RELEASE_ASSETS | ALLOWED_AGENT_V6_CHANGES)])
def test_v3_3_manifest_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
