"""O1 deterministic stationing, coverage, physical checks and artifact reconciliation."""
import json
from pathlib import Path

import pytest

from pavement_knowledge.agent_v6_4.road_engineering_primitives import (
    ROAD, audit_distress_spatial_coverage, audit_plan_numeric_and_spatial_consistency,
    compute_stake_interval_quantities, format_stake_m, parse_stake_m, verify_workzone_and_clearance_preconditions,
)


def test_stake_math_and_grid_cover():
    left = [("K164+950", "K165+200"), (165100, 165350), (165100, 165350)]
    right = [(164900, 165000), (165110, 165190), (165300, 165500)]
    assert parse_stake_m("K165+007") == 165007
    assert format_stake_m(165007) == "K165+007"
    assert compute_stake_interval_quantities(left, right)["intervals_m"] == [(164900, 165500)]
    shared = compute_stake_interval_quantities(left, right, operation="intersection")
    assert shared["intervals_m"] == [(164950, 165000), (165110, 165190), (165300, 165350)]
    q = compute_stake_interval_quantities(left, right, operation="difference", lane_count=2,
            lane_width_m=3.75, milling_depth_mm=40, overlay_depth_mm=50, unit_price_yuan_m2=12.5)
    assert q["intervals_m"] == [(165000, 165110), (165190, 165300)]
    assert q["length_m"] == 220 and q["unit_count"] == 3 and q["aligned_length_m"] == 300
    assert q["area_m2"] == 1650 and q["milling_volume_m3"] == 66 and q["overlay_volume_m3"] == 82.5
    assert q["reference_cost_yuan"] == 20625 and q["is_reference_cost_only"] is True
    assert compute_stake_interval_quantities(left, left, operation="difference")["length_m"] == 0


def test_m165_strict_posts_and_physical_inputs():
    for bad in ["M165", "K165+1000", "K165+07", "165.120", "165+120", -1, True, 165.12, float("inf")]:
        with pytest.raises(ValueError):
            parse_stake_m(bad)
    with pytest.raises(ValueError, match="公里桩"):
        parse_stake_m("K166+007", expected_km=165)
    for kwargs in (dict(lane_count=True), dict(lane_width_m=0), dict(unit_price_yuan_m2=float("nan")),
                   dict(unit_m=0), dict(overlay_depth_mm=-1)):
        with pytest.raises(ValueError):
            compute_stake_interval_quantities([(0, 100)], **kwargs)
    with pytest.raises(ValueError):
        compute_stake_interval_quantities([(100, 99)])


def test_m006_localized_distress_and_conflict():
    cells = [dict(start_m=900, end_m=1100, measured=True, distress=True),
             dict(start_m=1050, end_m=1200, measured=True, distress=True),
             dict(start_m=1200, end_m=1300, measured=True, distress=False),
             dict(start_m=1300, end_m=1400, measured=False, distress=True),
             dict(measured=True, localized=False, distress=True, length_m=80)]
    result = audit_distress_spatial_coverage((1000, 1500), cells)
    assert result["localized_distress_length_m"] == 200 and result["coverage_ratio"] == .4
    assert result["measured_length_m"] == 300 and result["unmeasured_length_m"] == 200
    assert result["unlocalized_reported_length_m"] == 80 and result["coverage_bounds"] == [.4, .8]
    assert result["overclaim_blocked"] is True
    whole = dict(start_m=1000, end_m=1500, measured=True, distress=True)
    assert audit_distress_spatial_coverage((1000, 1500), [whole])["overclaim_blocked"]
    whole["full_width"] = True
    assert not audit_distress_spatial_coverage((1000, 1500), [whole])["overclaim_blocked"]
    conflict = audit_distress_spatial_coverage((1000, 1500), [whole, cells[2]])
    assert conflict["conflicting_length_m"] == 100 and conflict["overclaim_blocked"]
    aggregate = audit_distress_spatial_coverage((1000, 1500), [dict(whole, length_m=30)])
    assert aggregate["unlocalized_length_m"] == 500 and aggregate["unmeasured_length_m"] == 0
    assert aggregate["overclaim_blocked"] and aggregate["unlocalized_reported_length_m"] == 30


def test_verbatim_cross_references_are_not_primary_thresholds():
    rules = ROAD["workzone_and_clearance"]
    path = Path("data/knowledge_v4_2/normative_corpus_v4_2.jsonl")
    corpus = {r["id"]: r for r in map(json.loads, path.read_bytes().splitlines())}
    for item in rules["anchors"]:
        row = corpus[item["id"]]
        assert item["standard_code"] == row["standard_code"]
        assert item["verbatim"] == (row.get("verbatim_text") or row["raw_text"])
        assert row["verbatim_check_status"] == "matched" and row["review_status"] == "approved"
    assert {r["standard_code"] for r in corpus.values()}.isdisjoint({"JTG H30-2015", "JTG B01-2014"})
    assert all(r["minimum"] is None and r["status"] == "unverified" for r in rules["thresholds"].values())


def test_g161_g162_missing_and_project_only_preconditions():
    v = verify_workzone_and_clearance_preconditions()
    assert v["status"] == v["workzone_diversion_status"] == v["clearance_status"] == "L1_unverified_precondition"
    assert set(v["checks"]) <= set(v["required_field_verification_items"])
    assert v["cannot_claim_half_width_or_contraflow"] is True
    data = dict(lane_width_m=3.6, emergency_shoulder_width_m=0, bridge_load_rating_t=45, tunnel_headroom_m=5)
    v = verify_workzone_and_clearance_preconditions(data, project_minima=data, overlay_depth_mm=50, milling_depth_mm=20)
    assert v["checks"]["tunnel_headroom_m"]["value"] == 4.97
    assert v["checks"]["bridge_load_rating_t"]["project_check"] == "meets_project_minimum"
    assert v["clearance_status"] == "L2_project_minimum_conflict"
    assert v["workzone_diversion_status"] == "L1_unverified_precondition" and v["cannot_claim_half_width_or_contraflow"]
    with pytest.raises(ValueError):
        verify_workzone_and_clearance_preconditions({"lane_width_m": True})


def test_plan_consistency_distinguishes_equal_length_km_shift_and_budget_cap():
    rows = [dict(start_m=165000, end_m=165100, area_m2=375, allocated_yuan=100,
                 unit_allocations=[{"allocated_yuan": 100}]),
            dict(start_m=165100, end_m=165200, area_m2=375, allocated_yuan=200)]
    claims = dict(intervals=[("K165+000", "K165+200")], scheduled_sections=2,
                  length_m=200, area_m2=750, total_cost_yuan=300, budget_yuan=310)
    assert audit_plan_numeric_and_spatial_consistency(rows, claims)["status"] == "consistent"
    bad = dict(claims, intervals=[("K166+000", "K166+200")], area_m2=1, total_cost_yuan=290, budget_yuan=290)
    audit = audit_plan_numeric_and_spatial_consistency(rows, bad)
    assert audit["status"] == "conflict" and audit["budget_delta_yuan"] == -10
    assert set(audit["issues"]) == {"stake_interval_mismatch", "area_m2_mismatch", "total_cost_yuan_mismatch", "budget_exceeded"}
    rows[0]["start_stake"] = "K166+000"
    assert "km_post_mismatch:0:start_stake" in audit_plan_numeric_and_spatial_consistency(rows, claims)["issues"]
    partial = audit_plan_numeric_and_spatial_consistency(rows[1:], {"overlay_volume_m3": 10, "length_m": 100})
    assert partial["status"] == "L1_partial" and partial["actual_totals"]["length_m"] == 100


def test_same_chainage_on_different_lanes_and_contradictory_claims():
    row = dict(start_m=1000, end_m=1100, lane="1", route="G80", allocated_yuan=100)
    rows = [row, dict(row, lane="2")]
    claims = dict(intervals=rows, length_m=200, total_cost_yuan=200)
    assert audit_plan_numeric_and_spatial_consistency(rows, claims)["status"] == "consistent"
    duplicate = audit_plan_numeric_and_spatial_consistency([row, row], claims)
    assert "overlapping_artifact_intervals" in duplicate["issues"]
    claims["intervals"] = [row, dict(rows[1], start_stake="K2+000")]
    assert "km_post_mismatch:claim_1:start_stake" in audit_plan_numeric_and_spatial_consistency(rows, claims)["issues"]
