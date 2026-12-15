"""Deterministic source locator formatting and read-only cell sampling."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import docx
import openpyxl
from openpyxl.utils import column_index_from_string, get_column_letter


@dataclass(frozen=True)
class ExcelCellSample:
    locator: str
    relative_path: str
    sheet_name: str
    row: int
    col: int
    col_letter: str
    value: Any
    formula: str | None


@dataclass(frozen=True)
class DocxCellSample:
    locator: str
    relative_path: str
    table_index: int
    row: int
    col: int
    text: str


def col_idx_to_letter(col_idx: int) -> str:
    return get_column_letter(col_idx)


def col_letter_to_idx(col_letter: str) -> int:
    return column_index_from_string(col_letter)


def format_excel_cell_locator(
    relative_path: str,
    sheet_name: str,
    row: int,
    col: int | str,
) -> str:
    col_letter = col if isinstance(col, str) else get_column_letter(col)
    norm_path = relative_path.replace("\\", "/")
    return f"{norm_path}#sheet={sheet_name}!{col_letter}{row}"


def format_excel_row_locator(
    relative_path: str,
    sheet_name: str,
    row: int,
) -> str:
    norm_path = relative_path.replace("\\", "/")
    return f"{norm_path}#sheet={sheet_name}!R{row}"


def format_docx_cell_locator(
    relative_path: str,
    table_index: int,
    row: int,
    col: int,
    table_label: str | None = None,
) -> str:
    norm_path = relative_path.replace("\\", "/")
    label_part = f"&label={table_label}" if table_label else ""
    return f"{norm_path}#table={table_index}{label_part}!R{row}C{col}"


def parse_excel_cell_locator(locator: str) -> tuple[str, str, str, int]:
    """Parse `<rel_path>#sheet=<sheet_name>!<COL><ROW>` into components."""
    if "#sheet=" not in locator or "!" not in locator:
        raise ValueError(f"Invalid Excel cell locator: {locator}")
    rel_path, frag = locator.split("#sheet=", 1)
    sheet_name, cell_ref = frag.rsplit("!", 1)
    m = re.fullmatch(r"([A-Za-z]+)(\d+)", cell_ref.strip())
    if not m:
        raise ValueError(f"Invalid Excel cell reference '{cell_ref}' in locator: {locator}")
    return rel_path, sheet_name, m.group(1).upper(), int(m.group(2))


def parse_docx_cell_locator(locator: str) -> tuple[str, int, int, int]:
    """Parse `<rel_path>#table=<idx>[&label=...]!R<row>C<col>` into components."""
    if "#table=" not in locator or "!" not in locator:
        raise ValueError(f"Invalid DOCX cell locator: {locator}")
    rel_path, frag = locator.split("#", 1)
    meta_part, rc_part = frag.rsplit("!", 1)
    params = parse_qs(meta_part, keep_blank_values=True)
    if "table" not in params:
        raise ValueError(f"Missing table index in DOCX locator: {locator}")
    table_idx = int(params["table"][0])
    m = re.fullmatch(r"R(\d+)C(\d+)", rc_part.strip())
    if not m:
        raise ValueError(f"Invalid DOCX R/C coordinates '{rc_part}' in locator: {locator}")
    return rel_path, table_idx, int(m.group(1)), int(m.group(2))


def fetch_excel_cell(project_root: Path, locator: str) -> ExcelCellSample:
    """Read a single cell from an Excel file strictly via in-memory BytesIO (read-only)."""
    rel_path, sheet_name, col_letter, row = parse_excel_cell_locator(locator)
    full_path = (project_root / rel_path).resolve()
    raw_bytes = full_path.read_bytes()
    col_idx = column_index_from_string(col_letter)

    wb_val = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=False)
    wb_frm = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=False, read_only=False)
    try:
        if sheet_name not in wb_val.sheetnames:
            raise KeyError(f"Worksheet '{sheet_name}' not found in {rel_path}")
        val = wb_val[sheet_name].cell(row, col_idx).value
        raw_f = wb_frm[sheet_name].cell(row, col_idx).value
        formula = raw_f if isinstance(raw_f, str) and raw_f.startswith("=") else None
    finally:
        wb_val.close()
        wb_frm.close()

    return ExcelCellSample(
        locator=locator,
        relative_path=rel_path,
        sheet_name=sheet_name,
        row=row,
        col=col_idx,
        col_letter=col_letter,
        value=val,
        formula=formula,
    )


def fetch_docx_table_cell(project_root: Path, locator: str) -> DocxCellSample:
    """Read a single table cell from a DOCX file strictly via in-memory BytesIO (read-only)."""
    rel_path, table_idx, row_idx, col_idx = parse_docx_cell_locator(locator)
    full_path = (project_root / rel_path).resolve()
    raw_bytes = full_path.read_bytes()
    document = docx.Document(io.BytesIO(raw_bytes))
    if table_idx < 0 or table_idx >= len(document.tables):
        raise IndexError(f"Table index {table_idx} out of range in {rel_path}")
    tbl = document.tables[table_idx]
    cell_text = tbl.rows[row_idx].cells[col_idx].text.strip()
    return DocxCellSample(
        locator=locator,
        relative_path=rel_path,
        table_index=table_idx,
        row=row_idx,
        col=col_idx,
        text=cell_text,
    )
