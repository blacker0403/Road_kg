"""Automated unit and integration tests for Stage P11 Spatiotemporal Alignment (RQ1)."""

from __future__ import annotations

import csv
import json

from pavement_knowledge.alignment.matchers import (
    derive_raw_source_reference_decisions,
    run_alignment_matcher,
)
from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import read_jsonl


def test_p11_same_route_code_different_management_segments_and_conflicts():
    """Verify S14 East vs S14 West isolation, unknown lane MQI candidate status, and conflict preservation."""
    query = {
        "query_id": "UNIT_P11_S14",
        "alignment_type": "inspection_to_maintenance",
        "split": "dev",
        "group_id": "S14E:600",
        "route_id": "S14_XINYANG_EAST",
        "direction_code": "UP",
        "lane_code": "A",
        "start_stake_m": 600100.0,
        "end_stake_m": 600200.0,
        "target_year": 2023,
        "as_of_year": 2023,
        "require_clear_prior_event": True,
        "knowledge_time_mode": "retrospective",
    }
    candidates = [
        # Same route code S14, but different management segment S14_XINYANG_WEST -> MUST reject
        {
            "candidate_id": "EVT_S14_WEST",
            "route_id": "S14_XINYANG_WEST",
            "direction_code": "UP",
            "lane_code": "A",
            "start_stake_m": 600100.0,
            "end_stake_m": 600200.0,
            "reported_year": 2022,
            "event_status": "reported",
            "available_time_status": "unknown_retrospective",
            "source_locator": "loc_west",
        },
        # Unspecified lane from MQI sheet -> candidate only, never accepted as lane-level
        {
            "candidate_id": "EVT_MQI_NOLANE",
            "route_id": "S14_XINYANG_EAST",
            "direction_code": "UP",
            "lane_code": None,
            "start_stake_m": 600000.0,
            "end_stake_m": 600500.0,
            "reported_year": 2022,
            "event_status": "reported",
            "available_time_status": "unknown_retrospective",
            "source_locator": "loc_mqi",
        },
        # Same-year annotation without exact date when clear prior event is required -> unknown
        {
            "candidate_id": "EVT_SAME_YEAR",
            "route_id": "S14_XINYANG_EAST",
            "direction_code": "UP",
            "lane_code": "A",
            "start_stake_m": 600100.0,
            "end_stake_m": 600200.0,
            "reported_year": 2023,
            "event_status": "reported",
            "available_time_status": "unknown_retrospective",
            "source_locator": "loc_same_yr",
        },
        # Cross-year conflicting annotation -> conflict
        {
            "candidate_id": "EVT_CONFLICT",
            "route_id": "S14_XINYANG_EAST",
            "direction_code": "UP",
            "lane_code": "A",
            "start_stake_m": 600100.0,
            "end_stake_m": 600200.0,
            "reported_year": 2022,
            "event_status": "conflict",
            "available_time_status": "unknown_retrospective",
            "source_locator": "loc_conf",
        },
    ]
    preds = {p.source_record_key: p.status for p in run_alignment_matcher("E1-5", query, candidates)}
    refs = {r["candidate_id"]: r["gold_status"] for r in derive_raw_source_reference_decisions(query, candidates)}
    assert preds == {
        "EVT_S14_WEST": "rejected",
        "EVT_MQI_NOLANE": "candidate",
        "EVT_SAME_YEAR": "unknown",
        "EVT_CONFLICT": "conflict",
    }
    assert preds == refs


def test_p11_benchmark_and_results_integrity():
    root = find_project_root()
    p11_dir = root / "results/research/spatiotemporal_alignment"
    manifest_file = p11_dir / "run_manifest.json"
    assert manifest_file.is_file(), "Run scripts/experiments/evaluate_alignment.py first"
    manifest = json.loads(manifest_file.read_text("utf-8"))

    assert manifest["total_queries"] == 300
    assert manifest["p16_frozen_subset_count"] == 40
    assert manifest["hard_gate_e15_false_accepts"] == 0
    assert manifest["gate_status"] == "PASS"
    assert len(manifest["verified_raw_error_examples"]) >= 3

    bench = read_jsonl(root / "data/benchmark/research/alignment_benchmark.jsonl")
    dev_groups = {q["group_id"] for q in bench if q["split"] == "dev"}
    test_groups = {q["group_id"] for q in bench if q["split"] == "test"}
    assert not (dev_groups & test_groups)

    with (p11_dir / "method_comparison.csv").open(encoding="utf-8-sig", newline="") as h:
        rows = list(csv.DictReader(h))
    test_e15 = next(r for r in rows if r["split"] == "test" and r["scope"] == "ALL" and r["method"] == "E1-5")
    assert int(test_e15["accepted_fp"]) == 0
    assert float(test_e15["cross_dir_lane_error_rate"]) == 0.0
