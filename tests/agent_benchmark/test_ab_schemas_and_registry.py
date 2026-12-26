from collections import Counter

import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_benchmark import (
    ArmSpec, BenchmarkTask, EvidenceGrade, ExecutionMode, TelemetryRecord, TrialRecord, VerificationScores,
)
from pavement_knowledge.agent_benchmark.registry import get_adapter, load_registry


def test_registry_has_exact_sources_and_counts():
    registry = load_registry()
    assert {k: v.task_count for k, v in registry.items()} == {
        "tier1_road_history": 400, "tier1_paired_pilot": 28, "tier1_road_dev_regression": 64,
        "tier2_v6_native": 112, "tier3_v6_4_mech": 48}
    assert len(EvidenceGrade) == 5 and len(ExecutionMode) == 5
    for name, spec in registry.items():
        tasks = get_adapter(name).list_tasks()
        assert len({t.task_id for t in tasks}) == len(tasks) == spec.task_count
        assert all(t.tier == spec.tier and t.suite == name for t in tasks)
        if spec.strata:
            assert Counter(t.track for t in tasks) == spec.strata
        assert "formal_holdout" not in spec.modes.values()


def test_pilot_contract_prevents_cross_backend_and_scripted_turns():
    task = get_adapter("tier1_paired_pilot").list_tasks()[-1]
    for patch in ({"fixture_spec": task.fixture_spec | {"project_id": "road_kg_default"}},
                  {"turns": [{"text": "问", "actions": []}]}, {"actions": []}):
        with pytest.raises(ValidationError):
            BenchmarkTask.model_validate(task.model_dump() | patch)
    with pytest.raises(ValidationError):
        ArmSpec(arm_id="a", stack_profile="legacy", backend_track=task.track, max_calls=2001)


def test_historical_and_mechanism_verdicts_cannot_be_upgraded():
    row = get_adapter("tier3_v6_4_mech").run()[0]
    for patch in ({"evidence_grade": "formal_holdout"}, {"execution_mode": "live_qwen_paired_pilot"},
                  {"track": "E2_regional_workspace", "telemetry": {"resolved_versions": {"decision_version": "v4"}}}):
        with pytest.raises(ValidationError):
            TrialRecord.model_validate(row.model_dump() | patch)


def test_real_cache_rate_and_unknown_cost():
    assert TelemetryRecord().cached_tokens is None
    assert TelemetryRecord(prompt_tokens=40, cached_tokens=5).cache_hit_rate_pct == 12.5
    for kwargs in ({"cached_tokens": 6, "prompt_tokens": 5}, {"evaluated": False}, {"wall_seconds": -1}):
        with pytest.raises(ValidationError):
            TelemetryRecord(**kwargs)
    with pytest.raises(ValidationError):
        VerificationScores(strict_pass=True, false_completion=True)
