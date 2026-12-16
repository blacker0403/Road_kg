"""Profile first. Only an explicitly confirmed mapping creates a project."""
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unicodedata
from uuid import uuid4

import numpy as np
import pandas as pd

from pavement_knowledge.knowledge_v4_1 import load_config

from . import EMPTY, ROAD, ROOT
from .schemas import ProjectMetadata, SchemaMappingProposal
from .workspace_manager import WorkspaceManager, json_value

KEY = ["route_id", "segment_id", "as_of_year"]
CORE = [*KEY, "pci_standard_t"]
RANK_FIELDS = ["direction_code", "lane_code", "start_m", "end_m", "highway_grade", "pavement_type"]
GEOMETRY = [*RANK_FIELDS, "structure_category", "area_m2"]
L1_KEYS = ["highway_grade", "pavement_type", "start_m", "end_m"]
SCORES = ["pci_standard_t", "rqi_t", "rdi_t", "pbi_t", "sri_t"]
ALIASES = {
    "route_id": "路线 路线编号 路线编码 路线ID 道路编号 route road_id",
    "segment_id": "单元 单元ID 路段ID 路段编号 单元编号 区间ID segment unit_id",
    "direction_code": "方向 行车方向 路线方向 direction",
    "lane_code": "车道 车道号 车道编码 lane",
    "start_m": "起点 起点桩号 起始桩号 起点里程 起桩 起点米 start start_stake from",
    "end_m": "终点 终点桩号 结束桩号 终点里程 止桩 终点米 end end_stake to",
    "as_of_year": "年份 年度 基准年 检测年份 评定年份 检测年 year evaluation_year",
    "highway_grade": "公路等级 道路等级 技术等级 grade",
    "pavement_type": "路面类型 路面材质 路面种类 surface",
    "pci_standard_t": "PCI 标准PCI PCI标准 PCI标准值 PCI_standard 路面损坏状况指数",
    "rqi_t": "RQI 行驶质量指数", "rdi_t": "RDI 车辙深度指数", "sri_t": "SRI 抗滑性能指数",
    "pwi_t": "PWI 路面磨耗指数",
    "pbi_t": "PBI 路面跳车指数", "pqi_t": "PQI", "pssi": "PSSI_t 结构强度指数",
    "structure_category": "构造物 结构类别 构造物类型 结构类型 structure",
    "area_m2": "面积 检测面积 路面面积 inspected_area_m2 area",
    "width_m": "宽度 车道宽度 车道宽 路面宽度 width",
    "natural_traffic_veh_per_day": "交通量 日均交通量 AADT traffic",
    "service_age_years": "服役年限 路龄 使用年限 age",
    "traffic_year": "交通年份", "heavy_vehicle_veh_per_day": "重车交通量",
    "safety_recheck": "安全复核", "distress_items": "病害 病害明细 distress",
    "maintenance_records": "养护记录 养护历史 maintenance", "rut_depth_mm": "车辙深度",
    "source_record_id": "来源记录ID", "tau_crit": "预警阈值",
}
YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d)")
STAKE = re.compile(r"[Kk]?\s*(\d+)\s*\+\s*(\d+(?:\.\d+)?)")
DOMAINS = {"高速公路": "expressway", "高速": "expressway", "一级": "class_1", "二级": "class_2",
           "三级": "class_3", "四级": "class_4", "沥青": "asphalt", "沥青路面": "asphalt",
           "水泥混凝土": "cement", "水泥": "cement", "水泥混凝土路面": "cement",
           "路基": "subgrade", "roadbed": "subgrade", "桥梁": "bridge", "隧道": "tunnel"}


def _read(file_path):
    path = Path(file_path).resolve()
    if any(path.is_relative_to(ROOT / d) for d in ("data", "results/research", "databases", "archive")):
        raise ValueError("Choose an external input, not a repository data or state file")
    opts = dict(dtype=object, keep_default_na=False, na_values=[""])
    sheet = None
    if path.suffix.lower() == ".csv":
        df = pd.read_csv(path, encoding="utf-8-sig", **opts)
    elif path.suffix.lower() == ".xlsx":
        with pd.ExcelFile(path) as book:
            sheet = book.sheet_names[0]
            df = pd.read_excel(book, sheet_name=sheet, **opts)
    elif path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path)
    else:
        raise ValueError("Expected .csv, .xlsx or .parquet")
    df.columns = df.columns.astype(str)
    return df, sheet


def _key(s):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", s).lower())


def _proposal(df):
    cfg = load_config()
    fields = set(ALIASES).union(*cfg["layers"].values()) - {"pci", "rqi", "sri", "rdi", "pbi", "pqi", "pwi"}
    names = {_key(alias): k for k in fields for alias in [k, *ALIASES.get(k, "").split()]}
    mapping, hints, flags = {}, {}, []
    for col in df:
        name = _key(col)
        year = YEAR.search(name)
        if year:
            name = name.replace(year[0], "").strip("年")
        field = names.get(name)
        if not field:
            field = names.get(re.sub(r"(?:公里|千米|米|km|mm|m2|m|平方米|辆日|分)$", "", name))
        if not field:
            continue
        if field in ("start_m", "end_m"):
            unit = "km" if name.endswith(("km", "千米", "公里")) else "m"
            if df[col].dropna().astype(str).str.fullmatch(STAKE).any():
                unit = "K+m" if unit == "m" else unit
            elif not name.endswith(("m", "米", "公里")):
                flags.append(f"{col}: confirm stake unit (assumed m)")
            hints[col] = unit
        if name == "pci":
            flags.append(f"{col}: confirm standard PCI, not repaired PCI")
        if year and field in (*SCORES, "pqi_t", "pwi_t", "pssi"):
            field += "@" + year[0]
        if field in mapping.values():
            flags.append(f"{field}: multiple source columns")
        mapping[col] = field
    if any("@" in k for k in mapping.values()):
        for k in set(mapping.values()) & set([*SCORES, "pqi_t", "pwi_t", "pssi"]):
            flags.append(f"{k}: undated observation assigned only to the latest year")
    return mapping, hints, flags


def _profile(df, mapping, hints, sheet):
    inverse = {v: k for k, v in mapping.items()}
    keys = [inverse[k] for k in KEY if k in inverse]
    # Profile nested values by content without flattening the stored Parquet columns.
    comparable = df.copy(deep=False)
    for col in df.columns[df.dtypes.eq(object)]:
        comparable[col] = df[col].map(lambda v: json.dumps(json_value(v), sort_keys=True)
                                      if isinstance(v, (list, dict, np.ndarray)) else v)
    conflicts = 0
    if len(keys) == len(KEY) and len(df):
        conflicts = int(comparable.drop_duplicates().duplicated(keys, keep=False).sum())
    years = [c for c in df if YEAR.search(c) or mapping.get(c) == "as_of_year"]
    return dict(row_count=len(df), columns=df.columns.tolist(), sheet_name=sheet, year_columns=years,
                unit_hints=hints, missingness=df.isna().sum().to_dict(),
                duplicate_rows=int(comparable.duplicated().sum()), conflicting_rows=conflicts)


def profile_dataset(file_path):
    df, sheet = _read(file_path)
    mapping, hints, _ = _proposal(df)
    return _profile(df, mapping, hints, sheet)


def propose_schema_mapping(file_path):
    df, sheet = _read(file_path)
    mapping, hints, flags = _proposal(df)
    fields = {v.split("@")[0] for v in mapping.values()}
    if any("@" in v for v in mapping.values()):
        fields.add("as_of_year")
    return SchemaMappingProposal(file_path=str(file_path), mapping=mapping, unit_hints=hints,
                                 ambiguities=flags, unmapped_columns=[c for c in df if c not in mapping],
                                 missing_fields=sorted(set(CORE)-fields),
                                 profile=_profile(df, mapping, hints, sheet))


def _stake(value, unit):
    if pd.isna(value):
        return np.nan
    match = STAKE.fullmatch(str(value).strip())
    if match:
        return 1000*int(match[1]) + float(match[2])
    return pd.to_numeric(value, errors="coerce") * (1000 if unit == "km" else 1)


def _long_form(df):
    dated = {c: c.split("@") for c in df if "@" in c}
    if not dated:
        return df
    if "as_of_year" in df:
        raise ValueError("Choose either a year column or year-specific indicators")
    base = df.drop(columns=list(dated))
    if set(base).intersection(k for k, _ in dated.values()):
        raise ValueError("Ambiguous dated and undated columns for the same observation")
    years = sorted({y for _, y in dated.values()})
    # Undated measurements must not become historical training features.
    stable = [*GEOMETRY, "route_id", "segment_id", "width_m", "source_record_id", "source_row",
              "source_file", "source_sheet", "source_locator"]
    identity = base[base.columns.intersection(stable)]
    return pd.concat([(base if year == years[-1] else identity).assign(
        as_of_year=int(year), **{k: df[c] for c, (k, y) in dated.items() if y == year})
        for year in years], ignore_index=True)


def _normalize(raw, mapping, overrides, sheet, path):
    if not set(mapping) <= set(raw) and set(mapping.values()) <= set(raw):
        mapping = {src: dest for dest, src in mapping.items()}
    if set(mapping)-set(raw) or len(set(mapping.values())) != len(mapping):
        raise ValueError("Missing source column or ambiguous canonical mapping")
    cfg = load_config()
    known = set(ALIASES).union(*cfg["layers"].values())
    unknown = {k.split("@")[0] for k in mapping.values()} - known
    if unknown:
        raise ValueError(f"Unknown canonical fields: {sorted(unknown)}")
    df = raw[list(mapping)].rename(columns=mapping).copy()
    df["source_row"] = np.arange(len(df)) + (1 if path.suffix.lower() == ".parquet" else 2)
    df["source_file"], df["source_sheet"] = path.name, sheet
    df["source_locator"] = path.name + (f"#sheet={sheet}" if sheet else "") + "!R" + df.source_row.astype(str)
    if "source_record_id" in df:
        raw_ids = df.source_record_id.astype("string").str.strip()
        df["source_record_id"] = raw_ids.replace("", pd.NA).fillna(df.source_locator)
    else:
        df["source_record_id"] = df.source_locator
    df = _long_form(df)
    for k in ["highway_grade", "pavement_type", "structure_category", "width_m"]:
        if k not in df and k in overrides:
            df[k] = overrides[k]
    original = df.copy()
    issues = []

    def isolate(field, mask, reason):
        if not mask.any():
            return
        for idx in df.index[mask]:
            row = original.loc[idx]
            value = row[field]
            issues.append(dict(source_locator=row.source_locator, source_record_id=str(row.source_record_id),
                               source_row=int(row.source_row), as_of_year=str(row.get("as_of_year", "")),
                               segment_id=str(row.get("segment_id", "")), field=field, reason=reason,
                               original_value=None if pd.isna(value) else str(value),
                               action="exclude_observation" if field == "pci_standard_t" else "set_missing"))
        df.loc[mask, field] = np.nan

    for src, field in mapping.items():
        if field in ("start_m", "end_m"):
            unit = overrides.get("unit_hints", {}).get(src, overrides.get("stake_unit"))
            if unit is None:
                unit = "km" if _key(src).endswith(("km", "公里", "千米")) else "m"
            if unit not in ("km", "m", "K+m"):
                raise ValueError(f"Unknown stake unit: {unit}")
            df[field] = df[field].map(lambda v: _stake(v, unit))
    for col in sorted(set(cfg["domains"]) & set(df)):
        df[col] = df[col].map(lambda v: DOMAINS.get(str(v).strip().lower(), str(v).strip().lower())
                              if pd.notna(v) else None)
        # Keep special-asset labels for the engineering adapter. Never turn an
        # invalid supplied condition into a favourable configured default.
        if col != "structure_category" and col not in cfg["field_defaults"]:
            isolate(col, df[col].notna() & ~df[col].isin(cfg["domains"][col]), "unknown_category")
    booleans = set(cfg["boolean_fields"]) | {"safety_recheck"}
    for col in sorted(booleans & set(df)):
        values = df[col].astype(str).str.lower().map({"true": True, "是": True, "1": True, "1.0": True,
                                                        "false": False, "否": False, "0": False, "0.0": False})
        invalid = df[col].notna() & values.isna()
        if col in {"safety_recheck", "poor_skid_resistance"} and invalid.any():
            df["invalid_safety_input"] = invalid | df.get("invalid_safety_input", False)
        isolate(col, invalid, "invalid_boolean")
        df[col] = values
    numbers = known - set(cfg["domains"]) - booleans - {"route_id", "segment_id", "direction_code",
              "lane_code", "distress_items", "maintenance_records", "source_record_id"}
    scores = set(SCORES) | set(cfg["index_fields"]) | {"pssi", "pqi_t", "pwi_t"}
    nonnegative = (set().union(*cfg["layers"].values())
                   - set(cfg["signed_fields"])) | {"natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day",
                                                   "service_age_years"}
    for col in sorted(numbers & set(df)):
        values = pd.to_numeric(df[col], errors="coerce").astype(float)
        df[col] = values
        invalid = original[col].notna() & ~np.isfinite(values)
        if col in ("as_of_year", "traffic_year"):
            if invalid.any() or (values.dropna() % 1 != 0).any():
                raise ValueError(f"Expected integer year: {col}")
            continue
        if col in scores:
            invalid |= values.notna() & ~values.between(0, 100)
        elif col in {"area_m2", "width_m", "tau_crit"}:
            invalid |= values.le(0) | ((col == "tau_crit") & values.gt(100))
        elif col in nonnegative:
            invalid |= values.lt(0)
        isolate(col, invalid, "invalid_number_or_range")
    if "pci_standard_t" in df:
        isolate("pci_standard_t", original.pci_standard_t.isna(), "missing_pci")
    if {"start_m", "end_m"} <= set(df):
        length = df.end_m - df.start_m
        if length.le(0).any():
            isolate("end_m", length.le(0), "nonpositive_segment_length")
            length = df.end_m - df.start_m
        if "width_m" in df:
            area = df.width_m * length
            df["area_m2"] = df.area_m2.fillna(area) if "area_m2" in df else area
        location = ["route_id", "direction_code", "lane_code", "start_m", "end_m"]
        if "segment_id" not in df and set(location) <= set(df) and not df[location].isna().any().any():
            df["segment_id"] = df[location].astype(str).agg("/".join, axis=1)
    if set(CORE)-set(df) or df[KEY].isna().any().any():
        raise ValueError(f"Required nonmissing columns: {CORE}")
    df["as_of_year"] = df.as_of_year.astype(int)
    for c in {"route_id", "segment_id", "source_record_id", "direction_code", "lane_code"} & set(df):
        df[c] = df[c].map(lambda v: str(v).strip() if pd.notna(v) else None)
        if c in ("direction_code", "lane_code"):
            isolate(c, df[c].eq(""), "empty_location")
        elif df[c].eq("").any():
            raise ValueError(f"Empty identifier: {c}")
    if df.duplicated(["segment_id", "as_of_year"]).any() or df.groupby("segment_id").route_id.nunique().gt(1).any():
        raise ValueError("Conflicting or duplicate segment/year keys; provide network-unique segment IDs")
    spatial = [c for c in ("direction_code", "lane_code", "start_m", "end_m") if c in df]
    if spatial and df.groupby("segment_id")[spatial].nunique().gt(1).any().any():
        raise ValueError("Segment location changes across observation years")
    if "traffic_year" in df and df.traffic_year.gt(df.as_of_year).any():
        raise ValueError("Future traffic data")
    valid = df.pci_standard_t.notna()
    if len(df) and not (valid & df.as_of_year.eq(df.as_of_year.max())).any():
        raise ValueError("No valid PCI in the latest observation year")
    return df.loc[valid].copy(), mapping, issues


def input_coverage(units):
    """Count complete rows jointly. Marginal counts cannot establish eligibility."""
    present = units.reindex(columns=GEOMETRY).notna()
    return {name: int(present[fields].all(axis=1).sum()) for name, fields in
            (("l1", L1_KEYS), ("ranking", RANK_FIELDS), ("pricing", GEOMETRY))}


def _tier(units, years):
    needed = GEOMETRY + SCORES[1:] + ["pssi", "distress_items", "structural_strength_adequate"]
    missing = [c for c in needed if c not in units or units[c].isna().any()]
    if units.empty:
        return "empty", missing
    if all(c not in units or units[c].isna().all() for c in SCORES[1:]):
        return "pci_only", missing
    if len(years) < 3:
        return "no_history", missing
    return ("no_fwd" if missing else "full"), missing


def confirm_and_ingest(project_id, file_path, mapping, metadata_overrides=None, projects_root=None):
    manager = WorkspaceManager(projects_root)
    root = manager.project_dir(project_id)
    if project_id in (EMPTY, ROAD) or root.exists():
        raise ValueError("Choose a new, non-reserved project_id")
    if isinstance(mapping, SchemaMappingProposal):
        mapping = mapping.mapping
    overrides = metadata_overrides or {}
    raw, sheet = _read(file_path)
    panel, mapping, issues = _normalize(raw, mapping, overrides, sheet, Path(file_path))
    years = sorted(panel.as_of_year.unique().tolist())
    units = panel[panel.as_of_year.eq(years[-1])] if years else panel
    tier, missing = _tier(units, years)
    meta = ProjectMetadata(project_id=project_id, data_source="project_parquet", data_version=uuid4().hex,
                           years=years, route_ids=sorted(panel.route_id.unique()), unit_count=len(units),
                           input_coverage=input_coverage(units),
                           import_issues=dict(count=len(issues), excluded_observations=sum(
                               i["action"] == "exclude_observation" for i in issues)),
                           completeness_tier=tier, missing_fields=missing, columns=list(units),
                           overrides=overrides, mapping=mapping, source_file=Path(file_path).name)
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root.parent) as tmp:
        out = Path(tmp)
        units.to_parquet(out / "units.parquet", index=False)
        if issues:
            (out / "import_issues.jsonl").write_text("".join(
                json.dumps(i, ensure_ascii=False, allow_nan=False) + "\n" for i in issues))
        if len(years) > 1:
            panel.to_parquet(out / "panel.parquet", index=False)
        (out / "metadata.json").write_text(meta.model_dump_json(indent=2))
        out.rename(root)
    return meta
