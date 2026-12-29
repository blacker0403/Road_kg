"""Unit-grain review counts, independent of demand selection and funding."""
from .network_loader import structure_kind
from .rolling_unified_planner import (
    SAFETY_STATUSES, _num, _safety_review, normalize_pavement_type, safety_status_counts,
)

COUNT_KEYS = ("cement_isolated_units", "special_structure_units", "quarantined_units", "safety_review_units")
REVIEW_STATUSES = SAFETY_STATUSES[:2]


def review_fields(row):
    """Normalize historical indicator and gap aliases without treating funding as clearance."""
    result = {}
    for key in ("sri", "pwi"):
        field = "baseline_" + key
        result[field] = next((n for k in (field, key+"_t", key, key.upper())
                              if (n := _num(row.get(k))) is not None), None)
    result["is_special"] = bool(structure_kind(row))
    result["quarantined"] = (row.get("quality_blocked") is True or row.get("quarantined") is True
                              or row.get("conflict") is True or row.get("excluded_reason") == "quality_blocked"
                              or row.get("status") == "quality_blocked")
    result["safety_recheck"] = row.get("safety_recheck") is True or row.get("poor_skid_resistance") is True
    status, years = _safety_review(row | result)
    result.update(safety_status=status, safety_review_required=status in REVIEW_STATUSES,
                  safety_review_years=sorted(set(years) | set(row.get("safety_review_years") or ())))
    return result


def scope_counts(rows, *, complete=True):
    """Counts overlap by design. A partial historic ledger cannot certify absence."""
    ids, cement, special, blocked = set(), set(), set(), set()
    for i, row in enumerate(rows):
        key = row.get("segment_id") or ("unidentified", i)
        ids.add(key)
        if (row.get("pavement_type") == "cement" or row.get("excluded_reason") == "cement_separate_audit"
                or normalize_pavement_type(row.get("raw_pavement_label")) == "cement"):
            cement.add(key)
        if row.get("is_special"):
            special.add(key)
        if row.get("quarantined"):
            blocked.add(key)
    statuses = safety_status_counts(rows)
    values = (len(cement), len(special), len(blocked), sum(statuses[s] for s in REVIEW_STATUSES))
    result = {k: count if count or complete else None for k, count in zip(COUNT_KEYS, values)}
    if complete:
        result.update(scope_inventory_units=len(ids), safety_status_counts=statuses)
    return result


def export_inventory(rows, metadata, *, complete=False):
    """Prefer published scope totals. Never replace them with counts from a funding subset."""
    counts = scope_counts(rows, complete=complete)
    for key, value in counts.items():
        # Reconcile stale review labels only if the rows cover the entire
        # scoped inventory. A seed forecast can omit isolated H1 units.
        if metadata.get(key) is None or (complete and key in ("safety_review_units", "safety_status_counts")
                and metadata.get("scope_inventory_units") == counts["scope_inventory_units"]):
            metadata[key] = value
    return metadata
