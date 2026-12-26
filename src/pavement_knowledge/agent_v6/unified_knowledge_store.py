"""Project-local evidence. Descriptive cases and climate hints never become decision rules."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

from ..agent_v5.workspace_manager import json_value, records
from ..knowledge_v4_2.holistic_view import _diagnosis, _has_distress, _SIGNS

_DISTRESS_UNITS = {"ASPHALT_" + code: unit for code, unit in _SIGNS.values()}


def _rows(data):
    # DataFrame.to_dict("records") can still contain NaN or pd.NA, including in dates.
    return records(data) if isinstance(data, pd.DataFrame) else map(json_value, data)


def diagnose_unit_distresses(distress_rows):
    """Apply the v4.2 sign model (JTG 5421 Table 5.4.5, §5.5.3 and §A.2.7) to one survey."""
    observations = []
    for i, row in enumerate(_rows(distress_rows)):
        if (row.get("pavement_type") not in (None, "asphalt", "沥青", "沥青路面")
                or row.get("review_status") == "pending_review" or row.get("measured_value") is None):
            continue
        code = row.get("distress_code")
        value = float(row["measured_value"])
        if not isfinite(value) or value < 0:
            raise ValueError("病害实测值必须为非负有限数。")
        unit = row.get("unit") or _DISTRESS_UNITS.get(code)
        unit = {"m²": "m2", "平方米": "m2", "米": "m"}.get(unit, unit)
        if row.get("is_patch_trace") is True:
            code = "ASPHALT_PATCH_STRIP" if unit == "m" else "ASPHALT_PATCH_BLOCK"
        severity = row.get("severity") or "unknown"
        severity = {"轻": "light", "轻度": "light", "重": "heavy", "重度": "heavy"}.get(severity, severity)
        key = row.get("distress_record_id") or row.get("source_locator") or str(i)
        observations.append((code, severity, value, unit, key))
    signs, causes = _diagnosis(observations)
    non_patch = _has_distress(signs)
    alligator = signs["alligator_crack"].count > 0
    return dict(distress={name: asdict(s) for name, s in signs.items()}, candidate_cause_types=list(causes),
                has_patch_trace=any(signs[name].count > 0 for name in ("strip_patch", "block_patch")),
                has_alligator_crack=alligator, has_non_patch_distress=non_patch,
                requires_pretreatment=non_patch, requires_dual_point_coring=alligator)


def environment_risk_tags(env_rows, *, high_rainfall_mm=None):
    """Return evidence hints. A numerical rain threshold must come from the project."""
    if high_rainfall_mm is not None and (not isfinite(high_rainfall_mm) or high_rainfall_mm <= 0):
        raise ValueError("年降雨量筛查值必须为正的有限数。")
    tags = set()
    for row in _rows(env_rows):
        zone = str(row.get("freeze_thaw_zone") or "").strip().lower()
        negatives = ("不", "非", "无")
        if ((row.get("annual_freeze_thaw_cycles") or 0) > 0
                or zone in {"是", "有", "1", "true", "freeze_thaw", "季冻区"}
                or not zone.startswith(negatives) and ("冻融" in zone or "冻土" in zone)):
            tags.add("freeze_thaw")
        risk = str(row.get("hydrology_risk") or "").lower()
        climate = str(row.get("climate_zone") or "").lower()
        rain = row.get("annual_rainfall_mm")
        if ((rain is not None and high_rainfall_mm is not None and rain >= high_rainfall_mm)
                or any(term in descriptor for descriptor in (climate, risk) if not descriptor.startswith(negatives)
                       for term in ("高降雨", "多雨", "强降雨", "暴雨", "high_rainfall"))):
            tags.add("high_rainfall")
        geology = str(row.get("geology_type") or "").lower()
        if not geology.startswith(negatives) and any(
                term in geology for term in ("软土", "软基", "软弱路基", "soft_subgrade", "soft soil")):
            tags.add("soft_subgrade")
        if risk in {"高", "高风险", "high", "洪涝", "易涝", "积水", "排水不良"}:
            tags.add("hydrology_risk")
    return sorted(tags)


def _json(item):
    return json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _target(project_dir, filename):
    path = Path(project_dir).absolute() / "tables" / filename
    if path.resolve() != path:
        raise ValueError("项目证据路径不得包含符号链接。")
    return path


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return path


class ConflictLedger:
    """Deduplicate identical observations; distinct source locators retain separate evidence."""

    KINDS = {"thickness", "overlap", "structure_category", "indicator", "traffic", "maintenance_date"}

    def __init__(self, project_dir, *, load=True):
        self.path = _target(project_dir, "conflicts.jsonl")
        self._entries = {}
        if load and self.path.is_file():
            for line in self.path.read_bytes().splitlines():
                item = json.loads(line)
                if item.get("kind") not in self.KINDS:
                    raise ValueError("冲突类型无效。")
                self._entries[_json(item)] = item

    @property
    def records(self):
        return list(self._entries.values())

    def add(self, kind, **details):
        if kind not in self.KINDS:
            raise ValueError("冲突类型无效。")
        item = dict(kind=kind, **json_value(details))
        self._entries[_json(item)] = item
        return item

    @classmethod
    def from_events(cls, project_dir, events):
        """Create a full replacement in memory, for atomic publication with the matching panel."""
        ledger = cls(project_dir, load=False)
        for event in events:
            if "kind" in event:
                ledger.add(**event)
                continue
            code = event["code"]
            if "thickness" in code:
                kind = "thickness"
            elif "overlap" in code or "ambiguous_boundary" in code:
                kind = "overlap"
            elif "structure_category" in code or "pavement_type" in code:
                kind = "structure_category"
            elif code.startswith("traffic_"):
                kind = "traffic"
            elif code.startswith("maintenance_") or "date_conflict" in code:
                kind = "maintenance_date"
            else:
                kind = "indicator"
            ledger.add(kind, **event)
        return ledger

    def aggregate(self):
        return dict(Counter(r["kind"] for r in self.records))

    def to_bytes(self):
        return "".join(line + "\n" for line in sorted(self._entries)).encode()

    def save(self):
        return _write(self.path, self.to_bytes())


def jtg5310_coverage(project_dir, meta, manifest):
    """Presence at the current scope, not completeness or a declaration of code compliance."""
    summary = manifest.get("summary", {})
    unit_count = meta.get("unit_count") if isinstance(meta, dict) else getattr(meta, "unit_count", None)
    result = {"inspection_append": bool(unit_count)}
    for role in ("distress_detail", "section", "structure", "traffic", "maintenance_history", "environment"):
        field = ("distress" if role == "distress_detail" else role) + "_matched_rows"
        if field in summary:
            result[role] = bool(summary[field])
        else:
            result[role] = any(t.get("active", True) and t["role"] == role and t.get("matched_rows", 0) > 0
                               for t in manifest.get("tables", ()))
    return result


# An empty or withdrawn history has the same parquet schema as a populated one.
_CASE_TYPES = {
    "string": ("case_id", "case_level", "case_origin", "case_quality_grade", "segment_id", "route_id",
               "direction_code", "lane_code", "spatial_eval_block_id", "treatment_id", "raw_measure_name",
               "truncation_status", "pre_structure_category", "pre_pavement_type", "primary_source_locator",
               "before_source_locator", "after_source_locator", "source_record_ids_json", "cost_basis", "contract_no"),
    "Int64": ("before_eval_year", "reported_year", "after_eval_year", "decision_cutoff_year", "re_maintenance_year"),
    "Float64": ("start_stake_m", "end_stake_m", "pre_pci_standard", "post_pci_standard", "observed_pci_delta",
                "pre_pqi", "post_pqi", "observed_pqi_delta", "cost_yuan", "thickness_cm", "coverage_ratio"),
    "bool": ("is_causal_effect_claimed", "is_confirmed_contract_assumed", "eligible_for_formal_recommendation_retrieval"),
}
_CASE_SCHEMA = {k: type_ for type_, cols in _CASE_TYPES.items() for k in cols}
_GRAIN = ("route_id", "segment_id", "direction_code", "lane_code", "start_m", "end_m")
_IMPLEMENTATION = {
    "cancelled": {"cancelled", "canceled", "已取消", "取消"},
    "planned": {"planned", "proposed", "计划", "计划中", "拟实施", "待实施"},
    "not_implemented": {"not_implemented", "not_started", "未实施", "未施工", "未开工"},
    "in_progress": {"in_progress", "ongoing", "施工中", "实施中", "在建", "进行中"},
    "completed": {"completed", "implemented", "finished", "已施工", "已实施", "已完成", "已完工", "完工", "已竣工", "竣工"},
}


def implementation_status(row):
    """Method review says nothing about whether the recorded work took place."""
    raw = row.get("raw_event_status") or row.get("implementation_status") or row.get("event_status")
    status = str(raw or "").strip().casefold()
    # Older history snapshots used timing labels when no implementation column was supplied.
    if status in {"", "reported", "dated", "same_year_order_unknown"}:
        return "reported"
    return next((key for key, values in _IMPLEMENTATION.items() if status in values), "unknown")


def status_at_inspection(event, inspection):
    """Order works relative to the survey, keeping any unresolved same-day boundary explicit."""
    status = implementation_status(event)
    if status in {"planned", "not_implemented", "cancelled", "unknown"}:
        return status
    day, year = inspection.get("inspection_date"), inspection["as_of_year"]
    if inspection.get("inspection_date_precision") in {"year", "year_only", "month", "month_only"}:
        day = None
    start, end = event.get("start_date"), event.get("end_date")
    if day and start and day < start:
        return "not_started"
    if day and start and end and start < day < end:
        return "in_progress"
    if day and end and end < day:
        return "completed" if status != "in_progress" else "unknown"
    if year == event["reported_year"] or end and int(end[:4]) >= year:
        return "same_year_order_unknown"
    return event.get("event_status") or status


def is_maintenance_record(row):
    """Keep unresolved activities as possible interference, without counting them as implementation."""
    return (any(row.get(k) for k in ("raw_measure_name", "raw_treatment_id", "treatment_id"))
            and implementation_status(row) != "cancelled")


def _reported_work(event):
    return (implementation_status(event) in {"reported", "completed"}
            and event.get("temporal_status") != "date_conflict")


def _interference(by_year, year, before, after):
    """Reported years outside the observation window may still describe ongoing works."""
    earliest = before.get("inspection_date") or f"{before['as_of_year']}-01-01"
    latest = after.get("inspection_date") or f"{after['as_of_year']}-12-31"
    for other, rows in by_year.items():
        if other < year and any(e.get("end_date") and e["end_date"] >= earliest for _, e in rows):
            return True
        if other > year and any(e.get("start_date") and e["start_date"] <= latest for _, e in rows):
            return True
    return False


def _case(before, after, event, ratio, following, sources):
    year = int(event["reported_year"])
    # A reported year can fall within a multi-year construction window. Year-only
    # inspections are safe only when even the order of their extreme dates is clear.
    start_date = event.get("start_date") or f"{year}-01-01"
    end_date = event.get("end_date") or f"{year}-12-31"
    before_date = before.get("inspection_date") or f"{before['as_of_year']}-12-31"
    after_date = after.get("inspection_date") or f"{after['as_of_year']}-01-01"
    names = {r["route_name"] for r in (before, event, after) if r.get("route_name")}
    if (event.get("treatment_id") in {None, "", "unknown", "pending_review"}
            or len(names) > 1
            or event.get("review_status", "approved") != "approved"
            or not _reported_work(event)
            or event.get("event_status") in {"pending_review", "date_conflict"}
            or any(before.get(k) is not None and not event.get(k) for k in ("lane_code", "direction_code"))
            or not before_date < start_date <= end_date < after_date
            or before.get("pavement_type") != after.get("pavement_type")):
        return None
    route, start = before["route_id"], before["start_m"]
    key = [*(before.get(k) for k in _GRAIN), sorted(names), year, event["treatment_id"]]
    case = dict(case_id="local_" + sha256(_json(key).encode()).hexdigest()[:24],
                case_level="unit_subcase", case_origin="project_local", case_quality_grade="C",
                segment_id=before.get("segment_id"), route_id=route, direction_code=before.get("direction_code"),
                lane_code=before.get("lane_code"), spatial_eval_block_id=f"{route}_KM{int(start // 1000)}",
                start_stake_m=start, end_stake_m=before["end_m"], coverage_ratio=ratio,
                treatment_id=event["treatment_id"], raw_measure_name=event.get("raw_measure_name"),
                before_eval_year=before["as_of_year"], reported_year=year, after_eval_year=after["as_of_year"],
                decision_cutoff_year=before["as_of_year"], re_maintenance_year=following,
                truncation_status=("truncated_by_subsequent_maintenance" if following else "right_censored_at_last_survey"),
                pre_structure_category=before.get("structure_category"), pre_pavement_type=before.get("pavement_type"),
                primary_source_locator=event.get("source_locator"), before_source_locator=before.get("source_locator"),
                after_source_locator=after.get("source_locator"), source_record_ids_json=_json(sources),
                is_causal_effect_claimed=False, is_confirmed_contract_assumed=False,
                eligible_for_formal_recommendation_retrieval=False)
    for field in ("cost_yuan", "thickness_cm", "cost_basis", "contract_no"):
        case[field] = event.get(field)
    for metric, key in (("pci", "pci_standard_t"), ("pqi", "pqi_t")):
        left, right = before.get(key), after.get(key)
        name = "pci_standard" if metric == "pci" else "pqi"
        case["pre_" + name], case["post_" + name] = left, right
        case[f"observed_{metric}_delta"] = None if left is None or right is None else right - left
    if case["observed_pci_delta"] is not None or case["observed_pqi_delta"] is not None:
        return case


def local_case_frame(panel, maintenance_rows):
    """Pair the nearest strictly earlier and later measured years, excluding contaminated windows.

    Unmapped maintenance can interrupt a window. A blank history cannot create an event.
    Same-year measures are never ordered using the order of their source rows.
    """
    from .supplemental_tables import _Intervals

    events = [e for e in _rows(maintenance_rows) if e.get("reported_year") is not None and is_maintenance_record(e)]
    cases = []
    if events:
        index = _Intervals("maintenance_history", events)
        histories = defaultdict(dict)
        if not isinstance(panel, pd.DataFrame):
            panel = pd.DataFrame.from_records(panel)
        columns = {*_GRAIN, "as_of_year", "route_name", "source_locator", "structure_category",
                   "pavement_type", "inspection_date", "pci_standard_t", "pqi_t",
                   "inspection_id", "quality_blocked", "conflict"}
        panel = panel[panel.columns.intersection(columns)]
        if "inspection_id" in panel and panel.inspection_id.notna().any():
            from .unified_project import seed_quality_mask
            panel = panel.loc[~seed_quality_mask(panel)]
        for r in _rows(panel):
            if (r.get("conflict") or r.get("quality_blocked")
                    or r.get("start_m") is None or r.get("end_m") is None):
                continue
            group = histories[tuple(r.get(k) for k in _GRAIN)]
            if r["as_of_year"] in group:
                raise ValueError("同一单元的检测年份重复。")
            group[r["as_of_year"]] = r
        for group in histories.values():
            years = sorted(group)
            if len(years) < 2:
                continue
            by_year = defaultdict(list)
            for _, ratio, event in index.candidates(group[years[-1]]):
                by_year[event["reported_year"]].append((ratio, event))
            timeline = sorted(by_year)
            # An unresolved report can contaminate the observation window, but cannot
            # independently establish a later treatment or truncate an earlier case.
            works = [y for y in timeline if any(_reported_work(e) for _, e in by_year[y])]
            for i, year in enumerate(timeline):
                left = bisect_left(years, year) - 1
                right = bisect_right(years, year)
                if left < 0 or right == len(years):
                    continue
                if ((i and timeline[i-1] >= years[left]) or (i+1 < len(timeline) and timeline[i+1] <= years[right])
                        or _interference(by_year, year, group[years[left]], group[years[right]])):
                    continue
                matches = by_year[year]
                # Retain all repeated sources, without choosing between conflicting reports.
                if len({tuple(e.get(k) for k in ("treatment_id", "raw_measure_name", "start_date", "end_date",
                        "contract_no", "cost_yuan", "cost_basis", "thickness_cm", "start_m", "end_m",
                        "event_status", "raw_event_status", "implementation_status",
                        "temporal_status", "review_status")) for _, e in matches}) > 1:
                    continue
                locators = sorted({e["source_locator"] for _, e in matches if e.get("source_locator")})
                ratio, event = min(matches, key=lambda m: m[1].get("source_locator") or "")
                next_work = bisect_right(works, year)
                following = works[next_work] if next_work < len(works) else None
                case = _case(group[years[left]], group[years[right]], event, ratio, following, locators)
                if case:
                    cases.append(case)
    return pd.DataFrame(cases, columns=list(_CASE_SCHEMA)).astype(_CASE_SCHEMA).sort_values(
        ["route_id", "segment_id", "reported_year", "case_id"], ignore_index=True)


def build_local_cases(project_dir, panel, maintenance_rows):
    """Write the local project snapshot, including a typed empty snapshot after withdrawal."""
    frame = local_case_frame(panel, maintenance_rows)
    _write(_target(project_dir, "local_cases.parquet"), frame.to_parquet(index=False))
    return frame
