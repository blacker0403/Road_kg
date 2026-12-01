"""Temporal ordering of inspections/events and dual-clock as-of filtering (valid time vs available time)."""

from __future__ import annotations

from datetime import date
from typing import Any, Mapping, Sequence


def _parse_iso_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def classify_event_inspection_order(
    event_year: int | None,
    inspection_year: int | None,
    event_start_date: str | date | None = None,
    event_end_date: str | date | None = None,
    inspection_date: str | date | None = None,
) -> str:
    """Determine temporal relation between a maintenance event and an inspection without guessing same-year order."""
    ev_s = _parse_iso_date(event_start_date)
    ev_e = _parse_iso_date(event_end_date) or ev_s
    in_d = _parse_iso_date(inspection_date)

    if ev_s is not None and ev_e is not None and in_d is not None:
        if in_d < ev_s:
            return "before_event_exact_date"
        if in_d > ev_e:
            return "after_event_exact_date"
        return "during_event_or_ambiguous_date"

    if event_year is None or inspection_year is None:
        return "unknown_missing_year"

    if inspection_year < event_year:
        return "before_event_by_year"
    if inspection_year > event_year:
        return "after_event_by_year"
    return "same_year_order_unknown"


def filter_records_as_of(
    records: Sequence[Mapping[str, Any]],
    as_of_year: int,
    as_of_date: str | date | None = None,
    mode: str = "strict_as_of",
    valid_year_field: str = "evaluation_year",
    valid_date_field: str | None = None,
    available_year_field: str = "available_from_year",
    available_date_field: str | None = None,
    available_status_field: str = "available_time_status",
    superseded_year_field: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Filter engineering facts, maintenance events, or standard clauses as of a query cutoff time.

    Modes:
    - 'strict_as_of': For historical backtesting. Requires BOTH valid_time <= cutoff AND verified available_time <= cutoff.
      Records with unknown availability ('unknown_retrospective') or backfilled future annotations are strictly excluded.
    - 'retrospective': For retrospective analysis when historical platform availability timestamps are unknown.
      Requires valid_time <= cutoff (and excludes future backfilled events > cutoff), tagging output as 'retrospective'.
    """
    if mode not in ("strict_as_of", "retrospective"):
        raise ValueError(f"Unsupported knowledge_time_mode '{mode}'. Expected 'strict_as_of' or 'retrospective'.")

    cutoff_date = _parse_iso_date(as_of_date)
    allowed: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for rec in records:
        item = dict(rec)
        v_year = item.get(valid_year_field)
        v_date = _parse_iso_date(item.get(valid_date_field)) if valid_date_field else None

        # 1. Valid time check (never leak future occurrences in any mode)
        if v_date is not None and cutoff_date is not None:
            if v_date > cutoff_date:
                excluded.append({"record": item, "reason": "future_valid_date"})
                continue
        elif v_year is not None and int(v_year) > as_of_year:
            excluded.append({"record": item, "reason": "future_valid_year"})
            continue

        # Also check reported_year if present on a joined/annotated record (prevents backfilled D-col leakage)
        rep_yr = item.get("reported_year")
        if rep_yr is not None and int(rep_yr) > as_of_year:
            excluded.append({"record": item, "reason": "future_backfilled_maintenance_year"})
            continue

        # Check version supersession (for standards/clauses)
        if superseded_year_field and item.get(superseded_year_field) is not None:
            if int(item[superseded_year_field]) <= as_of_year:
                excluded.append({"record": item, "reason": "superseded_before_or_at_cutoff"})
                continue

        # 2. Data availability check
        avail_status = str(item.get(available_status_field) or "unknown_retrospective")
        avail_year = item.get(available_year_field)
        avail_date = _parse_iso_date(item.get(available_date_field)) if available_date_field else None

        if mode == "strict_as_of":
            if avail_status != "verified_contemporary":
                excluded.append({"record": item, "reason": f"availability_not_verified:{avail_status}"})
                continue
            if avail_date is not None and cutoff_date is not None:
                if avail_date > cutoff_date:
                    excluded.append({"record": item, "reason": "available_after_cutoff_date"})
                    continue
            elif avail_year is None or int(avail_year) > as_of_year:
                excluded.append({"record": item, "reason": "available_after_or_unknown_cutoff_year"})
                continue
            item["_knowledge_time_mode"] = "strict_as_of"
            allowed.append(item)
        else:
            # retrospective mode: still verify explicit available_year if known? No, retrospective studies historical valid state,
            # while explicitly marking that contemporary availability was not strictly gated.
            item["_knowledge_time_mode"] = "retrospective"
            allowed.append(item)

    return allowed, excluded
