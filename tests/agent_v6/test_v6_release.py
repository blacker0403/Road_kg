"""Agent V6 Stage 2–6 and Workbench manifests are additive over S03 and keep all prior seals intact."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
BASE = "configs/thesis_evaluation_v3/mainline_sha256.json"
S02 = "configs/thesis_evaluation_v3/mainline_agent_s02_sha256.json"
S03 = "configs/thesis_evaluation_v3/mainline_agent_s03_sha256.json"
V6_S2 = "configs/thesis_evaluation_v3/mainline_agent_v6_stage2_sha256.json"
V6_S3 = "configs/thesis_evaluation_v3/mainline_agent_v6_stage3_sha256.json"
V6_S4 = "configs/thesis_evaluation_v3/mainline_agent_v6_stage4_sha256.json"
V6_S5 = "configs/thesis_evaluation_v3/mainline_agent_v6_stage5_sha256.json"
V6_S6 = "configs/thesis_evaluation_v3/mainline_agent_v6_stage6_sha256.json"
V6_WB = "configs/thesis_evaluation_v3/mainline_agent_v6_workbench_sha256.json"
V6_WB2 = "configs/thesis_evaluation_v3/mainline_agent_v6_workbench_v2_sha256.json"
V6_1 = "configs/thesis_evaluation_v3/mainline_agent_v6_1_sha256.json"
V6_2 = "configs/thesis_evaluation_v3/mainline_agent_v6_2_sha256.json"
V6_3 = "configs/thesis_evaluation_v3/mainline_agent_v6_3_sha256.json"
V6_4 = "configs/thesis_evaluation_v3/mainline_agent_v6_4_sha256.json"
V6_5 = "configs/thesis_evaluation_v3/mainline_agent_v6_5_sha256.json"
S03_SHA256 = "7a03b51847291147958ffdab213008b224af2ed9996b52249b935527f5dd6a3c"
V6_S2_SHA256 = "fc3a869bda98ef69382bef6520c2816d935864882742a6113782b75ec4066061"
V6_S3_SHA256 = "f7e357bfb68ceb58d55690fc657120f1a34a82f6131b48f930c9e2a1f5a59cc6"
V6_S4_SHA256 = "c0ebb38f711b85e0a79809e7ca9260a0a0fd6a6e1b6b4dcd1d7556156001e1bc"
V6_S5_SHA256 = "212370250e20ac875b79959b1a074dc5225cd3ceff3b5aa23b4f8c7460cf9056"
V6_S6_SHA256 = "2cf8fbf3a803773c51754145a970669bf44ef90e1e9125000373d32cf9cf3a03"
V6_WB_SHA256 = "af9c09bb3e37a50202d8d1204d3d468bd1687cd6a281f6e39cae7f6fb46a4c23"
V6_WB2_SHA256 = "a0a941600d8a83df5f8ac9d16245057b3dc03d9622cb049c17bb3ced6976ce99"
V6_1_SHA256 = "128f9c82860e0b4a0c8370d9632f445b712ee23481ce27f58eb612ca39eeba3d"
V6_2_SHA256 = "264c18fe037d5a988eb7986e310babec2d10bb7dfaf51d5ad219f9c247ea0301"
V6_3_SHA256 = "06d46b98d1ceb93347f94aec1fa0758355bc1cf1abeaba43323d9a09bac6dcbd"
V6_4_SHA256 = "c758f3bff418836155283b2fc6f2cb5827d59e54535f65293e594bc0098280ef"
V6_ROOTS = (
    "src/pavement_knowledge/agent_v6/",
    "configs/agent_v6/",
    "scripts/agent_v6/",
    "tests/agent_v6/",
)
V6_WORKBENCH_ROOTS = (*V6_ROOTS, "app/agent_v6/")
# Pre-existing V5.5 files already present on main (commit 7645f2a) before Agent V6 work began.
PREEXISTING_V55_FILES = {
    "app/agent_v5_5/index.html",
    "app/agent_v5_5/ui.js",
    "src/pavement_knowledge/agent_v5/orchestration_v5_5/forecast_dialogue.py",
    "src/pavement_knowledge/agent_v5/orchestration_v5_5/performance_forecast.py",
    "src/pavement_knowledge/agent_v5/orchestration_v5_5/project_assessment.py",
    "src/pavement_knowledge/agent_v5/orchestration_v5_5/run_trace.py",
    "src/pavement_knowledge/agent_v5/orchestration_v5_5/runtime.py",
    "src/pavement_knowledge/agent_v5/orchestration_v5_5/server.py",
    "src/pavement_knowledge/agent_v5/orchestration_v5_5/workbench_tools.py",
    "tests/agent_v5/test_v55_live_run.py",
    "tests/agent_v5/test_v55_performance_run.py",
    "tests/agent_v5/test_v55_ui.mjs",
}


def test_stage2_manifest_pins_s03_and_registers_agent_v6_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256
    if manifests.LOCK != V6_S2:
        assert active["active"][V6_S2] == V6_S2_SHA256
    current = json.loads((ROOT / V6_S2).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in s03.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    # Every S03 entry outside the 12 pre-existing V5.5 files remains byte-for-byte identical.
    for name, digest in s03["active"].items():
        if name not in PREEXISTING_V55_FILES:
            assert current["active"][name] == digest

    added = current["active"].keys() - s03["active"].keys() - {S03}
    v6_added = {name for name in added if name.startswith(V6_ROOTS)}
    non_v6_added = added - v6_added
    assert non_v6_added <= PREEXISTING_V55_FILES
    assert {
        "src/pavement_knowledge/agent_v6/loop.py",
        "src/pavement_knowledge/agent_v6/feature_flags.py",
        "src/pavement_knowledge/agent_v6/observability.py",
        "src/pavement_knowledge/agent_v6/verifiers.py",
        "src/pavement_knowledge/agent_v6/parametric.py",
        "src/pavement_knowledge/agent_v6/eval_harness.py",
        "src/pavement_knowledge/agent_v6/metrics.py",
        "configs/agent_v6/system_prompt.md",
        "configs/agent_v6/eval/retention_tasks.json",
        "configs/agent_v6/eval/boundary_tasks.json",
        "configs/agent_v6/eval/prefix_regression_tasks.json",
        "scripts/agent_v6/run_cli.py",
        "scripts/agent_v6/run_eval.py",
        "tests/agent_v6/test_v6_release.py",
    } <= v6_added
    if manifests.LOCK == V6_S2:
        for name in v6_added:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_stage3_manifest_pins_stage2_and_registers_stage3_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    s2 = json.loads((ROOT / V6_S2).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    if manifests.LOCK != V6_S3:
        assert active["active"][V6_S3] == manifests.sha256(ROOT / V6_S3)
    current = json.loads((ROOT / V6_S3).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in s2.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    # Every file outside V6_ROOTS remains byte-for-byte identical to Stage 2.
    for name, digest in s2["active"].items():
        if not name.startswith(V6_ROOTS):
            assert current["active"][name] == digest

    added = current["active"].keys() - s2["active"].keys() - {V6_S2}
    changed = {
        name for name in current["active"].keys() & s2["active"].keys()
        if current["active"][name] != s2["active"][name]
    }
    assert all(name.startswith(V6_ROOTS) for name in added | changed)
    assert {
        "src/pavement_knowledge/agent_v6/knowledge_index.py",
        "src/pavement_knowledge/agent_v6/case_prototypes.py",
        "src/pavement_knowledge/agent_v6/project_memory.py",
        "configs/agent_v6/skills/normative_and_case_synthesis/SKILL.md",
        "configs/agent_v6/skills/normative_and_case_synthesis/references/checks.md",
        "configs/agent_v6/eval/memory_rag_tasks.json",
        "tests/agent_v6/test_knowledge_index.py",
        "tests/agent_v6/test_case_prototypes.py",
        "tests/agent_v6/test_project_memory.py",
        "tests/agent_v6/test_stage3_eval_and_ablation.py",
        "tests/agent_v6/test_stage3_audit_fixes.py",
    } <= added
    if manifests.LOCK == V6_S3:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_stage4_manifest_pins_stage3_and_registers_stage4_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    s3 = json.loads((ROOT / V6_S3).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256
    if manifests.LOCK != V6_S4:
        assert active["active"][V6_S4] == manifests.sha256(ROOT / V6_S4)
    current = json.loads((ROOT / V6_S4).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in s3.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    # Every file outside V6_ROOTS remains byte-for-byte identical to Stage 3.
    for name, digest in s3["active"].items():
        if not name.startswith(V6_ROOTS):
            assert current["active"][name] == digest

    added = current["active"].keys() - s3["active"].keys() - {V6_S3}
    changed = {
        name for name in current["active"].keys() & s3["active"].keys()
        if current["active"][name] != s3["active"][name]
    }
    assert all(name.startswith(V6_ROOTS) for name in added | changed)
    assert {
        "src/pavement_knowledge/agent_v6/event_bus.py",
        "src/pavement_knowledge/agent_v6/async_jobs.py",
        "src/pavement_knowledge/agent_v6/hitl_queue.py",
        "src/pavement_knowledge/agent_v6/judge_eval.py",
        "configs/agent_v6/skills/async_hitl_workflow/SKILL.md",
        "configs/agent_v6/skills/async_hitl_workflow/references/checks.md",
        "configs/agent_v6/eval/async_hitl_tasks.json",
        "tests/agent_v6/test_event_bus_and_recovery.py",
        "tests/agent_v6/test_async_jobs.py",
        "tests/agent_v6/test_hitl_queue.py",
        "tests/agent_v6/test_judge_and_pass_k.py",
        "tests/agent_v6/test_stage4_eval_and_ablation.py",
        "tests/agent_v6/test_stage4_audit_fixes.py",
        "tests/agent_v6/test_stage4_qwen_fixes.py",
    } <= added
    if manifests.LOCK == V6_S4:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_stage5_manifest_pins_stage4_and_registers_stage5_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    s4 = json.loads((ROOT / V6_S4).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256
    if manifests.LOCK != V6_S5:
        assert active["active"][V6_S5] == manifests.sha256(ROOT / V6_S5)
    current = json.loads((ROOT / V6_S5).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in s4.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    # Every file outside V6_ROOTS remains byte-for-byte identical to Stage 4.
    for name, digest in s4["active"].items():
        if not name.startswith(V6_ROOTS):
            assert current["active"][name] == digest

    added = current["active"].keys() - s4["active"].keys() - {V6_S4}
    changed = {
        name for name in current["active"].keys() & s4["active"].keys()
        if current["active"][name] != s4["active"][name]
    }
    assert all(name.startswith(V6_ROOTS) for name in added | changed)
    assert {
        "src/pavement_knowledge/agent_v6/subagents.py",
        "src/pavement_knowledge/agent_v6/reviewer_loop.py",
        "configs/agent_v6/skills/multi_agent_review_and_delegation/SKILL.md",
        "configs/agent_v6/skills/multi_agent_review_and_delegation/references/checks.md",
        "configs/agent_v6/eval/multi_agent_tasks.json",
        "tests/agent_v6/test_subagents.py",
        "tests/agent_v6/test_reviewer_loop.py",
        "tests/agent_v6/test_multi_agent_failure_modes.py",
        "tests/agent_v6/test_stage5_eval_and_ablation.py",
        "tests/agent_v6/test_stage5_audit_fixes.py",
        "tests/agent_v6/test_stage5_live_qwen_fixes.py",
    } <= added
    if manifests.LOCK == V6_S5:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_stage6_manifest_pins_stage5_and_registers_stage6_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    s5 = json.loads((ROOT / V6_S5).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256
    if manifests.LOCK != V6_S6:
        assert active["active"][V6_S6] == manifests.sha256(ROOT / V6_S6)
    current = json.loads((ROOT / V6_S6).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256 == current["active"][V6_S5]
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in s5.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    # Every file outside V6_ROOTS remains byte-for-byte identical to Stage 5.
    for name, digest in s5["active"].items():
        if not name.startswith(V6_ROOTS):
            assert current["active"][name] == digest

    added = current["active"].keys() - s5["active"].keys() - {V6_S5}
    changed = {
        name for name in current["active"].keys() & s5["active"].keys()
        if current["active"][name] != s5["active"][name]
    }
    assert all(name.startswith(V6_ROOTS) for name in added | changed)
    assert {
        "src/pavement_knowledge/agent_v6/experience_bank.py",
        "src/pavement_knowledge/agent_v6/evolution_loop.py",
        "scripts/agent_v6/run_evolution.py",
        "configs/agent_v6/eval/evolution_tasks.json",
        "tests/agent_v6/test_experience_bank.py",
        "tests/agent_v6/test_evolution_loop_and_sleep.py",
        "tests/agent_v6/test_evolution_safety_boundaries.py",
        "tests/agent_v6/test_stage6_eval_and_ablation.py",
        "tests/agent_v6/test_stage6_audit_fixes.py",
        "tests/agent_v6/test_stage6_live_qwen_fixes.py",
    } <= added
    if manifests.LOCK == V6_S6:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_workbench_manifest_pins_stage6_and_registers_workbench_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    s6 = json.loads((ROOT / V6_S6).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_S6) == V6_S6_SHA256
    if manifests.LOCK != V6_WB:
        assert active["active"][V6_WB] == manifests.sha256(ROOT / V6_WB)
    current = json.loads((ROOT / V6_WB).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_S6) == V6_S6_SHA256 == current["active"][V6_S6]
    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256 == current["active"][V6_S5]
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in s6.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    # Every file outside V6_WORKBENCH_ROOTS (and every core Stage 1-6 agent_v6 module) remains unchanged.
    for name, digest in s6["active"].items():
        if name != "tests/agent_v6/test_v6_release.py":
            assert current["active"][name] == digest

    added = current["active"].keys() - s6["active"].keys() - {V6_S6}
    changed = {
        name for name in current["active"].keys() & s6["active"].keys()
        if current["active"][name] != s6["active"][name]
    }
    assert all(name.startswith(V6_WORKBENCH_ROOTS) for name in added | changed)
    assert changed <= {"tests/agent_v6/test_v6_release.py"}
    expected_added = {
        "src/pavement_knowledge/agent_v6/server_v6.py",
        "scripts/agent_v6/run_server.py",
        "tests/agent_v6/test_server_v6.py",
        "app/agent_v6/index.html",
        "app/agent_v6/styles.css",
        "app/agent_v6/app.js",
        "app/agent_v6/artifact_views.js",
        "app/agent_v6/project_dialogs.js",
    }
    assert added == expected_added
    if manifests.LOCK == V6_WB:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_workbench_v2_manifest_pins_workbench_and_registers_ui_markdown_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    wb = json.loads((ROOT / V6_WB).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_WB) == V6_WB_SHA256
    if manifests.LOCK != V6_WB2:
        assert active["active"][V6_WB2] == manifests.sha256(ROOT / V6_WB2)
    current = json.loads((ROOT / V6_WB2).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_WB) == V6_WB_SHA256 == current["active"][V6_WB]
    assert manifests.sha256(ROOT / V6_S6) == V6_S6_SHA256 == current["active"][V6_S6]
    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256 == current["active"][V6_S5]
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in wb.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    allowed_changed = {
        "app/agent_v6/index.html",
        "app/agent_v6/styles.css",
        "app/agent_v6/app.js",
        "app/agent_v6/artifact_views.js",
        "tests/agent_v6/test_server_v6.py",
        "tests/agent_v6/test_v6_release.py",
    }
    for name, digest in wb["active"].items():
        if name not in allowed_changed:
            assert current["active"][name] == digest

    added = current["active"].keys() - wb["active"].keys() - {V6_WB}
    changed = {
        name for name in current["active"].keys() & wb["active"].keys()
        if current["active"][name] != wb["active"][name]
    }
    assert added == {"app/agent_v6/markdown.js"}
    assert changed <= allowed_changed
    if manifests.LOCK == V6_WB2:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_v6_1_manifest_pins_workbench_v2_and_registers_inquiry_fixes_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    wb2 = json.loads((ROOT / V6_WB2).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_WB2) == V6_WB2_SHA256
    if manifests.LOCK != V6_1:
        assert active["active"][V6_1] == manifests.sha256(ROOT / V6_1)
    current = json.loads((ROOT / V6_1).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_WB2) == V6_WB2_SHA256 == current["active"][V6_WB2]
    assert manifests.sha256(ROOT / V6_WB) == V6_WB_SHA256 == current["active"][V6_WB]
    assert manifests.sha256(ROOT / V6_S6) == V6_S6_SHA256 == current["active"][V6_S6]
    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256 == current["active"][V6_S5]
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in wb2.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    allowed_changed = {
        "configs/agent_v6/system_prompt.md",
        "src/pavement_knowledge/agent_v6/domain_adapter.py",
        "src/pavement_knowledge/agent_v6/guardrails.py",
        "src/pavement_knowledge/agent_v6/loop.py",
        "src/pavement_knowledge/agent_v6/schemas.py",
        "src/pavement_knowledge/agent_v6/server_v6.py",
        "src/pavement_knowledge/agent_v6/status_bar.py",
        "src/pavement_knowledge/agent_v6/subagents.py",
        "src/pavement_knowledge/agent_v6/tools.py",
        "src/pavement_knowledge/agent_v6/transport.py",
        "src/pavement_knowledge/agent_v6/verifiers.py",
        "tests/agent_v6/test_experience_bank.py",
        "tests/agent_v6/test_server_v6.py",
        "tests/agent_v6/test_v6_release.py",
    }
    for name, digest in wb2["active"].items():
        if name not in allowed_changed:
            assert current["active"][name] == digest

    added = current["active"].keys() - wb2["active"].keys() - {V6_WB2}
    changed = {
        name for name in current["active"].keys() & wb2["active"].keys()
        if current["active"][name] != wb2["active"][name]
    }
    assert added == {"tests/agent_v6/test_inquiry_and_params_fixes.py"}
    assert changed <= allowed_changed
    if manifests.LOCK == V6_1:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_v6_2_manifest_pins_v6_1_and_registers_materials_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    v6_1 = json.loads((ROOT / V6_1).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_1) == V6_1_SHA256
    if manifests.LOCK != V6_2:
        assert active["active"][V6_2] == manifests.sha256(ROOT / V6_2)
    current = json.loads((ROOT / V6_2).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_1) == V6_1_SHA256 == current["active"][V6_1]
    assert manifests.sha256(ROOT / V6_WB2) == V6_WB2_SHA256 == current["active"][V6_WB2]
    assert manifests.sha256(ROOT / V6_WB) == V6_WB_SHA256 == current["active"][V6_WB]
    assert manifests.sha256(ROOT / V6_S6) == V6_S6_SHA256 == current["active"][V6_S6]
    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256 == current["active"][V6_S5]
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in v6_1.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    allowed_changed = {
        "app/agent_v6/app.js",
        "app/agent_v6/index.html",
        "app/agent_v6/project_dialogs.js",
        "app/agent_v6/styles.css",
        "src/pavement_knowledge/agent_v6/domain_adapter.py",
        "src/pavement_knowledge/agent_v6/knowledge_index.py",
        "src/pavement_knowledge/agent_v6/server_v6.py",
        "src/pavement_knowledge/agent_v6/tools.py",
        "src/pavement_knowledge/agent_v6/transport.py",
        "tests/agent_v6/test_knowledge_index.py",
        "tests/agent_v6/test_server_v6.py",
        "tests/agent_v6/test_v6_release.py",
    }
    for name, digest in v6_1["active"].items():
        if name not in allowed_changed:
            assert current["active"][name] == digest

    added = current["active"].keys() - v6_1["active"].keys() - {V6_1}
    changed = {
        name for name in current["active"].keys() & v6_1["active"].keys()
        if current["active"][name] != v6_1["active"][name]
    }
    assert added == set()
    assert changed <= allowed_changed
    if manifests.LOCK == V6_2:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_v6_3_manifest_pins_v6_2_and_registers_supplemental_tables_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    v6_2 = json.loads((ROOT / V6_2).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_2) == V6_2_SHA256
    if manifests.LOCK != V6_3:
        assert active["active"][V6_3] == manifests.sha256(ROOT / V6_3)
    current = json.loads((ROOT / V6_3).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_2) == V6_2_SHA256 == current["active"][V6_2]
    assert manifests.sha256(ROOT / V6_1) == V6_1_SHA256 == current["active"][V6_1]
    assert manifests.sha256(ROOT / V6_WB2) == V6_WB2_SHA256 == current["active"][V6_WB2]
    assert manifests.sha256(ROOT / V6_WB) == V6_WB_SHA256 == current["active"][V6_WB]
    assert manifests.sha256(ROOT / V6_S6) == V6_S6_SHA256 == current["active"][V6_S6]
    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256 == current["active"][V6_S5]
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in v6_2.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    expected_added = {
        "src/pavement_knowledge/agent_v6/supplemental_tables.py",
        "tests/agent_v6/test_supplemental_tables.py",
    }
    allowed_changed = {
        "app/agent_v6/app.js",
        "app/agent_v6/artifact_views.js",
        "app/agent_v6/index.html",
        "app/agent_v6/project_dialogs.js",
        "app/agent_v6/styles.css",
        "src/pavement_knowledge/agent_v6/domain_adapter.py",
        "src/pavement_knowledge/agent_v6/schemas.py",
        "src/pavement_knowledge/agent_v6/server_v6.py",
        "src/pavement_knowledge/agent_v6/transport.py",
        "tests/agent_v6/test_server_v6.py",
        "tests/agent_v6/test_v6_release.py",
    }
    for name, digest in v6_2["active"].items():
        if name not in allowed_changed:
            assert current["active"][name] == digest

    added = current["active"].keys() - v6_2["active"].keys() - {V6_2}
    changed = {
        name for name in current["active"].keys() & v6_2["active"].keys()
        if current["active"][name] != v6_2["active"][name]
    }
    assert added == expected_added
    assert changed <= allowed_changed
    if manifests.LOCK == V6_3:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_v6_4_manifest_pins_v6_3_and_registers_three_directions_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    v6_3 = json.loads((ROOT / V6_3).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_3) == V6_3_SHA256
    if manifests.LOCK != V6_4:
        assert active["active"][V6_4] == manifests.sha256(ROOT / V6_4)
    current = json.loads((ROOT / V6_4).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_3) == V6_3_SHA256 == current["active"][V6_3]
    assert manifests.sha256(ROOT / V6_2) == V6_2_SHA256 == current["active"][V6_2]
    assert manifests.sha256(ROOT / V6_1) == V6_1_SHA256 == current["active"][V6_1]
    assert manifests.sha256(ROOT / V6_WB2) == V6_WB2_SHA256 == current["active"][V6_WB2]
    assert manifests.sha256(ROOT / V6_WB) == V6_WB_SHA256 == current["active"][V6_WB]
    assert manifests.sha256(ROOT / V6_S6) == V6_S6_SHA256 == current["active"][V6_S6]
    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256 == current["active"][V6_S5]
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in v6_3.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    expected_added = {
        "src/pavement_knowledge/agent_v6/document_excerpts.py",
        "tests/agent_v6/test_v6_4_audit.py",
        "tests/agent_v6/test_v6_4_improvements.py",
    }
    allowed_changed = {
        "app/agent_v6/artifact_views.js",
        "app/agent_v6/styles.css",
        "configs/agent_v6/system_prompt.md",
        "scripts/agent_v6/run_cli.py",
        "src/pavement_knowledge/agent_v6/async_jobs.py",
        "src/pavement_knowledge/agent_v6/case_prototypes.py",
        "src/pavement_knowledge/agent_v6/context_manager.py",
        "src/pavement_knowledge/agent_v6/domain_adapter.py",
        "src/pavement_knowledge/agent_v6/event_bus.py",
        "src/pavement_knowledge/agent_v6/guardrails.py",
        "src/pavement_knowledge/agent_v6/knowledge_index.py",
        "src/pavement_knowledge/agent_v6/loop.py",
        "src/pavement_knowledge/agent_v6/observability.py",
        "src/pavement_knowledge/agent_v6/schemas.py",
        "src/pavement_knowledge/agent_v6/server_v6.py",
        "src/pavement_knowledge/agent_v6/session_store.py",
        "src/pavement_knowledge/agent_v6/status_bar.py",
        "src/pavement_knowledge/agent_v6/subagents.py",
        "src/pavement_knowledge/agent_v6/tools.py",
        "src/pavement_knowledge/agent_v6/transport.py",
        "src/pavement_knowledge/agent_v6/verifiers.py",
        "tests/agent_v6/test_experience_bank.py",
        "tests/agent_v6/test_server_v6.py",
        "tests/agent_v6/test_supplemental_tables.py",
        "tests/agent_v6/test_v6_release.py",
    }
    for name, digest in v6_3["active"].items():
        if name not in allowed_changed:
            assert current["active"][name] == digest

    added = current["active"].keys() - v6_3["active"].keys() - {V6_3}
    changed = {
        name for name in current["active"].keys() & v6_3["active"].keys()
        if current["active"][name] != v6_3["active"][name]
    }
    assert added == expected_added
    assert changed <= allowed_changed
    if manifests.LOCK == V6_4:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


def test_v6_5_manifest_pins_v6_4_and_registers_privacy_scope_pavement_fixes_cleanly():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    s03 = json.loads((ROOT / S03).read_text(encoding="utf-8"))
    v6_4 = json.loads((ROOT / V6_4).read_text(encoding="utf-8"))
    active = manifests.mainline_lock(ROOT)
    assert manifests.sha256(ROOT / V6_4) == V6_4_SHA256
    if manifests.LOCK != V6_5:
        assert active["active"][V6_5] == manifests.sha256(ROOT / V6_5)
    current = json.loads((ROOT / V6_5).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_4) == V6_4_SHA256 == current["active"][V6_4]
    assert manifests.sha256(ROOT / V6_3) == V6_3_SHA256 == current["active"][V6_3]
    assert manifests.sha256(ROOT / V6_2) == V6_2_SHA256 == current["active"][V6_2]
    assert manifests.sha256(ROOT / V6_1) == V6_1_SHA256 == current["active"][V6_1]
    assert manifests.sha256(ROOT / V6_WB2) == V6_WB2_SHA256 == current["active"][V6_WB2]
    assert manifests.sha256(ROOT / V6_WB) == V6_WB_SHA256 == current["active"][V6_WB]
    assert manifests.sha256(ROOT / V6_S6) == V6_S6_SHA256 == current["active"][V6_S6]
    assert manifests.sha256(ROOT / V6_S5) == V6_S5_SHA256 == current["active"][V6_S5]
    assert manifests.sha256(ROOT / V6_S4) == V6_S4_SHA256 == current["active"][V6_S4]
    assert manifests.sha256(ROOT / V6_S3) == V6_S3_SHA256 == current["active"][V6_S3]
    assert manifests.sha256(ROOT / V6_S2) == V6_S2_SHA256 == current["active"][V6_S2]
    assert manifests.sha256(ROOT / S03) == S03_SHA256 == current["active"][S03]
    assert current["active"][S02] == s03["active"][S02] == manifests.sha256(ROOT / S02)
    assert base["active"].items() <= current["active"].items()
    assert {k: v for k, v in v6_4.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }

    expected_added = {
        "tests/agent_v6/test_v6_5_fixes.py",
    }
    allowed_changed = {
        "configs/agent_v6/system_prompt.md",
        "src/pavement_knowledge/agent_v6/context_manager.py",
        "src/pavement_knowledge/agent_v6/domain_adapter.py",
        "src/pavement_knowledge/agent_v6/guardrails.py",
        "src/pavement_knowledge/agent_v6/loop.py",
        "src/pavement_knowledge/agent_v6/project_memory.py",
        "src/pavement_knowledge/agent_v6/schemas.py",
        "src/pavement_knowledge/agent_v6/status_bar.py",
        "src/pavement_knowledge/agent_v6/subagents.py",
        "src/pavement_knowledge/agent_v6/tools.py",
        "src/pavement_knowledge/agent_v6/transport.py",
        "src/pavement_knowledge/agent_v6/verifiers.py",
        "tests/agent_v6/test_experience_bank.py",
        "tests/agent_v6/test_server_v6.py",
        "tests/agent_v6/test_supplemental_tables.py",
        "tests/agent_v6/test_v6_release.py",
    }
    for name, digest in v6_4["active"].items():
        if name not in allowed_changed:
            assert current["active"][name] == digest

    added = current["active"].keys() - v6_4["active"].keys() - {V6_4}
    changed = {
        name for name in current["active"].keys() & v6_4["active"].keys()
        if current["active"][name] != v6_4["active"][name]
    }
    assert added == expected_added
    assert changed <= allowed_changed
    if manifests.LOCK == V6_5:
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize(
    "name",
    [
        S03,
        V6_S2,
        V6_S3,
        V6_S4,
        V6_S5,
        V6_S6,
        V6_WB,
        V6_WB2,
        V6_1,
        V6_2,
        V6_3,
        V6_4,
        "src/pavement_knowledge/agent_v6/loop.py",
        "src/pavement_knowledge/agent_v6/verifiers.py",
        "src/pavement_knowledge/agent_v6/guardrails.py",
        "src/pavement_knowledge/agent_v6/domain_adapter.py",
        "src/pavement_knowledge/agent_v6/document_excerpts.py",
        "src/pavement_knowledge/agent_v6/supplemental_tables.py",
        "src/pavement_knowledge/agent_v6/observability.py",
        "src/pavement_knowledge/agent_v6/eval_harness.py",
        "src/pavement_knowledge/agent_v6/knowledge_index.py",
        "src/pavement_knowledge/agent_v6/case_prototypes.py",
        "src/pavement_knowledge/agent_v6/project_memory.py",
        "src/pavement_knowledge/agent_v6/event_bus.py",
        "src/pavement_knowledge/agent_v6/async_jobs.py",
        "src/pavement_knowledge/agent_v6/hitl_queue.py",
        "src/pavement_knowledge/agent_v6/judge_eval.py",
        "src/pavement_knowledge/agent_v6/subagents.py",
        "src/pavement_knowledge/agent_v6/reviewer_loop.py",
        "src/pavement_knowledge/agent_v6/experience_bank.py",
        "src/pavement_knowledge/agent_v6/evolution_loop.py",
        "src/pavement_knowledge/agent_v6/server_v6.py",
        "configs/agent_v6/system_prompt.md",
        "configs/agent_v6/eval/memory_rag_tasks.json",
        "configs/agent_v6/eval/async_hitl_tasks.json",
        "configs/agent_v6/eval/multi_agent_tasks.json",
        "configs/agent_v6/eval/evolution_tasks.json",
        "scripts/agent_v6/run_eval.py",
        "scripts/agent_v6/run_evolution.py",
        "scripts/agent_v6/run_server.py",
        "tests/agent_v6/test_inquiry_and_params_fixes.py",
        "tests/agent_v6/test_supplemental_tables.py",
        "tests/agent_v6/test_v6_4_improvements.py",
        "tests/agent_v6/test_v6_4_audit.py",
        "tests/agent_v6/test_v6_5_fixes.py",
        "app/agent_v6/index.html",
        "app/agent_v6/styles.css",
        "app/agent_v6/app.js",
        "app/agent_v6/markdown.js",
        "app/agent_v6/artifact_views.js",
        "app/agent_v6/project_dialogs.js",
    ],
)
def test_workbench_manifest_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
