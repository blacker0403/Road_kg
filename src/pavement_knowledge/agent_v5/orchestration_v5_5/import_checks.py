"""Check original column identities before a dataframe library can disambiguate them."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
import csv
from pathlib import Path
from unicodedata import normalize

import pandas as pd
from openpyxl import load_workbook

from .. import data_onboarding as onboarding
from .tabular import FIELDS, NAMES, SCORES, _key


class TableSizeError(ValueError):
    """Fixed, non-sensitive messages for table limits independent of upload size."""


def check_table_size(rows, columns):
    if rows > 150_000 or columns > 512 or rows * columns > 4_000_000:
        raise TableSizeError("单表最多 15 万行数据、512 列、400 万个数据单元格。请按年度或管理段拆分。")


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
        width = None
        try:
            while True:
                line = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    break
                if not row or (len(row) == 1 and not row[0].strip()):
                    continue
                if width is None:
                    _check_header(row)
                    width = len(row)
                    check_table_size(0, width)
                else:
                    check_table_size(len(lines) + 1, width)
                    if len(row)>width:
                        raise ValueError(f"CSV 第{line}行字段多于表头，无法核对列位置。")
                    lines.append(line)
        except csv.Error:
            raise ValueError("CSV 引号、分隔符或字段长度异常。") from None
        return lines


def excel_cells(path, sheet, *, header_only=False, layout=None):
    with closing(load_workbook(path, read_only=True, data_only=False, keep_links=False)) as book:
        if not sheet and len(book.sheetnames) != 1:
            raise ValueError("多工作表文件请明确选择一张工作表。")
        if sheet and sheet not in book.sheetnames:
            raise ValueError("请核对工作表名称。")
        page = book[sheet or book.sheetnames[0]]
        # Some exporters hard-code A1 as the dimension of a populated worksheet.
        # Inspect real rows, including cells beyond an understated dimension.
        page.reset_dimensions()
        rows = page.iter_rows()
        header = [cell.value for cell in next(rows, ())]
        if layout:
            for _ in range(layout["rows"]-1):
                next(rows)
            header = layout["columns"]
        width = len(header)
        check_table_size(0, width)
        _check_header(header)
        if header_only:
            return set()
        formulas = set()
        for n, row in enumerate(rows, 2):
            width = max(width, len(row))
            check_table_size(n - 1, width)
            formulas.update((n, str(header[i])) for i, cell in enumerate(row)
                            if cell.data_type == "f" and i < len(header))
        return formulas


def _unit(value):
    return {"千米":"km", "公里":"km", "米":"m", "m":"m", "km":"km"}.get(
        normalize("NFKC", str(value)).strip().casefold())


def unit_hints(raw, mapping, fallback):
    hints, undecided = onboarding._distance_hints(raw, mapping)
    for col in hints:
        if hints[col] == "K+m" and pd.to_numeric(raw[col], errors="coerce").notna().any():
            # _stake parses K+metres per cell. Numeric neighbours still need a
            # scale. Reuse the header-only inference before applying declarations.
            header, unknown = onboarding._distance_hints(raw.iloc[:0], {col: mapping[col]})
            hints[col] = header[col]
            undecided.extend(unknown)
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


def _alias_identity(value, *, numeric):
    """Only physically empty cells can yield to another column. Zero is evidence."""
    if value is None or pd.isna(value) or not str(value).strip():
        return None
    if numeric:
        try:
            number=Decimal(str(value).strip())
            if number.is_finite():
                return number
        except InvalidOperation:
            pass
    return str(value)


class ProjectIdentityError(ValueError):
    """An upload cannot establish a single project context."""


def check_project_identity(raw, formulas):
    """One upload is one project. 项目编号 identifies plan or payment details."""
    columns = []
    for column in raw:
        name = normalize("NFKC", column).casefold()
        name = "".join(name.split()).replace("_", "").replace("-", "")
        if name in {"项目id", "projectid", "项目标识"}:
            columns.append(column)
    if not columns:
        return
    if any(column in columns for _, column in formulas):
        raise ProjectIdentityError("项目标识含公式，请核对并提供原始标识值。")
    identity = None
    missing = False
    for column in columns:
        for value in raw[column]:
            key = _alias_identity(value, numeric=False)
            if key is None:
                missing = True
            elif identity is None:
                identity = key.strip()
            elif key.strip() != identity:
                raise ProjectIdentityError("项目标识不一致，请核对标识列并按项目拆表导入。")
    if missing and identity is not None:
        raise ProjectIdentityError("项目标识部分缺失，请补齐各行及同义列后再导入。")
    return identity


def metric_aliases(raw, mapping, indicator_names, formulas, lines=None):
    """Resolve aliases within this one file/sheet, keeping dated observations separate."""
    groups=defaultdict(list)
    for col in raw:
        field=mapping.get(col,"")
        base,_,year=field.partition("@")
        name=indicator_names.get(base)
        if name is None:
            key=_key(normalize("NFKC",col))
            date=onboarding.YEAR.search(key)
            if date:
                year=date[0]
                key=key.replace(year,"").strip("年")
            name=NAMES.get(key,(None,))[0]
            if name not in (*FIELDS,"原表行号") or (year and name not in SCORES):
                continue
        groups[name,year].append(col)
    for (name,year),cols in groups.items():
        if len(cols)<2:
            continue
        coverage=dict.fromkeys(cols,0)
        for index,values in enumerate(raw[cols].itertuples(index=False,name=None),2):
            distinct=set()
            for col,value in zip(cols,values):
                key=_alias_identity(value,numeric=name!="原表行号")
                if key is None and (index,col) in formulas:
                    key="公式结果不可用"
                if key is not None:
                    distinct.add(key)
                    coverage[col]+=1
            line=lines[index-2] if lines is not None else index
            if len(distinct)>1:
                raise ValueError(f"文件第{line}行的{name}{year}别名列值冲突，请核对原列及口径。")
            if name in SCORES and any(isinstance(k,Decimal) and not 0<=k<=100 for k in distinct):
                raise ValueError(f"文件第{line}行的{name}别名列指标值不在有效范围内。")
        # Prefer the most complete spelling for the existing single-column importer.
        cols.sort(key=lambda col:-coverage[col])
    return groups
