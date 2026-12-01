"""Deterministic Derived Knowledge Engine (DK01-DK07) for Stage P12.

Produces traceable `DerivedAssertion` dictionaries without mutating raw DuckDB tables or Neo4j fact nodes.
Strictly enforces dual-clock (`strict_as_of` vs `retrospective`) gating on all premises and rules.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from pavement_knowledge.alignment.spatial import (
    check_spatial_compatibility,
    compute_half_open_overlap,
)
from pavement_knowledge.alignment.temporal import (
    classify_event_inspection_order,
    filter_records_as_of,
)
from pavement_knowledge.reasoning.rule_engine import infer

INDICATOR_META: dict[str, tuple[str, set[str]]] = {
    "pqi": ("index_0_100", {"PQI"}),
    "rqi": ("index_0_100", {"PQI"}),
    "rdi": ("index_0_100", {"PQI"}),
    "sri": ("index_0_100", {"PQI"}),
    "pssi": ("index_0_100", {"PQI"}),
    "pci_standard": ("index_0_100", {"asphalt_PCI", "cement_PCI", "PQI"}),
    "pci_repaired": ("index_0_100", {"asphalt_PCI", "cement_PCI", "PQI"}),
    "mqi": ("index_0_100", {"MQI"}),
}


def load_dk_registry(root: Path) -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load(
        (root / "ontology/rules/derived_knowledge_rules.yaml").read_text("utf-8")
    )
    return {r["rule_id"]: r for r in doc["rules"]}


def _make_assertion(
    *,
    rule_id: str,
    rule_version: str,
    subject_id: str,
    predicate: str,
    value: Any,
    unit: str | None,
    premise_ids: Sequence[str],
    source_ids: Sequence[str],
    time_scope: Mapping[str, Any],
    knowledge_time_mode: str,
    derivation_status: str,
    quality_status: str,
    reason: str,
) -> dict[str, Any]:
    clean_premises = sorted({str(p) for p in premise_ids if p})
    clean_sources = sorted({str(s) for s in source_ids if s})
    sig = json.dumps(
        [
            rule_id,
            rule_version,
            subject_id,
            predicate,
            clean_premises,
            dict(time_scope),
            knowledge_time_mode,
            derivation_status,
        ],
        sort_keys=True,
        ensure_ascii=False,
    )
    aid = f"DRV_{rule_id}_{hashlib.sha256(sig.encode('utf-8')).hexdigest()[:12]}"
    return {
        "assertion_id": aid,
        "subject_id": subject_id,
        "predicate": predicate,
        "value": value,
        "unit": unit,
        "rule_id": rule_id,
        "rule_version": rule_version,
        "premise_ids": clean_premises,
        "source_ids": clean_sources,
        "time_scope": dict(time_scope),
        "knowledge_time_mode": knowledge_time_mode,
        "derivation_status": derivation_status,  # derived | candidate | not_applicable | conflict | unknown
        "quality_status": quality_status,
        "reason": reason,
        "is_causal_effect_claimed": False,
    }


def _check_strict_gate(
    records: Sequence[Mapping[str, Any]],
    mode: str,
    as_of_year: int,
    as_of_date: str | None,
    valid_year_field: str = "evaluation_year",
) -> tuple[bool, str]:
    if mode != "strict_as_of":
        # Still check no future valid year leaks in retrospective cutoff
        for r in records:
            vy = r.get(valid_year_field)
            if vy is not None and int(vy) > as_of_year:
                return False, "future_valid_year"
        return True, "ok"
    allowed, excluded = filter_records_as_of(
        records,
        as_of_year=as_of_year,
        as_of_date=as_of_date,
        mode="strict_as_of",
        valid_year_field=valid_year_field,
        available_date_field="available_date",
    )
    if len(allowed) != len(records):
        reason = excluded[0]["reason"] if excluded else "unverified_availability"
        return False, reason
    return True, "ok"


def evaluate_dk01_comparable(
    subject_id: str,
    insp_before: Mapping[str, Any],
    insp_after: Mapping[str, Any],
    indicator: str,
    *,
    mode: str = "retrospective",
    as_of_year: int = 9999,
    as_of_date: str | None = None,
    rule_version: str = "1.0",
) -> dict[str, Any]:
    premises = [insp_before["inspection_id"], insp_after["inspection_id"]]
    sources = [insp_before.get("source_record_id"), insp_after.get("source_record_id")]
    y1, y2 = int(insp_before["evaluation_year"]), int(insp_after["evaluation_year"])
    t_scope = {"from_year": y1, "to_year": y2, "precision": "year"}

    gate_ok, gate_reason = _check_strict_gate(
        [insp_before, insp_after], mode, as_of_year, as_of_date, "evaluation_year"
    )
    if not gate_ok:
        st = "not_applicable" if gate_reason.startswith("future_") else "unknown"
        return _make_assertion(
            rule_id="DK01",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="comparable_observation",
            value=False if st == "not_applicable" else None,
            unit="ratio_0_1",
            premise_ids=premises,
            source_ids=sources,
            time_scope=t_scope,
            knowledge_time_mode=mode,
            derivation_status=st,
            quality_status=gate_reason,
            reason=gate_reason,
        )

    if indicator not in INDICATOR_META:
        return _make_assertion(
            rule_id="DK01",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="comparable_observation",
            value=False,
            unit="ratio_0_1",
            premise_ids=premises,
            source_ids=sources,
            time_scope=t_scope,
            knowledge_time_mode=mode,
            derivation_status="not_applicable",
            quality_status="unsupported_indicator",
            reason="unsupported_or_mismatched_indicator_definition",
        )

    _, allowed_tables = INDICATOR_META[indicator]
    if (
        insp_before.get("source_table_type") not in allowed_tables
        or insp_after.get("source_table_type") not in allowed_tables
    ):
        return _make_assertion(
            rule_id="DK01",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="comparable_observation",
            value=False,
            unit="ratio_0_1",
            premise_ids=premises,
            source_ids=sources,
            time_scope=t_scope,
            knowledge_time_mode=mode,
            derivation_status="not_applicable",
            quality_status="table_domain_mismatch",
            reason="source_table_type_incompatible_with_indicator",
        )

    if insp_before.get("pavement_type") != insp_after.get("pavement_type"):
        return _make_assertion(
            rule_id="DK01",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="comparable_observation",
            value=False,
            unit="ratio_0_1",
            premise_ids=premises,
            source_ids=sources,
            time_scope=t_scope,
            knowledge_time_mode=mode,
            derivation_status="not_applicable",
            quality_status="pavement_type_changed",
            reason="asphalt_cement_domain_mismatch",
        )

    compat = check_spatial_compatibility(
        insp_before["route_id"],
        insp_before["direction_code"],
        insp_before.get("lane_code") or "",
        insp_after["route_id"],
        insp_after["direction_code"],
        insp_after.get("lane_code"),
    )
    if not compat.is_compatible:
        return _make_assertion(
            rule_id="DK01",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="comparable_observation",
            value=False,
            unit="ratio_0_1",
            premise_ids=premises,
            source_ids=sources,
            time_scope=t_scope,
            knowledge_time_mode=mode,
            derivation_status="not_applicable",
            quality_status="spatial_incompatible",
            reason=compat.incompatibility_reason or "spatial_mismatch",
        )

    ov = compute_half_open_overlap(
        float(insp_before["start_stake_m"]),
        float(insp_before["end_stake_m"]),
        float(insp_after["start_stake_m"]),
        float(insp_after["end_stake_m"]),
    )
    if not ov.has_positive_overlap:
        return _make_assertion(
            rule_id="DK01",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="comparable_observation",
            value=0.0,
            unit="ratio_0_1",
            premise_ids=premises,
            source_ids=sources,
            time_scope=t_scope,
            knowledge_time_mode=mode,
            derivation_status="not_applicable",
            quality_status="disjoint_or_touching",
            reason="zero_interval_overlap",
        )

    if y1 >= y2:
        st = "unknown" if y1 == y2 else "not_applicable"
        return _make_assertion(
            rule_id="DK01",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="comparable_observation",
            value=None if st == "unknown" else False,
            unit="ratio_0_1",
            premise_ids=premises,
            source_ids=sources,
            time_scope=t_scope,
            knowledge_time_mode=mode,
            derivation_status=st,
            quality_status="temporal_order_not_increasing",
            reason="same_year_order_unknown" if y1 == y2 else "reversed_observation_years",
        )

    if not insp_before.get("lane_code") or not insp_after.get("lane_code") or ov.target_coverage_ratio < 0.80:
        return _make_assertion(
            rule_id="DK01",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="comparable_observation",
            value=ov.target_coverage_ratio,
            unit="ratio_0_1",
            premise_ids=premises,
            source_ids=sources,
            time_scope=t_scope,
            knowledge_time_mode=mode,
            derivation_status="candidate",
            quality_status="direction_level_or_partial_overlap",
            reason="unspecified_lane_or_partial_coverage",
        )

    return _make_assertion(
        rule_id="DK01",
        rule_version=rule_version,
        subject_id=subject_id,
        predicate="comparable_observation",
        value=ov.target_coverage_ratio,
        unit="ratio_0_1",
        premise_ids=premises,
        source_ids=sources,
        time_scope=t_scope | {"year_gap": y2 - y1},
        knowledge_time_mode=mode,
        derivation_status="derived",
        quality_status="verified_lane_comparable",
        reason="comparable_lane_observations_verified",
    )


def evaluate_dk02_observed_delta(
    subject_id: str,
    insp_before: Mapping[str, Any],
    insp_after: Mapping[str, Any],
    indicator: str,
    *,
    mode: str = "retrospective",
    as_of_year: int = 9999,
    as_of_date: str | None = None,
    rule_version: str = "1.0",
) -> dict[str, Any]:
    dk01 = evaluate_dk01_comparable(
        subject_id,
        insp_before,
        insp_after,
        indicator,
        mode=mode,
        as_of_year=as_of_year,
        as_of_date=as_of_date,
    )
    unit = INDICATOR_META.get(indicator, ("unknown", set()))[0]
    if dk01["derivation_status"] != "derived":
        st = "unknown" if dk01["derivation_status"] in ("unknown", "candidate") else "not_applicable"
        return _make_assertion(
            rule_id="DK02",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="observed_delta",
            value=None,
            unit=unit,
            premise_ids=[dk01["assertion_id"], *dk01["premise_ids"]],
            source_ids=dk01["source_ids"],
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status=st,
            quality_status=dk01["quality_status"],
            reason=f"dk01_not_derived:{dk01['reason']}",
        )

    v1, v2 = insp_before.get(indicator), insp_after.get(indicator)
    if v1 is None or v2 is None:
        return _make_assertion(
            rule_id="DK02",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="observed_delta",
            value=None,
            unit=unit,
            premise_ids=[dk01["assertion_id"], *dk01["premise_ids"]],
            source_ids=dk01["source_ids"],
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status="unknown",
            quality_status="indicator_value_null",
            reason=f"missing_{indicator}_measurement",
        )

    delta = round(float(v2) - float(v1), 4)
    return _make_assertion(
        rule_id="DK02",
        rule_version=rule_version,
        subject_id=subject_id,
        predicate="observed_delta",
        value=delta,
        unit=unit,
        premise_ids=[dk01["assertion_id"], *dk01["premise_ids"]],
        source_ids=dk01["source_ids"],
        time_scope=dk01["time_scope"] | {"indicator": indicator},
        knowledge_time_mode=mode,
        derivation_status="derived",
        quality_status="descriptive_delta_not_causal",
        reason="valid_comparable_pair_difference",
    )


def evaluate_dk03_repeated_distress(
    subject_id: str,
    insp_before: Mapping[str, Any],
    insp_after: Mapping[str, Any],
    distress_before: Sequence[Mapping[str, Any]],
    distress_after: Sequence[Mapping[str, Any]],
    target_distress_code: str,
    *,
    mode: str = "retrospective",
    as_of_year: int = 9999,
    as_of_date: str | None = None,
    rule_version: str = "1.0",
) -> dict[str, Any]:
    dk01 = evaluate_dk01_comparable(
        subject_id,
        insp_before,
        insp_after,
        "pci_standard",
        mode=mode,
        as_of_year=as_of_year,
        as_of_date=as_of_date,
    )
    if dk01["derivation_status"] != "derived":
        return _make_assertion(
            rule_id="DK03",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="repeated_observed_distress",
            value=None,
            unit="count_of_inspections",
            premise_ids=dk01["premise_ids"],
            source_ids=dk01["source_ids"],
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status=dk01["derivation_status"] if dk01["derivation_status"] == "unknown" else "not_applicable",
            quality_status=dk01["quality_status"],
            reason=dk01["reason"],
        )

    if any(
        r.get("distress_observation_status") in ("not_inspected", "not_in_pci_detail_sheet")
        for r in (insp_before, insp_after)
    ):
        return _make_assertion(
            rule_id="DK03",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="repeated_observed_distress",
            value=None,
            unit="count_of_inspections",
            premise_ids=dk01["premise_ids"],
            source_ids=dk01["source_ids"],
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status="unknown",
            quality_status="pci_detail_not_inspected",
            reason="distress_detail_unavailable",
        )

    b_hits = [
        d
        for d in distress_before
        if d["distress_code"] == target_distress_code
        and not d.get("is_patch_trace", False)
        and float(d["measured_value"]) > 0
    ]
    a_hits = [
        d
        for d in distress_after
        if d["distress_code"] == target_distress_code
        and not d.get("is_patch_trace", False)
        and float(d["measured_value"]) > 0
    ]
    if b_hits and a_hits:
        prem = [
            *dk01["premise_ids"],
            *(d["distress_record_id"] for d in b_hits + a_hits if d.get("distress_record_id")),
        ]
        return _make_assertion(
            rule_id="DK03",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="repeated_observed_distress",
            value={"distress_code": target_distress_code, "inspections_observed": 2},
            unit="count_of_inspections",
            premise_ids=prem,
            source_ids=dk01["source_ids"],
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status="derived",
            quality_status="discrete_inspections_only_not_continuous_claim",
            reason="distress_present_in_both_comparable_pci_inspections",
        )

    return _make_assertion(
        rule_id="DK03",
        rule_version=rule_version,
        subject_id=subject_id,
        predicate="repeated_observed_distress",
        value={"distress_code": target_distress_code, "repeated": False},
        unit="count_of_inspections",
        premise_ids=dk01["premise_ids"],
        source_ids=dk01["source_ids"],
        time_scope=dk01["time_scope"],
        knowledge_time_mode=mode,
        derivation_status="not_applicable",
        quality_status="verified_non_repeated",
        reason="distress_absent_in_at_least_one_inspection",
    )


def evaluate_dk04_newly_recorded_distress(
    subject_id: str,
    insp_before: Mapping[str, Any] | None,
    insp_after: Mapping[str, Any],
    distress_before: Sequence[Mapping[str, Any]],
    distress_after: Sequence[Mapping[str, Any]],
    target_distress_code: str,
    *,
    mode: str = "retrospective",
    as_of_year: int = 9999,
    as_of_date: str | None = None,
    rule_version: str = "1.0",
) -> dict[str, Any]:
    if insp_before is None or insp_before.get("distress_observation_status") in (
        "not_inspected",
        "not_in_pci_detail_sheet",
        None,
    ):
        return _make_assertion(
            rule_id="DK04",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="newly_recorded_distress",
            value=None,
            unit="measured_unit",
            premise_ids=[insp_after["inspection_id"]],
            source_ids=[insp_after.get("source_record_id")],
            time_scope={"from_year": None, "to_year": int(insp_after["evaluation_year"]), "precision": "year"},
            knowledge_time_mode=mode,
            derivation_status="unknown",
            quality_status="prior_pci_detail_missing",
            reason="prior_inspection_missing_cannot_confirm_newly_recorded",
        )

    dk01 = evaluate_dk01_comparable(
        subject_id,
        insp_before,
        insp_after,
        "pci_standard",
        mode=mode,
        as_of_year=as_of_year,
        as_of_date=as_of_date,
    )
    if dk01["derivation_status"] != "derived":
        return _make_assertion(
            rule_id="DK04",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="newly_recorded_distress",
            value=None,
            unit="measured_unit",
            premise_ids=dk01["premise_ids"],
            source_ids=dk01["source_ids"],
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status=dk01["derivation_status"] if dk01["derivation_status"] == "unknown" else "not_applicable",
            quality_status=dk01["quality_status"],
            reason=dk01["reason"],
        )

    b_hits = [
        d
        for d in distress_before
        if d["distress_code"] == target_distress_code
        and not d.get("is_patch_trace", False)
        and float(d["measured_value"]) > 0
    ]
    a_hits = [
        d
        for d in distress_after
        if d["distress_code"] == target_distress_code
        and not d.get("is_patch_trace", False)
        and float(d["measured_value"]) > 0
    ]
    if not b_hits and a_hits:
        total_val = round(sum(float(d["measured_value"]) for d in a_hits), 4)
        unit = a_hits[0].get("unit", "m2")
        prem = [*dk01["premise_ids"], *(d["distress_record_id"] for d in a_hits if d.get("distress_record_id"))]
        return _make_assertion(
            rule_id="DK04",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="newly_recorded_distress",
            value={"distress_code": target_distress_code, "measured_value": total_val},
            unit=unit,
            premise_ids=prem,
            source_ids=dk01["source_ids"],
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status="derived",
            quality_status="newly_recorded_in_sheet_not_onset_date",
            reason="absent_in_verified_prior_detail_present_in_later_detail",
        )

    return _make_assertion(
        rule_id="DK04",
        rule_version=rule_version,
        subject_id=subject_id,
        predicate="newly_recorded_distress",
        value={"distress_code": target_distress_code, "newly_recorded": False},
        unit="measured_unit",
        premise_ids=dk01["premise_ids"],
        source_ids=dk01["source_ids"],
        time_scope=dk01["time_scope"],
        knowledge_time_mode=mode,
        derivation_status="not_applicable",
        quality_status="not_newly_recorded",
        reason="already_present_earlier_or_absent_later",
    )


def evaluate_dk05_event_between(
    subject_id: str,
    insp_before: Mapping[str, Any],
    insp_after: Mapping[str, Any],
    event: Mapping[str, Any],
    *,
    mode: str = "retrospective",
    as_of_year: int = 9999,
    as_of_date: str | None = None,
    rule_version: str = "1.0",
) -> dict[str, Any]:
    dk01 = evaluate_dk01_comparable(
        subject_id,
        insp_before,
        insp_after,
        "pqi" if insp_before.get("source_table_type") == "PQI" else "pci_standard",
        mode=mode,
        as_of_year=as_of_year,
        as_of_date=as_of_date,
    )
    ev_id = event["event_id"]
    premises = [*dk01["premise_ids"], ev_id]
    sources = [*dk01["source_ids"], event.get("source_record_id") or event.get("sample_source_locator")]

    gate_ok, gate_reason = _check_strict_gate([event], mode, as_of_year, as_of_date, "reported_year")
    if not gate_ok or dk01["derivation_status"] != "derived":
        st = "unknown" if (not gate_ok and not gate_reason.startswith("future_")) or dk01["derivation_status"] == "unknown" else "not_applicable"
        return _make_assertion(
            rule_id="DK05",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="event_between_observations",
            value=None,
            unit="event_reference",
            premise_ids=premises,
            source_ids=sources,
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status=st,
            quality_status=gate_reason if not gate_ok else dk01["quality_status"],
            reason=gate_reason if not gate_ok else dk01["reason"],
        )

    compat = check_spatial_compatibility(
        insp_before["route_id"],
        insp_before["direction_code"],
        insp_before.get("lane_code") or "",
        event["route_id"],
        event["direction_code"],
        event.get("lane_code"),
        source_domain="maintenance",
    )
    ov = compute_half_open_overlap(
        float(insp_before["start_stake_m"]),
        float(insp_before["end_stake_m"]),
        float(event["start_stake_m"]),
        float(event["end_stake_m"]),
    )
    if not compat.is_compatible or not ov.has_positive_overlap:
        return _make_assertion(
            rule_id="DK05",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="event_between_observations",
            value=None,
            unit="event_reference",
            premise_ids=premises,
            source_ids=sources,
            time_scope=dk01["time_scope"],
            knowledge_time_mode=mode,
            derivation_status="not_applicable",
            quality_status="event_not_overlapping_or_incompatible",
            reason="event_outside_segment_or_wrong_lane",
        )

    if event.get("event_status") == "conflict":
        return _make_assertion(
            rule_id="DK05",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="event_between_observations",
            value=ev_id,
            unit="event_reference",
            premise_ids=premises,
            source_ids=sources,
            time_scope=dk01["time_scope"] | {"reported_year": int(event["reported_year"])},
            knowledge_time_mode=mode,
            derivation_status="conflict",
            quality_status="conflicting_maintenance_annotation",
            reason="event_has_cross_year_or_sheet_conflict",
        )

    ord_pre = classify_event_inspection_order(
        int(event["reported_year"]),
        int(insp_before["evaluation_year"]),
        event.get("start_date"),
        event.get("end_date"),
        insp_before.get("inspection_date"),
    )
    ord_post = classify_event_inspection_order(
        int(event["reported_year"]),
        int(insp_after["evaluation_year"]),
        event.get("start_date"),
        event.get("end_date"),
        insp_after.get("inspection_date"),
    )

    if "same_year_order_unknown" in (ord_pre, ord_post) or "during_event" in f"{ord_pre},{ord_post}":
        return _make_assertion(
            rule_id="DK05",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="event_between_observations",
            value=ev_id,
            unit="event_reference",
            premise_ids=premises,
            source_ids=sources,
            time_scope=dk01["time_scope"] | {"reported_year": int(event["reported_year"])},
            knowledge_time_mode=mode,
            derivation_status="unknown",
            quality_status="same_year_order_unknown",
            reason="annotation_year_equals_inspection_year_without_exact_dates",
        )

    if ord_pre == "before_event_exact_date" and ord_post == "after_event_exact_date" and event.get("lane_code"):
        return _make_assertion(
            rule_id="DK05",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="event_between_observations",
            value=ev_id,
            unit="event_reference",
            premise_ids=premises,
            source_ids=sources,
            time_scope=dk01["time_scope"] | {"reported_year": int(event["reported_year"]), "precision": "date"},
            knowledge_time_mode=mode,
            derivation_status="derived",
            quality_status="exact_dates_verified",
            reason="verified_construction_dates_strictly_between_inspections",
        )

    if ord_pre == "before_event_by_year" and ord_post == "after_event_by_year":
        # Candidate event from historical annotation (never upgraded to confirmed contract construction!)
        return _make_assertion(
            rule_id="DK05",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="event_between_observations",
            value=ev_id,
            unit="event_reference",
            premise_ids=premises,
            source_ids=sources,
            time_scope=dk01["time_scope"] | {"reported_year": int(event["reported_year"])},
            knowledge_time_mode=mode,
            derivation_status="candidate",
            quality_status="candidate_annotation_year_between_not_confirmed_contract",
            reason="strict_year_order_between_inspections_candidate_event",
        )

    return _make_assertion(
        rule_id="DK05",
        rule_version=rule_version,
        subject_id=subject_id,
        predicate="event_between_observations",
        value=None,
        unit="event_reference",
        premise_ids=premises,
        source_ids=sources,
        time_scope=dk01["time_scope"],
        knowledge_time_mode=mode,
        derivation_status="not_applicable",
        quality_status="outside_observation_window",
        reason="event_not_between_inspection_window",
    )


def evaluate_dk06_record_conflict(
    subject_id: str,
    records: Sequence[Mapping[str, Any]],
    conflict_domain: str,
    *,
    mode: str = "retrospective",
    as_of_year: int = 9999,
    as_of_date: str | None = None,
    rule_version: str = "1.0",
) -> dict[str, Any]:
    """Identify explicit contradictions without overwriting or majority-voting."""
    premises = [
        str(r.get("structure_id") or r.get("inspection_id") or r.get("event_id") or r.get("id"))
        for r in records
    ]
    sources = [
        str(r.get("source_record_id") or r.get("source_locator") or r.get("sample_source_locator") or "")
        for r in records
    ]

    if mode == "strict_as_of":
        valid_year_field = {
            "structure_thickness": "effective_year",
            "mqi_direction": "evaluation_year",
            "maintenance_event": "reported_year",
        }.get(conflict_domain, "evaluation_year")
        allowed, excluded = filter_records_as_of(
            records,
            as_of_year=as_of_year,
            as_of_date=as_of_date,
            mode=mode,
            valid_year_field=valid_year_field,
            available_date_field="available_date",
        )
        if excluded or not allowed:
            return _make_assertion(
                rule_id="DK06",
                rule_version=rule_version,
                subject_id=subject_id,
                predicate="potential_conflict",
                value=None,
                unit="conflict_bundle",
                premise_ids=[],
                source_ids=[],
                time_scope={"precision": "as_of", "as_of_date": as_of_date},
                knowledge_time_mode=mode,
                derivation_status="unknown",
                quality_status=excluded[0]["reason"] if excluded else "missing_conflict_premises",
                reason="records_unavailable_at_strict_cutoff",
            )

    conflicts_found: list[dict[str, Any]] = []
    if conflict_domain == "structure_thickness":
        for r in records:
            rep = r.get("surface_thickness_cm")
            l_sum = r.get("parsed_surface_layers_sum_cm")
            if r.get("has_thickness_conflict") or (
                rep is not None and l_sum is not None and abs(float(rep) - float(l_sum)) > 0.05
            ):
                conflicts_found.append(
                    {
                        "id": r.get("structure_id"),
                        "reported_cm": rep,
                        "layers_sum_cm": l_sum,
                    }
                )
    elif conflict_domain == "mqi_direction":
        by_key: dict[tuple[Any, ...], list[Mapping[str, Any]]] = {}
        for r in records:
            k = (r.get("route_id"), r.get("evaluation_year"), r.get("direction_code"), r.get("start_stake_m"), r.get("end_stake_m"))
            by_key.setdefault(k, []).append(r)
        for k, grp in by_key.items():
            vals = {r.get("mqi") for r in grp if r.get("mqi") is not None}
            if len(grp) > 1 and len(vals) > 1:
                conflicts_found.append(
                    {"scope": list(k), "conflicting_mqi_values": sorted(vals), "ids": [g["inspection_id"] for g in grp]}
                )
    elif conflict_domain == "maintenance_event":
        for r in records:
            if r.get("event_status") == "conflict":
                conflicts_found.append(
                    {"event_id": r.get("event_id"), "reason": r.get("conflict_reason"), "reported_year": r.get("reported_year")}
                )

    if conflicts_found:
        return _make_assertion(
            rule_id="DK06",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="potential_conflict",
            value=conflicts_found,
            unit="conflict_bundle",
            premise_ids=premises,
            source_ids=sources,
            time_scope={"domain": conflict_domain},
            knowledge_time_mode=mode,
            derivation_status="conflict",
            quality_status="explicit_source_contradiction_preserved",
            reason=f"detected_{conflict_domain}_contradiction",
        )

    return _make_assertion(
        rule_id="DK06",
        rule_version=rule_version,
        subject_id=subject_id,
        predicate="potential_conflict",
        value=[],
        unit="conflict_bundle",
        premise_ids=premises,
        source_ids=sources,
        time_scope={"domain": conflict_domain},
        knowledge_time_mode=mode,
        derivation_status="not_applicable",
        quality_status="no_contradiction_in_scope",
        reason="records_mutually_consistent",
    )


def evaluate_dk07_missing_evidence(
    subject_id: str,
    treatment_id: str,
    inputs: Mapping[str, Any],
    rules: Sequence[Mapping[str, Any]],
    fields: Mapping[str, Any],
    qualification: Mapping[str, Any],
    *,
    as_of_date: str | None = None,
    standard: str | None = None,
    mode: str = "retrospective",
    rule_version: str = "1.0",
) -> dict[str, Any]:
    """Reuse existing P4/P9 deterministic rule engine to surface missing required normative evidence."""
    strict = mode == "strict_as_of"
    res = infer(
        treatment_id,
        dict(inputs),
        rules,
        dict(fields),
        cutoff=as_of_date,
        standard=standard,
        strict=strict,
        qualification=dict(qualification),
    )
    active_traces = res["rules"]
    premises = [r["rule_id"] for r in active_traces]
    sources = [r["source_id"] for r in active_traces] + [r["clause_id"] for r in active_traces]

    if not active_traces:
        return _make_assertion(
            rule_id="DK07",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="missing_required_evidence",
            value=None,
            unit="field_list",
            premise_ids=[],
            source_ids=[],
            time_scope={"as_of_date": as_of_date, "treatment_id": treatment_id},
            knowledge_time_mode=mode,
            derivation_status="unknown",
            quality_status="no_audited_active_rule_in_scope",
            reason="no_eligible_audited_rule_cannot_assert_required_gap",
        )

    if res["status"] == "insufficient_information" and res["missing_fields"]:
        return _make_assertion(
            rule_id="DK07",
            rule_version=rule_version,
            subject_id=subject_id,
            predicate="missing_required_evidence",
            value=res["missing_fields"],
            unit="field_list",
            premise_ids=premises,
            source_ids=sources,
            time_scope={"as_of_date": as_of_date, "treatment_id": treatment_id},
            knowledge_time_mode=mode,
            derivation_status="derived",
            quality_status="verified_normative_evidence_gap",
            reason="audited_rule_requires_missing_inputs",
        )

    return _make_assertion(
        rule_id="DK07",
        rule_version=rule_version,
        subject_id=subject_id,
        predicate="missing_required_evidence",
        value=[],
        unit="field_list",
        premise_ids=premises,
        source_ids=sources,
        time_scope={"as_of_date": as_of_date, "treatment_id": treatment_id, "rule_status": res["status"]},
        knowledge_time_mode=mode,
        derivation_status="not_applicable",
        quality_status=f"rule_resolved_as_{res['status']}",
        reason="all_decisive_conditions_present",
    )
