"""P2 spatial interval matching, temporal ordering, and as-of gating package."""

from pavement_knowledge.alignment.spatial import (
    CompatibilityResult,
    IntervalOverlapResult,
    aggregate_length_weighted_indicator,
    check_spatial_compatibility,
    compute_half_open_overlap,
)
from pavement_knowledge.alignment.temporal import (
    classify_event_inspection_order,
    filter_records_as_of,
)

__all__ = [
    "CompatibilityResult",
    "IntervalOverlapResult",
    "aggregate_length_weighted_indicator",
    "check_spatial_compatibility",
    "classify_event_inspection_order",
    "compute_half_open_overlap",
    "filter_records_as_of",
]
