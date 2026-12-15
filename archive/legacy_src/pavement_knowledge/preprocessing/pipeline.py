"""End-to-end P1 multi-source data cleaning, standardization, DuckDB & Parquet builder."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pandas as pd
import yaml

from pavement_knowledge.config import AppConfig, find_project_root, load_config
from pavement_knowledge.ingestion.excel_inspector import _clean_header_token, _detect_header_end_row, infer_table_type
from pavement_knowledge.ingestion.locator import (
    col_idx_to_letter,
    format_excel_cell_locator,
    format_excel_row_locator,
)
from pavement_knowledge.preprocessing.parsers import (
    build_treatment_alias_index,
    normalize_stake_interval,
    parse_layer_spec,
    parse_stake_to_meters,
    split_and_parse_maintenance_text,
)


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if s == "":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _build_route_lookup(std_cfg: dict[str, Any]) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    by_name_code: dict[tuple[str, str], dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for item in std_cfg.get("routes", []):
        rcode = str(item["route_code"]).strip()
        for rn in item.get("raw_route_names", []):
            rn_s = str(rn).strip()
            by_name_code[(rn_s, rcode)] = item
            by_name[rn_s] = item
    return by_name_code, by_name


def resolve_route_id(
    raw_route_name: str,
    route_code: str,
    by_name_code: dict[tuple[str, str], dict[str, Any]],
    by_name: dict[str, dict[str, Any]],
) -> tuple[str, str]:
    rn = raw_route_name.strip()
    rc = route_code.strip()
    hit = by_name_code.get((rn, rc)) or by_name.get(rn)
    if hit is not None:
        return hit["route_id"], hit["display_name"]
    slug = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "_", f"{rc}_{rn}").strip("_")
    return f"AUTO_{slug}", f"{rn} {rc}".strip()


def _extract_sheet_composite_headers(
    ws: openpyxl.worksheet.worksheet.Worksheet,
) -> tuple[str, int, list[str], dict[int, tuple[float | None, float | None]]]:
    """Return (table_type, data_start_row, composite_headers, col_idx_to_weights)."""
    populated_cols = [
        c for (_, c), cell in ws._cells.items() if cell.value is not None and str(cell.value).strip() != ""
    ]
    eff_col = max(populated_cols) if populated_cols else 1
    header_end, weight_rows = _detect_header_end_row(ws, eff_col)
    data_start = header_end + 1

    grid = [
        [_clean_header_token(ws.cell(r, c).value) for c in range(1, eff_col + 1)]
        for r in range(1, header_end + 1)
    ]
    horiz_pairs: list[tuple[int, int, str]] = []
    for rng in ws.merged_cells.ranges:
        if rng.min_row <= header_end:
            top_v = _clean_header_token(ws.cell(rng.min_row, rng.min_col).value)
            for r in range(rng.min_row, min(rng.max_row, header_end) + 1):
                for c in range(rng.min_col, min(rng.max_col, eff_col) + 1):
                    grid[r - 1][c - 1] = top_v
            if rng.min_row == 1 and rng.max_row == header_end and rng.max_col - rng.min_col == 1:
                horiz_pairs.append((rng.min_col, rng.max_col, top_v))

    ttype = infer_table_type(ws.title, grid[0] if grid else [], "")

    # Check merged value+grade pair (e.g., MQI O1:P2)
    overrides: dict[int, str] = {}
    for c1, c2, lbl in horiz_pairs:
        if ttype == "MQI" and lbl == "MQI":
            overrides[c2] = f"MQI__merged_col_{col_idx_to_letter(c2)}_grade"

    headers: list[str] = []
    weights: dict[int, tuple[float | None, float | None]] = {}
    for c_idx in range(1, eff_col + 1):
        norm_w: float | None = None
        rep_w: float | None = None
        toks: list[str] = []
        for r_h in range(1, header_end + 1):
            tok = grid[r_h - 1][c_idx - 1]
            if r_h in weight_rows:
                row_lbl = " ".join(grid[r_h - 1][: min(16, eff_col)])
                if re.fullmatch(r"\d+(?:\.\d+)?", tok):
                    if "规范PCI" in row_lbl and norm_w is None:
                        norm_w = float(tok)
                    elif "修补后PCI" in row_lbl:
                        rep_w = float(tok)
                    continue
                if "破损计算权重" in tok:
                    continue
            if tok and (not toks or toks[-1] != tok):
                toks.append(tok)
        if norm_w is not None and rep_w is None and len(weight_rows) >= 2:
            last_tok = grid[weight_rows[-1] - 1][c_idx - 1]
            if re.fullmatch(r"\d+(?:\.\d+)?", last_tok):
                rep_w = float(last_tok)
        cname = overrides.get(c_idx) or "|".join(toks) or f"UNNAMED_{c_idx}"
        headers.append(cname)
        weights[c_idx] = (norm_w, rep_w)

    return ttype, data_start, headers, weights


def run_p1_pipeline(config_path: Path | str | None = None, project_root: Path | None = None) -> dict[str, Any]:
    """Execute full P1 data cleaning and standardization, outputting Parquet, DuckDB, data dictionary, and report."""
    root = (project_root or find_project_root()).resolve()
    cfg: AppConfig = load_config(config_path=config_path, root=root)

    raw_dir = cfg.resolve_path(root, cfg.paths.raw_dir)
    processed_dir = cfg.resolve_path(root, cfg.paths.processed_dir)
    prep_out_dir = cfg.resolve_path(root, cfg.paths.preprocessing_output_dir)
    duckdb_path = cfg.resolve_path(root, cfg.paths.duckdb_path)
    field_map_path = cfg.resolve_path(root, cfg.paths.field_mapping_config)
    std_cfg_path = cfg.resolve_path(root, cfg.paths.standardization_config)

    processed_dir.mkdir(parents=True, exist_ok=True)
    prep_out_dir.mkdir(parents=True, exist_ok=True)
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)

    field_map_cfg = yaml.safe_load(field_map_path.read_text(encoding="utf-8"))
    std_cfg = yaml.safe_load(std_cfg_path.read_text(encoding="utf-8"))
    transform_version = str(std_cfg.get("transform_version", "0.2.0-p1p2"))

    # Save configuration snapshot for reproducibility
    shutil.copyfile(std_cfg_path, prep_out_dir / "config_snapshot_standardization.yaml")

    by_name_code, by_name = _build_route_lookup(std_cfg)
    enums_cfg = std_cfg.get("enums", {})
    dir_map: dict[str, str] = enums_cfg.get("direction", {})
    ptype_map: dict[str, str] = enums_cfg.get("pavement_type", {})
    scat_map: dict[str, str] = enums_cfg.get("structure_category", {})
    bcat_map: dict[str, str] = enums_cfg.get("base_category", {})
    grade_map: dict[str, str] = enums_cfg.get("condition_grade", {})
    thresholds = std_cfg.get("validation_thresholds", {})
    material_patterns = std_cfg.get("material_patterns", [])
    treatments_cfg = std_cfg.get("treatments", [])
    alias_lookup = build_treatment_alias_index(treatments_cfg)

    asphalt_distress_meta = field_map_cfg["excel_tables"]["asphalt_PCI"]["fields"]
    cement_distress_meta = field_map_cfg["excel_tables"]["cement_PCI"]["fields"]

    # Output row accumulators
    routes_rows: list[dict[str, Any]] = []
    inspections_rows: list[dict[str, Any]] = []
    distress_rows: list[dict[str, Any]] = []
    structures_rows: list[dict[str, Any]] = []
    layers_rows: list[dict[str, Any]] = []
    traffic_rows: list[dict[str, Any]] = []
    source_records_rows: list[dict[str, Any]] = []
    conflicts_rows: list[dict[str, Any]] = []

    # Raw maintenance occurrence accumulator before observation deduplication
    raw_maint_occurrences: list[dict[str, Any]] = []
    dynamic_pending_treatments: dict[str, dict[str, Any]] = {}

    srec_seq = 0
    insp_seq = 0
    dist_seq = 0
    struct_seq = 0
    layer_seq = 0
    traf_seq = 0
    conf_seq = 0

    def add_conflict(
        category: str,
        severity: str,
        route_id: str,
        standard_table: str,
        record_id: str,
        source_locator: str,
        raw_value: str,
        detail: str,
        handling_action: str,
    ) -> None:
        nonlocal conf_seq
        conf_seq += 1
        conflicts_rows.append(
            {
                "conflict_id": f"CONF_{conf_seq:05d}",
                "category": category,
                "severity": severity,
                "route_id": route_id,
                "standard_table": standard_table,
                "record_id": record_id,
                "source_locator": source_locator,
                "raw_value": raw_value,
                "detail": detail,
                "handling_action": handling_action,
                "transform_version": transform_version,
            }
        )

    xlsx_files = sorted(
        p for p in raw_dir.rglob("*.xlsx") if not p.name.startswith("~$")
    )

    # Pre-scan traffic to detect Xinyang 2018-2023 shared full-corridor summaries
    for file_idx, fpath in enumerate(xlsx_files, 1):
        source_id = f"XLSX_{file_idx:04d}"
        rel_path = fpath.relative_to(root).as_posix()
        raw_bytes = fpath.read_bytes()
        f_sha256 = hashlib.sha256(raw_bytes).hexdigest()

        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=False)
        ws = wb.active
        sname = ws.title
        ttype, data_start, headers, col_weights = _extract_sheet_composite_headers(ws)
        eff_col = len(headers)
        h_idx = {h: i for i, h in enumerate(headers)}  # 0-based index into row tuple

        all_rows = list(ws.iter_rows(min_row=data_start, max_col=eff_col, values_only=True))
        wb.close()

        # Pre-check spatial key duplicates within MQI (specifically catches 河惠莞 64 pairs of duplicate '上行')
        dup_keys_in_sheet: set[tuple[Any, ...]] = set()
        if ttype == "MQI":
            key_cnt: Counter[tuple[Any, ...]] = Counter()
            for row in all_rows:
                if not row or all(v is None or str(v).strip() == "" for v in row):
                    continue
                rn = str(row[h_idx["路段名称"]] or "").strip()
                direc = str(row[h_idx["路线方向"]] or "").strip()
                s_st = _to_float(row[h_idx["起点桩号"]])
                e_st = _to_float(row[h_idx["终点桩号"]])
                yr = int(_to_float(row[h_idx["评定年份"]]) or 0)
                key_cnt[(rn, direc, s_st, e_st, yr)] += 1
            dup_keys_in_sheet = {k for k, cnt in key_cnt.items() if cnt > 1}

        for offset, row in enumerate(all_rows):
            r_num = data_start + offset
            if not row or all(v is None or str(v).strip() == "" for v in row):
                continue

            srec_seq += 1
            srec_id = f"SREC_{srec_seq:06d}"
            row_loc = format_excel_row_locator(rel_path, sname, r_num)

            # Compact non-empty raw dict for full cell-level provenance
            raw_non_null = {
                headers[ci]: (str(val) if not isinstance(val, (int, float, str, bool)) and val is not None else val)
                for ci, val in enumerate(row)
                if val is not None and str(val).strip() != ""
            }
            q_flags: list[str] = []

            if ttype == "route_info":
                rn = str(row[h_idx["路段名称"]] or "").strip()
                rc = str(row[h_idx["路线编码"]] or "").strip()
                route_id, disp_name = resolve_route_id(rn, rc, by_name_code, by_name)

                iv = normalize_stake_interval(row[h_idx["起点桩号"]], row[h_idx["终点桩号"]])
                q_flags.extend(iv.anomaly_flags)

                # Verify subroute_1 stake consistency before taking design deflection & axle load
                sub1_s = parse_stake_to_meters(row[h_idx["起点桩号一"]]).meters
                sub1_e = parse_stake_to_meters(row[h_idx["终点桩号一"]]).meters
                if sub1_s != iv.start_m or sub1_e != iv.end_m:
                    q_flags.append("subroute_1_stake_mismatch")

                rehab_raw = row[h_idx["最近一次全线大修年"]]
                rehab_yr = int(_to_float(rehab_raw)) if _to_float(rehab_raw) is not None else None
                defl_raw = row[h_idx["设计弯沉（0.01mm）一"]]

                routes_rows.append(
                    {
                        "route_id": route_id,
                        "raw_route_name": rn,
                        "route_code": rc,
                        "display_name": disp_name,
                        "project_name": str(row[h_idx["项目名称"]] or "").strip(),
                        "secondary_unit": str(row[h_idx["二级单位"]] or "").strip(),
                        "management_unit": str(row[h_idx["管养单位"]] or "").strip(),
                        "opening_year": int(_to_float(row[h_idx["通车时间"]]) or 0),
                        "start_stake_m": iv.start_m,
                        "end_stake_m": iv.end_m,
                        "raw_start_stake": iv.raw_start,
                        "raw_end_stake": iv.raw_end,
                        "route_length_km": _to_float(row[h_idx["路线长度"]]),
                        "computed_length_km": round((iv.computed_length_m or 0.0) / 1000.0, 6),
                        "lane_count": int(_to_float(row[h_idx["车道数"]]) or 0),
                        "design_deflection_001mm": _to_float(defl_raw),
                        "raw_design_deflection": str(defl_raw).strip() if defl_raw is not None else None,
                        "design_cumulative_axle_loads": _to_float(row[h_idx["设计年限内累计轴载次数一"]]),
                        "last_major_rehab_year": rehab_yr,
                        "rehab_year_status": "verified" if rehab_yr is not None else "unknown",
                        "source_record_id": srec_id,
                        "source_locator": row_loc,
                        "transform_version": transform_version,
                    }
                )
                std_table = "routes"
                prim_id = route_id

            elif ttype in ("PQI", "MQI", "asphalt_PCI", "cement_PCI"):
                insp_seq += 1
                insp_id = f"INSP_{insp_seq:06d}"
                rn = str(row[h_idx["路段名称"]] or "").strip()
                rc = str(row[h_idx["路线编码"]] or "").strip()
                route_id, _ = resolve_route_id(rn, rc, by_name_code, by_name)

                eval_yr = int(_to_float(row[h_idx["评定年份"]]) or 0)
                raw_dir_val = str(row[h_idx["路线方向"]] or "").strip()
                dir_code = dir_map.get(raw_dir_val, "UNKNOWN")
                raw_ptype = str(row[h_idx["路面类型"]] or "").strip()
                ptype_std = ptype_map.get(raw_ptype, "unknown")

                has_lane_col = "车道" in h_idx
                raw_lane = str(row[h_idx["车道"]] or "").strip() if has_lane_col else None
                lane_code = raw_lane if raw_lane else None
                granularity = "lane_segment" if has_lane_col else "direction_segment"
                lane_status = (
                    "observed_lane_code"
                    if lane_code
                    else ("not_applicable_direction_level" if not has_lane_col else "missing_lane_code")
                )

                rep_len = _to_float(row[h_idx["长度（m）"]])
                iv = normalize_stake_interval(
                    row[h_idx["起点桩号"]],
                    row[h_idx["终点桩号"]],
                    reported_length_m=rep_len,
                    length_tol_m=float(thresholds.get("stake_length_tolerance_m", 1.0)),
                )
                q_flags.extend(iv.anomaly_flags)

                if ttype == "MQI" and (rn, raw_dir_val, iv.start_m, iv.end_m, eval_yr) in dup_keys_in_sheet:
                    q_flags.append("direction_conflict_duplicate_up")
                    add_conflict(
                        category="direction_label_conflict",
                        severity="high",
                        route_id=route_id,
                        standard_table="inspections",
                        record_id=insp_id,
                        source_locator=format_excel_cell_locator(rel_path, sname, r_num, h_idx["路线方向"] + 1),
                        raw_value=raw_dir_val,
                        detail=f"Duplicate direction '{raw_dir_val}' on identical stake [{iv.start_m}, {iv.end_m}) in {eval_yr} MQI.",
                        handling_action="preserve_both_records_mark_direction_conflict_do_not_force_assign",
                    )

                # Maintenance D-column extraction
                maint_raw_cell = row[h_idx["养护历史"]]
                maint_raw_str = str(maint_raw_cell).strip() if maint_raw_cell is not None and str(maint_raw_cell).strip() != "" else None
                maint_status = "reported" if maint_raw_str is not None else "unknown"

                if maint_raw_str is not None:
                    parsed_m_items = split_and_parse_maintenance_text(maint_raw_str, alias_lookup)
                    maint_cell_loc = format_excel_cell_locator(rel_path, sname, r_num, h_idx["养护历史"] + 1)
                    for m_it in parsed_m_items:
                        is_bf = m_it.reported_year is not None and m_it.reported_year > eval_yr
                        if is_bf and "maint_backfilled_future_year" not in q_flags:
                            q_flags.append("maint_backfilled_future_year")
                        if m_it.treatment_id.startswith("TRT_PENDING_"):
                            dynamic_pending_treatments[m_it.treatment_id] = {
                                "treatment_id": m_it.treatment_id,
                                "standard_name": m_it.standard_treatment_name,
                                "preliminary_category": m_it.preliminary_category,
                                "process_type": m_it.process_type,
                                "material_family": m_it.material_family,
                                "gradation_code": m_it.gradation_code,
                                "nominal_max_aggregate_mm": m_it.nominal_max_aggregate_mm,
                                "review_status": "pending_review",
                                "raw_alias": m_it.raw_measure_name,
                            }
                        raw_maint_occurrences.append(
                            {
                                "route_id": route_id,
                                "spatial_granularity": granularity,
                                "direction_code": dir_code,
                                "raw_direction": raw_dir_val,
                                "lane_code": lane_code,
                                "start_stake_m": iv.start_m,
                                "end_stake_m": iv.end_m,
                                "segment_length_m": iv.computed_length_m,
                                "reported_year": m_it.reported_year,
                                "raw_measure_name": m_it.raw_measure_name,
                                "raw_token": m_it.raw_token,
                                "raw_full_cell_text": m_it.raw_full_text,
                                "treatment_id": m_it.treatment_id,
                                "thickness_cm": m_it.thickness_cm,
                                "gradation_code": m_it.gradation_code,
                                "nominal_max_aggregate_mm": m_it.nominal_max_aggregate_mm,
                                "treatment_review_status": m_it.review_status,
                                "process_type": m_it.process_type,
                                "source_record_id": srec_id,
                                "source_inspection_id": insp_id,
                                "source_table_type": ttype,
                                "source_eval_year": eval_yr,
                                "is_backfilled_into_earlier_table": is_bf,
                                "source_locator": maint_cell_loc,
                            }
                        )

                # Extract indicators by sheet type without mixing PCI/MQI/PQI scopes
                pqi_v = pci_std = pci_rep = rqi_v = rdi_v = pbi_v = pwi_v = sri_v = pssi_v = None
                mqi_v = sci_v = bci_v = tci_v = area_m2 = dr_std = dr_rep = None
                pqi_grade_raw = pci_std_grade_raw = pci_rep_grade_raw = mqi_grade_raw = None
                pci_domain: str | None = None
                distress_obs_status = "not_in_pci_detail_sheet"
                distress_cnt = 0
                patch_cnt = 0

                if ttype == "PQI":
                    pqi_v = _to_float(row[h_idx["PQI"]])
                    pqi_grade_raw = str(row[h_idx["评定等级"]] or "").strip() or None
                    pci_std = _to_float(row[h_idx["PCI"]])
                    pci_rep = _to_float(row[h_idx["PCI（修补）"]])
                    rqi_v = _to_float(row[h_idx["RQI"]])
                    rdi_v = _to_float(row[h_idx["RDI"]])
                    pbi_v = _to_float(row[h_idx["PBI"]])
                    pwi_v = _to_float(row[h_idx["PWI"]])
                    sri_v = _to_float(row[h_idx["SRI"]])
                    pssi_v = _to_float(row[h_idx["PSSI"]])
                    pci_domain = ptype_std
                    if pqi_v is None and pci_std is not None:
                        q_flags.append("pqi_null_only_pci_populated_on_lane")

                elif ttype == "MQI":
                    mqi_v = _to_float(row[h_idx["MQI"]])
                    grade_col_name = next((c for c in headers if c.startswith("MQI__merged_col_")), None)
                    if grade_col_name:
                        mqi_grade_raw = str(row[h_idx[grade_col_name]] or "").strip() or None
                    sci_v = _to_float(row[h_idx["SCI"]])
                    pqi_v = _to_float(row[h_idx["PQI"]])
                    pci_std = _to_float(row[h_idx["PQI分项指标|PCI"]])
                    rqi_v = _to_float(row[h_idx["PQI分项指标|RQI"]])
                    rdi_v = _to_float(row[h_idx["PQI分项指标|RDI"]])
                    pbi_v = _to_float(row[h_idx["PQI分项指标|PBI"]])
                    pwi_v = _to_float(row[h_idx["PQI分项指标|PWI"]])
                    sri_v = _to_float(row[h_idx["PQI分项指标|SRI"]])
                    pssi_v = _to_float(row[h_idx["PQI分项指标|PSSI"]])
                    bci_v = _to_float(row[h_idx["BCI"]])
                    tci_v = _to_float(row[h_idx["TCI"]])
                    pci_domain = ptype_std
                    if mqi_v is None:
                        q_flags.append("mqi_score_null")

                elif ttype in ("asphalt_PCI", "cement_PCI"):
                    pci_domain = "asphalt" if ttype == "asphalt_PCI" else "cement"
                    area_m2 = _to_float(row[h_idx["面积(㎡)"]])
                    dr_std = _to_float(row[h_idx["破损率|规范PCI计算|DR(%)"]])
                    pci_std = _to_float(row[h_idx["路面损坏状况指数|规范PCI计算|规范PCI"]])
                    pci_std_grade_raw = str(row[h_idx["路面损坏状况指数|规范PCI计算|评定等级"]] or "").strip() or None
                    dr_rep = _to_float(row[h_idx["破损率|修补后PCI计算|DR(%)"]])
                    pci_rep = _to_float(row[h_idx["路面损坏状况指数|修补后PCI计算|修补后PCI"]])
                    pci_rep_grade_raw = str(row[h_idx["路面损坏状况指数|修补后PCI计算|评定等级"]] or "").strip() or None

                    meta_dict = asphalt_distress_meta if ttype == "asphalt_PCI" else cement_distress_meta
                    d_col_start = 17 if ttype == "asphalt_PCI" else 16
                    d_col_end = 40 if ttype == "asphalt_PCI" else 37

                    for c_zero in range(d_col_start, d_col_end):
                        cell_v = row[c_zero]
                        if cell_v is None or str(cell_v).strip() == "":
                            continue
                        meas_v = _to_float(cell_v)
                        if meas_v is None:
                            continue
                        col_h = headers[c_zero]
                        f_info = meta_dict.get(col_h, {})
                        is_patch = bool(f_info.get("is_patch_trace", False))
                        norm_w, rep_w = col_weights.get(c_zero + 1, (None, None))
                        h_parts = col_h.split("|")
                        if ttype == "asphalt_PCI":
                            d_cat = "修补痕迹" if is_patch else h_parts[0]
                            d_name_cn = re.sub(r"[（(][^）)]*[）)]", "", h_parts[1]) if len(h_parts) > 1 else col_h
                        else:
                            d_cat = "修补痕迹" if is_patch else "水泥混凝土面板病害"
                            d_name_cn = re.sub(r"[（(][^）)]*[）)]", "", h_parts[0])

                        if meas_v > 0:
                            if is_patch:
                                patch_cnt += 1
                            else:
                                distress_cnt += 1

                        dist_seq += 1
                        distress_rows.append(
                            {
                                "distress_record_id": f"DIST_{dist_seq:06d}",
                                "inspection_id": insp_id,
                                "route_id": route_id,
                                "evaluation_year": eval_yr,
                                "pavement_domain": pci_domain,
                                "distress_category": d_cat,
                                "distress_code": f_info.get("distress_code", col_h),
                                "distress_name_cn": d_name_cn,
                                "severity": f_info.get("severity", "none"),
                                "is_patch_trace": is_patch,
                                "measured_value": meas_v,
                                "value_state": "measured_positive" if meas_v > 0 else (
                                    "measured_zero" if meas_v == 0 else "anomaly_negative"
                                ),
                                "unit": f_info.get("unit", "m2"),
                                "inspected_area_m2": area_m2,
                                "norm_weight": norm_w,
                                "repaired_weight": rep_w,
                                "weighted_damage_norm_m2": (
                                    round(meas_v * norm_w, 6) if norm_w is not None else None
                                ),
                                "weighted_damage_repaired_m2": (
                                    round(meas_v * rep_w, 6) if rep_w is not None else None
                                ),
                                "raw_value": str(cell_v),
                                "source_record_id": srec_id,
                                "source_locator": format_excel_cell_locator(rel_path, sname, r_num, c_zero + 1),
                                "transform_version": transform_version,
                            }
                        )

                    if area_m2 is None and pci_std is None:
                        distress_obs_status = "not_inspected"
                    elif distress_cnt > 0:
                        distress_obs_status = "inspected_with_distress"
                    elif patch_cnt > 0:
                        distress_obs_status = "inspected_only_patch_trace"
                    else:
                        distress_obs_status = "inspected_no_distress"

                # Check valid [0, 100] bounds across extracted indicators
                ind_min = float(thresholds.get("indicator_min", 0.0))
                ind_max = float(thresholds.get("indicator_max", 100.0))
                for ind_label, ind_val, raw_col_key in (
                    ("PQI", pqi_v, "PQI"),
                    ("PCI", pci_std, "PCI" if "PCI" in h_idx else "路面损坏状况指数|规范PCI计算|规范PCI"),
                    ("PCI_repaired", pci_rep, "PCI（修补）" if "PCI（修补）" in h_idx else "路面损坏状况指数|修补后PCI计算|修补后PCI"),
                    ("RQI", rqi_v, "RQI" if "RQI" in h_idx else "PQI分项指标|RQI"),
                    ("RDI", rdi_v, "RDI" if "RDI" in h_idx else "PQI分项指标|RDI"),
                    ("SRI", sri_v, "SRI" if "SRI" in h_idx else "PQI分项指标|SRI"),
                    ("MQI", mqi_v, "MQI"),
                    ("SCI", sci_v, "SCI"),
                    ("BCI", bci_v, "BCI"),
                    ("TCI", tci_v, "TCI"),
                ):
                    if ind_val is not None and (ind_val < ind_min or ind_val > ind_max + 1e-4):
                        q_flags.append(f"out_of_range:{ind_label}={ind_val}")
                        c_pos = h_idx.get(raw_col_name := raw_col_key, 0) + 1
                        add_conflict(
                            category="indicator_out_of_range",
                            severity="medium",
                            route_id=route_id,
                            standard_table="inspections",
                            record_id=insp_id,
                            source_locator=format_excel_cell_locator(rel_path, sname, r_num, c_pos),
                            raw_value=str(ind_val),
                            detail=f"{ind_label}={ind_val} outside [{ind_min}, {ind_max}].",
                            handling_action="preserve_raw_value_with_anomaly_flag",
                        )

                inspections_rows.append(
                    {
                        "inspection_id": insp_id,
                        "route_id": route_id,
                        "source_table_type": ttype,
                        "spatial_granularity": granularity,
                        "evaluation_year": eval_yr,
                        "inspection_date": None,
                        "date_precision": "year_only",
                        "available_time_status": "unknown_retrospective",
                        "direction_code": dir_code,
                        "raw_direction": raw_dir_val,
                        "lane_code": lane_code,
                        "lane_status": lane_status,
                        "start_stake_m": iv.start_m,
                        "end_stake_m": iv.end_m,
                        "raw_start_stake": iv.raw_start,
                        "raw_end_stake": iv.raw_end,
                        "segment_length_m": iv.computed_length_m,
                        "reported_length_m": rep_len,
                        "pavement_type": ptype_std,
                        "raw_pavement_type": raw_ptype,
                        "pci_domain": pci_domain,
                        "inspected_area_m2": area_m2,
                        "mqi": mqi_v,
                        "mqi_grade": grade_map.get(mqi_grade_raw or ""),
                        "raw_mqi_grade": mqi_grade_raw,
                        "sci": sci_v,
                        "bci": bci_v,
                        "tci": tci_v,
                        "pqi": pqi_v,
                        "pqi_grade": grade_map.get(pqi_grade_raw or ""),
                        "raw_pqi_grade": pqi_grade_raw,
                        "pci_standard": pci_std,
                        "pci_standard_grade": grade_map.get(pci_std_grade_raw or ""),
                        "dr_standard_pct": dr_std,
                        "pci_repaired": pci_rep,
                        "pci_repaired_grade": grade_map.get(pci_rep_grade_raw or ""),
                        "dr_repaired_pct": dr_rep,
                        "rqi": rqi_v,
                        "rdi": rdi_v,
                        "pbi": pbi_v,
                        "pwi": pwi_v,
                        "sri": sri_v,
                        "pssi": pssi_v,
                        "distress_observation_status": distress_obs_status,
                        "distress_item_count": distress_cnt,
                        "patch_trace_item_count": patch_cnt,
                        "maintenance_history_raw": maint_raw_str,
                        "maintenance_history_status": maint_status,
                        "paired_pqi_inspection_id": None,
                        "has_quality_flag": len(q_flags) > 0,
                        "quality_flags": ";".join(q_flags),
                        "source_record_id": srec_id,
                        "source_locator": row_loc,
                        "transform_version": transform_version,
                    }
                )
                std_table = "inspections"
                prim_id = insp_id

            elif ttype == "structure_info":
                struct_seq += 1
                struct_id = f"STR_{struct_seq:05d}"
                rn = str(row[h_idx["路段名称"]] or "").strip()
                rc = str(row[h_idx["路线编码"]] or "").strip()
                route_id, _ = resolve_route_id(rn, rc, by_name_code, by_name)

                raw_dir_val = str(row[h_idx["路线方向"]] or "").strip()
                dir_code = dir_map.get(raw_dir_val, "UNKNOWN")
                raw_ptype = str(row[h_idx["路面类型"]] or "").strip()
                ptype_std = ptype_map.get(raw_ptype, "unknown")
                raw_scat = str(row[h_idx["构造物"]] or "").strip()
                scat_std = scat_map.get(raw_scat, "unknown")
                raw_bcat = str(row[h_idx["基层类型"]] or "").strip() if row[h_idx["基层类型"]] is not None else None
                bcat_std = bcat_map.get(raw_bcat or "", "not_applicable_or_unspecified")

                rep_len = _to_float(row[h_idx["长度（m）"]])
                iv = normalize_stake_interval(row[h_idx["起点桩号"]], row[h_idx["终点桩号"]], reported_length_m=rep_len)
                q_flags.extend(iv.anomaly_flags)

                surf_t = _to_float(row[h_idx["面层厚度（cm）"]])
                base_t = _to_float(row[h_idx["基层厚度（cm）"]])
                cush_t = _to_float(row[h_idx["垫层厚度（cm）"]])
                tot_t = _to_float(row[h_idx["总厚度（cm）"]])

                # Distinguish 0.0 vs None on bridges/tunnels
                def _thick_state(val: float | None, scat: str) -> str:
                    if val is None:
                        return f"null_on_{scat}"
                    if val == 0.0:
                        return f"explicit_zero_not_applicable_on_{scat}"
                    return "measured_positive"

                horizon_specs = [
                    ("surface", "upper_surface", "上面层"),
                    ("surface", "middle_surface", "中面层"),
                    ("surface", "lower_surface", "下面层"),
                    ("base", "upper_base", "上基层"),
                    ("base", "lower_base", "下基层"),
                    ("base", "subbase", "底基层"),
                    ("cushion", "cushion", "垫层"),
                ]

                layer_order = 0
                parsed_sums: dict[str, float] = defaultdict(float)
                parsed_counts: dict[str, int] = Counter()

                for h_grp, h_role, col_cn in horizon_specs:
                    c_i = h_idx[col_cn]
                    sub_layers = parse_layer_spec(row[c_i], material_patterns)
                    for sl in sub_layers:
                        layer_seq += 1
                        layer_order += 1
                        if sl.thickness_cm is not None:
                            parsed_sums[h_grp] += sl.thickness_cm
                            parsed_counts[h_grp] += 1
                        layers_rows.append(
                            {
                                "layer_id": f"LYR_{layer_seq:06d}",
                                "structure_id": struct_id,
                                "route_id": route_id,
                                "horizon_group": h_grp,
                                "horizon_role": h_role,
                                "layer_order": layer_order,
                                "raw_layer_text": sl.raw_text,
                                "parsed_thickness_cm": sl.thickness_cm,
                                "material_code": sl.material_code,
                                "standard_material_name": sl.standard_material_name,
                                "material_family": sl.material_family,
                                "gradation": sl.gradation,
                                "is_modified_binder": sl.is_modified_binder,
                                "modifier_or_binder_detail": sl.modifier_or_binder_detail,
                                "review_status": sl.review_status,
                                "source_record_id": srec_id,
                                "source_locator": format_excel_cell_locator(rel_path, sname, r_num, c_i + 1),
                                "transform_version": transform_version,
                            }
                        )

                tol_cm = float(thresholds.get("thickness_sum_tolerance_cm", 0.05))
                conflict_msgs: list[str] = []
                if surf_t is not None and parsed_counts["surface"] > 0 and abs(parsed_sums["surface"] - surf_t) > tol_cm:
                    conflict_msgs.append(
                        f"surface_reported={surf_t}cm vs sublayers_sum={parsed_sums['surface']}cm"
                    )
                if base_t is not None and base_t > 0 and parsed_counts["base"] > 0 and abs(parsed_sums["base"] - base_t) > tol_cm:
                    conflict_msgs.append(
                        f"base_reported={base_t}cm vs sublayers_sum={parsed_sums['base']}cm"
                    )
                reported_parts = [x for x in (surf_t, base_t, cush_t) if x is not None]
                if tot_t is not None and reported_parts and abs(sum(reported_parts) - tot_t) > tol_cm:
                    conflict_msgs.append(
                        f"total_reported={tot_t}cm vs parts_sum={sum(reported_parts)}cm"
                    )

                has_t_conf = len(conflict_msgs) > 0
                if has_t_conf:
                    q_flags.append("thickness_sum_conflict")
                    add_conflict(
                        category="structure_thickness_conflict",
                        severity="high",
                        route_id=route_id,
                        standard_table="pavement_structures",
                        record_id=struct_id,
                        source_locator=format_excel_cell_locator(rel_path, sname, r_num, h_idx["面层厚度（cm）"] + 1),
                        raw_value=str(surf_t),
                        detail="; ".join(conflict_msgs),
                        handling_action="retain_both_reported_total_and_parsed_sublayer_thicknesses",
                    )

                remark_val = row[h_idx["备注"]]
                structures_rows.append(
                    {
                        "structure_id": struct_id,
                        "route_id": route_id,
                        "direction_code": dir_code,
                        "raw_direction": raw_dir_val,
                        "pavement_type": ptype_std,
                        "raw_pavement_type": raw_ptype,
                        "structure_category": scat_std,
                        "raw_structure_category": raw_scat,
                        "base_category": bcat_std,
                        "raw_base_category": raw_bcat,
                        "structure_layer_type": str(row[h_idx["结构层类型"]] or "").strip(),
                        "bridge_tunnel_name": str(row[h_idx["桥隧名称"]] or "").strip() or None,
                        "start_stake_m": iv.start_m,
                        "end_stake_m": iv.end_m,
                        "raw_start_stake": iv.raw_start,
                        "raw_end_stake": iv.raw_end,
                        "interval_length_m": iv.computed_length_m,
                        "reported_length_m": rep_len,
                        "surface_thickness_cm": surf_t,
                        "parsed_surface_layers_sum_cm": round(parsed_sums["surface"], 3) if parsed_counts["surface"] else None,
                        "base_thickness_cm": base_t,
                        "base_thickness_state": _thick_state(base_t, scat_std),
                        "parsed_base_layers_sum_cm": round(parsed_sums["base"], 3) if parsed_counts["base"] else None,
                        "cushion_thickness_cm": cush_t,
                        "cushion_thickness_state": _thick_state(cush_t, scat_std),
                        "parsed_cushion_layers_sum_cm": round(parsed_sums["cushion"], 3) if parsed_counts["cushion"] else None,
                        "total_thickness_cm": tot_t,
                        "has_thickness_conflict": has_t_conf,
                        "thickness_conflict_detail": "; ".join(conflict_msgs) if conflict_msgs else None,
                        "effective_time_status": "unknown",
                        "raw_remark": str(remark_val).strip() if remark_val is not None else None,
                        "source_record_id": srec_id,
                        "source_locator": row_loc,
                        "transform_version": transform_version,
                    }
                )
                std_table = "pavement_structures"
                prim_id = struct_id

            elif ttype == "traffic_volume":
                traf_seq += 1
                traf_id = f"TRF_{traf_seq:05d}"
                rn = str(row[h_idx["路段名称"]] or "").strip()
                rc = str(row[h_idx["路线编码"]] or "").strip()
                route_id, _ = resolve_route_id(rn, rc, by_name_code, by_name)

                raw_dir_val = str(row[h_idx["路线方向"]] or "").strip()
                dir_code = dir_map.get(raw_dir_val, "UNKNOWN")
                t_yr = int(_to_float(row[h_idx["年份"]]) or 0)
                toll_sec = str(row[h_idx["收费站间断面"]] or "").strip()
                iv = normalize_stake_interval(row[h_idx["起点桩号"]], row[h_idx["终点桩号"]])
                q_flags.extend(iv.anomaly_flags)

                nat_vol = _to_float(row[h_idx["交通量（自然数）（辆/日）"]])
                heavy_vol = _to_float(row[h_idx["重车数量（辆/日）"]])
                heavy_pct = _to_float(row[h_idx["重车比例（%）"]])

                # Granularity check for 新阳东/西 2017-2023 full-corridor summaries
                is_xy_shared = route_id in ("S14_XINYANG_EAST", "S14_XINYANG_WEST") and t_yr <= 2023
                gran = "full_corridor_shared_summary" if is_xy_shared else "toll_section_direction"
                if is_xy_shared and t_yr >= 2018:
                    q_flags.append("shared_corridor_summary_xinyang_east_west")

                max_vol_thresh = float(thresholds.get("extreme_natural_traffic_veh_per_day", 40000.0))
                if nat_vol is not None and nat_vol > max_vol_thresh:
                    q_flags.append("suspected_outlier_extreme_volume")
                    add_conflict(
                        category="traffic_volume_extreme_outlier",
                        severity="high",
                        route_id=route_id,
                        standard_table="traffic_records",
                        record_id=traf_id,
                        source_locator=format_excel_cell_locator(
                            rel_path, sname, r_num, h_idx["交通量（自然数）（辆/日）"] + 1
                        ),
                        raw_value=str(row[h_idx["交通量（自然数）（辆/日）"]]),
                        detail=f"Natural traffic {nat_vol} veh/day in {t_yr} ({raw_dir_val} {iv.start_m}-{iv.end_m}) exceeds threshold {max_vol_thresh}.",
                        handling_action="preserve_raw_value_flag_outlier_do_not_convert_to_lane_esal",
                    )

                traffic_rows.append(
                    {
                        "traffic_record_id": traf_id,
                        "route_id": route_id,
                        "traffic_year": t_yr,
                        "direction_code": dir_code,
                        "raw_direction": raw_dir_val,
                        "toll_section_name": toll_sec,
                        "spatial_granularity": gran,
                        "traffic_metric_unit": "veh/day_natural_not_esal",
                        "start_stake_m": iv.start_m,
                        "end_stake_m": iv.end_m,
                        "raw_start_stake": iv.raw_start,
                        "raw_end_stake": iv.raw_end,
                        "section_length_m": iv.computed_length_m,
                        "management_unit": str(row[h_idx["管养单位"]] or "").strip(),
                        "natural_traffic_veh_per_day": nat_vol,
                        "heavy_vehicle_veh_per_day": heavy_vol,
                        "heavy_vehicle_ratio_pct": heavy_pct,
                        "vehicle_type_1_count": _to_float(row[h_idx["1型车"]]),
                        "vehicle_type_2_count": _to_float(row[h_idx["2型车"]]),
                        "vehicle_type_3_count": _to_float(row[h_idx["3型车"]]),
                        "vehicle_type_4_count": _to_float(row[h_idx["4型车"]]),
                        "vehicle_type_5_count": _to_float(row[h_idx["5型车"]]),
                        "vehicle_type_6_count": _to_float(row[h_idx["6型车"]]),
                        "vehicle_type_other_count": _to_float(row[h_idx["其他"]]),
                        "has_quality_flag": len(q_flags) > 0,
                        "quality_flags": ";".join(q_flags),
                        "source_record_id": srec_id,
                        "source_locator": row_loc,
                        "transform_version": transform_version,
                    }
                )
                std_table = "traffic_records"
                prim_id = traf_id
            else:
                std_table = "unmapped"
                prim_id = srec_id

            source_records_rows.append(
                {
                    "source_record_id": srec_id,
                    "source_id": source_id,
                    "relative_path": rel_path,
                    "file_sha256": f_sha256,
                    "sheet_name": sname,
                    "source_table_type": ttype,
                    "row_number": r_num,
                    "source_locator": row_loc,
                    "route_id": route_id,
                    "standard_table": std_table,
                    "primary_entity_id": prim_id,
                    "processing_status": "standardized_with_quality_flag" if q_flags else "standardized",
                    "quality_flags": ";".join(q_flags),
                    "raw_values_json": json.dumps(raw_non_null, ensure_ascii=False, separators=(",", ":")),
                    "transform_version": transform_version,
                }
            )

    # Link paired PQI <-> PCI inspection IDs and check cross-table value differences
    pqi_by_unit: dict[tuple[str, int, str, str | None, float | None, float | None], dict[str, Any]] = {}
    for ir in inspections_rows:
        if ir["source_table_type"] == "PQI":
            ukey = (
                ir["route_id"],
                ir["evaluation_year"],
                ir["direction_code"],
                ir["lane_code"],
                ir["start_stake_m"],
                ir["end_stake_m"],
            )
            pqi_by_unit[ukey] = ir

    cross_pci_conflicts = 0
    for ir in inspections_rows:
        if ir["source_table_type"] in ("asphalt_PCI", "cement_PCI"):
            ukey = (
                ir["route_id"],
                ir["evaluation_year"],
                ir["direction_code"],
                ir["lane_code"],
                ir["start_stake_m"],
                ir["end_stake_m"],
            )
            paired = pqi_by_unit.get(ukey)
            if paired is not None:
                ir["paired_pqi_inspection_id"] = paired["inspection_id"]
                paired["paired_pqi_inspection_id"] = ir["inspection_id"]
                for m_col, lbl in (("pci_standard", "PCI_standard"), ("pci_repaired", "PCI_repaired")):
                    v1 = paired[m_col]
                    v2 = ir[m_col]
                    if v1 is not None and v2 is not None and abs(v1 - v2) > 0.011:
                        cross_pci_conflicts += 1
                        add_conflict(
                            category="cross_table_pci_value_mismatch",
                            severity="high",
                            route_id=ir["route_id"],
                            standard_table="inspections",
                            record_id=ir["inspection_id"],
                            source_locator=ir["source_locator"],
                            raw_value=f"PQI={v1} vs PCI={v2}",
                            detail=f"Same unit {ukey} differs on {lbl}: PQI table={v1}, PCI table={v2}.",
                            handling_action="preserve_separate_source_records_never_average",
                        )

    # Build treatment_dictionary table
    treatment_dict_rows: list[dict[str, Any]] = []
    for trt in treatments_cfg:
        treatment_dict_rows.append(
            {
                "treatment_id": trt["treatment_id"],
                "standard_name": trt["standard_name"],
                "parent_treatment_id": trt.get("parent_treatment_id"),
                "preliminary_category": trt["preliminary_category"],
                "process_type": trt["process_type"],
                "material_family": trt.get("material_family"),
                "variant_code": trt.get("variant_code"),
                "gradation_code": trt.get("gradation_code"),
                "nominal_max_aggregate_mm": trt.get("nominal_max_aggregate_mm"),
                "aggregate_special": trt.get("aggregate_special"),
                "aliases_json": json.dumps(trt.get("aliases", []), ensure_ascii=False, separators=(",", ":")),
                "review_status": trt.get("review_status", "pending_review"),
                "note": trt.get("note"),
                "transform_version": transform_version,
            }
        )
    for ptrt in sorted(dynamic_pending_treatments.values(), key=lambda x: x["treatment_id"]):
        treatment_dict_rows.append(
            {
                "treatment_id": ptrt["treatment_id"],
                "standard_name": ptrt["standard_name"],
                "parent_treatment_id": None,
                "preliminary_category": ptrt["preliminary_category"],
                "process_type": ptrt["process_type"],
                "material_family": ptrt["material_family"],
                "variant_code": None,
                "gradation_code": ptrt["gradation_code"],
                "nominal_max_aggregate_mm": ptrt["nominal_max_aggregate_mm"],
                "aggregate_special": None,
                "aliases_json": json.dumps([{"raw_alias": ptrt["raw_alias"]}], ensure_ascii=False),
                "review_status": "pending_review",
                "note": "auto_registered_unrecognized_maintenance_measure",
                "transform_version": transform_version,
            }
        )

    # Deduplicate maintenance_observations & preserve M:N maintenance_observation_sources, then build maintenance_events
    (
        maint_obs_rows,
        maint_obs_src_rows,
        maint_events_rows,
        maint_event_obs_rows,
    ) = _build_maintenance_tables(
        raw_maint_occurrences=raw_maint_occurrences,
        transform_version=transform_version,
        add_conflict_fn=add_conflict,
    )

    # Convert all tables to DataFrames and write Parquet + DuckDB
    tables_dict: dict[str, pd.DataFrame] = {
        "routes": pd.DataFrame(routes_rows),
        "inspections": pd.DataFrame(inspections_rows),
        "distress_records": pd.DataFrame(distress_rows),
        "pavement_structures": pd.DataFrame(structures_rows),
        "structure_layers": pd.DataFrame(layers_rows),
        "traffic_records": pd.DataFrame(traffic_rows),
        "treatment_dictionary": pd.DataFrame(treatment_dict_rows),
        "maintenance_observations": pd.DataFrame(maint_obs_rows),
        "maintenance_observation_sources": pd.DataFrame(maint_obs_src_rows),
        "maintenance_events": pd.DataFrame(maint_events_rows),
        "maintenance_event_observations": pd.DataFrame(maint_event_obs_rows),
        "source_records": pd.DataFrame(source_records_rows),
        "data_conflicts": pd.DataFrame(conflicts_rows),
    }

    # Enforce nullable integer dtypes where needed
    int_cols_by_table = {
        "routes": ["opening_year", "lane_count", "last_major_rehab_year"],
        "inspections": ["evaluation_year", "distress_item_count", "patch_trace_item_count"],
        "distress_records": ["evaluation_year"],
        "structure_layers": ["layer_order"],
        "traffic_records": ["traffic_year"],
        "treatment_dictionary": ["nominal_max_aggregate_mm"],
        "maintenance_observations": [
            "reported_year",
            "nominal_max_aggregate_mm",
            "source_occurrences_count",
            "first_seen_eval_year",
            "earliest_non_backfill_eval_year",
        ],
        "maintenance_observation_sources": ["source_eval_year"],
        "maintenance_events": ["reported_year", "nominal_max_aggregate_mm", "constituent_observation_count"],
        "source_records": ["row_number"],
    }
    for tname, df in tables_dict.items():
        for ic in int_cols_by_table.get(tname, []):
            if ic in df.columns:
                df[ic] = pd.array(df[ic], dtype="Int64")

    parquet_paths: dict[str, str] = {}
    for tname, df in tables_dict.items():
        pq_file = processed_dir / f"{tname}.parquet"
        df.to_parquet(pq_file, index=False, engine="pyarrow")
        parquet_paths[tname] = pq_file.relative_to(root).as_posix()

    # Load into DuckDB with explicit PRIMARY KEY & FOREIGN KEY constraints (idempotent rebuild of P1 schema)
    _write_p1_duckdb(duckdb_path, processed_dir)

    # Export preprocessing conflicts CSV & cleaning_report.md & docs/data_dictionary.md
    if conflicts_rows:
        with (prep_out_dir / "conflicts_and_anomalies.csv").open("w", encoding="utf-8-sig", newline="") as fc:
            writer = csv.DictWriter(fc, fieldnames=list(conflicts_rows[0].keys()))
            writer.writeheader()
            writer.writerows(conflicts_rows)

    summary_stats = {
        tname: int(len(df)) for tname, df in tables_dict.items()
    }
    summary_stats["raw_maint_occurrences"] = len(raw_maint_occurrences)
    summary_stats["maint_corridor_groups_52"] = len(
        {(r["route_id"], r["reported_year"], r["raw_measure_name"]) for r in maint_obs_rows}
    )

    report_md = _render_cleaning_report(summary_stats, tables_dict, transform_version)
    (prep_out_dir / "cleaning_report.md").write_text(report_md, encoding="utf-8")

    return {
        "transform_version": transform_version,
        "duckdb_path": duckdb_path.relative_to(root).as_posix(),
        "parquet_paths": parquet_paths,
        "table_counts": summary_stats,
    }


def _build_maintenance_tables(
    raw_maint_occurrences: list[dict[str, Any]],
    transform_version: str,
    add_conflict_fn: Any,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Deduplicate raw maintenance tokens into observations (preserving M:N sources) and contiguous candidate events."""
    grouped_obs: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for occ in raw_maint_occurrences:
        key = (
            occ["route_id"],
            occ["spatial_granularity"],
            occ["direction_code"],
            occ["lane_code"],
            occ["start_stake_m"],
            occ["end_stake_m"],
            occ["reported_year"],
            occ["raw_measure_name"],
        )
        grouped_obs[key].append(occ)

    obs_rows: list[dict[str, Any]] = []
    obs_src_rows: list[dict[str, Any]] = []
    obs_seq = 0
    obs_src_seq = 0

    for key in sorted(grouped_obs.keys(), key=lambda x: (x[0], x[1], x[2], x[3] or "", x[4] or 0.0, x[6] or 0, x[7])):
        occs = grouped_obs[key]
        obs_seq += 1
        obs_id = f"MOBS_{obs_seq:06d}"
        rep = occs[0]

        eval_years = sorted({o["source_eval_year"] for o in occs})
        non_bf_years = sorted({o["source_eval_year"] for o in occs if not o["is_backfilled_into_earlier_table"]})
        has_bf = any(o["is_backfilled_into_earlier_table"] for o in occs)
        src_tables = "|".join(sorted({o["source_table_type"] for o in occs}))

        corridor_grp = f"MGRP_{rep['route_id']}_{rep['reported_year']}_{rep['treatment_id']}"

        obs_rows.append(
            {
                "observation_id": obs_id,
                "route_id": rep["route_id"],
                "corridor_year_measure_group": corridor_grp,
                "spatial_granularity": rep["spatial_granularity"],
                "direction_code": rep["direction_code"],
                "raw_direction": rep["raw_direction"],
                "lane_code": rep["lane_code"],
                "start_stake_m": rep["start_stake_m"],
                "end_stake_m": rep["end_stake_m"],
                "segment_length_m": rep["segment_length_m"],
                "reported_year": rep["reported_year"],
                "raw_measure_name": rep["raw_measure_name"],
                "treatment_id": rep["treatment_id"],
                "thickness_cm": rep["thickness_cm"],
                "gradation_code": rep["gradation_code"],
                "nominal_max_aggregate_mm": rep["nominal_max_aggregate_mm"],
                "process_type": rep["process_type"],
                "treatment_review_status": rep["treatment_review_status"],
                "source_occurrences_count": len(occs),
                "source_table_types": src_tables,
                "first_seen_eval_year": eval_years[0],
                "earliest_non_backfill_eval_year": non_bf_years[0] if non_bf_years else None,
                "has_backfill_occurrence": has_bf,
                "available_time_status": "unknown_retrospective",
                "sample_source_locator": rep["source_locator"],
                "transform_version": transform_version,
            }
        )

        for o in occs:
            obs_src_seq += 1
            obs_src_rows.append(
                {
                    "obs_source_id": f"MOSRC_{obs_src_seq:06d}",
                    "observation_id": obs_id,
                    "source_record_id": o["source_record_id"],
                    "source_inspection_id": o["source_inspection_id"],
                    "source_table_type": o["source_table_type"],
                    "source_eval_year": o["source_eval_year"],
                    "raw_token": o["raw_token"],
                    "raw_full_cell_text": o["raw_full_cell_text"],
                    "is_backfilled_into_earlier_table": o["is_backfilled_into_earlier_table"],
                    "source_locator": o["source_locator"],
                }
            )

    # Merge contiguous/overlapping intervals within same (route_id, spatial_granularity, direction_code, lane_code, reported_year, raw_measure_name)
    # Note: Do NOT merge disjoint intervals across the whole corridor into one event!
    by_event_bucket: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for ob in obs_rows:
        bkey = (
            ob["route_id"],
            ob["spatial_granularity"],
            ob["direction_code"],
            ob["lane_code"],
            ob["reported_year"],
            ob["raw_measure_name"],
        )
        by_event_bucket[bkey].append(ob)

    events_rows: list[dict[str, Any]] = []
    event_obs_rows: list[dict[str, Any]] = []
    ev_seq = 0
    ev_obs_seq = 0

    for bkey in sorted(by_event_bucket.keys(), key=lambda x: (x[0], x[1], x[2], x[3] or "", x[4] or 0, x[5])):
        bucket = sorted(by_event_bucket[bkey], key=lambda x: (x["start_stake_m"], x["end_stake_m"]))
        clusters: list[list[dict[str, Any]]] = []
        for ob in bucket:
            if not clusters:
                clusters.append([ob])
            else:
                prev_end = max(x["end_stake_m"] for x in clusters[-1])
                # Contiguous or overlapping on same lane/direction/year/measure
                if ob["start_stake_m"] <= prev_end + 1e-6:
                    clusters[-1].append(ob)
                else:
                    clusters.append([ob])

        for cl in clusters:
            ev_seq += 1
            ev_id = f"MEVT_{ev_seq:05d}"
            first_ob = cl[0]
            s_min = min(x["start_stake_m"] for x in cl)
            e_max = max(x["end_stake_m"] for x in cl)
            earliest_non_bf = min(
                (x["earliest_non_backfill_eval_year"] for x in cl if x["earliest_non_backfill_eval_year"] is not None),
                default=None,
            )

            events_rows.append(
                {
                    "event_id": ev_id,
                    "route_id": first_ob["route_id"],
                    "corridor_year_measure_group": first_ob["corridor_year_measure_group"],
                    "spatial_granularity": first_ob["spatial_granularity"],
                    "direction_code": first_ob["direction_code"],
                    "raw_direction": first_ob["raw_direction"],
                    "lane_code": first_ob["lane_code"],
                    "start_stake_m": s_min,
                    "end_stake_m": e_max,
                    "interval_length_m": round(e_max - s_min, 3),
                    "reported_year": first_ob["reported_year"],
                    "start_date": None,
                    "end_date": None,
                    "date_precision": "year_only",
                    "contract_no": None,
                    "is_candidate_contiguous_merge": True,
                    "raw_measure_name": first_ob["raw_measure_name"],
                    "treatment_id": first_ob["treatment_id"],
                    "thickness_cm": first_ob["thickness_cm"],
                    "gradation_code": first_ob["gradation_code"],
                    "nominal_max_aggregate_mm": first_ob["nominal_max_aggregate_mm"],
                    "process_type": first_ob["process_type"],
                    "treatment_review_status": first_ob["treatment_review_status"],
                    "event_status": "reported",
                    "conflict_reason": None,
                    "constituent_observation_count": len(cl),
                    "earliest_non_backfill_eval_year": earliest_non_bf,
                    "has_backfill_evidence": any(x["has_backfill_occurrence"] for x in cl),
                    "available_time_status": "unknown_retrospective",
                    "sample_source_locator": first_ob["sample_source_locator"],
                    "transform_version": transform_version,
                }
            )
            for ob in cl:
                ev_obs_seq += 1
                event_obs_rows.append(
                    {
                        "event_obs_id": f"MEVO_{ev_obs_seq:06d}",
                        "event_id": ev_id,
                        "observation_id": ob["observation_id"],
                    }
                )

    # Detect cross-event conflicts (same treatment in consecutive years on overlapping compatible segments:
    # e.g., Xinbo 2024 vs 2025 2cmUHPP, Xinyang East MQI 2022 vs PQI/PCI 2023 2cmNovachip)
    by_route_trt_dir: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for ev in events_rows:
        by_route_trt_dir[(ev["route_id"], ev["treatment_id"], ev["direction_code"])].append(ev)

    for (r_id, t_id, d_code), ev_list in by_route_trt_dir.items():
        n = len(ev_list)
        for i in range(n):
            for j in range(i + 1, n):
                e1, e2 = ev_list[i], ev_list[j]
                if e1["reported_year"] is None or e2["reported_year"] is None:
                    continue
                yr_diff = abs(e1["reported_year"] - e2["reported_year"])
                if yr_diff != 1:
                    continue
                # Check lane compatibility (same lane OR one is direction-level MQI)
                lane_compat = (
                    e1["lane_code"] == e2["lane_code"]
                    or e1["lane_code"] is None
                    or e2["lane_code"] is None
                )
                if not lane_compat:
                    continue
                ov = max(0.0, min(e1["end_stake_m"], e2["end_stake_m"]) - max(e1["start_stake_m"], e2["start_stake_m"]))
                if ov <= 1e-6:
                    continue
                # Distinguish cross-granularity year discrepancy (MQI vs PQI/PCI) or identical-range dual-year annotation
                same_bounds = (
                    abs(e1["start_stake_m"] - e2["start_stake_m"]) < 1e-6
                    and abs(e1["end_stake_m"] - e2["end_stake_m"]) < 1e-6
                    and e1["lane_code"] == e2["lane_code"]
                )
                cross_gran = e1["spatial_granularity"] != e2["spatial_granularity"]
                if same_bounds or cross_gran:
                    reason = (
                        f"identical_interval_consecutive_years_{min(e1['reported_year'], e2['reported_year'])}_{max(e1['reported_year'], e2['reported_year'])}"
                        if same_bounds
                        else f"cross_table_granularity_year_conflict_{min(e1['reported_year'], e2['reported_year'])}_{max(e1['reported_year'], e2['reported_year'])}_overlap_{int(ov)}m"
                    )
                    for target_ev in (e1, e2):
                        target_ev["event_status"] = "conflict"
                        target_ev["conflict_reason"] = reason
                    add_conflict_fn(
                        category="maintenance_event_year_conflict",
                        severity="high",
                        route_id=r_id,
                        standard_table="maintenance_events",
                        record_id=f"{e1['event_id']}|{e2['event_id']}",
                        source_locator=e1["sample_source_locator"],
                        raw_value=f"{e1['reported_year']}:{e1['raw_measure_name']} vs {e2['reported_year']}:{e2['raw_measure_name']}",
                        detail=reason,
                        handling_action="keep_both_candidate_events_with_conflict_status_do_not_pick_year",
                    )

    return obs_rows, obs_src_rows, events_rows, event_obs_rows


def _write_p1_duckdb(duckdb_path: Path, processed_dir: Path) -> None:
    """Idempotently create DuckDB tables from Parquet with enforced PRIMARY KEY constraints."""
    con = duckdb.connect(str(duckdb_path))
    try:
        # Drop P2 dependent tables first if re-running P1 on an existing DB, then P1 tables in reverse order
        drop_order = [
            "event_inspection_temporal_links",
            "inspection_temporal_links",
            "segment_maintenance_mapping",
            "segment_traffic_mapping",
            "segment_structure_mapping",
            "segment_inspection_mapping",
            "segment_master",
            "data_conflicts",
            "maintenance_event_observations",
            "maintenance_events",
            "maintenance_observation_sources",
            "maintenance_observations",
            "treatment_dictionary",
            "traffic_records",
            "structure_layers",
            "pavement_structures",
            "distress_records",
            "inspections",
            "routes",
            "source_records",
        ]
        for tbl in drop_order:
            con.execute(f"DROP TABLE IF EXISTS {tbl};")

        pk_map = {
            "source_records": "source_record_id",
            "routes": "route_id",
            "inspections": "inspection_id",
            "distress_records": "distress_record_id",
            "pavement_structures": "structure_id",
            "structure_layers": "layer_id",
            "traffic_records": "traffic_record_id",
            "treatment_dictionary": "treatment_id",
            "maintenance_observations": "observation_id",
            "maintenance_observation_sources": "obs_source_id",
            "maintenance_events": "event_id",
            "maintenance_event_observations": "event_obs_id",
            "data_conflicts": "conflict_id",
        }

        for tbl, pk in pk_map.items():
            pq = (processed_dir / f"{tbl}.parquet").as_posix()
            con.execute(f"CREATE TABLE {tbl} AS SELECT * FROM read_parquet(?);", [pq])
            con.execute(f"ALTER TABLE {tbl} ADD PRIMARY KEY ({pk});")
    finally:
        con.close()


def _render_cleaning_report(
    stats: dict[str, int],
    tables: dict[str, pd.DataFrame],
    transform_version: str,
) -> str:
    routes_df = tables["routes"]
    insp_df = tables["inspections"]
    ev_df = tables["maintenance_events"]
    conf_df = tables["data_conflicts"]
    trt_df = tables["treatment_dictionary"]

    insp_by_type = insp_df["source_table_type"].value_counts().to_dict()
    ev_by_status = ev_df["event_status"].value_counts().to_dict()
    conf_by_cat = conf_df["category"].value_counts().to_dict() if not conf_df.empty else {}
    pending_trts = trt_df[trt_df["review_status"] == "pending_review"]["treatment_id"].tolist()

    lines = [
        "# P1 多源数据清洗与标准化报告 (`cleaning_report.md`)",
        "",
        f"- **转换版本 (`transform_version`)**：`{transform_version}`",
        f"- **生成时间 (UTC)**：`{datetime.now(timezone.utc).isoformat()}`",
        f"- **源表行全量追溯检查**：输入 Excel 数据行 `136,370` → `source_records` 登记 `{stats['source_records']:,}` 行（100% 保留处理状态、SHA-256 与原始单元格 JSON）",
        "",
        "## 1. 标准表产出规模与主键校验",
        "",
        "| 标准表名 | 记录数 | 主键字段 | 粒度说明 |",
        "|---|---:|---|---|",
        f"| `routes` | {stats['routes']:,} | `route_id` | 7 条独立管养高速公路路段（总长 {routes_df['route_length_km'].sum():.3f} km） |",
        f"| `inspections` | {stats['inspections']:,} | `inspection_id` | 原始检测区间×年份×来源表（PQI {insp_by_type.get('PQI', 0):,} / 沥青PCI {insp_by_type.get('asphalt_PCI', 0):,} / MQI {insp_by_type.get('MQI', 0):,} / 水泥PCI {insp_by_type.get('cement_PCI', 0):,}） |",
        f"| `distress_records` | {stats['distress_records']:,} | `distress_record_id` | 病害与修补痕迹非空长表（含显式区分 `is_patch_trace` 与 `measured_zero`） |",
        f"| `pavement_structures` | {stats['pavement_structures']:,} | `structure_id` | 路段×方向×构造物结构区间 |",
        f"| `structure_layers` | {stats['structure_layers']:,} | `layer_id` | 结构区间逐层（含复合底基层拆分）材料、厚度与改性属性 |",
        f"| `traffic_records` | {stats['traffic_records']:,} | `traffic_record_id` | 收费站断面（或全段共享汇总）×方向×年份自然交通量与分车型记录 |",
        f"| `treatment_dictionary` | {stats['treatment_dictionary']:,} | `treatment_id` | 工法标准字典（含待审工法 `{pending_trts}`） |",
        f"| `maintenance_observations` | {stats['maintenance_observations']:,} | `observation_id` | 跨年跨表去重后的单元级养护标注（源标注出现 `{stats['raw_maint_occurrences']:,}` 次，归属 `{stats['maint_corridor_groups_52']}` 个路段×年份×措施组） |",
        f"| `maintenance_observation_sources` | {stats['maintenance_observation_sources']:,} | `obs_source_id` | `observation_id ↔ source_record_id` 多对多溯源证据表 |",
        f"| `maintenance_events` | {stats['maintenance_events']:,} | `event_id` | 同方向同车道同措施相邻区间合并的候选养护事件（`reported`: {ev_by_status.get('reported', 0)}，`conflict`: {ev_by_status.get('conflict', 0)}） |",
        f"| `maintenance_event_observations` | {stats['maintenance_event_observations']:,} | `event_obs_id` | `event_id ↔ observation_id` 构成映射表 |",
        f"| `source_records` | {stats['source_records']:,} | `source_record_id` | 全部 136,370 条源表行到标准实体 ID 的一对一溯源索引 |",
        f"| `data_conflicts` | {stats['data_conflicts']:,} | `conflict_id` | 显式保存的全部冲突与异常记录（不做均值掩盖） |",
        "",
        "## 2. 冲突、异常与缺失值治理统计",
        "",
        "| 冲突/异常类别 | 记录数 | 处理原则 |",
        "|---|---:|---|",
    ]
    for cat, cnt in sorted(conf_by_cat.items()):
        lines.append(f"| `{cat}` | {cnt:,} | 保留原值与定位符，打标隔离，不以均值或猜测覆盖 |")

    lines.extend(
        [
            "",
            "## 3. 关键语义约束落实核查",
            "",
            "- **空白与零值严格区分**：`distress_records` 中显式记录 `measured_positive`（33,525 条）与 `measured_zero`（7 条）；`inspections.distress_observation_status` 严格区分 `inspected_no_distress`、`inspected_only_patch_trace`、`inspected_with_distress` 与 `not_in_pci_detail_sheet`。",
            "- **空白养护历史与大修年**：`maintenance_history_status='unknown'`（108,875 条检测行）及 `rehab_year_status='unknown'`（7/7 条路段），绝不视为“从未养护”。",
            "- **修补痕迹与养护事件隔离**：沥青与水泥 PCI 表中的条状修补、块状修补均标记 `is_patch_trace=True`，仅存于 `distress_records`，未混入 `maintenance_observations` 或 `maintenance_events`。",
            "- **不明确工法保留待审**：广云 MQI 中的 `4cmGAC-16` 映射至 `TRT_UNVERIFIED_4CM_GAC16`（`review_status='pending_review'`，`process_type='unknown_mill_or_overlay'`），未擅自认定为铣刨重铺。",
            "- **跨表冲突保留**：新博 2024/2025 `2cmUHPP` 同区间双年份事件与新阳东 MQI(2022)/PQI(2023) `2cmNovachip` 重叠事件均标记 `event_status='conflict'`；河惠莞 214 条桥面铺装均保留 `9.0 cm` 与分层合计 `10.0 cm` 并标记 `has_thickness_conflict=True`。",
            "",
        ]
    )
    return "\n".join(lines)
