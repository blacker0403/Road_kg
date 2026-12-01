"""Multi-source spatiotemporal alignment matchers (E1-0 to E1-5) and raw-source reference builder.

Reuses P2 `compute_half_open_overlap`, `check_spatial_compatibility`, `classify_event_inspection_order`,
and `filter_records_as_of` without duplicating any P1/P2 data cleaning pipeline.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from pavement_knowledge.alignment.spatial import (
    check_spatial_compatibility,
    compute_half_open_overlap,
)
from pavement_knowledge.alignment.temporal import (
    classify_event_inspection_order,
    filter_records_as_of,
)

FIVE_STATES = ("accepted", "candidate", "rejected", "conflict", "unknown")


@dataclass(frozen=True)
class AlignmentDecision:
    source_record_key: str
    status: str  # accepted | candidate | rejected | conflict | unknown
    overlap_length_m: float
    target_coverage: float
    source_coverage: float
    reason: str
    source_locator: str | None


def _source_year_for_domain(domain: str, candidate: Mapping[str, Any]) -> int | None:
    if domain in ("inspection_to_inspection", "inspection_to_mqi"):
        v = candidate.get("evaluation_year")
        return int(v) if v is not None else None
    if domain == "inspection_to_traffic":
        v = candidate.get("traffic_year")
        return int(v) if v is not None else None
    if domain == "inspection_to_maintenance":
        v = candidate.get("reported_year")
        return int(v) if v is not None else None
    # pavement_structures has unknown effective year in raw archive
    return None


def _evaluate_domain_temporal_and_quality(
    query: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    enforce_temporal: bool = True,
    enforce_conflict_quality: bool = True,
) -> tuple[str, str]:
    """Return (status_modifier, reason) among ('ok', 'candidate', 'conflict', 'unknown', 'rejected')."""
    domain = query["alignment_type"]
    mode = query.get("knowledge_time_mode", "retrospective")
    target_year = int(query["target_year"])
    cutoff_year = int(query.get("as_of_year") or target_year)
    cutoff_date = query.get("as_of_date")

    if enforce_temporal:
        if mode == "strict_as_of":
            # Verify dual-clock availability via P2 filter_records_as_of
            valid_field = {
                "inspection_to_structure": "effective_year",
                "inspection_to_traffic": "traffic_year",
                "inspection_to_mqi": "evaluation_year",
                "inspection_to_maintenance": "reported_year",
                "inspection_to_inspection": "evaluation_year",
            }[domain]
            allowed, excluded = filter_records_as_of(
                [candidate],
                as_of_year=cutoff_year,
                as_of_date=cutoff_date,
                mode="strict_as_of",
                valid_year_field=valid_field,
                available_date_field="available_date",
            )
            if not allowed:
                reason = excluded[0]["reason"] if excluded else "unavailable_in_strict_as_of"
                if reason.startswith("future_"):
                    return "rejected", reason
                return "unknown", reason

        if domain == "inspection_to_structure":
            # Structure intervals apply across years unless effective interval contradicts;
            # effective_time_status is 'unknown' in archive, valid in retrospective mode.
            pass
        elif domain == "inspection_to_traffic":
            ty = _source_year_for_domain(domain, candidate)
            if ty is None or ty != target_year:
                return "rejected", "traffic_year_mismatch"
        elif domain == "inspection_to_mqi":
            ey = _source_year_for_domain(domain, candidate)
            if ey is None or ey != target_year:
                return "rejected", "mqi_year_mismatch"
            if candidate.get("mqi") is None:
                return "unknown", "mqi_value_missing_in_sheet"
        elif domain == "inspection_to_maintenance":
            ry = _source_year_for_domain(domain, candidate)
            if ry is None:
                return "unknown", "missing_reported_year"
            if ry > cutoff_year:
                return "rejected", "future_maintenance_annotation"
            order = classify_event_inspection_order(
                event_year=ry,
                inspection_year=target_year,
                event_start_date=candidate.get("start_date"),
                event_end_date=candidate.get("end_date"),
                inspection_date=query.get("inspection_date"),
            )
            if query.get("require_clear_prior_event") and order == "same_year_order_unknown":
                return "unknown", "same_year_order_unknown"
        elif domain == "inspection_to_inspection":
            ey = _source_year_for_domain(domain, candidate)
            desired_year = int(query.get("comparison_year", target_year))
            if ey is None or ey != desired_year:
                return "rejected", "comparison_year_mismatch"
            if candidate.get("pavement_type") != query.get("target_pavement_type"):
                return "rejected", "incompatible_pavement_pci_domain"
            if candidate.get("source_table_type") != query.get("comparison_table_type"):
                return "rejected", "incompatible_indicator_table_type"

    if enforce_conflict_quality:
        if domain == "inspection_to_structure" and candidate.get("has_thickness_conflict"):
            return "conflict", "structure_surface_thickness_conflict"
        if domain == "inspection_to_mqi" and candidate.get("has_direction_conflict"):
            return "conflict", "mqi_duplicate_up_direction_conflict"
        if domain == "inspection_to_maintenance" and candidate.get("event_status") == "conflict":
            return "conflict", "maintenance_cross_year_or_table_conflict"
        if domain == "inspection_to_traffic" and candidate.get("spatial_granularity") == "full_corridor_shared_summary":
            # Corridor-level shared summary across S14 East/West: valid direction-level context, marked candidate
            if query.get("require_section_specific_traffic"):
                return "candidate", "full_corridor_shared_summary_granularity"

    return "ok", "temporal_and_quality_verified"


def run_alignment_matcher(
    method_id: str,
    query: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    *,
    nearest_threshold_m: float = 50.0,
    eps: float = 1e-6,
) -> list[AlignmentDecision]:
    """Evaluate a candidate pool for a single alignment query under method E1-0 .. E1-5 (and ablations)."""
    t_route = query["route_id"]
    t_dir = query["direction_code"]
    t_lane = query["lane_code"]
    t_start = float(query["start_stake_m"])
    t_end = float(query["end_stake_m"])
    target_year = int(query["target_year"])
    domain = query["alignment_type"]

    source_domain_tag = {
        "inspection_to_structure": "structure",
        "inspection_to_traffic": "traffic",
        "inspection_to_mqi": "inspection",
        "inspection_to_maintenance": "maintenance",
        "inspection_to_inspection": "inspection",
    }[domain]

    decisions: list[AlignmentDecision] = []

    if method_id in ("E1-1", "E1-1_domain_time"):
        # Nearest start stake within same management route; deterministic tie-break by source_record_key
        eligible_by_route: list[tuple[float, str, Mapping[str, Any]]] = []
        for cand in candidates:
            key = str(cand["candidate_id"])
            if cand["route_id"] != t_route:
                continue
            c_year = _source_year_for_domain(domain, cand)
            if method_id == "E1-1":
                expected_yr = int(query.get("comparison_year", target_year))
                if c_year is not None and c_year != expected_yr:
                    continue
            else:
                t_state, _ = _evaluate_domain_temporal_and_quality(
                    query, cand, enforce_temporal=True, enforce_conflict_quality=False
                )
                if t_state == "rejected":
                    continue
            dist = abs(float(cand["start_stake_m"]) - t_start)
            if dist <= nearest_threshold_m + eps:
                eligible_by_route.append((dist, key, cand))
        eligible_by_route.sort(key=lambda x: (x[0], x[1]))
        winner_key = eligible_by_route[0][1] if eligible_by_route else None

        for cand in candidates:
            key = str(cand["candidate_id"])
            c_start, c_end = float(cand["start_stake_m"]), float(cand["end_stake_m"])
            ov = (
                compute_half_open_overlap(t_start, t_end, c_start, c_end, eps=eps)
                if (t_end - t_start > eps and c_end - c_start > eps)
                else None
            )
            ov_len = ov.overlap_length_m if ov else 0.0
            t_cov = ov.target_coverage_ratio if ov else 0.0
            s_cov = ov.source_coverage_ratio if ov else 0.0
            if key == winner_key:
                decisions.append(
                    AlignmentDecision(
                        key,
                        "accepted",
                        ov_len,
                        t_cov,
                        s_cov,
                        f"nearest_start_stake_le_{nearest_threshold_m:g}m",
                        cand.get("source_locator"),
                    )
                )
            else:
                decisions.append(
                    AlignmentDecision(
                        key,
                        "rejected",
                        ov_len,
                        t_cov,
                        s_cov,
                        "not_nearest_or_outside_threshold",
                        cand.get("source_locator"),
                    )
                )
        return decisions

    for cand in candidates:
        key = str(cand["candidate_id"])
        loc = cand.get("source_locator")
        c_route = cand["route_id"]
        c_dir = cand["direction_code"]
        c_lane = cand.get("lane_code")
        c_start = float(cand["start_stake_m"])
        c_end = float(cand["end_stake_m"])

        if c_end - c_start <= eps or t_end - t_start <= eps:
            decisions.append(
                AlignmentDecision(key, "rejected", 0.0, 0.0, 0.0, "invalid_zero_or_negative_interval", loc)
            )
            continue

        ov = compute_half_open_overlap(t_start, t_end, c_start, c_end, eps=eps)

        # E1-0 / E1-0_domain_time: Exact route + start_stake_m + naive/domain year
        if method_id in ("E1-0", "E1-0_domain_time"):
            if c_route != t_route:
                decisions.append(AlignmentDecision(key, "rejected", 0.0, 0.0, 0.0, "cross_route_mismatch", loc))
                continue
            if abs(c_start - t_start) > eps:
                decisions.append(
                    AlignmentDecision(
                        key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "start_stake_not_exact", loc
                    )
                )
                continue
            if method_id == "E1-0":
                c_year = _source_year_for_domain(domain, cand)
                expected_yr = int(query.get("comparison_year", target_year))
                # Policy for yearless tables (structure): E1-0 accepts if start stake matches; otherwise requires exact year
                if c_year is not None and c_year != expected_yr:
                    decisions.append(
                        AlignmentDecision(
                            key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "naive_year_mismatch", loc
                        )
                    )
                    continue
            else:
                t_state, t_reason = _evaluate_domain_temporal_and_quality(
                    query, cand, enforce_temporal=True, enforce_conflict_quality=False
                )
                if t_state == "rejected":
                    decisions.append(
                        AlignmentDecision(
                            key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, t_reason, loc
                        )
                    )
                    continue
            decisions.append(
                AlignmentDecision(
                    key, "accepted", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "exact_start_stake_match", loc
                )
            )
            continue

        # E1-2 .. E1-5: Require same route and positive half-open overlap (touching endpoint -> rejected)
        if c_route != t_route:
            decisions.append(AlignmentDecision(key, "rejected", 0.0, 0.0, 0.0, "cross_route_mismatch", loc))
            continue

        if not ov.has_positive_overlap:
            reason = "touching_endpoint_zero_overlap" if ov.is_touching_endpoint_only else "disjoint_interval"
            decisions.append(AlignmentDecision(key, "rejected", 0.0, 0.0, 0.0, reason, loc))
            continue

        if method_id == "E1-2":
            # Interval overlap + naive year check where year exists (except maintenance<=target_year if retrospective)
            c_year = _source_year_for_domain(domain, cand)
            expected_yr = int(query.get("comparison_year", target_year))
            if domain in ("inspection_to_traffic", "inspection_to_mqi", "inspection_to_inspection"):
                if c_year is not None and c_year != expected_yr:
                    decisions.append(
                        AlignmentDecision(
                            key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "year_mismatch", loc
                        )
                    )
                    continue
            elif domain == "inspection_to_maintenance" and c_year is not None and c_year > expected_yr:
                decisions.append(
                    AlignmentDecision(
                        key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "future_year", loc
                    )
                )
                continue
            decisions.append(
                AlignmentDecision(
                    key, "accepted", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "interval_overlap_only", loc
                )
            )
            continue

        if method_id == "E1-3":
            if c_dir != t_dir:
                decisions.append(
                    AlignmentDecision(
                        key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "direction_mismatch", loc
                    )
                )
                continue
            c_year = _source_year_for_domain(domain, cand)
            expected_yr = int(query.get("comparison_year", target_year))
            if domain in ("inspection_to_traffic", "inspection_to_mqi", "inspection_to_inspection"):
                if c_year is not None and c_year != expected_yr:
                    decisions.append(
                        AlignmentDecision(
                            key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "year_mismatch", loc
                        )
                    )
                    continue
            elif domain == "inspection_to_maintenance" and c_year is not None and c_year > expected_yr:
                decisions.append(
                    AlignmentDecision(
                        key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "future_year", loc
                    )
                )
                continue
            decisions.append(
                AlignmentDecision(
                    key, "accepted", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "interval_plus_direction", loc
                )
            )
            continue

        # E1-4 & E1-5 (& single-factor ablations): check full spatial + lane/granularity compatibility
        has_dir_conflict = bool(cand.get("has_direction_conflict", False))
        compat = check_spatial_compatibility(
            target_route_id=t_route,
            target_direction=t_dir,
            target_lane=t_lane,
            source_route_id=c_route,
            source_direction=c_dir,
            source_lane=c_lane,
            source_has_direction_conflict=has_dir_conflict if method_id in ("E1-5", "E1-5_no_temporal") else False,
            source_domain=source_domain_tag,
        )
        if not compat.is_compatible:
            decisions.append(
                AlignmentDecision(
                    key,
                    "rejected",
                    ov.overlap_length_m,
                    ov.target_coverage_ratio,
                    ov.source_coverage_ratio,
                    compat.incompatibility_reason or "spatial_incompatible",
                    loc,
                )
            )
            continue

        if method_id == "E1-4":
            # Spatial + lane/granularity, with basic year filter, without full domain temporal/conflict/strict gates
            c_year = _source_year_for_domain(domain, cand)
            expected_yr = int(query.get("comparison_year", target_year))
            if domain in ("inspection_to_traffic", "inspection_to_mqi", "inspection_to_inspection"):
                if c_year is not None and c_year != expected_yr:
                    decisions.append(
                        AlignmentDecision(
                            key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "year_mismatch", loc
                        )
                    )
                    continue
            elif domain == "inspection_to_maintenance" and c_year is not None and c_year > expected_yr:
                decisions.append(
                    AlignmentDecision(
                        key, "rejected", ov.overlap_length_m, ov.target_coverage_ratio, ov.source_coverage_ratio, "future_year", loc
                    )
                )
                continue
            base_state = (
                "candidate"
                if compat.match_confidence == "candidate_direction_level"
                else "accepted"
            )
            decisions.append(
                AlignmentDecision(
                    key,
                    base_state,
                    ov.overlap_length_m,
                    ov.target_coverage_ratio,
                    ov.source_coverage_ratio,
                    f"spatial_lane_{compat.match_confidence}",
                    loc,
                )
            )
            continue

        # E1-5, E1-5_no_temporal, E1-5_no_conflict_check
        enforce_temp = method_id != "E1-5_no_temporal"
        enforce_conf = method_id != "E1-5_no_conflict_check"
        t_state, t_reason = _evaluate_domain_temporal_and_quality(
            query,
            cand,
            enforce_temporal=enforce_temp,
            enforce_conflict_quality=enforce_conf,
        )
        if t_state == "rejected":
            final_state = "rejected"
            final_reason = t_reason
        elif t_state == "unknown":
            final_state = "unknown"
            final_reason = t_reason
        elif t_state == "conflict" or compat.match_confidence == "conflict_unverified_direction":
            final_state = "conflict"
            final_reason = t_reason if t_state == "conflict" else "direction_conflict_unspecified_lane"
        elif t_state == "candidate" or compat.match_confidence == "candidate_direction_level":
            final_state = "candidate"
            final_reason = (
                t_reason
                if t_state == "candidate"
                else "direction_level_unspecified_lane_candidate"
            )
        elif domain == "inspection_to_inspection" and not ov.is_exact_bounds:
            # Shifted cross-year lane boundary (e.g., G80 53200-53317 vs 53200-53300): candidate unless exact/high overlap
            final_state = "candidate" if ov.target_coverage_ratio < 0.999 else "accepted"
            final_reason = "shifted_cross_year_lane_interval" if final_state == "candidate" else "verified_comparable_lane_interval"
        else:
            final_state = "accepted"
            final_reason = "verified_spatiotemporal_match"

        decisions.append(
            AlignmentDecision(
                key,
                final_state,
                ov.overlap_length_m,
                ov.target_coverage_ratio,
                ov.source_coverage_ratio,
                final_reason,
                loc,
            )
        )

    return decisions


def derive_raw_source_reference_decisions(
    query: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Derive independent reference labels directly from raw-sheet attributes (`raw_source_verified`)
    following the Section 2.1 annotation rubric in `docs/research_annotation_guidelines.md`."""
    t_route = query["route_id"]
    t_dir = query["direction_code"]
    t_lane = query["lane_code"]
    t_start = float(query["start_stake_m"])
    t_end = float(query["end_stake_m"])
    target_year = int(query["target_year"])
    cutoff_year = int(query.get("as_of_year") or target_year)
    domain = query["alignment_type"]
    mode = query.get("knowledge_time_mode", "retrospective")
    eps = 1e-6

    refs: list[dict[str, Any]] = []
    for cand in candidates:
        cid = str(cand["candidate_id"])
        c_start, c_end = float(cand["start_stake_m"]), float(cand["end_stake_m"])
        raw_len = min(t_end, c_end) - max(t_start, c_start)
        touching = abs(t_end - c_start) <= eps or abs(c_end - t_start) <= eps

        # 1. Route & geometry checks from raw coordinates
        if cand["route_id"] != t_route:
            status, reason = "rejected", "different_management_route"
        elif c_end - c_start <= eps:
            status, reason = "rejected", "zero_or_negative_raw_interval"
        elif raw_len <= eps:
            status = "rejected"
            reason = "touching_endpoint_only" if touching else "non_overlapping_stakes"
        elif cand["direction_code"] != t_dir:
            status, reason = "rejected", "opposite_direction_in_raw_sheet"
        elif cand.get("lane_code") not in (None, "") and cand.get("lane_code") != t_lane:
            status, reason = "rejected", "different_lane_in_raw_sheet"
        else:
            # Spatially overlapping and direction/lane compatible or direction-level
            # 2. Temporal & strict availability checks from raw metadata
            if domain == "inspection_to_traffic":
                if int(cand["traffic_year"]) > cutoff_year:
                    status, reason = "rejected", "future_traffic_year"
                elif int(cand["traffic_year"]) != target_year:
                    status, reason = "rejected", "non_matching_traffic_year"
                elif mode == "strict_as_of" and cand.get("available_time_status") != "verified_contemporary":
                    status, reason = "unknown", "unverified_contemporary_availability"
                elif cand.get("spatial_granularity") == "full_corridor_shared_summary" and query.get("require_section_specific_traffic"):
                    status, reason = "candidate", "shared_corridor_traffic_summary"
                else:
                    status, reason = "accepted", "raw_section_direction_traffic_verified"
            elif domain == "inspection_to_structure":
                if mode == "strict_as_of" and cand.get("available_time_status") != "verified_contemporary":
                    status, reason = "unknown", "unverified_structure_availability"
                elif cand.get("has_thickness_conflict"):
                    status, reason = "conflict", "raw_structure_sheet_thickness_conflict"
                else:
                    status, reason = "accepted", "raw_structure_interval_verified"
            elif domain == "inspection_to_mqi":
                if int(cand["evaluation_year"]) > cutoff_year:
                    status, reason = "rejected", "future_mqi_year"
                elif int(cand["evaluation_year"]) != target_year:
                    status, reason = "rejected", "non_matching_mqi_year"
                elif mode == "strict_as_of" and cand.get("available_time_status") != "verified_contemporary":
                    status, reason = "unknown", "unverified_mqi_availability"
                elif cand.get("has_direction_conflict"):
                    status, reason = "conflict", "raw_mqi_duplicate_up_direction_conflict"
                elif cand.get("mqi") is None:
                    status, reason = "unknown", "raw_mqi_column_blank"
                else:
                    # MQI is direction-level without lane_code -> candidate only, never lane measurement
                    status, reason = "candidate", "direction_level_mqi_no_lane_code"
            elif domain == "inspection_to_maintenance":
                ry = int(cand["reported_year"])
                if ry > cutoff_year:
                    status, reason = "rejected", "future_or_backfilled_maintenance_year"
                elif mode == "strict_as_of" and cand.get("available_time_status") != "verified_contemporary":
                    status, reason = "unknown", "unverified_event_availability"
                elif cand.get("event_status") == "conflict":
                    status, reason = "conflict", "raw_cross_year_or_sheet_event_conflict"
                elif query.get("require_clear_prior_event") and ry == target_year and not cand.get("start_date"):
                    status, reason = "unknown", "same_year_event_inspection_order_unknown"
                elif cand.get("lane_code") in (None, ""):
                    status, reason = "candidate", "mqi_unspecified_lane_maintenance_candidate"
                else:
                    status, reason = "accepted", "raw_lane_maintenance_annotation_verified"
            elif domain == "inspection_to_inspection":
                ey = int(cand["evaluation_year"])
                comp_yr = int(query.get("comparison_year", target_year))
                if ey > cutoff_year:
                    status, reason = "rejected", "future_inspection_year"
                elif ey != comp_yr:
                    status, reason = "rejected", "non_target_comparison_year"
                elif cand.get("pavement_type") != query.get("target_pavement_type"):
                    status, reason = "rejected", "raw_pavement_type_pci_domain_mismatch"
                elif cand.get("source_table_type") != query.get("comparison_table_type"):
                    status, reason = "rejected", "raw_table_indicator_domain_mismatch"
                elif mode == "strict_as_of" and cand.get("available_time_status") != "verified_contemporary":
                    status, reason = "unknown", "unverified_inspection_availability"
                elif cand.get("lane_code") in (None, ""):
                    status, reason = "candidate", "direction_level_inspection_no_lane"
                else:
                    cov = min(1.0, max(0.0, raw_len) / (t_end - t_start))
                    if cov < 0.999:
                        status, reason = "candidate", "partial_shifted_lane_interval"
                    else:
                        status, reason = "accepted", "raw_comparable_lane_inspection_verified"
            else:
                raise ValueError(f"Unknown alignment_type: {domain}")

        refs.append(
            {
                "candidate_id": cid,
                "gold_status": status,
                "gold_reason": reason,
                "raw_overlap_m": round(max(0.0, raw_len), 6),
                "source_locator": cand.get("source_locator"),
                "source_record_id": cand.get("source_record_id"),
            }
        )
    return refs


def score_query_alignment(
    query: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    references: Sequence[Mapping[str, Any]],
    predictions: Sequence[AlignmentDecision],
) -> dict[str, Any]:
    """Compute per-query alignment accuracy, false cross-lane/direction, temporal error, and state counts."""
    gold_by_id = {r["candidate_id"]: r for r in references}
    cand_by_id = {str(c["candidate_id"]): c for c in candidates}
    pred_by_id = {p.source_record_key: p for p in predictions}

    tp = fp = fn = 0
    cross_dir_or_lane_fp = 0
    temporal_fp = 0
    endpoint_or_disjoint_fp = 0
    conflict_tp = conflict_fp = conflict_fn = 0
    state_pairs: list[tuple[str, str]] = []

    for cid, gold in gold_by_id.items():
        g_state = gold["gold_status"]
        pred = pred_by_id[cid]
        p_state = pred.status
        cand = cand_by_id[cid]
        state_pairs.append((g_state, p_state))

        if g_state == "accepted" and p_state == "accepted":
            tp += 1
        elif g_state != "accepted" and p_state == "accepted":
            fp += 1
            if (
                cand["route_id"] != query["route_id"]
                or cand["direction_code"] != query["direction_code"]
                or (
                    cand.get("lane_code") not in (None, "")
                    and cand.get("lane_code") != query["lane_code"]
                )
                or (
                    cand.get("lane_code") in (None, "")
                    and query["alignment_type"] in ("inspection_to_mqi", "inspection_to_maintenance", "inspection_to_inspection")
                )
            ):
                cross_dir_or_lane_fp += 1
            if gold["raw_overlap_m"] <= 1e-6:
                endpoint_or_disjoint_fp += 1
            if any(
                tok in gold["gold_reason"]
                for tok in ("year", "future", "availability", "same_year")
            ):
                temporal_fp += 1
        elif g_state == "accepted" and p_state != "accepted":
            fn += 1

        if g_state == "conflict" and p_state == "conflict":
            conflict_tp += 1
        elif g_state != "conflict" and p_state == "conflict":
            conflict_fp += 1
        elif g_state == "conflict" and p_state != "conflict":
            conflict_fn += 1

    prec = tp / (tp + fp) if (tp + fp) > 0 else None
    rec = tp / (tp + fn) if (tp + fn) > 0 else None
    f1 = (2 * prec * rec / (prec + rec)) if (prec is not None and rec is not None and (prec + rec) > 0) else (0.0 if (tp + fp + fn) > 0 and (tp == 0) else None)
    miss_rate = fn / (tp + fn) if (tp + fn) > 0 else None
    cross_err_rate = cross_dir_or_lane_fp / (tp + fp) if (tp + fp) > 0 else 0.0
    temp_err_rate = temporal_fp / (tp + fp) if (tp + fp) > 0 else 0.0
    rejected_count = sum(1 for p in predictions if p.status in ("rejected", "unknown"))
    rejection_rate = rejected_count / len(predictions) if predictions else None
    has_accepted_or_cand = any(p.status in ("accepted", "candidate") for p in predictions)

    return {
        "query_id": query["query_id"],
        "alignment_type": query["alignment_type"],
        "split": query["split"],
        "group_id": query["group_id"],
        "sample_origin": query.get("sample_origin", "natural_random"),
        "stratum": query.get("stratum", "natural"),
        "knowledge_time_mode": query.get("knowledge_time_mode", "retrospective"),
        "candidate_count": len(candidates),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": prec,
        "recall": rec,
        "f1": f1,
        "miss_rate": miss_rate,
        "cross_dir_or_lane_fp": cross_dir_or_lane_fp,
        "cross_dir_or_lane_rate": cross_err_rate,
        "temporal_fp": temporal_fp,
        "temporal_error_rate": temp_err_rate,
        "endpoint_or_disjoint_fp": endpoint_or_disjoint_fp,
        "conflict_tp": conflict_tp,
        "conflict_fp": conflict_fp,
        "conflict_fn": conflict_fn,
        "rejection_rate": rejection_rate,
        "query_covered": float(has_accepted_or_cand),
        "state_pairs": state_pairs,
    }


def summarize_alignment_batch(query_scores: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute micro & macro P/R/F1, five-state Macro-F1, conflict F1, and error rates."""
    tp = sum(r["tp"] for r in query_scores)
    fp = sum(r["fp"] for r in query_scores)
    fn = sum(r["fn"] for r in query_scores)
    micro_p = tp / (tp + fp) if (tp + fp) > 0 else None
    micro_r = tp / (tp + fn) if (tp + fn) > 0 else None
    micro_f1 = (
        2 * micro_p * micro_r / (micro_p + micro_r)
        if (micro_p is not None and micro_r is not None and (micro_p + micro_r) > 0)
        else None
    )

    p_list = [r["precision"] for r in query_scores if r["precision"] is not None]
    r_list = [r["recall"] for r in query_scores if r["recall"] is not None]
    f_list = [r["f1"] for r in query_scores if r["f1"] is not None]
    miss_list = [r["miss_rate"] for r in query_scores if r["miss_rate"] is not None]

    cross_fp = sum(r["cross_dir_or_lane_fp"] for r in query_scores)
    temp_fp = sum(r["temporal_fp"] for r in query_scores)
    end_fp = sum(r["endpoint_or_disjoint_fp"] for r in query_scores)
    total_acc_pred = tp + fp

    ctp = sum(r["conflict_tp"] for r in query_scores)
    cfp = sum(r["conflict_fp"] for r in query_scores)
    cfn = sum(r["conflict_fn"] for r in query_scores)
    conflict_f1 = (2 * ctp / (2 * ctp + cfp + cfn)) if (2 * ctp + cfp + cfn) > 0 else None

    counts = Counter(pair for r in query_scores for pair in r["state_pairs"])
    state_f1s: dict[str, float | None] = {}
    for s in FIVE_STATES:
        stp = counts[s, s]
        supp = sum(counts[s, p] for p in FIVE_STATES)
        pred_n = sum(counts[g, s] for g in FIVE_STATES)
        state_f1s[s] = (2 * stp / (supp + pred_n)) if (supp + pred_n) > 0 else None
    valid_state_f1s = [v for v in state_f1s.values() if v is not None]

    return {
        "queries": len(query_scores),
        "queries_with_gold_accepted": len(r_list),
        "micro_precision": micro_p,
        "micro_recall": micro_r,
        "micro_f1": micro_f1,
        "macro_precision": float(sum(p_list) / len(p_list)) if p_list else None,
        "macro_recall": float(sum(r_list) / len(r_list)) if r_list else None,
        "macro_f1": float(sum(f_list) / len(f_list)) if f_list else None,
        "macro_miss_rate": float(sum(miss_list) / len(miss_list)) if miss_list else None,
        "micro_miss_rate": fn / (tp + fn) if (tp + fn) > 0 else None,
        "cross_dir_lane_error_rate": cross_fp / total_acc_pred if total_acc_pred > 0 else 0.0,
        "temporal_error_rate": temp_fp / total_acc_pred if total_acc_pred > 0 else 0.0,
        "endpoint_disjoint_error_rate": end_fp / total_acc_pred if total_acc_pred > 0 else 0.0,
        "conflict_f1": conflict_f1,
        "state_macro_f1": float(sum(valid_state_f1s) / len(valid_state_f1s)) if valid_state_f1s else None,
        "state_f1_by_class": state_f1s,
        "query_coverage_rate": float(sum(r["query_covered"] for r in query_scores) / len(query_scores)) if query_scores else None,
        "mean_rejection_rate": float(sum(r["rejection_rate"] for r in query_scores if r["rejection_rate"] is not None) / len(query_scores)) if query_scores else None,
        "accepted_tp": tp,
        "accepted_fp": fp,
        "accepted_fn": fn,
    }
