"""Half-open, integer-metre intervals within one route, direction and lane scope."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .stack_unification import CONFIG

ROAD = CONFIG["road_engineering"]
Interval = tuple[int, int]
Stake = int | float | str


def parse_stake_m(value: Stake, *, expected_km: int | None = None) -> int:
    """Accept integral metres or a K-post with exactly three offset digits."""
    if isinstance(value, str) and (m := re.fullmatch(r"[Kk]([0-9]+)\+([0-9]{3})", value)):
        metres = 1000 * int(m[1]) + int(m[2])
    elif type(value) is int or type(value) is float and value.is_integer():
        metres = int(value)
    else:
        raise ValueError("桩号须为整米或 K公里+三位米数")
    if metres < 0 or expected_km is not None and (
            type(expected_km) is not int or metres // 1000 != expected_km):
        raise ValueError("公里桩不符")
    return metres


def format_stake_m(value: int) -> str:
    km, m = divmod(parse_stake_m(value), 1000)
    return f"K{km}+{m:03d}"


def _interval(pair) -> Interval:
    if isinstance(pair, dict):
        pair = (pair.get("start_m", pair.get("start_stake")), pair.get("end_m", pair.get("end_stake")))
    a, b = map(parse_stake_m, pair)
    if a >= b:
        raise ValueError("桩号区间须按里程递增")
    return a, b


def _union(pairs) -> list[Interval]:
    merged = []
    for a, b in sorted(map(_interval, pairs)):
        if merged and a <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(b, merged[-1][1])
        else:
            merged.append((a, b))
    return merged


def _subtract(left, right) -> list[Interval]:
    # Both inputs are sorted, disjoint unions. Retain the open right boundary.
    result, j = [], 0
    for a, b in left:
        while j < len(right) and right[j][1] <= a:
            j += 1
        while j < len(right) and right[j][0] < b:
            c, d = right[j]
            if c > a:
                result.append((a, c))
            a = max(a, d)
            if a >= b:
                break
            j += 1
        if a < b:
            result.append((a, b))
    return result


def _length(pairs):
    return sum(b - a for a, b in pairs)


def _number(value, *, positive=False):
    if type(value) not in (int, float) or not isfinite(value) or value < 0 or positive and value == 0:
        raise ValueError("工程参数须为有效非负数，宽度须大于零")
    return Decimal(str(value))


def compute_stake_interval_quantities(
    intervals, other_intervals=(), *, operation: Literal["union", "intersection", "difference"] = "union",
    unit_m: int = ROAD["unit_m"]["value"], lane_width_m: float = ROAD["lane_width_m"]["value"],
    lane_count: int = ROAD["lane_count"]["value"], milling_depth_mm: float = ROAD["milling_depth_mm"]["value"],
    overlay_depth_mm: float = ROAD["overlay_depth_mm"]["value"], unit_price_yuan_m2: float | None = None,
) -> dict:
    """A = |S| × width × lanes, V = A × depth / 1000. Grid cover never changes |S|."""
    if any(type(x) is not int or x <= 0 for x in (unit_m, lane_count)):
        raise ValueError("单元长度和车道数须为正整数")
    left, right = _union(intervals), _union(other_intervals)
    if operation == "union":
        result = _union(left + right)
    elif operation == "difference":
        result = _subtract(left, right)
    elif operation == "intersection":
        result = _subtract(left, _subtract(left, right))
    else:
        raise ValueError("未知区间运算")
    grid = _union((a // unit_m * unit_m, -(-b // unit_m) * unit_m) for a, b in result)
    length = _length(result)
    area = length * lane_count * _number(lane_width_m, positive=True)
    cost = None if unit_price_yuan_m2 is None else float(
        (area * _number(unit_price_yuan_m2)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return dict(intervals_m=result, length_m=length, aligned_intervals_m=grid, unit_count=_length(grid) // unit_m,
                aligned_length_m=_length(grid), area_m2=float(area),
                milling_volume_m3=float(area * _number(milling_depth_mm) / 1000),
                overlay_volume_m3=float(area * _number(overlay_depth_mm) / 1000),
                reference_cost_yuan=cost, is_reference_cost_only=True)


class DistressCell(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    start_m: Stake | None = None
    end_m: Stake | None = None
    localized: bool = True
    measured: bool
    distress: bool | None = None
    full_width: bool = False
    length_m: float | None = Field(None, ge=0)


def audit_distress_spatial_coverage(scope: Interval, cells: list[dict]) -> dict:
    """Only located, measured evidence contributes to the numerator. Unknown extent stays separate."""
    a, b = _interval(scope)
    measured, distressed, full_width, clear = [], [], [], []
    unknown, aggregate, unbounded = [], [], []
    unlocated, reported = 0, 0.0
    for data in cells:
        cell = DistressCell.model_validate(data)
        if not cell.measured:
            continue
        if cell.start_m is None or cell.end_m is None:
            if cell.distress:
                unlocated += 1
                reported += cell.length_m or 0
                unbounded.append(cell.length_m)
            continue
        x, y = _interval((cell.start_m, cell.end_m))
        visible = max(x, a), min(y, b)
        if visible[0] >= visible[1]:
            continue
        measured.append(visible)
        if cell.distress is None:
            unknown.append(visible)
            continue
        if not cell.localized or cell.distress and cell.length_m is not None and cell.length_m != y - x:
            # An aggregate length inside a cell does not locate the distressed subinterval.
            if cell.distress:
                unlocated += 1
                reported += cell.length_m or 0
                aggregate.append(visible)
            continue
        (distressed if cell.distress else clear).append(visible)
        if cell.distress and cell.full_width:
            full_width.append(visible)
    known, positive, negative = map(_union, (measured, distressed, clear))
    confirmed = _subtract(positive, negative)
    localized, extent = _length(confirmed), b - a
    # Count the disputed footprint once, without locating a reported sub-length inside it.
    # Without even a parent interval, a report can coexist with a partial negative survey.
    capacity = extent - _length(negative)
    if unbounded and (not capacity or any((length or 0) > capacity for length in unbounded)):
        aggregate.append((a, b))
    possible = _union(positive + aggregate)
    conflict = _length(possible) - _length(_subtract(possible, negative))
    unmeasured = extent - _length(known)
    unresolved = _subtract(known, _union(positive + negative))
    unlocalized = _length(_subtract(unresolved, _union(unknown)))
    measured_unknown = _length(unresolved) - unlocalized
    return dict(localized_distress_intervals_m=confirmed, localized_distress_length_m=localized,
                coverage_ratio=localized / extent, measured_length_m=_length(known),
                unmeasured_length_m=unmeasured, unlocalized_length_m=unlocalized, unlocalized_distress_cells=unlocated,
                unlocalized_reported_length_m=reported, conflicting_length_m=conflict,
                measured_unknown_length_m=measured_unknown, conflict_review_required=conflict > 0,
                coverage_bounds=[localized / extent, (localized + unmeasured + _length(unresolved) + conflict) / extent],
                overclaim_blocked=localized != extent or _length(_union(full_width)) != extent)


class CrossSection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    lane_width_m: float | None = Field(None, gt=0)
    emergency_shoulder_width_m: float | None = Field(None, ge=0)
    bridge_load_rating_t: float | None = Field(None, ge=0)
    tunnel_headroom_m: float | None = Field(None, ge=0)


def verify_workzone_and_clearance_preconditions(
    fields: dict | CrossSection | None = None, *, project_minima: dict | CrossSection | None = None,
    milling_depth_mm: float = 0, overlay_depth_mm: float = 0,
) -> dict:
    """Compare project assumptions separately. Cross-references cannot certify an H30/B01 minimum."""
    values = CrossSection.model_validate({} if fields is None else fields).model_dump()
    minima = CrossSection.model_validate({} if project_minima is None else project_minima).model_dump()
    delta = (_number(milling_depth_mm) - _number(overlay_depth_mm)) / 1000
    if values["tunnel_headroom_m"] is not None:
        values["tunnel_headroom_m"] = float(_number(values["tunnel_headroom_m"]) + delta)
    checks, required = {}, []
    for key, rule in ROAD["workzone_and_clearance"]["thresholds"].items():
        value, limit = values[key], minima[key]
        if value is None:
            required.append(key)
        required.append(f'{rule["standard"]}:{key}:verbatim_threshold')
        checks[key] = dict(value=value, standard=rule["standard"], normative_status="unverified",
                           project_minimum=limit, basis="research_assumption",
                           project_check="unverified" if value is None or limit is None else
                           "below_minimum" if value < limit else "meets_project_minimum")

    def status(*keys):
        if any(checks[k]["project_check"] == "below_minimum" for k in keys):
            return "L2_project_minimum_conflict"
        return "L1_unverified_precondition"

    return dict(status=CONFIG["gate_calibration"]["missing_preconditions"], checks=checks,
                reference_anchors={a["scope"]: a["id"] for a in ROAD["workzone_and_clearance"]["anchors"]},
                workzone_diversion_status=status("lane_width_m", "emergency_shoulder_width_m"),
                clearance_status=status("bridge_load_rating_t", "tunnel_headroom_m"),
                cannot_claim_half_width_or_contraflow=True, required_field_verification_items=required)


def audit_plan_numeric_and_spatial_consistency(artifact_rows: list[dict], claims: dict) -> dict:
    """Compare scope-wise station sets and additive quantities. Never add unit allocations to section costs."""
    quantities = ("length_m", "area_m2", "milling_volume_m3", "overlay_volume_m3", "total_cost_yuan")
    allowed = {*quantities, "intervals", "budget_yuan", "scheduled_sections"}
    if not claims or claims.keys() - allowed:
        raise ValueError("未知方案核对字段")
    totals = defaultdict(Decimal)
    missing, issues = set(), []
    actual = defaultdict(list)
    tolerance = Decimal(str(CONFIG["gate_calibration"]["cost_tolerance_yuan"]))

    def scope(row):
        return (row.get("route_id", row.get("route")), row.get("section"),
                row.get("direction"), row.get("lane"), row.get("year"))

    def checked_interval(row, index):
        a, b = _interval(row)
        if isinstance(row, dict):
            for key, point in (("start_stake", a), ("end_stake", b)):
                if key in row and parse_stake_m(row[key]) != point:
                    issues.append(f"km_post_mismatch:{index}:{key}")
        return a, b

    for i, row in enumerate(artifact_rows):
        a, b = checked_interval(row, i)
        actual[scope(row)].append((a, b))
        if row.get("length_m") is not None and _number(row["length_m"]) != b - a:
            issues.append(f"length_m_mismatch:{i}")
        totals["length_m"] += b - a
        cost = next((row[k] for k in ("total_cost_yuan", "allocated_yuan", "reference_cost_yuan", "cost_yuan")
                     if row.get(k) is not None), None)
        for key in quantities[1:]:
            value = cost if key == "total_cost_yuan" else row.get(key)
            if value is None:
                missing.add(key)
            else:
                totals[key] += _number(value)
    if not artifact_rows:
        missing.update(quantities)
    spatial = {k: _union(v) for k, v in actual.items()}
    if sum(map(_length, spatial.values())) != totals["length_m"]:
        issues.append("overlapping_artifact_intervals")
    if "intervals" in claims:
        expected = defaultdict(list)
        for i, item in enumerate(claims["intervals"]):
            if isinstance(item, dict) and any(v is not None for v in scope(item)):
                key = scope(item)
            elif len(actual) <= 1:
                key = next(iter(actual), None)
            else:
                raise ValueError("多范围方案须逐项提供路线、方向、车道和年份")
            expected[key].append(checked_interval(item, f"claim_{i}"))
        if {k: _union(v) for k, v in expected.items()} != spatial:
            issues.append("stake_interval_mismatch")
    for key in claims.keys() & set(quantities):
        diff = _number(claims[key]) - totals[key]
        if key not in missing and abs(diff) > (tolerance if key == "total_cost_yuan" else Decimal("0.000001")):
            issues.append(f"{key}_mismatch")
    if "scheduled_sections" in claims and _number(claims["scheduled_sections"]) != len(artifact_rows):
        issues.append("scheduled_sections_mismatch")
    if "budget_yuan" in claims and totals["total_cost_yuan"] > _number(claims["budget_yuan"]) + tolerance:
        issues.append("budget_exceeded")
    unchecked = missing.intersection(claims)
    if "budget_yuan" in claims and "total_cost_yuan" in missing:
        unchecked.add("budget_yuan")
    delta = (float(_number(claims["total_cost_yuan"]) - totals["total_cost_yuan"])
             if "total_cost_yuan" in claims and "total_cost_yuan" not in missing else None)
    return dict(status="conflict" if issues else "L1_partial" if unchecked or not artifact_rows else "consistent",
                issues=sorted(issues), unverified_fields=sorted(unchecked), budget_delta_yuan=delta,
                actual_totals={k: float(totals[k]) for k in quantities if k not in missing},
                is_reference_cost_only=True)
