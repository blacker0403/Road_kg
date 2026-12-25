"""Agent V6.4 extends the sealed Decision v4 inventory with nine V6 integration changes."""
import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
D4_LOCK = "configs/thesis_evaluation_v3/mainline_decision_v4_sha256.json"
D4_SHA256 = "e9012a7f5f6c2730bc42c8e09e94661f9894c3cd1450fee7fb1661d7bb3aabd9"
A64_LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_4_sha256.json"
A64_ROOTS = (
    "configs/agent_v6_4/",
    "scripts/agent_v6_4/",
    "src/pavement_knowledge/agent_v6_4/",
    "tests/agent_v6_4/",
)
ALLOWED_AGENT_V6_CHANGES = {
    "app/agent_v6/app.js",
    "app/agent_v6/artifact_views.js",
    "app/agent_v6/index.html",
    "app/agent_v6/styles.css",
    "scripts/agent_v6/run_cli.py",
    "src/pavement_knowledge/agent_v6/loop.py",
    "src/pavement_knowledge/agent_v6/server_v6.py",
    "src/pavement_knowledge/agent_v6/subagents.py",
    "src/pavement_knowledge/agent_v6/tools.py",
}
RELEASE_ASSETS = {
    "configs/agent_v6_4/eval/unified_4layer_tasks.json",
    "configs/agent_v6_4/orchestration_v6_4.yaml",
    "configs/agent_v6_4/skills/normative_safety_specialist.md",
    "configs/agent_v6_4/skills/pavement_diagnostics_specialist.md",
    "configs/agent_v6_4/skills/portfolio_risk_voi_specialist.md",
    "scripts/agent_v6_4/run_agent_v6_4.py",
    "src/pavement_knowledge/agent_v6_4/__init__.py",
    "src/pavement_knowledge/agent_v6_4/benchmark_v6_4.py",
    "src/pavement_knowledge/agent_v6_4/domain_orchestration.py",
    "src/pavement_knowledge/agent_v6_4/evolution_v6_4.py",
    "src/pavement_knowledge/agent_v6_4/figures_v6_4.py",
    "src/pavement_knowledge/agent_v6_4/gate_calibration.py",
    "src/pavement_knowledge/agent_v6_4/road_engineering_primitives.py",
    "src/pavement_knowledge/agent_v6_4/stack_unification.py",
    "tests/agent_v6_4/test_a64_benchmark_and_evolution.py",
    "tests/agent_v6_4/test_a64_domain_and_gate.py",
    "tests/agent_v6_4/test_a64_pipeline.py",
    "tests/agent_v6_4/test_a64_release.py",
    "tests/agent_v6_4/test_a64_review_fixes.py",
    "tests/agent_v6_4/test_a64_road_primitives.py",
    "tests/agent_v6_4/test_a64_stack_unification.py",
}


def test_a64_manifest_pins_d4_and_registers_only_scoped_changes():
    prev = json.loads((ROOT / D4_LOCK).read_text(encoding="utf-8"))
    current = json.loads((ROOT / A64_LOCK).read_text(encoding="utf-8"))
    pins = current["active"]
    assert manifests.sha256(ROOT / D4_LOCK) == D4_SHA256 == pins[D4_LOCK]
    assert {k: v for k, v in prev.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    for name in (*A64_ROOTS, *ALLOWED_AGENT_V6_CHANGES):
        assert any(Path(name).is_relative_to(directory) for directory in prev["directories"])
    assert not {A64_LOCK, "src/pavement_knowledge/core/manifests.py"} & pins.keys()
    assert prev["active"].keys() <= pins.keys()
    added = pins.keys() - prev["active"].keys() - {D4_LOCK}
    changed = {name for name, digest in prev["active"].items() if pins[name] != digest}
    assert all(name.startswith(A64_ROOTS) for name in added)
    assert added == RELEASE_ASSETS
    assert changed == ALLOWED_AGENT_V6_CHANGES
    if manifests.LOCK == A64_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        assert added == {
            str(path.relative_to(ROOT)) for folder in A64_ROOTS for path in (ROOT / folder).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store"
        }
        for name in added | changed:
            assert pins[name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize("name", [D4_LOCK, *sorted(RELEASE_ASSETS | ALLOWED_AGENT_V6_CHANGES)])
def test_a64_manifest_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
