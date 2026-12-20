"""Check original column identities before a dataframe library can disambiguate them."""
from __future__ import annotations

from contextlib import closing
import csv
from pathlib import Path
from unicodedata import normalize

from openpyxl import load_workbook

from .. import data_onboarding as onboarding


def _check_header(values):
    seen = set()
    for value in values:
        if value is None or not str(value).strip():
            continue
        key = normalize("NFKC", str(value)).strip().casefold()
        if key in seen:
            raise ValueError("表头重复，请先为同名列指定不同名称及口径。")
        seen.add(key)


def csv_lines(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        lines = []
        header = False
        try:
            while True:
                line = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    break
                if not row or (len(row) == 1 and not row[0].strip()):
                    continue
                if not header:
                    _check_header(row)
                    header = True
                else:
                    lines.append(line)
        except csv.Error:
            raise ValueError("CSV 引号、分隔符或字段长度异常。") from None
        return lines


def excel_cells(path, sheet, *, header_only=False):
    with closing(load_workbook(path, read_only=True, data_only=False, keep_links=False)) as book:
        if not sheet and len(book.sheetnames) != 1:
            raise ValueError("多工作表文件请明确选择一张工作表。")
        if sheet and sheet not in book.sheetnames:
            raise ValueError("请核对工作表名称。")
        page = book[sheet or book.sheetnames[0]]
        if ((page.max_column or 0) > 512 or (page.max_row or 0) > 150001
                or (page.max_column or 0) * (page.max_row or 0) > 4000512):
            raise ValueError("工作表过大，请按年度或管理段拆分。")
        rows = page.iter_rows()
        header = [cell.value for cell in next(rows, ())]
        _check_header(header)
        if header_only:
            return set()
        return {(n, str(header[i])) for n, row in enumerate(rows, 2)
                for i, cell in enumerate(row) if cell.data_type == "f" and i < len(header)}


def _unit(value):
    return {"千米":"km", "公里":"km", "米":"m", "m":"m", "km":"km"}.get(
        normalize("NFKC", str(value)).strip().casefold())


def unit_hints(raw, mapping, fallback):
    hints, undecided = onboarding._distance_hints(raw, mapping)
    for col in hints:
        sibling = "长度单位" if mapping[col] == "segment_length_m" else "桩号单位"
        declared = set()
        if sibling in raw:
            declared = {_unit(v) for v in raw.loc[raw[col].notna(), sibling]}
        if None in declared or len(declared) > 1:
            raise ValueError("单位列缺值、不一致或不受支持，请统一为米或公里。")
        if col in undecided:
            hints[col] = next(iter(declared), fallback)
        elif declared and hints[col] not in declared and hints[col] != "K+m":
            raise ValueError("列名与表内长度单位冲突。")
    return hints
