"""Read-only DOCX reference document structure and table inspector."""

from __future__ import annotations

import hashlib
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import docx

from pavement_knowledge.ingestion.locator import format_docx_cell_locator

WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def inspect_docx_file(
    file_path: Path,
    project_root: Path,
    field_mapping_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Inspect paragraphs, table structures, XML merges, and anomalies in a DOCX reference file."""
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
        "table_type": "cost_and_treatment_reference",
        "paragraphs_non_empty": [],
        "tables": [],
        "anomalies": [],
    }

    try:
        doc = docx.Document(io.BytesIO(raw_bytes))
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            xml_root = ET.fromstring(zf.read("word/document.xml"))
    except Exception as exc:  # pragma: no cover
        result["read_status"] = "error"
        result["error_message"] = f"{type(exc).__name__}: {exc}"
        return result

    # Extract ordered block sequence (paragraphs & tables) from XML so captions align accurately with tables
    body = xml_root.find("w:body", WORD_NS)
    table_captions: dict[int, str] = {}
    last_caption = ""
    t_counter = 0
    if body is not None:
        for child in list(body):
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                txt = "".join(t.text or "" for t in child.findall(".//w:t", WORD_NS)).strip()
                if re.match(r"^表\s*A\.\d+-\d+", txt):
                    last_caption = txt
            elif tag == "tbl":
                table_captions[t_counter] = last_caption
                t_counter += 1

    for p_idx, p in enumerate(doc.paragraphs):
        txt = p.text.strip()
        if txt:
            result["paragraphs_non_empty"].append(
                {
                    "paragraph_index": p_idx,
                    "style": p.style.name if p.style else None,
                    "text": txt,
                }
            )

    docx_cfg_tables = {
        item["table_index"]: item
        for item in field_mapping_cfg.get("docx_tables", {})
        .get("cost_and_treatment_reference", {})
        .get("tables", [])
    }

    xml_tables = xml_root.findall(".//w:tbl", WORD_NS)

    for t_idx, tbl in enumerate(doc.tables):
        caption = table_captions.get(t_idx, "")
        m_code = re.search(r"(A\.\d+-\d+)", caption)
        table_code = m_code.group(1) if m_code else f"TABLE_{t_idx}"
        cfg_entry = docx_cfg_tables.get(t_idx, {})

        # Inspect XML vMerge / gridSpan / PUA characters
        xml_tbl = xml_tables[t_idx] if t_idx < len(xml_tables) else None
        vmerge_continue_rows = 0
        gridspan_cells = 0
        pua_char_cells = 0
        if xml_tbl is not None:
            for tr in xml_tbl.findall("w:tr", WORD_NS):
                tcs = tr.findall("w:tc", WORD_NS)
                all_continue = bool(tcs)
                for tc in tcs:
                    vm = tc.find(".//w:vMerge", WORD_NS)
                    if vm is not None and vm.attrib.get(f"{{{WORD_NS['w']}}}val", "continue") == "continue":
                        pass
                    else:
                        all_continue = False
                    gs = tc.find(".//w:gridSpan", WORD_NS)
                    if gs is not None:
                        gridspan_cells += 1
                if all_continue:
                    vmerge_continue_rows += 1

        rows_matrix: list[list[str]] = []
        for r_i, row in enumerate(tbl.rows):
            r_cells: list[str] = []
            for c_i, cell in enumerate(row.cells):
                raw_txt = cell.text.strip()
                if any(0xE000 <= ord(ch) <= 0xF8FF for ch in raw_txt):
                    pua_char_cells += 1
                r_cells.append(re.sub(r"\s*\n\s*", " / ", raw_txt))
            rows_matrix.append(r_cells)

        physical_rows = len(rows_matrix)
        logical_rows = physical_rows - vmerge_continue_rows
        col_count = len(tbl.columns)

        # Quality checks on DOCX table contents
        for r_i, r_cells in enumerate(rows_matrix):
            for c_i, c_txt in enumerate(r_cells):
                loc = format_docx_cell_locator(rel_path, t_idx, r_i, c_i, table_label=table_code)
                if "元/m1" in c_txt:
                    result["anomalies"].append(
                        {
                            "issue_type": "docx_suspicious_price_unit_m1",
                            "locator": loc,
                            "table_code": table_code,
                            "detail": f"Unit written as '元/m1' in '{c_txt}'; keep raw unit pending review.",
                        }
                    )
                if "%%" in c_txt:
                    result["anomalies"].append(
                        {
                            "issue_type": "docx_double_percent_typo",
                            "locator": loc,
                            "table_code": table_code,
                            "detail": f"Double percent symbol in '{c_txt}'.",
                        }
                    )

        # Check caption traffic level vs first row traffic level (specifically catches A.1-5 conflict)
        if rows_matrix and ("中、轻交通" in caption or "重、特重交通" in caption):
            row0_joined = " ".join(rows_matrix[0])
            if "中、轻交通" in caption and "重、特重" in row0_joined and "中" not in row0_joined:
                result["anomalies"].append(
                    {
                        "issue_type": "docx_caption_vs_header_traffic_conflict",
                        "locator": format_docx_cell_locator(rel_path, t_idx, 0, 2, table_label=table_code),
                        "table_code": table_code,
                        "detail": f"Caption says '{caption}', but Row 0 cells all state '重、特重'. Rules must remain disabled until verified.",
                    }
                )

        # Check thickness row vs feature description thickness discrepancy (e.g., A.1-2 CAP/EST 0.5cm vs '仅1cm')
        if len(rows_matrix) >= 3 and rows_matrix[1] and "厚度" in rows_matrix[1][0]:
            for c_i in range(1, len(rows_matrix[0])):
                measure_name = rows_matrix[0][c_i]
                thick_str = rows_matrix[1][c_i]
                feat_str = rows_matrix[2][c_i]
                if "0.5cm" in thick_str and "仅1cm" in feat_str:
                    result["anomalies"].append(
                        {
                            "issue_type": "docx_thickness_vs_description_conflict",
                            "locator": format_docx_cell_locator(rel_path, t_idx, 2, c_i, table_label=table_code),
                            "table_code": table_code,
                            "detail": f"Measure '{measure_name}' lists thickness '{thick_str}' in R1C{c_i}, but feature text in R2C{c_i} states '仅1cm'.",
                        }
                    )

        if vmerge_continue_rows > 0:
            result["anomalies"].append(
                {
                    "issue_type": "docx_full_row_vertical_merge_duplication",
                    "locator": format_docx_cell_locator(rel_path, t_idx, 1, 0, table_label=table_code),
                    "table_code": table_code,
                    "detail": (
                        f"Table {table_code} has {physical_rows} physical XML rows but {vmerge_continue_rows} rows "
                        f"are full-width w:vMerge continuations ({logical_rows} logical rows including header)."
                    ),
                }
            )

        result["tables"].append(
            {
                "table_index": t_idx,
                "table_code": table_code,
                "caption": caption,
                "orientation": cfg_entry.get("orientation", "unknown"),
                "target_candidates": cfg_entry.get("target_candidates", []),
                "physical_row_count": physical_rows,
                "logical_row_count": logical_rows,
                "vmerge_continuation_rows": vmerge_continue_rows,
                "col_count": col_count,
                "gridspan_cells_count": gridspan_cells,
                "pua_bullet_cells_count": pua_char_cells,
                "header_or_first_col": (
                    rows_matrix[0]
                    if cfg_entry.get("orientation") != "transposed_row_attributes"
                    else [r[0] for r in rows_matrix if r]
                ),
                "sample_locator": format_docx_cell_locator(rel_path, t_idx, 0, 0, table_label=table_code),
                "preview_rows": rows_matrix[:4],
            }
        )

    return result
