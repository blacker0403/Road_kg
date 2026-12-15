"""Unit and integration tests for Stage P13 Case Retrieval Rankers & Pooling Isolation (RQ3)."""

from __future__ import annotations

import json

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import read_jsonl
from pavement_knowledge.retrieval.case_rankers import (
    classify_case_query_task,
    pre_maintenance_redundancy,
)


def test_p13_task_classifier_and_post_observation_blindness():
    # Changing post-maintenance PCI delta or historical treatment MUST NOT affect task classification or redundancy!
    pre_rut = {"pre_pci_standard": 88.0, "pre_rdi": 78.0, "pre_pavement_type": "asphalt", "pre_structure_category": "subgrade"}
    assert classify_case_query_task("某路段车辙明显，查询历史参考案例", pre_rut) == "rutting_focused"
    assert classify_case_query_task("结构基层补强参考案例", {"pre_pci_standard": 75.0}) == "structural_distress"
    assert classify_case_query_task("预防性养护经验", {"pre_pci_standard": 93.0, "pre_rdi": 92.0}) == "preventive_experience"

    scales = {
        "pre_pci_standard": 100,
        "pre_rqi": 100,
        "pre_rdi": 100,
        "pre_sri": 100,
        "pre_natural_traffic_veh_per_day": 50000,
        "pre_heavy_vehicle_ratio_pct": 100,
        "pre_service_age_years": 30,
        "pre_prior_treatment_count": 10,
    }
    c1 = {
        "case_id": "C1",
        "case_group_id": "G1",
        "spatial_eval_block_id": "B1",
        "retrospective_pre_state_features": pre_rut,
        "historical_action_and_post_observations": {"treatment_id": "TRT_A", "observed_pci_delta": 10.0},
    }
    c2_same_pre_diff_post = {
        "case_id": "C2",
        "case_group_id": "G1",
        "spatial_eval_block_id": "B1",
        "retrospective_pre_state_features": pre_rut,
        "historical_action_and_post_observations": {"treatment_id": "TRT_B", "observed_pci_delta": -5.0},
    }
    c3_identical_post = dict(
        c2_same_pre_diff_post,
        historical_action_and_post_observations={"treatment_id": "TRT_A", "observed_pci_delta": 10.0},
    )
    assert pre_maintenance_redundancy(c1, c2_same_pre_diff_post, scales) == pre_maintenance_redundancy(
        c1, c3_identical_post, scales
    )


def test_p13_pool_blindness_and_zero_leakage():
    root = find_project_root()
    p13_dir = root / "results/research/case_retrieval"
    manifest_file = p13_dir / "run_manifest.json"
    assert manifest_file.is_file(), "Run scripts/experiments/evaluate_case_retrieval.py first"
    manifest = json.loads(manifest_file.read_text("utf-8"))

    assert manifest["gate_status"] == "PASS"
    assert manifest["total_queries"] == 50
    assert manifest["p8_overlap_count"] == 0
    assert manifest["leakage_or_d_grade_violations"] == 0
    assert manifest["strict_as_of_returned_count"] == 0
    assert manifest["expert_human_review_status"] == "BLOCKED_PENDING_EXTERNAL_EXPERTS"

    pools = read_jsonl(p13_dir / "labeling_pool.jsonl")
    assert len(pools) == 50
    for p in pools:
        for cand in p["candidates"]:
            assert "historical_treatment" not in cand
            assert "observed_pci_delta" not in cand
            assert "score" not in cand
