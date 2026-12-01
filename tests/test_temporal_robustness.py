"""Regressions for the strict-date leaks found by P16 T4."""

from pavement_knowledge.alignment.matchers import run_alignment_matcher
from pavement_knowledge.reasoning.derived_rules import evaluate_dk06_record_conflict


def test_association_requires_availability_before_exact_cutoff():
    query = {
        "alignment_type": "inspection_to_maintenance", "route_id": "S14_XINYANG_EAST",
        "direction_code": "UP", "lane_code": "A", "start_stake_m": 600100.0, "end_stake_m": 600200.0,
        "target_year": 2023, "as_of_year": 2023, "as_of_date": "2023-06-01",
        "knowledge_time_mode": "strict_as_of", "require_clear_prior_event": True,
    }
    event = {
        "candidate_id": "SYNTH_LATE_EVENT", "route_id": query["route_id"], "direction_code": "UP", "lane_code": "A",
        "start_stake_m": 600100.0, "end_stake_m": 600200.0, "reported_year": 2022,
        "event_status": "reported", "available_time_status": "verified_contemporary",
        "available_from_year": 2023, "available_date": "2023-12-01",
    }
    decision, = run_alignment_matcher("E1-5", query, [event])
    assert decision.status == "unknown"
    assert decision.reason == "available_after_cutoff_date"
    available, = run_alignment_matcher("E1-5", query, [dict(event, available_date="2023-06-01")])
    assert available.status == "accepted"


def test_dk06_withholds_conflict_and_sources_until_the_source_is_available():
    record = {
        "structure_id": "SYNTH_STRUCTURE", "source_record_id": "SYNTH_SRC",
        "surface_thickness_cm": 6, "parsed_surface_layers_sum_cm": 8,
        "available_time_status": "verified_contemporary", "available_from_year": 2023,
        "available_date": "2023-12-01",
    }
    def check(date):
        return evaluate_dk06_record_conflict(
            record["structure_id"], [record], "structure_thickness",
            mode="strict_as_of", as_of_year=2023, as_of_date=date,
        )

    withheld = check("2023-06-01")
    assert withheld["derivation_status"] == "unknown"
    assert withheld["premise_ids"] == withheld["source_ids"] == []
    released = check("2023-12-01")
    assert released["derivation_status"] == "conflict"
    assert released["source_ids"] == ["SYNTH_SRC"]
