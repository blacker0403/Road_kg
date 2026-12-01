"""Half-open interval overlap geometry, route/direction/lane compatibility, and safe length weighting."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class IntervalOverlapResult:
    overlap_length_m: float
    target_coverage_ratio: float
    source_coverage_ratio: float
    has_positive_overlap: bool
    is_touching_endpoint_only: bool
    is_exact_bounds: bool


@dataclass(frozen=True)
class CompatibilityResult:
    is_compatible: bool
    lane_compatibility: str
    match_confidence: str
    incompatibility_reason: str | None


def compute_half_open_overlap(
    target_start_m: float,
    target_end_m: float,
    source_start_m: float,
    source_end_m: float,
    eps: float = 1e-6,
) -> IntervalOverlapResult:
    """Compute intersection of half-open intervals [target_start_m, target_end_m) and [source_start_m, source_end_m).

    Touching endpoints (e.g., [50900, 51000) and [51000, 51100)) yield 0 overlap.
    Raises ValueError on zero-length or reversed unnormalized intervals.
    """
    target_len = target_end_m - target_start_m
    source_len = source_end_m - source_start_m
    if target_len <= eps:
        raise ValueError(f"Invalid target interval [{target_start_m}, {target_end_m}): non-positive length.")
    if source_len <= eps:
        raise ValueError(f"Invalid source interval [{source_start_m}, {source_end_m}): non-positive length.")

    raw_ov = min(target_end_m, source_end_m) - max(target_start_m, source_start_m)
    touching = abs(target_end_m - source_start_m) <= eps or abs(source_end_m - target_start_m) <= eps

    if raw_ov <= eps:
        return IntervalOverlapResult(
            overlap_length_m=0.0,
            target_coverage_ratio=0.0,
            source_coverage_ratio=0.0,
            has_positive_overlap=False,
            is_touching_endpoint_only=touching,
            is_exact_bounds=False,
        )

    ov = round(raw_ov, 6)
    t_ratio = round(min(1.0, ov / target_len), 6)
    s_ratio = round(min(1.0, ov / source_len), 6)
    exact = abs(target_start_m - source_start_m) <= eps and abs(target_end_m - source_end_m) <= eps

    return IntervalOverlapResult(
        overlap_length_m=ov,
        target_coverage_ratio=t_ratio,
        source_coverage_ratio=s_ratio,
        has_positive_overlap=True,
        is_touching_endpoint_only=False,
        is_exact_bounds=exact,
    )


def check_spatial_compatibility(
    target_route_id: str,
    target_direction: str,
    target_lane: str,
    source_route_id: str,
    source_direction: str,
    source_lane: str | None,
    source_has_direction_conflict: bool = False,
    source_domain: str = "inspection",
) -> CompatibilityResult:
    """Check route, direction, and lane compatibility without cross-route or cross-lane coercion."""
    if target_route_id != source_route_id:
        return CompatibilityResult(False, "incompatible_route", "rejected", "cross_route_mismatch")

    if target_direction != source_direction:
        return CompatibilityResult(False, "incompatible_direction", "rejected", "direction_mismatch")

    if source_has_direction_conflict:
        return CompatibilityResult(
            True,
            "direction_conflict_unspecified_lane",
            "conflict_unverified_direction",
            None,
        )

    if source_lane is not None and source_lane != "":
        if source_lane != target_lane:
            return CompatibilityResult(False, "incompatible_lane", "rejected", "lane_mismatch")
        return CompatibilityResult(True, "exact_lane", "verified_lane_level", None)

    # Unspecified lane (MQI, structure, traffic, MQI maintenance) -> direction-level candidate/association only
    conf = (
        "verified_direction_interval"
        if source_domain in ("structure", "traffic")
        else "candidate_direction_level"
    )
    return CompatibilityResult(True, "direction_level_unspecified_lane", conf, None)


def _compute_intervals_union_length(intervals: Sequence[tuple[float, float]], eps: float = 1e-6) -> float:
    if not intervals:
        return 0.0
    sorted_ivs = sorted(intervals, key=lambda x: (x[0], x[1]))
    cur_s, cur_e = sorted_ivs[0]
    total = 0.0
    for s, e in sorted_ivs[1:]:
        if s <= cur_e + eps:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return total


def aggregate_length_weighted_indicator(
    metric_name: str,
    target_start_m: float,
    target_end_m: float,
    matched_slices: Sequence[tuple[float, float, float | None]],
    allowed_weightable_metrics: set[str],
    non_splittable_metrics: set[str] | None = None,
    eps: float = 1e-4,
) -> tuple[float | None, float]:
    """Compute length-weighted average of an intensive indicator over [target_start_m, target_end_m).

    - Rejects extensive/count metrics (such as distress area/length/count) that cannot be split or length-averaged.
    - Rejects overlapping source slices whose sum of overlap lengths exceeds union length (prevents >100% double coverage).
    Returns (weighted_value_or_none, valid_coverage_ratio).
    """
    if non_splittable_metrics and metric_name in non_splittable_metrics:
        raise ValueError(f"Metric '{metric_name}' is an extensive/distress quantity and cannot be length-split or averaged.")
    if metric_name not in allowed_weightable_metrics:
        raise ValueError(f"Metric '{metric_name}' is not registered as a length-weightable intensive indicator.")

    target_len = target_end_m - target_start_m
    if target_len <= 0:
        raise ValueError("Target interval length must be positive.")

    clipped_valid: list[tuple[float, float, float]] = []
    for s, e, val in matched_slices:
        if val is None:
            continue
        cs = max(target_start_m, s)
        ce = min(target_end_m, e)
        if ce - cs > 1e-6:
            clipped_valid.append((cs, ce, val))

    if not clipped_valid:
        return None, 0.0

    sum_len = sum(ce - cs for cs, ce, _ in clipped_valid)
    union_len = _compute_intervals_union_length([(cs, ce) for cs, ce, _ in clipped_valid])
    if sum_len > union_len + eps or sum_len > target_len + eps:
        raise ValueError(
            f"Overlapping source intervals detected during aggregation: sum_len={sum_len:.4f} > union_len={union_len:.4f}."
        )

    weighted_val = sum((ce - cs) * val for cs, ce, val in clipped_valid) / sum_len
    cov_ratio = min(1.0, sum_len / target_len)
    return round(weighted_val, 4), round(cov_ratio, 6)
