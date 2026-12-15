"""Read-only dynamic Excel workbook schema and data quality inspector."""

from __future__ import annotations

import hashlib
import io
import re
import warnings
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import openpyxl

from pavement_knowledge.ingestion.locator import (
    col_idx_to_letter,
    format_excel_cell_locator,
    format_excel_row_locator,
)

SUMMARY_KEYWORDS = ("合计", "总计", "汇总", "平均", "小计")
GRADE_VALUES = {"优", "良", "中", "次", "差"}


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _clean_header_token(val: Any) -> str:
    if val is None:
        return ""
    # Collapse internal whitespace/newlines cleanly
    return re.sub(r"\s+", "", str(val).strip())


def _extract_unit_from_header(header_text: str) -> str | None:
    m = re.search(r"[（(]([^（）()]+)[）)]", header_text)
    if m:
        candidate = m.group(1).strip()
        if candidate in {"m", "km", "cm", "mm", "0.01mm", "㎡", "m2", "m²", "%", "辆/日"}:
            return candidate
    return None


def infer_table_type(sheet_name: str, row1_tokens: list[str], file_name: str) -> str:
    """Infer logical table type from sheet name and actual header tokens (no fixed filename reliance)."""
    if "路面评定结果汇总" in sheet_name or ("PQI" in row1_tokens and "PCI（修补）" in row1_tokens):
        return "PQI"
    if "MQI" in sheet_name or ("MQI" in row1_tokens and "SCI" in row1_tokens):
        return "MQI"
    if "沥青" in sheet_name and "PCI" in sheet_name:
        return "asphalt_PCI"
    if "水泥" in sheet_name and "PCI" in sheet_name:
        return "cement_PCI"
    if "裂缝类" in row1_tokens and "变形类" in row1_tokens:
        return "asphalt_PCI"
    if any("破碎板" in t for t in row1_tokens):
        return "cement_PCI"
    if sheet_name == "路面结构信息" or ("面层厚度（cm）" in row1_tokens and "上面层" in row1_tokens):
        return "structure_info"
    if sheet_name == "路面交通流量" or any("交通量（自然数）" in t for t in row1_tokens):
        return "traffic_volume"
    if "最近一次全线大修年" in row1_tokens or ("路线编码" in row1_tokens and "通车时间" in row1_tokens):
        return "route_info"
    return f"unrecognized_sheet:{sheet_name or file_name}"


def _inspect_xlsx_zip_xml(raw_bytes: bytes) -> dict[str, Any]:
    """Inspect raw OOXML metadata for <dimension> tags and presence of <f> formula tags."""
    sheet_dims: list[str] = []
    has_formula_xml = False
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        for name in sorted(zf.namelist()):
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                xml_data = zf.read(name)
                head = xml_data[:2500].decode("utf-8", errors="ignore")
                m = re.search(r'<dimension\s+ref="([^"]+)"', head)
                sheet_dims.append(m.group(1) if m else "MISSING")
                if b"<f>" in xml_data or b"<f " in xml_data:
                    has_formula_xml = True
    return {
        "ooxml_dimensions": sheet_dims,
        "has_formula_xml": has_formula_xml,
    }


def _detect_header_end_row(ws: openpyxl.worksheet.worksheet.Worksheet, max_scan_col: int) -> tuple[int, list[int]]:
    """Dynamically determine header end row and any weight-metadata rows without fixed row numbers."""
    header_end = 1
    for rng in ws.merged_cells.ranges:
        if rng.min_row == 1 and rng.max_row <= 10:
            header_end = max(header_end, rng.max_row)

    weight_rows: list[int] = []
    # Check whether rows within or immediately after merged header contain weight definitions
    for r in range(1, min(ws.max_row + 1, header_end + 4)):
        vals = [ws.cell(r, c).value for c in range(1, min(max_scan_col + 1, 25))]
        joined = " ".join(str(v) for v in vals if v is not None)
        if "破损计算权重" in joined or "计算权重" in joined:
            weight_rows.append(r)
            header_end = max(header_end, r)

    # Also check if row 2 has sub-headers under a row-1 horizontal merge when no vertical merge reached row 2
    if header_end == 1 and ws.max_row >= 2:
        has_row1_horiz_merge = any(
            rng.min_row == 1 and rng.max_row == 1 and rng.max_col > rng.min_col
            for rng in ws.merged_cells.ranges
        )
        if has_row1_horiz_merge:
            header_end = 2

    return header_end, sorted(set(weight_rows))


def inspect_excel_file(
    file_path: Path,
    project_root: Path,
    field_mapping_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Perform a complete read-only P0 audit of a single Excel workbook."""
    rel_path = file_path.relative_to(project_root).as_posix()
    raw_bytes = file_path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    file_size = len(raw_bytes)

    result: dict[str, Any] = {
        "relative_path": rel_path,
        "file_name": file_path.name,
        "directory_group": file_path.parent.name if file_path.parent != project_root / "data" / "raw" else "raw_root",
        "file_size_bytes": file_size,
        "sha256": sha256,
        "read_status": "ok",
        "warnings": [],
        "ooxml_dimensions": [],
        "sheets": [],
    }

    try:
        xml_meta = _inspect_xlsx_zip_xml(raw_bytes)
        result["ooxml_dimensions"] = xml_meta["ooxml_dimensions"]
        for dim in xml_meta["ooxml_dimensions"]:
            if dim in ("A1", "A1:A1", "MISSING"):
                result["warnings"].append(f"ooxml_dimension_truncated:{dim}")
            elif "XFD" in dim:
                result["warnings"].append(f"ooxml_dimension_max_cols:{dim}")

        with warnings.catch_warnings(record=True) as caught_warnings:
            warnings.simplefilter("always")
            wb_val = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=False)
            wb_frm = (
                openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=False, read_only=False)
                if xml_meta["has_formula_xml"]
                else None
            )
        for w in caught_warnings:
            msg = str(w.message)
            if "no default style" in msg:
                result["warnings"].append("openpyxl_no_default_style")
            else:
                result["warnings"].append(msg)

    except Exception as exc:  # pragma: no cover - defensive read error capture
        result["read_status"] = "error"
        result["error_message"] = f"{type(exc).__name__}: {exc}"
        return result

    excel_map_cfg = field_mapping_cfg.get("excel_tables", {})

    try:
        for sname in wb_val.sheetnames:
            ws = wb_val[sname]
            ws_f = wb_frm[sname] if wb_frm is not None else None
            raw_max_row = ws.max_row or 0
            raw_max_col = ws.max_column or 0

            # Materialize rows up to reasonable column scan bound (handle 16384 phantom cols cleanly)
            # First find true rightmost non-empty column across all rows using ws._cells
            populated_cols = [c for (_, c), cell in ws._cells.items() if cell.value is not None and str(cell.value).strip() != ""]
            effective_col_count = max(populated_cols) if populated_cols else min(raw_max_col, 1)
            populated_rows = [r for (r, _), cell in ws._cells.items() if cell.value is not None and str(cell.value).strip() != ""]
            effective_max_row = max(populated_rows) if populated_rows else 0

            header_end_row, weight_rows = _detect_header_end_row(ws, effective_col_count)
            data_start_row = header_end_row + 1

            # Build expanded header matrix for [1..header_end_row] x [1..effective_col_count]
            header_grid: list[list[str]] = [
                [_clean_header_token(ws.cell(r, c).value) for c in range(1, effective_col_count + 1)]
                for r in range(1, header_end_row + 1)
            ]
            header_merges: list[str] = []
            data_merges: list[str] = []
            horiz_multi_row_merges: list[tuple[int, int, int, int, str]] = []

            for rng in ws.merged_cells.ranges:
                if rng.min_row <= header_end_row:
                    header_merges.append(str(rng))
                    top_val = _clean_header_token(ws.cell(rng.min_row, rng.min_col).value)
                    for r in range(rng.min_row, min(rng.max_row, header_end_row) + 1):
                        for c in range(rng.min_col, min(rng.max_col, effective_col_count) + 1):
                            header_grid[r - 1][c - 1] = top_val
                    if rng.min_row == 1 and rng.max_row == header_end_row and rng.max_col > rng.min_col:
                        horiz_multi_row_merges.append((rng.min_row, rng.max_row, rng.min_col, rng.max_col, top_val))
                else:
                    data_merges.append(str(rng))

            row1_tokens = header_grid[0] if header_grid else []
            table_type = infer_table_type(sname, row1_tokens, file_path.name)

            # Extract data rows into memory up to effective_col_count
            all_rows_matrix: list[tuple[int, list[Any]]] = []
            empty_rows: list[int] = []
            summary_rows: list[tuple[int, str]] = []

            for r_idx in range(data_start_row, effective_max_row + 1):
                vals = [ws.cell(r_idx, c).value for c in range(1, effective_col_count + 1)]
                if all(v is None or str(v).strip() == "" for v in vals):
                    empty_rows.append(r_idx)
                    continue
                head_str = " ".join(str(v).strip() for v in vals[:5] if v is not None)
                if any(kw in head_str for kw in SUMMARY_KEYWORDS):
                    summary_rows.append((r_idx, head_str))
                    continue
                all_rows_matrix.append((r_idx, vals))

            # Formula inspection (exact if ws_f exists)
            formula_count = 0
            missing_cache_count = 0
            formula_samples: list[dict[str, Any]] = []
            if ws_f is not None:
                for (r_idx, c_idx), cell_f in ws_f._cells.items():
                    if c_idx <= effective_col_count and isinstance(cell_f.value, str) and cell_f.value.startswith("="):
                        formula_count += 1
                        cached_v = ws.cell(r_idx, c_idx).value
                        if cached_v is None:
                            missing_cache_count += 1
                        if len(formula_samples) < 5:
                            formula_samples.append(
                                {
                                    "locator": format_excel_cell_locator(rel_path, sname, r_idx, c_idx),
                                    "formula": cell_f.value,
                                    "cached_value": cached_v,
                                }
                            )

            # Build composite column headers, weights, and disambiguate merged value+grade pairs (e.g. MQI O1:P2)
            merged_pair_overrides: dict[int, str] = {}
            for _, _, min_c, max_c, label in horiz_multi_row_merges:
                if max_c - min_c == 1 and all_rows_matrix:
                    # Check data types of min_c vs max_c
                    col1_vals = [row[min_c - 1] for _, row in all_rows_matrix if row[min_c - 1] is not None]
                    col2_vals = [str(row[max_c - 1]).strip() for _, row in all_rows_matrix if row[max_c - 1] is not None]
                    if col2_vals and set(col2_vals).issubset(GRADE_VALUES):
                        merged_pair_overrides[max_c] = f"{label}__merged_col_{col_idx_to_letter(max_c)}_grade"

            table_cfg = excel_map_cfg.get(table_type, {})
            fields_cfg: dict[str, Any] = table_cfg.get("fields", {})
            template_patterns: list[dict[str, Any]] = table_cfg.get("template_column_patterns", [])

            columns_schema: list[dict[str, Any]] = []
            unrecognized_fields: list[str] = []
            col_name_to_idx: dict[str, int] = {}

            for c_idx in range(1, effective_col_count + 1):
                c_letter = col_idx_to_letter(c_idx)
                norm_weight: str | None = None
                rep_weight: str | None = None

                tokens_non_weight: list[str] = []
                for r_h in range(1, header_end_row + 1):
                    tok = header_grid[r_h - 1][c_idx - 1]
                    if r_h in weight_rows:
                        # Distinguish whether this cell is a weight number or an actual sub-header (like DR(%), 规范PCI, 评定等级)
                        row_label = " ".join(header_grid[r_h - 1][:min(16, effective_col_count)])
                        if re.fullmatch(r"\d+(?:\.\d+)?", tok):
                            if "规范PCI" in row_label and norm_weight is None:
                                norm_weight = tok
                            elif "修补后PCI" in row_label:
                                rep_weight = tok
                            continue
                        if "破损计算权重" in tok:
                            continue
                    if tok and (not tokens_non_weight or tokens_non_weight[-1] != tok):
                        tokens_non_weight.append(tok)

                # If repair weight row merged vertically with norm weight row (e.g. cement PCI W3:W4, X3:X4)
                if norm_weight is not None and rep_weight is None and len(weight_rows) >= 2:
                    last_w_tok = header_grid[weight_rows[-1] - 1][c_idx - 1]
                    if re.fullmatch(r"\d+(?:\.\d+)?", last_w_tok):
                        rep_weight = last_w_tok

                composite_name = merged_pair_overrides.get(c_idx) or "|".join(tokens_non_weight) or f"UNNAMED_COL_{c_letter}"
                col_name_to_idx[composite_name] = c_idx

                # Match field mapping
                f_map = fields_cfg.get(composite_name)
                if f_map is None:
                    for pat_entry in template_patterns:
                        if re.match(pat_entry["pattern"], composite_name):
                            f_map = {
                                "candidate_field": None,
                                "type": "empty_template",
                                "unit": _extract_unit_from_header(composite_name),
                                "mapping_status": pat_entry.get("mapping_status", "empty_template_column"),
                                "note": pat_entry.get("note"),
                            }
                            break
                if f_map is None:
                    unrecognized_fields.append(composite_name)
                    f_map = {
                        "candidate_field": None,
                        "type": "unknown",
                        "unit": _extract_unit_from_header(composite_name),
                        "mapping_status": "unrecognized_preserved",
                    }

                # Column value statistics across data rows
                non_null = 0
                null_cnt = 0
                empty_str_cnt = 0
                zero_cnt = 0
                neg_cnt = 0
                type_counter: Counter[str] = Counter()
                num_min: float | None = None
                num_max: float | None = None
                sample_val: Any = None
                sample_loc: str | None = None

                for r_idx, row_vals in all_rows_matrix:
                    v = row_vals[c_idx - 1]
                    if v is None:
                        null_cnt += 1
                        continue
                    if isinstance(v, str) and v.strip() == "":
                        empty_str_cnt += 1
                        continue
                    non_null += 1
                    if sample_loc is None:
                        sample_val = v
                        sample_loc = format_excel_cell_locator(rel_path, sname, r_idx, c_letter)

                    fv = _to_float(v)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        type_counter["number"] += 1
                    elif fv is not None and isinstance(v, str):
                        type_counter["numeric_string"] += 1
                    else:
                        type_counter[type(v).__name__] += 1

                    if fv is not None:
                        if fv == 0.0:
                            zero_cnt += 1
                        if fv < 0.0:
                            neg_cnt += 1
                        num_min = fv if num_min is None else min(num_min, fv)
                        num_max = fv if num_max is None else max(num_max, fv)

                columns_schema.append(
                    {
                        "col_index": c_idx,
                        "col_letter": c_letter,
                        "composite_header": composite_name,
                        "header_tokens": tokens_non_weight,
                        "norm_pci_weight": float(norm_weight) if norm_weight is not None else None,
                        "repaired_pci_weight": float(rep_weight) if rep_weight is not None else None,
                        "inferred_unit": f_map.get("unit") or _extract_unit_from_header(composite_name),
                        "candidate_field": f_map.get("candidate_field"),
                        "mapping_status": f_map.get("mapping_status"),
                        "observed_types": dict(type_counter),
                        "non_null_count": non_null,
                        "null_count": null_cnt,
                        "empty_string_count": empty_str_cnt,
                        "zero_count": zero_cnt,
                        "negative_count": neg_cnt,
                        "numeric_min": num_min,
                        "numeric_max": num_max,
                        "sample_value": sample_val,
                        "sample_locator": sample_loc,
                    }
                )

            # Domain-level coverage, deduplication, maintenance & quality checks
            sheet_stats = _compute_domain_stats(
                rel_path=rel_path,
                file_name=file_path.name,
                dir_group=result["directory_group"],
                sheet_name=sname,
                table_type=table_type,
                col_name_to_idx=col_name_to_idx,
                all_rows_matrix=all_rows_matrix,
            )

            result["sheets"].append(
                {
                    "sheet_name": sname,
                    "table_type": table_type,
                    "header_start_row": 1,
                    "header_end_row": header_end_row,
                    "weight_metadata_rows": weight_rows,
                    "data_start_row": data_start_row,
                    "raw_max_row": raw_max_row,
                    "raw_max_col": raw_max_col,
                    "effective_max_row": effective_max_row,
                    "effective_col_count": effective_col_count,
                    "trimmed_trailing_empty_cols": max(0, raw_max_col - effective_col_count),
                    "header_merges_count": len(header_merges),
                    "header_merges": header_merges,
                    "data_merges_count": len(data_merges),
                    "data_merges_sample": data_merges[:10],
                    "source_data_rows": len(all_rows_matrix),
                    "empty_rows_count": len(empty_rows),
                    "empty_rows_sample": empty_rows[:10],
                    "summary_rows_count": len(summary_rows),
                    "summary_rows": summary_rows,
                    "formula_cells_count": formula_count,
                    "missing_formula_cache_count": missing_cache_count,
                    "formula_samples": formula_samples,
                    "unrecognized_fields": unrecognized_fields,
                    "columns": columns_schema,
                    **sheet_stats,
                }
            )
    finally:
        wb_val.close()
        if wb_frm is not None:
            wb_frm.close()

    if result["warnings"] and result["read_status"] == "ok":
        # File read succeeded completely; keep read_status='ok_with_format_warning' or 'ok' + warnings
        result["format_warning_count"] = len(result["warnings"])
    else:
        result["format_warning_count"] = 0

    return result


def _compute_domain_stats(
    rel_path: str,
    file_name: str,
    dir_group: str,
    sheet_name: str,
    table_type: str,
    col_name_to_idx: dict[str, int],
    all_rows_matrix: list[tuple[int, list[Any]]],
) -> dict[str, Any]:
    """Compute route/year/lane coverage, deduplication counts, maintenance groups, and row anomalies."""

    def get_val(row: list[Any], col_name: str) -> Any:
        idx = col_name_to_idx.get(col_name)
        return row[idx - 1] if idx is not None and idx - 1 < len(row) else None

    routes_covered: set[str] = set()
    route_codes: set[str] = set()
    management_units: set[str] = set()
    secondary_units: set[str] = set()
    years_covered: set[int] = set()
    lanes_covered: set[str] = set()
    directions_covered: set[str] = set()
    pavement_types_covered: set[str] = set()
    lane_row_counts: Counter[str] = Counter()
    lane_pqi_valid_counts: Counter[str] = Counter()
    lane_pci_valid_counts: Counter[str] = Counter()

    full_row_seen: Counter[tuple[Any, ...]] = Counter()
    spatial_key_seen: Counter[tuple[Any, ...]] = Counter()
    spatial_key_first_row: dict[tuple[Any, ...], int] = {}

    maint_annotated_rows = 0
    maint_raw_strings: Counter[str] = Counter()
    maint_groups: dict[tuple[str, str, int, str], int] = Counter()
    maint_backfill_rows: list[dict[str, Any]] = []
    maint_unparsed: list[dict[str, Any]] = []
    embedded_traffic_values: set[float] = set()
    embedded_traffic_zero_rows = 0

    row_anomalies: list[dict[str, Any]] = []

    year_col = "评定年份" if "评定年份" in col_name_to_idx else ("年份" if "年份" in col_name_to_idx else None)

    # Indicator columns expected in [0, 100]
    score_cols = [
        c
        for c in (
            "PQI",
            "PCI",
            "PCI（修补）",
            "RQI",
            "RDI",
            "PBI",
            "PWI",
            "SRI",
            "PSSI",
            "MQI",
            "SCI",
            "BCI",
            "TCI",
            "PQI分项指标|PCI",
            "PQI分项指标|RQI",
            "PQI分项指标|RDI",
            "PQI分项指标|PBI",
            "PQI分项指标|PWI",
            "PQI分项指标|SRI",
            "PQI分项指标|PSSI",
            "路面损坏状况指数|规范PCI计算|规范PCI",
            "路面损坏状况指数|修补后PCI计算|修补后PCI",
        )
        if c in col_name_to_idx
    ]

    for r_idx, row in all_rows_matrix:
        full_row_seen[tuple(row)] += 1

        rname = str(get_val(row, "路段名称") or "").strip()
        rcode = str(get_val(row, "路线编码") or "").strip()
        munit = str(get_val(row, "管养单位") or "").strip()
        sunit = str(get_val(row, "二级单位") or "").strip()
        direction = str(get_val(row, "路线方向") or "").strip()
        lane = str(get_val(row, "车道") or "").strip()
        ptype = str(get_val(row, "路面类型") or "").strip()
        yr_f = _to_float(get_val(row, year_col)) if year_col else None
        yr = int(yr_f) if yr_f is not None else None

        if rname:
            routes_covered.add(rname)
        if rcode:
            route_codes.add(rcode)
        if munit:
            management_units.add(munit)
        if sunit:
            secondary_units.add(sunit)
        if yr is not None:
            years_covered.add(yr)
        if direction:
            directions_covered.add(direction)
        if ptype:
            pavement_types_covered.add(ptype)

        lane_key = lane if lane else "UNSPECIFIED_DIRECTION_LEVEL"
        if "车道" in col_name_to_idx:
            lanes_covered.add(lane_key)
            lane_row_counts[lane_key] += 1
            if table_type == "PQI":
                if _to_float(get_val(row, "PQI")) is not None:
                    lane_pqi_valid_counts[lane_key] += 1
                if _to_float(get_val(row, "PCI")) is not None:
                    lane_pci_valid_counts[lane_key] += 1

        s_st = _to_float(get_val(row, "起点桩号"))
        e_st = _to_float(get_val(row, "终点桩号"))
        length_m = _to_float(get_val(row, "长度（m）"))

        # Spatial/business key check
        if table_type in ("PQI", "MQI", "asphalt_PCI", "cement_PCI"):
            skey = (rname, direction, lane_key, s_st, e_st, yr)
        elif table_type == "structure_info":
            skey = (rname, direction, s_st, e_st, str(get_val(row, "构造物") or "").strip())
        elif table_type == "traffic_volume":
            skey = (rname, direction, str(get_val(row, "收费站间断面") or "").strip(), yr)
        else:
            skey = (rname, rcode)
        spatial_key_seen[skey] += 1
        spatial_key_first_row.setdefault(skey, r_idx)

        # Stake & length checks
        if s_st is not None and e_st is not None:
            if e_st <= s_st:
                row_anomalies.append(
                    {
                        "issue_type": "reverse_or_zero_stake_interval",
                        "locator": format_excel_row_locator(rel_path, sheet_name, r_idx),
                        "detail": f"start_stake={s_st}, end_stake={e_st}",
                    }
                )
            elif length_m is not None and abs((e_st - s_st) - length_m) > 1.0:
                row_anomalies.append(
                    {
                        "issue_type": "segment_length_stake_mismatch",
                        "locator": format_excel_row_locator(rel_path, sheet_name, r_idx),
                        "detail": f"end-start={e_st - s_st}, reported_length={length_m}",
                    }
                )

        # Score range checks [0, 100]
        for sc in score_cols:
            sv = _to_float(get_val(row, sc))
            if sv is not None and (sv < 0.0 or sv > 100.0001):
                c_idx = col_name_to_idx[sc]
                row_anomalies.append(
                    {
                        "issue_type": "indicator_out_of_valid_range_0_100",
                        "locator": format_excel_cell_locator(rel_path, sheet_name, r_idx, c_idx),
                        "field": sc,
                        "value": sv,
                        "route": rname,
                        "direction": direction,
                        "start_stake": s_st,
                        "end_stake": e_st,
                    }
                )

        # Embedded snapshot traffic check in annual evaluation tables
        if "交通量" in col_name_to_idx and table_type in ("PQI", "MQI", "asphalt_PCI", "cement_PCI"):
            emb_v = _to_float(get_val(row, "交通量"))
            if emb_v is not None:
                embedded_traffic_values.add(emb_v)
                if emb_v == 0.0:
                    embedded_traffic_zero_rows += 1

        # Traffic volume specific checks
        if table_type == "traffic_volume":
            nat_vol = _to_float(get_val(row, "交通量（自然数）（辆/日）"))
            if nat_vol is not None and nat_vol > 40000:
                c_idx = col_name_to_idx["交通量（自然数）（辆/日）"]
                row_anomalies.append(
                    {
                        "issue_type": "extreme_natural_traffic_volume",
                        "locator": format_excel_cell_locator(rel_path, sheet_name, r_idx, c_idx),
                        "field": "交通量（自然数）（辆/日）",
                        "value": nat_vol,
                        "route": rname,
                        "year": yr,
                        "direction": direction,
                        "start_stake": s_st,
                        "end_stake": e_st,
                    }
                )

        # Structure layer thickness sum checks
        if table_type == "structure_info":
            surf_t = _to_float(get_val(row, "面层厚度（cm）"))
            layer_cms: list[float] = []
            for lname in ("上面层", "中面层", "下面层"):
                ltxt = str(get_val(row, lname) or "").strip()
                m = re.search(r"(\d+(?:\.\d+)?)\s*cm", ltxt, re.IGNORECASE)
                if m:
                    layer_cms.append(float(m.group(1)))
            if surf_t is not None and layer_cms and abs(sum(layer_cms) - surf_t) > 0.01:
                c_idx = col_name_to_idx["面层厚度（cm）"]
                row_anomalies.append(
                    {
                        "issue_type": "surface_thickness_layer_sum_conflict",
                        "locator": format_excel_cell_locator(rel_path, sheet_name, r_idx, c_idx),
                        "route": rname,
                        "direction": direction,
                        "bridge_or_subgrade": str(get_val(row, "桥隧名称") or ""),
                        "reported_surface_cm": surf_t,
                        "parsed_sublayer_cms": layer_cms,
                    }
                )

        # Maintenance D-column parsing in annual evaluation tables
        if "养护历史" in col_name_to_idx:
            m_raw = get_val(row, "养护历史")
            if m_raw is not None and str(m_raw).strip() != "":
                m_str = str(m_raw).strip()
                maint_annotated_rows += 1
                maint_raw_strings[m_str] += 1
                tokens = [t.strip() for t in re.split(r"[,，;；]+", m_str) if t.strip()]
                for tok in tokens:
                    m_match = re.match(r"^(\d{4})年(.+)$", tok)
                    if m_match:
                        m_yr = int(m_match.group(1))
                        m_measure = m_match.group(2).strip()
                        maint_groups[(rname, rcode, m_yr, m_measure)] += 1
                        if yr is not None and m_yr > yr:
                            maint_backfill_rows.append(
                                {
                                    "row": r_idx,
                                    "locator": format_excel_cell_locator(
                                        rel_path, sheet_name, r_idx, col_name_to_idx["养护历史"]
                                    ),
                                    "route": rname,
                                    "eval_year": yr,
                                    "maint_year": m_yr,
                                    "measure": m_measure,
                                    "raw_text": m_str,
                                }
                            )
                    else:
                        maint_unparsed.append(
                            {
                                "row": r_idx,
                                "locator": format_excel_cell_locator(
                                    rel_path, sheet_name, r_idx, col_name_to_idx["养护历史"]
                                ),
                                "raw_text": m_str,
                                "token": tok,
                            }
                        )

    dup_spatial = {
        str(k): {"count": cnt, "first_row": spatial_key_first_row[k]}
        for k, cnt in spatial_key_seen.items()
        if cnt > 1
    }

    return {
        "dedup_full_rows": len(full_row_seen),
        "exact_full_row_duplicates": len(all_rows_matrix) - len(full_row_seen),
        "dedup_spatial_key_rows": len(spatial_key_seen),
        "spatial_key_extra_rows": len(all_rows_matrix) - len(spatial_key_seen),
        "spatial_key_duplicate_groups_count": len(dup_spatial),
        "spatial_key_duplicate_samples": dict(list(dup_spatial.items())[:5]),
        "routes_covered": sorted(routes_covered),
        "route_codes": sorted(route_codes),
        "management_units": sorted(management_units),
        "secondary_units": sorted(secondary_units),
        "years_covered": sorted(years_covered),
        "directions_covered": sorted(directions_covered),
        "pavement_types_covered": sorted(pavement_types_covered),
        "lanes_covered": sorted(lanes_covered),
        "lane_row_counts": dict(sorted(lane_row_counts.items())),
        "lane_pqi_valid_counts": dict(sorted(lane_pqi_valid_counts.items())),
        "lane_pci_valid_counts": dict(sorted(lane_pci_valid_counts.items())),
        "maint_annotated_rows": maint_annotated_rows,
        "maint_distinct_raw_values": dict(maint_raw_strings),
        "maint_parsed_groups": [
            {"route_name": k[0], "route_code": k[1], "maint_year": k[2], "measure": k[3], "occurrences": cnt}
            for k, cnt in sorted(maint_groups.items())
        ],
        "maint_backfill_count": len(maint_backfill_rows),
        "maint_backfill_samples": maint_backfill_rows[:5],
        "maint_backfill_summary": [
            {"route": k[0], "eval_year": k[1], "maint_year": k[2], "count": cnt}
            for k, cnt in sorted(
                Counter((x["route"], x["eval_year"], x["maint_year"]) for x in maint_backfill_rows).items()
            )
        ],
        "maint_unparsed_tokens": maint_unparsed,
        "embedded_traffic_minmax": (
            [min(embedded_traffic_values), max(embedded_traffic_values)] if embedded_traffic_values else None
        ),
        "embedded_traffic_nonzero_minmax": (
            [
                min(v for v in embedded_traffic_values if v > 0),
                max(v for v in embedded_traffic_values if v > 0),
            ]
            if any(v > 0 for v in embedded_traffic_values)
            else None
        ),
        "embedded_traffic_zero_rows": embedded_traffic_zero_rows,
        "row_anomalies_count": len(row_anomalies),
        "row_anomalies_samples": row_anomalies[:10],
        "all_row_anomalies": row_anomalies,
    }
