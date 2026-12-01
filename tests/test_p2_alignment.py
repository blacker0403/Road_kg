"""Unit and integration tests for P2 spatial interval matching, temporal ordering, and as-of gating."""

from __future__ import annotations

import duckdb
import pytest

from pavement_knowledge.alignment.spatial import (
    aggregate_length_weighted_indicator,
    check_spatial_compatibility,
    compute_half_open_overlap,
)
from pavement_knowledge.alignment.temporal import (
    classify_event_inspection_order,
    filter_records_as_of,
)
from pavement_knowledge.config import find_project_root


def test_half_open_interval_overlap_geometry_and_touching_endpoints() -> None:
    # Touching endpoint [50900, 51000) and [51000, 51100) -> strictly 0 overlap!
    touch = compute_half_open_overlap(50900.0, 51000.0, 51000.0, 51100.0)
    assert touch.has_positive_overlap is False
    assert touch.overlap_length_m == 0.0
    assert touch.target_coverage_ratio == 0.0
    assert touch.is_touching_endpoint_only is True

    # Hand-calculated partial overlap: target [36400, 36500) (100m), source [36358, 36797) (439m) -> overlap=100m, target_ratio=1.0
    full_cont = compute_half_open_overlap(36400.0, 36500.0, 36358.0, 36797.0)
    assert full_cont.overlap_length_m == pytest.approx(100.0)
    assert full_cont.target_coverage_ratio == pytest.approx(1.0)
    assert full_cont.source_coverage_ratio == pytest.approx(100.0 / 439.0, abs=1e-5)

    # Partial overlap: target [36300, 36400) (100m), source [36358, 36797) -> overlap = 42m, target_ratio = 0.42
    part = compute_half_open_overlap(36300.0, 36400.0, 36358.0, 36797.0)
    assert part.overlap_length_m == pytest.approx(42.0)
    assert part.target_coverage_ratio == pytest.approx(0.42)

    # Zero or negative length must raise ValueError
    with pytest.raises(ValueError):
        compute_half_open_overlap(51000.0, 51000.0, 50900.0, 51100.0)
    with pytest.raises(ValueError):
        compute_half_open_overlap(51000.0, 51100.0, 51200.0, 51100.0)


def test_spatial_compatibility_and_safe_length_weighting() -> None:
    # Cross-route rejected even if stakes match
    c_cross_route = check_spatial_compatibility("S14_XINYANG_EAST", "UP", "A", "S14_XINYANG_WEST", "UP", "A")
    assert c_cross_route.is_compatible is False
    assert c_cross_route.incompatibility_reason == "cross_route_mismatch"

    # Cross-lane rejected
    c_cross_lane = check_spatial_compatibility("S51_YUNLUO", "UP", "A", "S51_YUNLUO", "UP", "C")
    assert c_cross_lane.is_compatible is False

    # Unknown lane (MQI) becomes direction-level candidate, NOT verified lane measurement
    c_unknown_lane = check_spatial_compatibility("S51_YUNLUO", "UP", "A", "S51_YUNLUO", "UP", None, source_domain="maintenance")
    assert c_unknown_lane.is_compatible is True
    assert c_unknown_lane.match_confidence == "candidate_direction_level"

    # Multi-interval length weighting: [53300, 53317) @ 90.0 (17m) + [53317, 53400) @ 100.0 (83m) = 98.30
    w_val, cov = aggregate_length_weighted_indicator(
        metric_name="pci_standard",
        target_start_m=53300.0,
        target_end_m=53400.0,
        matched_slices=[(53200.0, 53317.0, 90.0), (53317.0, 53400.0, 100.0)],
        allowed_weightable_metrics={"pci_standard", "pqi"},
        non_splittable_metrics={"distress_measured_value"},
    )
    assert w_val == pytest.approx(98.3)
    assert cov == pytest.approx(1.0)

    # Overlapping >100% slices must raise ValueError
    with pytest.raises(ValueError, match="Overlapping"):
        aggregate_length_weighted_indicator(
            metric_name="pci_standard",
            target_start_m=53300.0,
            target_end_m=53400.0,
            matched_slices=[(53300.0, 53360.0, 90.0), (53340.0, 53400.0, 95.0)],
            allowed_weightable_metrics={"pci_standard"},
        )

    # Splitting extensive distress quantities must raise ValueError
    with pytest.raises(ValueError, match="extensive"):
        aggregate_length_weighted_indicator(
            metric_name="distress_measured_value",
            target_start_m=53300.0,
            target_end_m=53400.0,
            matched_slices=[(53300.0, 53400.0, 12.0)],
            allowed_weightable_metrics={"pci_standard"},
            non_splittable_metrics={"distress_measured_value"},
        )


def test_temporal_same_year_unknown_and_as_of_leakage_prevention() -> None:
    # Year-only same year -> order unknown
    assert classify_event_inspection_order(2023, 2023) == "same_year_order_unknown"
    assert classify_event_inspection_order(2023, 2022) == "before_event_by_year"
    assert classify_event_inspection_order(2023, 2024) == "after_event_by_year"
    # Exact dates resolve same-year order cleanly
    assert (
        classify_event_inspection_order(2023, 2023, "2023-05-01", "2023-05-20", "2023-10-15")
        == "after_event_exact_date"
    )

    sample_records = [
        # Verified 2021 record available in 2021 -> allowed in both modes at cutoff=2021
        {"id": "R1", "evaluation_year": 2021, "available_from_year": 2021, "available_time_status": "verified_contemporary"},
        # Unverified platform export (unknown_retrospective) for 2020 -> excluded in strict_as_of, allowed in retrospective
        {"id": "R2", "evaluation_year": 2020, "available_from_year": None, "available_time_status": "unknown_retrospective"},
        # Backfilled 2023 maintenance inside a 2020 snapshot -> excluded in BOTH modes at cutoff=2021!
        {"id": "R3", "evaluation_year": 2020, "reported_year": 2023, "available_from_year": 2021, "available_time_status": "verified_contemporary"},
        # Future 2024 inspection -> excluded in BOTH modes at cutoff=2021!
        {"id": "R4", "evaluation_year": 2024, "available_from_year": 2024, "available_time_status": "verified_contemporary"},
    ]

    strict_ok, strict_ex = filter_records_as_of(sample_records, as_of_year=2021, mode="strict_as_of")
    assert [r["id"] for r in strict_ok] == ["R1"]
    assert len(strict_ex) == 3

    retro_ok, retro_ex = filter_records_as_of(sample_records, as_of_year=2021, mode="retrospective")
    assert [r["id"] for r in retro_ok] == ["R1", "R2"]
    assert all(r["_knowledge_time_mode"] == "retrospective" for r in retro_ok)
    assert {e["record"]["id"] for e in retro_ex} == {"R3", "R4"}


def test_p2_real_duckdb_tables_coverage_and_yunluo_candidate_spot_check() -> None:
    root = find_project_root()
    db_path = root / "databases" / "pavement_knowledge.duckdb"
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        # 1. Verify segment_master ID format (e.g. S51_YUNLUO_UP_A_50900_51000) & common A/B count (8,962)
        sample_seg = con.execute(
            "SELECT segment_id, segment_length_m, is_common_ab_comparable_set FROM segment_master WHERE segment_id = 'S51_YUNLUO_UP_A_50900_51000'"
        ).fetchone()
        assert sample_seg == ("S51_YUNLUO_UP_A_50900_51000", 100.0, True)

        common_ab_cnt = con.execute(
            "SELECT COUNT(*) FROM segment_master WHERE is_common_ab_comparable_set = TRUE"
        ).fetchone()[0]
        assert common_ab_cnt == 8962

        # 2. Verify 100.0% structure coverage across ALL canonical segments without >100% overflow
        bad_struct_cov = con.execute(
            """
            SELECT sm.segment_id, COALESCE(SUM(m.coverage_ratio), 0.0) AS cov
            FROM segment_master sm
            LEFT JOIN segment_structure_mapping m ON sm.segment_id = m.segment_id
            WHERE sm.is_canonical_non_overlapping_grid = TRUE
            GROUP BY sm.segment_id
            HAVING ABS(COALESCE(SUM(m.coverage_ratio), 0.0) - 1.0) > 1e-4
            """
        ).fetchall()
        assert bad_struct_cov == []

        # 3. Verify S51_YUNLUO UP A K36+400-K36+500 (2020 1.2cm高韧超薄磨耗层) has same_year_order_unknown in 2020!
        s51_evt = con.execute(
            """
            SELECT reported_year, same_year_order_status, before_status, after_status, after_eval_year
            FROM event_inspection_temporal_links
            WHERE segment_id = 'S51_YUNLUO_UP_A_36400_36500' AND reported_year = 2020
            """
        ).fetchall()
        assert len(s51_evt) >= 1
        # Both lane-level PQI/PCI event and MQI direction-level candidate have same_year_order_unknown and no prior inspection before 2020
        assert all(r[1] == "same_year_order_unknown" for r in s51_evt)
        assert all(r[2] == "no_prior_inspection_in_dataset" for r in s51_evt)
        assert any(r[3] == "clear_after_by_year" and r[4] == 2021 for r in s51_evt)

        # 4. Verify unmatched Xinyang West 2024 K665+775-K669+370 segments are queryable via SQL
        unmatched_xyw = con.execute(
            """
            SELECT COUNT(*)
            FROM segment_master sm
            LEFT JOIN segment_traffic_mapping stm
              ON sm.segment_id = stm.segment_id AND stm.traffic_year = 2024
            WHERE sm.route_id = 'S14_XINYANG_WEST'
              AND sm.end_stake_m <= 669370
              AND stm.seg_traffic_map_id IS NULL
            """
        ).fetchone()[0]
        assert unmatched_xyw > 0
    finally:
        con.close()
