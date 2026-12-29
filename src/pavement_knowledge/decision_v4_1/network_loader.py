"""Read-only adapters for the Guangdong operating grid and regional project frames."""
from math import isfinite
import re

import duckdb
import pandas as pd

from . import ROOT, load_config, validate_horizon
from .grade_assumptions import MISSING_GRADE_LABELS
from .engineering import distress_summary
from .rolling_unified_planner import (
    L2_CHECKS, L2_MEASUREMENTS, UnifiedUnit, _num, normalize_grade_code, normalize_pavement_type, parse_stake_m,
)

_STRUCTURE = {"桥梁": "bridge", "桥": "bridge", "桥面": "bridge", "bridge": "bridge",
              "隧道": "tunnel", "隧": "tunnel", "tunnel": "tunnel", "涵洞": "special", "culvert": "special",
              "special": "special", "boundary": "boundary"}
_MARKED_STAKE = re.compile(r"^([Kk]?\d+\+\d+(?:\.\d+)?|\d+(?:\.\d+)?)\s*[（(\[]?\s*"
                           r"(桥梁?|桥面|隧道?|涵洞|bridge|tunnel|culvert)\s*[）)\]]?$", re.I)
_INDICES = ("pci", "rqi", "rdi", "pbi", "sri", "pwi", "pqi", "mqi", "sci", "bci", "tci")


def _value(row, *names, default=None):
    for name in names:
        v = row.get(name)
        if v is not None and not pd.isna(v) and (not isinstance(v, str) or v.strip()):
            return v
    return default


def _flag(row, *names):
    for key in names:
        value = _value(row, key)
        if value is None:
            continue
        if isinstance(value, str):
            value = value.strip().lower()
            if value in ("false", "否", "0", "no"):
                continue
            if value not in ("true", "是", "1", "yes"):
                raise ValueError(f"无法识别布尔字段 {key}")
        if value:
            return True
    return False


def split_marked_stake(value):
    marked = _MARKED_STAKE.fullmatch(str(value).strip()) if isinstance(value, str) else None
    return (marked[1], _STRUCTURE[marked[2].casefold()]) if marked else (value, None)


def _stake(value):
    return parse_stake_m(split_marked_stake(value)[0])


def structure_kind(row):
    """Look only at location-specific evidence. A route name or design clearance is not a bridge."""
    for key in ("special_kind", "obstruction", "stake_structure_category", "structure_category", "supplemental_structure_category",
                "section_structure_category", "structure", "structure_type", "section_structure",
                "bridge_tunnel_name", "section_bridge_tunnel_name", "构造物", "桥隧名称"):
        value = str(_value(row, key, default="")).strip().casefold()
        if value in _STRUCTURE:
            return _STRUCTURE[value]
        if value.endswith(("大桥", "中桥", "小桥", "特大桥", "高架桥", "立交桥", "桥梁", "桥面铺装")):
            return "bridge"
        if value.endswith("隧道"):
            return "tunnel"
        if key.endswith("bridge_tunnel_name") or key == "桥隧名称":
            if value not in ("", "-", "—", "/", "0", "无", "否", "无桥隧", "路基", "未知", "未提供",
                             "不适用", "nan", "none", "null", "n/a"):
                return "bridge" if value.endswith("桥") else "special"
    for key in ("start_stake", "end_stake", "stake", "stake_marker", "起点桩号", "终点桩号", "桩号",
                "start_m", "end_m", "start_stake_m", "end_stake_m"):
        value = row.get(key)
        if isinstance(value, str) and (match := _MARKED_STAKE.fullmatch(value.strip())):
            return _STRUCTURE[match[2].casefold()]
    if _flag(row, "is_bridge"):
        return "bridge"
    if _flag(row, "is_tunnel"):
        return "tunnel"
    if (_flag(row, "is_special", "physical_obstruction", "structure_review")
            or _value(row, "excluded_reason") == "structure_special_review"):
        return "boundary"
    return ""


class NetworkUnitError(ValueError):
    """The offending identifier is available locally, never in the exception text."""

    def __init__(self, unit_id, reason):
        self.unit_id = unit_id
        super().__init__(reason)


def units_from_regional_frame(frame: pd.DataFrame, natural_paths_by_unit=None,
                              management_unit=None, *, highway_grades=None) -> list[UnifiedUnit]:
    """Convert one current observation per unit. Numeric locations are in metres."""
    if not frame.columns.is_unique:
        raise ValueError("项目表存在重名字段。")
    if highway_grades is not None:
        from ..agent_v5.highway_grades import apply_highway_grades
        frame = apply_highway_grades(frame, highway_grades)
    paths = natural_paths_by_unit if natural_paths_by_unit is not None else {}
    seen = set()
    units = []
    for r in frame.to_dict("records"):
        route = str(_value(r, "route_id", "route", "route_code", default="")).strip()
        direction = str(_value(r, "direction_code", "direction", default="")).strip()
        lane = str(_value(r, "lane_code", "lane", default="")).strip()
        start = _stake(_value(r, "start_m", "start_stake_m", "start_stake"))
        end = _stake(_value(r, "end_m", "end_stake_m", "end_stake"))
        length = _num(_value(r, "length_m", "segment_length_m"))
        if start is None and end is not None and length is not None:
            start = end-length
        if end is None and start is not None and length is not None:
            end = start+length
        if not route or start is None or end is None or not isfinite(start) or not isfinite(end) or end <= start:
            raise NetworkUnitError(_value(r, "segment_id", "unit_id"), "缺少路线或有效的起终点桩号。")
        if length is None:
            length = end-start
        if length <= 0:
            raise NetworkUnitError(_value(r, "segment_id", "unit_id"), "单元长度必须为正。")
        raw_id = _value(r, "segment_id", "unit_id", default=f"{route}|{direction}|{lane}|{start}|{end}")
        sid = str(raw_id).strip()
        if sid in seen:
            raise NetworkUnitError(sid, "同一基期存在重复的单元编号。")
        seen.add(sid)
        pavement = str(_value(r, "pavement_type", "raw_pavement_label", default="unknown"))
        surface = normalize_pavement_type(pavement)
        special_kind = structure_kind(r)
        special = bool(special_kind)
        blocked = (_flag(r, "quarantined", "quality_blocked", "conflict")
                   or _value(r, "status", "h1_status") == "quality_blocked")
        grade_raw = _value(r, "highway_grade", "grade")
        grade = normalize_grade_code(grade_raw)
        grade_source = _value(r, "grade_source")
        if grade == "unknown" and str(grade_raw or "").strip().casefold() not in MISSING_GRADE_LABELS:
            grade_source = "invalid"
        grade_context = " ".join(str(_value(r, key, default="")) for key in (
            "route_name", "source_file", "source_sheet", "management_unit", "project_name"))
        components = {key+"_t": _num(_value(r, key+"_t", key, key.upper())) for key in _INDICES}
        components["pci_t"] = _num(_value(r, "pci_standard_t", "pci_t", "pci_standard", "pci", "PCI"))
        natural = {}
        if surface == "asphalt" and not blocked:
            source = paths.get(raw_id, paths.get(sid, {}))
            for key, seq in source.items():
                name = "pci" if key == "pci_standard" else key.lower()
                if name in _INDICES and seq is not None:
                    natural[name] = [_num(v) for v in seq]
        label = management_unit or _value(r, "management_unit", "maintenance_unit", "route_name",
                                          default="未填管养单位")
        gaps = r.get("l2_missing")
        if isinstance(gaps, str):
            gaps = [gaps] if gaps.strip() else []
        elif not isinstance(gaps, (list, tuple)):
            gaps = []
        units.append(UnifiedUnit(
            segment_id=sid, route_id=route, direction=direction, lane=lane,
            highway_grade=grade, grade_source=grade_source, grade_context=grade_context,
            start_m=start, end_m=end, length_m=length, pavement_type=surface,
            raw_pavement_label=str(_value(r, "raw_pavement_label", default=pavement)),
            management_unit=str(label).strip(), **components,
            area_m2=_num(_value(r, "area_m2", "inspected_area_m2")),
            area_estimated=_flag(r, "area_estimated"),
            is_special=special, special_kind=special_kind,
            safety_recheck=_flag(r, "safety_recheck", "poor_skid_resistance"), quarantined=blocked,
            physical_pocket=_flag(r, "physical_pocket"), corridor_length_m=_num(r.get("corridor_length_m")),
            input_mode=str(_value(r, "input_mode", default="full_5")), natural_paths=natural,
            natural_paths_include_origin=False, l2_verified=_flag(r, "l2_verified"),
            **{key: _num(_value(r, key)) for key in L2_MEASUREMENTS},
            **{key: _flag(r, key) if _value(r, key) is not None else None for key in L2_CHECKS},
            source_record_id=_value(r, "source_record_id"),
            route_code=_value(r, "route_code"), route_name=_value(r, "route_name"),
            source_locator=_value(r, "source_locator"), area_source=_value(r, "area_source"),
            distress_source_locator=_value(r, "distress_detail_source_locator"),
            structure_source_locator=_value(r, "structure_source_locator"),
            structure_category=_value(r, "structure_category", "section_structure_category"),
            score_version=_value(r, "score_version"),
            distress_summary=_value(r, "distress_summary") or distress_summary(r.get("distress_diagnosis")),
            surface_thickness_cm=_num(_value(r, "surface_thickness_cm")),
            base_thickness_cm=_num(_value(r, "base_thickness_cm")),
            structure_thickness_conflict=_flag(r, "structure_thickness_conflict", "has_thickness_conflict"),
            requires_pretreatment=(_flag(r, "requires_pretreatment")
                                   if _value(r, "requires_pretreatment") is not None else None),
            forecast_model=_value(r, "forecast_model"), forecast_origin=_value(r, "forecast_origin"),
            eligible_methods=list(r["eligible_methods"]) if isinstance(r.get("eligible_methods"), (list, tuple)) else None,
            l2_missing=list(gaps),
        ))
    return units


def seed_review_rows(as_of_year, *, isolated_only=False):
    """Read the original H1 scope, including units absent from the forecast grid.

    Inspection quality is local to this source observation. Structure intersections
    flag review even when they cover less than half of a lane unit.
    """
    spec = load_config()["seed_network"]
    if as_of_year != spec["as_of_year"]:
        return []
    query = """
        WITH h1 AS (
          SELECT * FROM read_json(?, format='newline_delimited', columns={
              segment_id:'VARCHAR', source_record_id:'VARCHAR', inspection_id:'VARCHAR', route_id:'VARCHAR',
              direction_code:'VARCHAR', lane_code:'VARCHAR', start_stake_m:'DOUBLE',
              end_stake_m:'DOUBLE', evaluation_year:'INTEGER', status:'VARCHAR',
              pavement_type:'VARCHAR', sri:'DOUBLE', pwi:'DOUBLE'})
          WHERE evaluation_year=? AND (NOT ? OR status IN ('quality_blocked', 'other_pavement'))
        ), h2 AS (
          SELECT * FROM read_json(?, format='newline_delimited', columns={
              segment_id:'VARCHAR', source_record_id:'VARCHAR', need:'STRUCT(actions VARCHAR[])'})
        ), structure AS (
          SELECT segment_id, first(structure_category ORDER BY overlap_length_m DESC, structure_id) AS kind
          FROM segment_structure_mapping
          WHERE overlap_length_m>0 AND structure_category IN ('bridge','tunnel','culvert','桥梁','隧道','涵洞')
          GROUP BY segment_id
        )
        SELECT h1.segment_id, h1.route_id AS route, r.project_name AS section,
               r.route_code, r.display_name AS route_name, r.project_name AS management_unit,
               h1.direction_code AS direction, h1.lane_code AS lane, h1.start_stake_m AS start_m,
               h1.end_stake_m AS end_m, h1.evaluation_year AS year,
               coalesce(h1.pavement_type, i.pavement_type) AS pavement_type,
               'expressway' AS highway_grade, h1.sri AS baseline_sri,
               h1.pwi AS baseline_pwi, h1.status='quality_blocked' AS quarantined,
               structure.kind IS NOT NULL AS is_special, structure.kind AS special_kind,
               coalesce(list_contains(h2.need.actions, 'safety_recheck'), false) AS safety_recheck
        FROM h1 LEFT JOIN h2 USING (segment_id, source_record_id)
        LEFT JOIN structure USING (segment_id)
        JOIN routes r ON r.route_id=h1.route_id
        LEFT JOIN inspections i ON i.inspection_id=h1.inspection_id AND i.route_id=h1.route_id
            AND i.evaluation_year=h1.evaluation_year AND i.source_record_id=h1.source_record_id
    """
    with duckdb.connect(str(ROOT / spec["database"]), read_only=True) as db:
        return db.sql(query, params=[str(ROOT / spec["h1"]), as_of_year, isolated_only,
                                     str(ROOT / spec["h2"])]).to_arrow_table().to_pylist()


# Project only the observation and location columns of the old operating grid.
# No v2 forecasts or preselected first-year candidates enter the planning pool.
_GRID = """
WITH h1 AS (
  SELECT * FROM read_json(?, format='newline_delimited', columns={
    segment_id:'VARCHAR', inspection_id:'VARCHAR', source_record_id:'VARCHAR',
    evaluation_year:'INTEGER', status:'VARCHAR', pavement_type:'VARCHAR'})
), h2 AS (
  SELECT * FROM read_json(?, format='newline_delimited', columns={
    segment_id:'VARCHAR', source_record_id:'VARCHAR', status:'VARCHAR', need:'STRUCT(actions VARCHAR[])'})
), mixed AS (
  SELECT m.segment_id, first(m.structure_category ORDER BY m.overlap_length_m DESC, m.structure_id) AS obstruction,
         min(s.start_stake_m) AS obstruction_start, max(s.end_stake_m) AS obstruction_end
  FROM segment_structure_mapping m JOIN pavement_structures s USING (structure_id)
  WHERE m.overlap_length_m>0 AND m.structure_category IN ('bridge','tunnel','culvert','桥梁','隧道','涵洞')
  GROUP BY m.segment_id
), distress AS (
  SELECT inspection_id, string_agg(DISTINCT distress_name_cn, '、' ORDER BY distress_name_cn) AS description
  FROM distress_records WHERE measured_value > 0 GROUP BY inspection_id
)
SELECT o.segment_id, o.route_id, o.direction_code, o.lane_code, o.start_stake_m AS start_m,
       o.end_stake_m AS end_m, o.segment_length_m, o.source_record_id, o.input_mode,
       o.pci_standard_t, o.pqi_t, o.rqi_t, o.rdi_t, o.pbi_t, o.sri_t, o.as_of_year,
       h1.pavement_type, h1.status AS h1_status, h2.status AS h2_status,
       h1.status='quality_blocked' AS quarantined,
       list_contains(h2.need.actions, 'safety_recheck') AS safety_recheck,
       r.project_name AS management_unit, 'expressway' AS highway_grade,
       r.route_code, r.display_name AS route_name, src.source_locator,
       a.inspected_area_m2 AS area_m2, o.structure_category, o.surface_thickness_cm, o.base_thickness_cm,
       o.has_thickness_conflict, d.description AS distress_summary, a.source_locator AS distress_detail_source_locator,
       ps.source_locator AS structure_source_locator,
       mixed.obstruction, mixed.obstruction_start, mixed.obstruction_end,
       coalesce(mixed.obstruction, o.structure_category) AS special_kind,
       (o.dominant_structure_coverage_t IS DISTINCT FROM 1 OR o.has_thickness_conflict
        OR o.structure_category NOT IN ('subgrade', 'roadbed', '路基')) AS structure_review
FROM read_parquet(?) o
LEFT JOIN routes r ON r.route_id=o.route_id
LEFT JOIN h1 ON h1.segment_id=o.segment_id AND h1.inspection_id=o.inspection_id
    AND h1.source_record_id=o.source_record_id AND h1.evaluation_year=o.as_of_year
LEFT JOIN h2 ON h2.segment_id=o.segment_id AND h2.source_record_id=o.source_record_id
LEFT JOIN inspections a ON a.source_record_id=o.distress_source_record_id AND a.route_id=o.route_id
    AND a.direction_code=o.direction_code AND a.lane_code=o.lane_code
    AND a.start_stake_m=o.start_stake_m AND a.end_stake_m=o.end_stake_m
    AND a.evaluation_year=o.as_of_year AND a.source_table_type='asphalt_PCI'
LEFT JOIN mixed ON mixed.segment_id=o.segment_id
LEFT JOIN distress d ON d.inspection_id=a.inspection_id
LEFT JOIN source_records src ON src.source_record_id=o.source_record_id
LEFT JOIN pavement_structures ps ON ps.structure_id=o.structure_id
WHERE o.as_of_year=? AND o.evaluation_year=o.as_of_year
ORDER BY o.route_id, o.direction_code, o.lane_code, o.start_stake_m
"""

_PATHS = """
SELECT segment_id, route_id, input_mode, horizon, pci_standard, rqi, rdi, pbi, sri, pqi,
       (target_year=as_of_year+horizon AND trained_through<=as_of_year
        AND knowledge_kind='model_prediction' AND advisory_only) AS valid
FROM read_parquet(?)
WHERE model=? AND scenario=? AND as_of_year=? AND horizon<=?
ORDER BY segment_id, horizon
"""

# One row per original PCI record. Retain shifted historical mapping IDs for audit,
# but never count those intersections as additional lengths or observations.
_CEMENT = """
WITH mapping AS (
  SELECT inspection_id, list(DISTINCT segment_id ORDER BY segment_id) AS mapped,
         max(segment_id) FILTER (WHERE match_method='exact_lane_interval') AS exact_id,
         count(*) FILTER (WHERE match_method='exact_lane_interval') AS exact_count
  FROM segment_inspection_mapping GROUP BY inspection_id
)
SELECT i.source_record_id, i.route_id, i.direction_code, i.lane_code, i.start_stake_m,
       i.end_stake_m, i.segment_length_m, i.inspected_area_m2, i.pci_standard, r.project_name,
       r.route_code, r.display_name, i.source_locator, m.exact_id, m.exact_count, m.mapped
FROM inspections i JOIN routes r USING (route_id) LEFT JOIN mapping m USING (inspection_id)
WHERE i.evaluation_year=? AND i.source_table_type='cement_PCI' AND i.pavement_type='cement'
ORDER BY i.route_id, i.direction_code, i.lane_code, i.start_stake_m
"""


def _pockets(frame):
    """Only two observed physical obstructions establish a minimum-length exemption."""
    same = frame[["route_id", "direction_code", "lane_code"]]
    touching = same.eq(same.shift()).all(axis=1) & (frame.start_m-frame.end_m.shift()).abs().le(1e-7)
    if (same.eq(same.shift()).all(axis=1) & (frame.start_m < frame.end_m.shift()-1e-7)).any():
        raise ValueError("运营路网存在同车道区间重叠。")
    blocked = frame.obstruction.notna()
    left = touching & blocked.shift(fill_value=False)
    right = touching.shift(-1, fill_value=False) & blocked.shift(-1, fill_value=False)
    group = (~touching | blocked | left).cumsum()
    frame["physical_pocket"] = ~blocked & left.groupby(group).transform("any") & right.groupby(group).transform("any")
    lo = frame.obstruction_start.clip(lower=frame.start_m)
    hi = frame.obstruction_end.clip(upper=frame.end_m)
    start = frame.start_m.mask(left & ~blocked, hi.shift()).groupby(group).transform("min")
    end = frame.end_m.mask(right & ~blocked, lo.shift(-1)).groupby(group).transform("max")
    frame["corridor_length_m"] = end-start


def _bind_forecasts(frame, paths, knots):
    keys = ["segment_id", "route_id", "input_mode"]
    full = paths.input_mode.eq("full_5")
    other = paths[["rqi", "rdi", "pbi", "sri", "pqi"]]
    if (not paths.valid.fillna(False).all() or not paths.pci_standard.between(0, 100).all()
            or not other.loc[full].notna().all().all() or other.loc[~full].notna().any().any()
            or len(paths) != len(frame)*knots or paths.duplicated(["segment_id", "horizon"]).any()
            or not paths.horizon.isin(range(1, knots+1)).all()
            or not pd.MultiIndex.from_frame(paths[keys].drop_duplicates()).sort_values().equals(
                pd.MultiIndex.from_frame(frame[keys]).sort_values())):
        raise ValueError("P3.3 路径存在重复、缺失、错位或起报时间错误。")
    names = ("pci", "rqi", "rdi", "pbi", "sri")
    values = paths[["pci_standard", *names[1:]]].to_numpy().reshape(len(frame), knots, len(names))
    return {sid: {k: row[:, j].tolist() for j, k in enumerate(names) if j == 0 or mode == "full_5"}
            for sid, mode, row in zip(paths.segment_id.iloc[::knots], paths.input_mode.iloc[::knots], values)}


def load_seed_network_units(as_of_year=2025, horizon_years=5) -> list[UnifiedUnit]:
    """Load the entire H1-approved operating grid and separately audited cement records."""
    spec = load_config()["seed_network"]
    h = validate_horizon(horizon_years)
    if type(as_of_year) is not int or as_of_year != spec["as_of_year"]:
        raise ValueError(f"内置 P3.3 路网仅支持 {spec['as_of_year']} 年起报。")
    knots = min(h, spec["forecast_years"])
    with duckdb.connect(str(ROOT / spec["database"]), read_only=True) as db:
        grid = db.execute(_GRID, [str(ROOT / spec[k]) for k in ("h1", "h2", "observations")]
                          + [as_of_year]).df()
        paths = db.execute(_PATHS, [str(ROOT / spec["paths"]), spec["model"], spec["scenario"],
                                    as_of_year, knots]).df()
        cement = db.sql(_CEMENT, params=[as_of_year]).to_arrow_table().to_pylist()
    if (grid.empty or not grid.segment_id.is_unique or grid.management_unit.isna().any()
            or not grid.pavement_type.eq("asphalt").all() or grid.h1_status.isna().any()
            or grid.h2_status.isna().any() or not grid.h1_status.eq(grid.h2_status).all()
            or not (grid.quarantined | grid.h1_status.eq(grid.input_mode)).all()
            or not grid.input_mode.isin(("full_5", "pci_fallback")).all()):
        raise ValueError("运营观测与 H1/H2 单元身份或质量状态不一致。")
    _pockets(grid)
    bound = _bind_forecasts(grid, paths, knots)
    grid["forecast_model"] = spec["model"]
    grid["forecast_origin"] = as_of_year
    units = units_from_regional_frame(grid, bound)
    asphalt_ids = set(grid.segment_id)
    if len({r["source_record_id"] for r in cement}) != len(cement):
        raise ValueError("水泥路面原始记录重复。")
    for r in cement:
        ids = tuple(r["mapped"] or ())
        if r["exact_count"] != 1 or not asphalt_ids.isdisjoint(ids):
            raise ValueError("水泥路面映射不唯一或与沥青单元重叠。")
        units.append(UnifiedUnit(
            segment_id=r["exact_id"], source_record_id=r["source_record_id"], mapped_segment_ids=ids,
            route_code=r["route_code"], route_name=r["display_name"], source_locator=r["source_locator"],
            route_id=r["route_id"], management_unit=r["project_name"], highway_grade="expressway",
            direction=r["direction_code"], lane=r["lane_code"], start_m=r["start_stake_m"],
            end_m=r["end_stake_m"], length_m=r["segment_length_m"], area_m2=r["inspected_area_m2"],
            pavement_type="cement", raw_pavement_label="水泥混凝土", pci_t=r["pci_standard"],
            input_mode="other_pavement",
        ))
    return units
