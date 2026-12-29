"""Resolve provisional and confirmed road classes without editing a measured panel."""
import json
from functools import lru_cache
from typing import get_args

import pandas as pd

from ..decision_v4_1.grade_assumptions import INFERRED_GRADE_SOURCE, MISSING_GRADE_LABELS, infer_highway_grade
from .schemas import HighwayGrade, HighwayGradeValue, ProjectParameters

VALID_GRADES = frozenset(get_args(HighwayGradeValue))
PENDING = MISSING_GRADE_LABELS | {"待确认"}
CONTEXT = ("route_name", "source_file", "source_sheet", "management_unit", "grade_context")
FIELDS = ("route_id", "start_m", "end_m", "highway_grade", "grade_source", "source_locator", *CONTEXT)


@lru_cache(maxsize=32)
def _invalid_locators(root, data_version):
    """Old normalized rows kept the rejected category only in the import audit."""
    from .data_onboarding import EMPTY_KEYS
    path = root / "import_issues.jsonl"
    if path.is_symlink():
        raise ValueError("项目导入记录必须位于本地项目目录。")
    if not path.exists():
        return frozenset()
    with path.open() as stream:
        return frozenset(row["source_locator"] for line in stream if line.strip()
                         and (row := json.loads(line)).get("field") == "highway_grade"
                         and str(row.get("original_value") or "").strip().lower() not in EMPTY_KEYS | PENDING)


def legacy_sources(root, meta):
    """Small, hashable description of provenance for old grade-bearing imports."""
    # A rebuilt project's metadata can list virtual columns that were never
    # present in the original normalized snapshot. Only row evidence can
    # distinguish an old default or an isolated category from a measurement.
    if "highway_grade" not in meta.columns:
        return None
    override = "highway_grade" in meta.overrides
    defaults = tuple(s.sheet_name for s in meta.sheets if (s.highway_grade or override)
                     and "highway_grade" not in s.mapping.values())
    whole = override and not meta.sheets and "highway_grade" not in meta.mapping.values()
    invalid = _invalid_locators(root, meta.data_version) if meta.import_issues.get("count") else frozenset()
    if not (whole or defaults or invalid):
        return None
    return meta.source_file, whole, defaults, invalid


def restore_sources(frame, legacy):
    if not legacy or "highway_grade" not in frame:
        return frame
    filename, whole, defaults, invalid = legacy
    source = (frame.grade_source.copy() if "grade_source" in frame
              else pd.Series(None, index=frame.index, dtype=object))
    if (whole or defaults) and "source_file" in frame:
        mask = source.isna() & frame.highway_grade.notna() & frame.source_file.eq(filename)
        if not whole:
            mask &= frame.source_sheet.isin(defaults)
        source.loc[mask] = "import_override"
    if invalid and "source_locator" in frame:
        source.loc[source.isna() & frame.source_locator.isin(invalid)] = "invalid"
    return frame.assign(grade_source=source)


def inferred_routes(frame):
    routes = frame.route_id.dropna().unique()
    inferred = {r for r in routes if infer_highway_grade(r)}
    if len(inferred) != len(routes):
        for key in CONTEXT:
            if key in frame:
                hinted = frame[key].astype("string").str.contains("高速", regex=False, na=False)
                inferred.update(frame.loc[hinted, "route_id"].dropna().unique())
    return inferred


def _grades(frame):
    from .data_onboarding import DOMAINS, EMPTY_KEYS
    blank = pd.Series(None, index=frame.index, dtype=object)
    grades = frame.get("highway_grade", frame.get("grade", blank)).astype("string").str.strip().str.lower()
    missing = grades.isna() | grades.isin(EMPTY_KEYS | PENDING)
    grades = grades.replace(DOMAINS).astype(object).where(~missing, None)
    source = frame.get("grade_source", blank).astype(object).copy()
    source.loc[grades.notna() & ~grades.isin(VALID_GRADES)] = "invalid"
    source.loc[source.isna() & grades.notna()] = "source_table"
    blocked = source.isin(["invalid", "conflict"])
    return grades.mask(blocked, None), source, ~blocked & (missing | source.eq(INFERRED_GRADE_SOURCE))


def apply_highway_grades(frame, highway_grades=()):
    """Source values win. An interval applies only to a unit wholly inside it."""
    if "route_id" not in frame:
        return frame.copy()
    entries = ProjectParameters(highway_grades=highway_grades or []).highway_grades
    grades, source, eligible = _grades(frame)
    if eligible.any():
        routes = frame.route_id
        inferred = eligible & routes.isin(inferred_routes(frame))
        grades.loc[inferred], source.loc[inferred] = "expressway", INFERRED_GRADE_SOURCE
        # Apply whole-route defaults before the more specific exceptions.
        start = end = None
        for entry in sorted(entries, key=lambda g: g.start_m is not None):
            scope = eligible & routes.eq(entry.route_id)
            if entry.start_m is not None:
                if not {"start_m", "end_m"} <= set(frame):
                    continue
                if start is None:
                    start, end = (pd.to_numeric(frame[k], errors="coerce") for k in ("start_m", "end_m"))
                scope &= start.ge(entry.start_m) & end.le(entry.end_m) & end.gt(start)
            grades.loc[scope], source.loc[scope] = entry.highway_grade, entry.grade_source
    return frame.assign(highway_grade=grades.infer_objects(), grade_source=source.infer_objects())


def candidates(frame, highway_grades=()):
    """Include editable mappings plus uncovered routes. Null choices are UI placeholders only."""
    rows = [g.model_dump(exclude_none=True) for g in highway_grades]
    if "route_id" not in frame:
        return rows
    effective = apply_highway_grades(frame, highway_grades)
    defaults = {g.route_id for g in highway_grades if g.start_m is None}
    pending = effective.grade_source.isna() | effective.grade_source.eq(INFERRED_GRADE_SOURCE)
    routes = set(effective.loc[pending, "route_id"].dropna()) - defaults
    inferred = inferred_routes(effective) if routes else set()
    for route in sorted(routes):
        rows.append(dict(route_id=route, highway_grade="expressway" if route in inferred else None,
                         grade_source=INFERRED_GRADE_SOURCE if route in inferred else None))
    return rows


def proposed_grades(frame, mapping, filename, sheet=None):
    """Preview source hints before accepting a sheet's field mapping."""
    from .data_onboarding import EMPTY_KEYS
    inverse = {target: col for col, target in mapping.items()}
    if "route_id" not in inverse:
        return []
    data = pd.DataFrame({k: frame[inverse[k]] for k in ("route_id", "highway_grade", "route_name", "management_unit")
                         if k in inverse})
    data["route_id"] = data.route_id.astype("string").str.strip()
    data = data[data.route_id.notna() & ~data.route_id.str.lower().isin(EMPTY_KEYS)]
    return candidates(data.assign(source_file=filename, source_sheet=sheet))


def import_parameters(params, panel):
    """Bind inferred defaults only at import time. Existing project hashes stay intact."""
    routes = set(panel.route_id)
    if any(g.route_id not in routes for g in params.highway_grades):
        raise ValueError("公路技术等级包含未导入的路线，请核对路线编码。")
    inferred = inferred_routes(panel)
    if any(g.grade_source == INFERRED_GRADE_SOURCE and g.route_id not in inferred for g in params.highway_grades):
        raise ValueError("缺少高速公路推定依据，请核实后再确认技术等级。")
    confirmed = [g for g in params.highway_grades if g.grade_source != INFERRED_GRADE_SOURCE]
    entries = [HighwayGrade.model_validate(g) for g in candidates(panel, confirmed) if g["highway_grade"]]
    return params.model_copy(update={"highway_grades": entries})
