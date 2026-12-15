"""Tests for Stage P10 baseline freeze, non-destructive verification, and alignment pilot."""

from __future__ import annotations

import json

from pavement_knowledge.alignment.matchers import (
    derive_raw_source_reference_decisions,
    run_alignment_matcher,
)
from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import (
    UnionFindGroups,
    paired_group_bootstrap,
    read_jsonl,
    sha256_file,
)


def test_p10_union_find_connected_groups_and_paired_bootstrap():
    uf = UnionFindGroups()
    mapping = uf.assign_components(
        {
            "Q1": ["route:G80", "block:EBLK_0001"],
            "Q2": ["block:EBLK_0001", "group:CGRP_0002"],
            "Q3": ["group:CGRP_0002"],
            "Q4": ["route:S51", "block:EBLK_0081"],
        }
    )
    assert mapping["Q1"] == mapping["Q2"] == mapping["Q3"]
    assert mapping["Q4"] != mapping["Q1"]

    res = paired_group_bootstrap(
        [
            ("G1", 0.90, 0.70),
            ("G1", 0.85, 0.65),
            ("G2", 0.80, 0.60),
            ("G3", 0.95, 0.75),
        ],
        repeats=500,
        seed=42,
    )
    assert res["n_paired"] == 4
    assert res["groups"] == 3
    assert abs(res["mean_diff"] - 0.20) < 1e-9
    assert res["ci_low"] is not None and res["ci_high"] is not None


def test_p10_touching_endpoint_and_strict_availability_gates():
    query = {
        "query_id": "TEST_ALIGN_01",
        "alignment_type": "inspection_to_structure",
        "split": "dev",
        "group_id": "G2518:309",
        "route_id": "G2518_YUNLUO",
        "direction_code": "UP",
        "lane_code": "A",
        "start_stake_m": 309500.0,
        "end_stake_m": 309600.0,
        "target_year": 2023,
        "as_of_year": 2023,
        "knowledge_time_mode": "retrospective",
    }
    candidates = [
        {
            "candidate_id": "STR_TOUCH",
            "route_id": "G2518_YUNLUO",
            "direction_code": "UP",
            "lane_code": None,
            "start_stake_m": 309600.0,
            "end_stake_m": 309700.0,
            "has_thickness_conflict": False,
            "available_time_status": "unknown_retrospective",
            "source_locator": "loc1",
        },
        {
            "candidate_id": "STR_OPP_DIR",
            "route_id": "G2518_YUNLUO",
            "direction_code": "DOWN",
            "lane_code": None,
            "start_stake_m": 309500.0,
            "end_stake_m": 309600.0,
            "has_thickness_conflict": False,
            "available_time_status": "unknown_retrospective",
            "source_locator": "loc2",
        },
        {
            "candidate_id": "STR_VALID",
            "route_id": "G2518_YUNLUO",
            "direction_code": "UP",
            "lane_code": None,
            "start_stake_m": 309450.0,
            "end_stake_m": 309650.0,
            "has_thickness_conflict": False,
            "available_time_status": "unknown_retrospective",
            "source_locator": "loc3",
        },
    ]
    refs = {r["candidate_id"]: r["gold_status"] for r in derive_raw_source_reference_decisions(query, candidates)}
    assert refs == {
        "STR_TOUCH": "rejected",
        "STR_OPP_DIR": "rejected",
        "STR_VALID": "accepted",
    }
    preds_e15 = {p.source_record_key: p.status for p in run_alignment_matcher("E1-5", query, candidates)}
    assert preds_e15 == refs

    # In strict_as_of mode, unknown_retrospective must NOT be accepted
    strict_q = dict(query, knowledge_time_mode="strict_as_of", as_of_date="2023-12-31")
    preds_strict = {p.source_record_key: p.status for p in run_alignment_matcher("E1-5", strict_q, candidates)}
    assert preds_strict["STR_VALID"] == "unknown"


def test_p10_artifacts_and_frozen_hashes_intact():
    root = find_project_root()
    p10_dir = root / "results/research/baseline_validation"
    manifest_path = p10_dir / "baseline_manifest.json"
    assert manifest_path.is_file(), "Run scripts/experiments/freeze_baseline.py before P10 test verification"
    manifest = json.loads(manifest_path.read_text("utf-8"))

    assert manifest["source_manifest_audit"]["all_intact"] is True
    assert manifest["p8_offline_recompute_check"]["numerical_mismatches"] == 0
    assert manifest["p8_offline_recompute_check"]["original_files_untouched"] is True
    assert manifest["p9_isolated_regression_check"]["matches_p9_delivery_summary"] is True
    assert manifest["p9_isolated_regression_check"]["delivery_files_untouched"] is True
    assert manifest["pilot_summary"]["dev_queries"] == 32
    assert manifest["pilot_summary"]["test_routes_touched"] == 0
    assert set(manifest["pilot_summary"]["routes_used"]).issubset(
        {"G2518_YUNLUO", "S14_XINYANG_EAST", "S14_XINYANG_WEST"}
    )

    obs = read_jsonl(p10_dir / "pilot_observations.jsonl")
    assert len(obs) == 64  # 32 queries * 2 methods

    # Confirm P8 benchmark hash unchanged
    split_manifest = json.loads((root / "data/benchmark/split_manifest.json").read_text("utf-8"))
    assert sha256_file(root / "data/benchmark/benchmark.jsonl") == split_manifest["benchmark_sha256"]
