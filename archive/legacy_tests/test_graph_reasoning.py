"""Unit and integration tests for Stage P12 Knowledge Graph Equivalence & Derived Rules (DK01-DK07)."""

from __future__ import annotations

import json

from pavement_knowledge.config import find_project_root
from pavement_knowledge.reasoning.derived_rules import (
    evaluate_dk01_comparable,
    evaluate_dk02_observed_delta,
    evaluate_dk03_repeated_distress,
    evaluate_dk04_newly_recorded_distress,
    evaluate_dk05_event_between,
    evaluate_dk06_record_conflict,
    evaluate_dk07_missing_evidence,
)


def _sample_insp(**overrides):
    base = {
        "inspection_id": "INSP_1",
        "route_id": "S51_YUNLUO",
        "direction_code": "UP",
        "lane_code": "A",
        "start_stake_m": 36400.0,
        "end_stake_m": 36500.0,
        "evaluation_year": 2022,
        "source_table_type": "PQI",
        "pavement_type": "asphalt",
        "distress_observation_status": "inspected_no_distress",
        "available_time_status": "unknown_retrospective",
        "pqi": 91.2,
        "pci_standard": 93.0,
        "pssi": None,
        "source_record_id": "SREC_1",
    }
    return base | overrides


def test_p12_dk01_to_dk07_positive_negative_unknown_and_strict_gates():
    i1 = _sample_insp(inspection_id="INSP_2022", evaluation_year=2022, pqi=90.0, pci_standard=92.0)
    i2 = _sample_insp(inspection_id="INSP_2023", evaluation_year=2023, pqi=92.5, pci_standard=94.0, source_record_id="SREC_2")

    # DK01 & DK02 positive
    r1 = evaluate_dk01_comparable("SEG_1", i1, i2, "pqi")
    assert r1["derivation_status"] == "derived"
    r2 = evaluate_dk02_observed_delta("SEG_1", i1, i2, "pqi")
    assert r2["derivation_status"] == "derived" and r2["value"] == 2.5
    assert r2["is_causal_effect_claimed"] is False

    # DK02 unknown on missing PSSI, strict_as_of blocked
    r2_miss = evaluate_dk02_observed_delta("SEG_1", i1, i2, "pssi")
    assert r2_miss["derivation_status"] == "unknown"
    r1_strict = evaluate_dk01_comparable("SEG_1", i1, i2, "pqi", mode="strict_as_of", as_of_year=2023, as_of_date="2023-12-31")
    assert r1_strict["derivation_status"] == "unknown"

    # DK01 negative on cross-lane or cement mismatch
    r1_neg = evaluate_dk01_comparable("SEG_1", i1, _sample_insp(inspection_id="INSP_B", lane_code="B", evaluation_year=2023), "pqi")
    assert r1_neg["derivation_status"] == "not_applicable"

    # DK03 & DK04 distress rules (patch traces ignored, missing prior inspection -> unknown)
    p1 = _sample_insp(inspection_id="PCI_1", evaluation_year=2022, source_table_type="asphalt_PCI")
    p2 = _sample_insp(inspection_id="PCI_2", evaluation_year=2023, source_table_type="asphalt_PCI", distress_observation_status="inspected_with_distress")
    d_patch = [{"distress_record_id": "D0", "distress_code": "PATCH_BLOCK", "is_patch_trace": True, "measured_value": 5.0, "unit": "m2"}]
    d_crack = [{"distress_record_id": "D1", "distress_code": "LONG_CRACK", "is_patch_trace": False, "measured_value": 3.2, "unit": "m"}]

    assert evaluate_dk03_repeated_distress("SEG_1", p1, p2, d_crack, d_crack, "LONG_CRACK")["derivation_status"] == "derived"
    assert evaluate_dk03_repeated_distress("SEG_1", p1, p2, d_patch, d_patch, "PATCH_BLOCK")["derivation_status"] == "not_applicable"
    assert evaluate_dk04_newly_recorded_distress("SEG_1", p1, p2, [], d_crack, "LONG_CRACK")["derivation_status"] == "derived"
    assert evaluate_dk04_newly_recorded_distress("SEG_1", None, p2, [], d_crack, "LONG_CRACK")["derivation_status"] == "unknown"

    # DK05 candidate vs same-year unknown vs conflict (never upgrades candidate annotation to confirmed construction!)
    i_2021 = _sample_insp(inspection_id="I21", evaluation_year=2021)
    ev_2022 = {
        "event_id": "MEVT_1",
        "route_id": "S51_YUNLUO",
        "direction_code": "UP",
        "lane_code": "A",
        "start_stake_m": 36400.0,
        "end_stake_m": 36500.0,
        "reported_year": 2022,
        "event_status": "reported",
        "available_time_status": "unknown_retrospective",
        "source_record_id": "SREC_E1",
    }
    assert evaluate_dk05_event_between("SEG_1", i_2021, i2, ev_2022)["derivation_status"] == "candidate"
    assert evaluate_dk05_event_between("SEG_1", i1, i2, ev_2022)["derivation_status"] == "unknown"
    assert evaluate_dk05_event_between("SEG_1", i_2021, i2, dict(ev_2022, event_status="conflict"))["derivation_status"] == "conflict"

    # DK06 structure thickness conflict
    s_conf = [{"structure_id": "STR_1", "surface_thickness_cm": 9.0, "parsed_surface_layers_sum_cm": 10.0, "has_thickness_conflict": True, "source_record_id": "SREC_S1"}]
    assert evaluate_dk06_record_conflict("STR_1", s_conf, "structure_thickness")["derivation_status"] == "conflict"

    # DK07 unverified rule never asserts gap
    assert (
        evaluate_dk07_missing_evidence("SEG_1", "TRT_UNVERIFIED_4CM_GAC16", {}, [], {}, {})["derivation_status"]
        == "unknown"
    )


def test_p12_evaluation_outputs_and_traceability():
    root = find_project_root()
    manifest_file = root / "results/research/graph_reasoning/run_manifest.json"
    assert manifest_file.is_file(), "Run scripts/experiments/evaluate_reasoning.py first"
    manifest = json.loads(manifest_file.read_text("utf-8"))
    assert manifest["gate_status"] == "PASS"
    assert manifest["sql_cypher_exact_equivalence_rate_test"] == 1.0
    assert manifest["dk_test_traceability_rate"] == 1.0
    assert manifest["dk_test_macro_f1"] >= 0.85
