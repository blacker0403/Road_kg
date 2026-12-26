"""Only benchmark assets and the immutable parent lock may extend the V6.4 inventory."""
import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
A64_LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_4_sha256.json"
A64_SHA256 = "44e4e6f3d42fe934edb196e01a431cef5b7f71d4e8b0103fd4b1a4c1b725cda9"
AB_LOCK = "configs/thesis_evaluation_v3/mainline_agent_benchmark_sha256.json"
AB_SHA256 = "0bdebe7566adc7567ba2c07587315955229c2f62271da4df7077c4828cdbb39f"
AB_V2_LOCK = "configs/thesis_evaluation_v3/mainline_agent_benchmark_v2_sha256.json"
AB_V2_SHA256 = "f9b0fffc111de6e61b3e34816fad866580d9dffea3a4e438484cf41e2aca6833"
AB_V3_LOCK = "configs/thesis_evaluation_v3/mainline_agent_benchmark_v3_sha256.json"
V3_ADDITIONS = {
    "configs/agent_benchmark/tier1_road_dev_regression_tasks.json",
    "src/pavement_knowledge/agent_benchmark/dev_regression.py",
    "src/pavement_knowledge/agent_benchmark/adapters/tier1_road_dev_regression.py",
    "tests/agent_benchmark/test_ab_dev_regression.py",
}
V2_ADDITIONS = {
    "configs/agent_benchmark/live_qwen_pilot_v1_prompts.json",
    "tests/agent_benchmark/test_ab_e1_reachability.py",
}
AB_ROOTS = (
    "configs/agent_benchmark/",
    "scripts/agent_benchmark/",
    "src/pavement_knowledge/agent_benchmark/",
    "tests/agent_benchmark/",
)
RELEASE_ASSETS = {
    "configs/agent_benchmark/benchmark_registry.yaml",
    "configs/agent_benchmark/exposure_registry.json",
    "configs/agent_benchmark/river_2024_2025.json",
    "configs/agent_benchmark/tier1_paired_pilot_tasks.json",
    "scripts/agent_benchmark/run_benchmark.py",
    "src/pavement_knowledge/agent_benchmark/__init__.py",
    "src/pavement_knowledge/agent_benchmark/adapters/__init__.py",
    "src/pavement_knowledge/agent_benchmark/adapters/base.py",
    "src/pavement_knowledge/agent_benchmark/adapters/tier1_road.py",
    "src/pavement_knowledge/agent_benchmark/adapters/tier2_v6_native.py",
    "src/pavement_knowledge/agent_benchmark/adapters/tier3_v6_4_mech.py",
    "src/pavement_knowledge/agent_benchmark/exposure.py",
    "src/pavement_knowledge/agent_benchmark/numeric.py",
    "src/pavement_knowledge/agent_benchmark/registry.py",
    "src/pavement_knowledge/agent_benchmark/reporting.py",
    "src/pavement_knowledge/agent_benchmark/runner.py",
    "src/pavement_knowledge/agent_benchmark/schemas.py",
    "src/pavement_knowledge/agent_benchmark/statistics.py",
    "src/pavement_knowledge/agent_benchmark/verifiers.py",
    "tests/agent_benchmark/test_ab_adapters_and_stats.py",
    "tests/agent_benchmark/test_ab_exposure.py",
    "tests/agent_benchmark/test_ab_release.py",
    "tests/agent_benchmark/test_ab_schemas_and_registry.py",
    "tests/agent_benchmark/test_ab_verifiers.py",
}


def test_ab_release_is_strictly_additive():
    previous = json.loads((ROOT / A64_LOCK).read_bytes())
    current = json.loads((ROOT / AB_LOCK).read_bytes())
    pins = current["active"]
    assert len(previous["active"]) == 759
    assert manifests.sha256(ROOT / A64_LOCK) == A64_SHA256 == pins[A64_LOCK]
    assert {k: v for k, v in current.items() if k != "active"} == {
        k: v for k, v in previous.items() if k != "active"
    }
    assert not {AB_LOCK, "src/pavement_knowledge/core/manifests.py"} & pins.keys()
    assert previous["active"].keys() <= pins.keys()
    changed = {name for name, digest in previous["active"].items() if pins[name] != digest}
    assert changed == set()
    added = pins.keys() - previous["active"].keys()
    assert added == RELEASE_ASSETS | {A64_LOCK}
    if manifests.LOCK == AB_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        assert added == {A64_LOCK} | {
            str(path.relative_to(ROOT)) for folder in AB_ROOTS for path in (ROOT / folder).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store"
        }
        for name in added:
            assert pins[name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize("name", [A64_LOCK, *sorted(RELEASE_ASSETS)])
def test_ab_release_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)


def test_ab_v2_preserves_the_sealed_v1_inventory():
    previous = json.loads((ROOT / AB_LOCK).read_bytes())
    current = json.loads((ROOT / AB_V2_LOCK).read_bytes())
    before, after = previous["active"], current["active"]
    assert len(before) == 784
    assert manifests.sha256(ROOT / AB_LOCK) == AB_SHA256 == after[AB_LOCK]
    assert before.keys() <= after.keys()
    assert {k: v for k, v in current.items() if k != "active"} == {
        k: v for k, v in previous.items() if k != "active"
    }
    assert not {AB_V2_LOCK, "src/pavement_knowledge/core/manifests.py"} & after.keys()
    assert after.keys() - before.keys() == V2_ADDITIONS | {AB_LOCK}
    changed = {name for name, digest in before.items() if after[name] != digest}
    assert changed <= RELEASE_ASSETS
    assert all(path.startswith(AB_ROOTS) for path in changed | V2_ADDITIONS)
    prompt_source = json.loads((ROOT / "configs/agent_benchmark/live_qwen_pilot_v1_prompts.json").read_bytes())
    assert prompt_source["source_sha256"] == before["configs/agent_benchmark/tier1_paired_pilot_tasks.json"]
    if manifests.LOCK == AB_V2_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        assert RELEASE_ASSETS | V2_ADDITIONS == {
            str(path.relative_to(ROOT)) for folder in AB_ROOTS for path in (ROOT / folder).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store"
        }
        for name in RELEASE_ASSETS | V2_ADDITIONS:
            assert after[name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize("name", [AB_LOCK, *sorted(V2_ADDITIONS)])
def test_ab_v2_rejects_parent_or_new_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)


def test_ab_v3_chains_only_benchmark_assets_over_v2():
    previous = json.loads((ROOT / AB_V2_LOCK).read_bytes())
    current = json.loads((ROOT / AB_V3_LOCK).read_bytes())
    before, after = previous["active"], current["active"]
    assert len(before) == 787
    assert manifests.sha256(ROOT / AB_V2_LOCK) == AB_V2_SHA256 == after[AB_V2_LOCK]
    assert before.keys() <= after.keys()
    assert {k: v for k, v in previous.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    assert not {AB_V3_LOCK, "src/pavement_knowledge/core/manifests.py"} & after.keys()
    assert after.keys() - before.keys() == V3_ADDITIONS | {AB_V2_LOCK}
    changed = {name for name, pin in before.items() if after[name] != pin}
    assert changed <= RELEASE_ASSETS | V2_ADDITIONS
    assert all(name.startswith(AB_ROOTS) for name in changed | V3_ADDITIONS)
    if manifests.LOCK == AB_V3_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        assets = {str(p.relative_to(ROOT)) for folder in AB_ROOTS for p in (ROOT / folder).rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store"}
        assert assets == RELEASE_ASSETS | V2_ADDITIONS | V3_ADDITIONS
        assert all(manifests.sha256(ROOT / path) == after[path] for path in assets)


@pytest.mark.parametrize("name", [AB_V2_LOCK, *sorted(V3_ADDITIONS)])
def test_ab_v3_rejects_parent_or_new_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
