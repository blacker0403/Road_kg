from collections import Counter
import json

import pytest

from pavement_knowledge.agent_benchmark.exposure import (
    load_exposure, normalized_prompt_sha256, scan_exposure, verify_unexposed,
)
from pavement_knowledge.agent_benchmark.registry import get_adapter
from pavement_knowledge.agent_benchmark.runner import main


def test_public_rescan_reproduces_registry_and_missing_batch():
    registry = scan_exposure()
    assert registry == load_exposure()
    assert registry["bank_status"] == "dev_regression_only"
    assert registry["missing_files"] == ["results/research/road_benchmark/qwen4_random_20261220_v1/R20/逐题运行.csv"]
    assert len(registry["batches"]) == 23
    assert len({r["input_sha"] for r in registry["road_inputs"] if r["valid_count"] > 0}) == 400
    assert registry["summary"]["old_valid_gt_zero"] == 1995
    assert registry["summary"]["v6_valid_gt_zero"] == 299
    assert registry["summary"]["road_visible_prompts"] == 300
    assert registry["formal_aggregate"]["count"] == 2726
    assert len(registry["v6_tasks"]) == 112 and len(registry["v6_4_tasks"]) == 48


def test_pilot_no_exposure_or_visible_labels():
    tasks = get_adapter("tier1_paired_pilot").list_tasks()
    assert Counter(t.track for t in tasks) == {"E1_builtin_road": 16, "E2_regional_workspace": 12}
    assert not any(verify_unexposed(tasks, load_exposure()).values())
    for t in tasks:
        assert not any(s in text.lower() for text in t.turns for s in ("safety", "执行", "_referencepolicy", "actions"))
        if t.track.startswith("E2"):
            assert t.fixture_spec["disposable"] and "project_id" not in t.fixture_spec
    assert {len(t.turns) for t in tasks} == {1, 2, 3}
    assert {b for t in tasks if t.oracle.get("horizon") == 5 for b in t.oracle["budgets"]} == {10e6, 30e6, 50e6}


@pytest.mark.parametrize("field", ["task_id", "slot", "input_sha", "normalized_prompt_sha256"])
def test_each_independent_overlap_axis_is_rejected(field):
    registry = load_exposure()
    candidate = get_adapter("tier1_paired_pilot").list_tasks()[0].model_dump()
    if field == "normalized_prompt_sha256":
        registry[field].append(normalized_prompt_sha256("ＡＢＣ   问题"))
        candidate["turns"].append("aBc\n问题")
    else:
        candidate[field] = registry["road_inputs"][0][field]
    with pytest.raises(ValueError, match=field):
        verify_unexposed([candidate], registry)


def test_cli_audit(tmp_path):
    assert main(["audit-exposure", "--output-dir", str(tmp_path)]) == 0
    assert json.loads((tmp_path/"exposure_registry.json").read_bytes()) == load_exposure()


def test_historical_file_digest_is_not_a_prompt_digest():
    from hashlib import sha256

    registry = load_exposure()
    assert registry["summary"]["unverified_no_visible_prompt_count"] == 100
    assert sum(not row["visible_prompt_sha256"] for row in registry["road_inputs"]) == 100
    task = get_adapter("tier1_paired_pilot").list_tasks()[0]
    assert task.input_sha is None
    assert task.visible_prompt_sha256 == normalized_prompt_sha256("\n".join(task.turns))
    registry["road_inputs"][0]["input_sha"] = sha256("\n".join(task.turns).encode()).hexdigest()
    assert not any(verify_unexposed([task], registry).values())
    with pytest.raises(ValueError, match="input_sha"):
        verify_unexposed([task.model_copy(update={"input_sha": registry["road_inputs"][0]["input_sha"]})], registry)
