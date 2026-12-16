"""Profile first. Only an explicitly confirmed mapping creates a project."""
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np
import pandas as pd

from pavement_knowledge.core.hashing import digest, sha256
from pavement_knowledge.knowledge_v4_1 import load_config

from . import EMPTY, ROAD, ROOT
from .import_fields import DISTANCES, INDICATORS, REFERENCE_FIELDS, YEAR, field_options, label, normalized
from .schemas import ProjectMetadata, SchemaMappingProposal, SheetMapping
from .workspace_manager import WorkspaceManager, json_value

KEY = ["route_id", "segment_id", "as_of_year"]
CORE = [*KEY, "pci_standard_t"]
RANK_FIELDS = ["direction_code", "lane_code", "start_m", "end_m", "highway_grade", "pavement_type"]
GEOMETRY = [*RANK_FIELDS, "structure_category", "area_m2"]
L1_KEYS = ["highway_grade", "pavement_type", "start_m", "end_m"]
SCORES = ["pci_standard_t", "rqi_t", "rdi_t", "pbi_t", "sri_t"]
LOCATION = ["route_id", "direction_code", "start_m", "end_m"]
TEXT_FIELDS = {"route_id", "segment_id", "direction_code", "lane_code", "route_name", "region_name",
               "management_unit", "maintenance_unit", "source_record_id", *REFERENCE_FIELDS}
MISSING_MARKS = {"-", "—", "－"}
STAKE = re.compile(r"[Kk]?\s*(\d+)\s*\+\s*(\d+(?:\.\d+)?)")
DOMAINS = {"高速公路": "expressway", "高速": "expressway", "一级": "class_1", "二级": "class_2",
           "三级": "class_3", "四级": "class_4", "水泥路面": "cement",
           **{f"{name}级公路": f"class_{i}" for i, name in enumerate("一二三四", 1)},
           "沥青": "asphalt", "沥青路面": "asphalt",
           "水泥混凝土": "cement", "水泥": "cement", "水泥混凝土路面": "cement",
           "路基": "subgrade", "roadbed": "subgrade", "桥梁": "bridge", "隧道": "tunnel"}


def _input_path(file_path):
    path = Path(file_path).resolve()
    if any(path.is_relative_to(ROOT / d) for d in ("data", "results/research", "databases", "archive")):
        raise ValueError("Choose an external input, not a repository data or state file")
    return path


_READ_OPTIONS = dict(dtype=object, keep_default_na=False, na_values=[""])


def _read(file_path, sheet_name=None):
    path = _input_path(file_path)
    sheet, sheets = None, []
    if sheet_name is not None and path.suffix.lower() != ".xlsx":
        raise ValueError("只有 Excel 文件可以指定工作表。")
    if path.suffix.lower() == ".csv":
        df = pd.read_csv(path, encoding="utf-8-sig", **_READ_OPTIONS)
    elif path.suffix.lower() == ".xlsx":
        with pd.ExcelFile(path) as book:
            sheets = book.sheet_names
            if not sheets or (sheet_name is not None and sheet_name not in sheets):
                raise ValueError("找不到所选工作表，请重新选择。")
            sheet = sheets[0] if sheet_name is None else sheet_name
            df = pd.read_excel(book, sheet_name=sheet, **_READ_OPTIONS)
    elif path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path)
    else:
        raise ValueError("Expected .csv, .xlsx or .parquet")
    df.columns = df.columns.astype(str)
    return df, sheet, sheets


def _sheet_year(sheet):
    years = set(YEAR.findall(sheet or ""))
    return int(years.pop()) if len(years) == 1 else None


def _distance_hints(df, mapping):
    cols = {field: col for col, field in mapping.items() if field in DISTANCES}
    hints, undecided = {}, []
    for col, field in mapping.items():
        if field not in DISTANCES:
            continue
        name = normalized(col)
        if field != "segment_length_m" and df[col].dropna().astype(str).str.strip().str.fullmatch(STAKE).any():
            hints[col] = "K+m"
        elif name.endswith(("km", "千米", "公里")):
            hints[col] = "km"
        elif name.endswith(("m", "米")):
            hints[col] = "m"
        else:
            undecided.append(col)
    # An unlabelled length that equals a short fractional stake span supports a km
    # suggestion. Never infer a scale from one absolute chainage alone.
    unit = "m"
    if undecided and DISTANCES <= cols.keys():
        start, end, length = (pd.to_numeric(df[cols[k]], errors="coerce")
                              for k in ("start_m", "end_m", "segment_length_m"))
        span = end - start
        valid = span.gt(0) & length.gt(0)
        if valid.any() and np.allclose(span[valid], length[valid], atol=1e-6):
            declared = set(hints.values())
            if declared == {"km"} or (not declared and length[valid].median() < 10
                                      and (start[valid] % 1 != 0).any()):
                unit = "km"
    hints.update(dict.fromkeys(undecided, unit))
    return hints, undecided


def _field_names():
    return {normalized(alias): opt["key"] for opt in field_options()
            for alias in (opt["key"], opt["label"], *opt["aliases"])}


def _accepts_unit(field, unit):
    if field in DISTANCES:
        return unit in {"公里", "千米", "km", "米", "m"}
    if field in INDICATORS:
        return unit == "分"
    return any(field.endswith(suffix) and unit in units for suffix, units in (
        ("_m", {"米", "m"}), ("_mm", {"毫米", "mm"}), ("_m2", {"平方米", "m2"}),
        ("_veh_per_day", {"辆日"})))


def _proposal(df):
    names = _field_names()
    mapping, flags = {}, []
    for col in df:
        name = normalized(col)
        year = YEAR.search(name)
        if year:
            name = name.replace(year[0], "").strip("年")
        field = names.get(name)
        if re.fullmatch(r"收费路段性质\d{2}年报", name):
            field = "reported_toll_type"
        if not field:
            base = re.sub(r"(?:公里|千米|平方米|毫米|米|km|mm|m2|m|辆日|分)$", "", name)
            field = names.get(base)
            if field and not _accepts_unit(field, name[len(base):]):
                continue
        if not field:
            continue
        if field == "natural_traffic_veh_per_day" and name == "交通量":
            values = df[col].dropna().astype(str).str.strip()
            if len(values) and values.str.endswith("交通").all():
                field = "traffic_class"
        if name == "pci":
            flags.append(f"请确认「{col}」为标准 PCI，修补折减值应跳过。")
        if year and field in INDICATORS:
            field += "@" + year[0]
        if field in mapping.values():
            flags.append(f"多列匹配到「{label(field)}」，请只保留一列。")
        mapping[col] = field
    hints, undecided = _distance_hints(df, mapping)
    if undecided:
        scale = "千米" if hints[undecided[0]] == "km" else "米"
        flags.append(f"「{'、'.join(undecided)}」未标单位，建议按{scale}读取，请核对。")
    if any("@" in k for k in mapping.values()):
        for k in sorted(set(mapping.values()) & INDICATORS):
            flags.append(f"未注明年份的「{label(k)}」只计入最新一年。")
    return mapping, hints, flags


def _profile(df, mapping, hints, sheet, sheets):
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
    samples, missing = {}, {}
    for col, values in comparable.items():
        available = values.dropna()
        if mapping.get(col, "").partition("@")[0] in INDICATORS or mapping.get(col) in REFERENCE_FIELDS:
            available = available[~available.isin(MISSING_MARKS)]
        missing[col] = len(values) - len(available)
        samples[col] = str(available.iloc[0])[:48] if len(available) else None
    return dict(row_count=len(df), columns=df.columns.tolist(), sheet_name=sheet, sheet_names=sheets,
                suggested_year=_sheet_year(sheet), year_columns=years, samples=samples,
                unit_hints=hints, missingness=missing,
                duplicate_rows=int(comparable.duplicated().sum()), conflicting_rows=conflicts)


def profile_dataset(file_path, sheet_name=None):
    return propose_schema_mapping(file_path, sheet_name).profile


def propose_schema_mapping(file_path, sheet_name=None):
    df, sheet, sheets = _read(file_path, sheet_name)
    mapping, hints, flags = _proposal(df)
    fields = {v.split("@")[0] for v in mapping.values()}
    if any("@" in v for v in mapping.values()) or _sheet_year(sheet):
        fields.add("as_of_year")
    if set(LOCATION) <= fields:
        fields.add("segment_id")
    return SchemaMappingProposal(file_path=str(file_path), mapping=mapping, unit_hints=hints,
                                 ambiguities=flags, unmapped_columns=[c for c in df if c not in mapping],
                                 missing_fields=sorted(set(CORE)-fields),
                                 profile=_profile(df, mapping, hints, sheet, sheets))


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
        raise ValueError("检测年份列和自带年份的指标列只能选择一种。")
    base = df.drop(columns=list(dated))
    if set(base).intersection(k for k, _ in dated.values()):
        raise ValueError("同一指标不能同时匹配带年份和不带年份的列。")
    years = sorted({y for _, y in dated.values()})
    # Undated measurements must not become historical training features.
    stable = [*GEOMETRY, "route_id", "segment_id", "segment_length_m", "width_m", "source_record_id", "source_row",
              "source_file", "source_sheet", "source_locator"]
    identity = base[base.columns.intersection(stable)]
    return pd.concat([(base if year == years[-1] else identity).assign(
        as_of_year=int(year), **{k: df[c] for c, (k, y) in dated.items() if y == year})
        for year in years], ignore_index=True)


def _location_ids(df):
    # Preserve existing lane IDs. Chinese or lane-free locations get a stable,
    # queryable key without inventing a lane or exposing a path in chat.
    def segment(route, direction, lane, start, end):
        if pd.notna(lane) and all(re.fullmatch(r"[\w-]+", v, re.ASCII) for v in (route, direction, lane)):
            return f"{route}/{direction}/{lane}/{start}/{end}"
        location = [route, direction, lane if pd.notna(lane) else None, start, end]
        return "SEG_" + digest(json.dumps(location, ensure_ascii=False))[:16]

    cols = ["route_id", "direction_code", "lane_code", "start_m", "end_m"]
    return [segment(*row) for row in df.reindex(columns=cols).itertuples(index=False, name=None)]


def _normalize(raw, mapping, overrides, sheet, path):
    if not set(mapping) <= set(raw) and set(mapping.values()) <= set(raw):
        mapping = {src: dest for dest, src in mapping.items()}
    if set(mapping) - set(raw):
        raise ValueError("所选工作表中找不到原始列，请重新匹配。")
    cfg = load_config()
    names = _field_names()
    known = set(names.values())
    resolved = {}
    for src, target in mapping.items():
        key, sep, year = target.partition("@")
        field = names.get(normalized(key))
        if not field or (sep and (field not in INDICATORS or not YEAR.fullmatch(year))):
            raise ValueError(f"「{src}」的目标字段或指标年份无效，请重新选择。")
        resolved[src] = field + sep + year
    mapping = resolved
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("多个原始列匹配到同一标准字段，请只保留一列。")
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
    if "as_of_year" not in df:
        year = overrides.get("as_of_year", _sheet_year(sheet))
        if not YEAR.fullmatch(str(year)):
            raise ValueError("请选择检测年份列，或为整张表填写四位检测年份。")
        df["as_of_year"] = int(year)
        overrides["as_of_year"] = int(year)
    for k in ["highway_grade", "pavement_type", "structure_category", "width_m"]:
        if k not in df and k in overrides:
            df[k] = overrides[k]
    original = df.copy()
    issues = []

    def isolate(field, mask, reason):
        if not mask.any():
            return
        cols = ["source_locator", "source_record_id", "source_row", "as_of_year", field]
        rows = original.loc[mask, cols]
        for idx, loc, rid, row, year, value in rows.itertuples(name=None):
            issues.append(dict(source_locator=loc, source_record_id=str(rid), source_row=int(row),
                               as_of_year=str(year), segment_id=str(original.at[idx, "segment_id"])
                               if "segment_id" in original else "", field=field, reason=reason,
                               original_value=None if pd.isna(value) else str(value),
                               action="exclude_observation" if field == "pci_standard_t" else "set_missing"))
        df.loc[mask, field] = np.nan

    hints, _ = _distance_hints(raw, mapping)
    for src, suggested in hints.items():
        field = mapping[src]
        unit = overrides.get("unit_hints", {}).get(src, overrides.get("stake_unit", suggested))
        if unit not in ("km", "m", "K+m") or (field == "segment_length_m" and unit == "K+m"):
            raise ValueError(f"请为「{src}」选择有效的单位。")
        df[field] = df[field].map(lambda v: _stake(v, unit))
        hints[src] = unit
    if hints:
        overrides["unit_hints"] = hints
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
    numbers = known - set(cfg["domains"]) - booleans - TEXT_FIELDS - {"distress_items", "maintenance_records"}
    scores = INDICATORS | {"dr_pct"}
    nonnegative = (set().union(*cfg["layers"].values())
                   - set(cfg["signed_fields"])) | {"natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day",
                                                   "service_age_years", "iri_m_per_km"}
    for col in sorted(numbers & set(df)):
        values = pd.to_numeric(df[col], errors="coerce").astype(float)
        df[col] = values
        invalid = original[col].notna() & ~np.isfinite(values)
        if col in ("as_of_year", "traffic_year"):
            if invalid.any() or (values.dropna() % 1 != 0).any():
                raise ValueError(f"「{label(col)}」应填写整数年份。")
            continue
        if col in INDICATORS:
            marker = original[col].isin(MISSING_MARKS)
            isolate(col, marker, "missing_marker")
            invalid &= ~marker
        if col in scores:
            invalid |= values.notna() & ~values.between(0, 100)
        elif col in {"area_m2", "width_m", "tau_crit", "segment_length_m"}:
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
    for c in TEXT_FIELDS & set(df):
        df[c] = df[c].map(lambda v: str(v).strip() if pd.notna(v) else None)
        if c in ("direction_code", "lane_code"):
            isolate(c, df[c].eq(""), "empty_location")
        elif c in KEY and df[c].eq("").any():
            raise ValueError(f"「{label(c)}」不能为空。")
    if "segment_id" not in df:
        if not set(LOCATION) <= set(df) or df[LOCATION].isna().any().any():
            raise ValueError("请匹配单元编号，或提供完整的路线编码、行车方向、起点桩号和终点桩号。")
        df["segment_id"] = _location_ids(df)
    for col in CORE:
        if col not in df or (col in KEY and df[col].isna().any()):
            raise ValueError(f"请匹配「{label(col)}」并检查空值。")
    df["as_of_year"] = df.as_of_year.astype(int)
    _check_identity(df)
    if "traffic_year" in df and df.traffic_year.gt(df.as_of_year).any():
        raise ValueError("交通量年份不能晚于检测年份。")
    valid = df.pci_standard_t.notna()
    if len(df) and not (valid & df.as_of_year.eq(df.as_of_year.max())).any():
        raise ValueError("最新检测年份没有有效的标准 PCI，请检查所选列和分值。")
    return df.loc[valid].copy(), mapping, issues


def _check_identity(df):
    conflict = df.duplicated(["segment_id", "as_of_year"], keep=False)
    if conflict.any() or df.groupby("segment_id").route_id.nunique().gt(1).any():
        examples = "、".join(df.loc[conflict, "source_locator"].head(2))
        raise ValueError(f"单元编号与年份重复或跨路线冲突，请核对车道，或指定全网唯一的单元编号。{examples}")
    spatial = [c for c in ("direction_code", "lane_code", "start_m", "end_m") if c in df]
    # A stable source ID can coexist with an unlocated historical measurement.
    # Leave missing coordinates missing and reject contradictory known values.
    if spatial and df.groupby("segment_id")[spatial].nunique().gt(1).any().any():
        raise ValueError("同一单元在不同年份的位置不一致，请核对方向、车道和桩号。")


def _combine_sheets(path, selections, overrides):
    """Normalise each source independently. Only publish a checked annual panel."""
    names = [s.sheet_name for s in selections]
    if path.suffix.lower() != ".xlsx" or len(names) != len(set(names)):
        raise ValueError("请选择同一个 Excel 中不重复的工作表。")
    frames, confirmed, issues = [], [], []
    with pd.ExcelFile(path) as book:
        for spec in selections:
            name = spec.sheet_name
            if name not in book.sheet_names:
                raise ValueError(f"找不到工作表「{name}」。")
            options = overrides | spec.model_dump(exclude={"mapping"}, exclude_none=True)
            raw = pd.read_excel(book, sheet_name=name, **_READ_OPTIONS)
            raw.columns = raw.columns.astype(str)
            try:
                frame, mapping, audit = _normalize(raw, spec.mapping, options, name, path)
                if frame.empty:
                    raise ValueError("没有检测记录，请取消勾选这张表。")
            except ValueError as exc:
                raise ValueError(f"工作表「{name}」需要调整。{exc}") from exc
            frames.append(frame)
            issues.extend(audit)
            confirmed.append(SheetMapping(sheet_name=name, mapping=mapping, unit_hints=options["unit_hints"],
                                          as_of_year=options.get("as_of_year"), highway_grade=spec.highway_grade))
    panel = pd.concat(frames, ignore_index=True)
    _check_identity(panel)
    return panel, confirmed, issues


def history_coverage(panel):
    """Report exact matches, never treating gaps as one-year transitions."""
    years = panel.groupby("as_of_year", sort=True).size()
    current = panel.loc[panel.as_of_year.eq(years.index[-1])]
    counts = panel.groupby("segment_id").size().reindex(current.segment_id)
    previous = panel[["segment_id", "as_of_year"]].copy()
    previous["as_of_year"] += 1
    pairs = previous.merge(panel[["segment_id", "as_of_year"]]).groupby("as_of_year").size()
    return dict(observations=len(panel), current_routes=sorted(current.route_id.unique()),
                annual=[dict(year=int(y), observations=int(n), previous_pairs=int(pairs.get(y, 0)))
                        for y, n in years.items()],
                current_history={str(k): int(v) for k, v in counts.value_counts().sort_index().items()},
                consecutive_pairs=int(pairs.sum()))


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


def confirm_and_ingest(project_id, file_path, mapping, metadata_overrides=None, projects_root=None, *, sheets=()):
    manager = WorkspaceManager(projects_root)
    root = manager.project_dir(project_id)
    if project_id in (EMPTY, ROAD) or root.exists():
        raise ValueError("该项目编号已存在或被保留，请换一个新编号。")
    overrides = dict(metadata_overrides or {})
    if isinstance(mapping, SchemaMappingProposal):
        if mapping.profile["sheet_name"]:
            overrides.setdefault("sheet_name", mapping.profile["sheet_name"])
        mapping = mapping.mapping
    path = _input_path(file_path)
    confirmed = []
    if sheets:
        if mapping or {"as_of_year", "sheet_name", "unit_hints", "stake_unit"} & overrides.keys():
            raise ValueError("合并时请逐表设置字段、年份和里程单位。")
        panel, confirmed, issues = _combine_sheets(path, [SheetMapping.model_validate(s) for s in sheets], overrides)
    else:
        raw, sheet, _ = _read(file_path, overrides.get("sheet_name"))
        panel, mapping, issues = _normalize(raw, mapping, overrides, sheet, path)
    years = sorted(panel.as_of_year.unique().tolist())
    units = panel[panel.as_of_year.eq(years[-1])] if years else panel
    tier, missing = _tier(units, years)
    markers = sum(i["reason"] == "missing_marker" for i in issues)
    audit = dict(count=len(issues) - markers, excluded_observations=sum(
        i["action"] == "exclude_observation" for i in issues))
    if markers:
        audit["missing_markers"] = markers
    meta = ProjectMetadata(project_id=project_id, data_source="project_parquet", data_version=uuid4().hex,
                           years=years, route_ids=sorted(panel.route_id.unique()), unit_count=len(units),
                           input_coverage=input_coverage(units),
                           import_issues=audit,
                           completeness_tier=tier, missing_fields=missing, columns=list(units),
                           overrides=overrides, mapping=mapping, source_file=path.name, source_sha256=sha256(path),
                           sheets=confirmed, history_coverage=history_coverage(panel) if years else {})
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
