"""Read original sheets under the V5.5 upload and worksheet limits."""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import csv
from hashlib import sha256
from itertools import chain, islice
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from ..agent_v5.import_fields import INDICATORS, YEAR, normalized
from ..agent_v5.orchestration_v5_4.privacy import private_payload
from ..agent_v5.orchestration_v5_5 import import_advice, import_checks, sheet_import, sources
from .fields import (
    ALIASES, ASPHALT_LABELS, FIELDS, _STATION, _apply, _raw, distance, header_unit, identity, text,
)

_ROLES = {
    "prediction": ("预测", "模型输出", "重算", "修补后", "折减", "prediction", "recomputed"),
    "cover": ("封面", "目录", "说明"), "summary": ("汇总", "统计表", "合计"),
    "traffic": ("交通", "车流"), "structure": ("结构", "基层"),
    "damage": ("病害", "损坏明细"), "maintenance": ("养护台账", "养护记录", "施工台账"),
    "price": ("造价", "单价", "价格", "费用"),
}


def _role(sheet):
    if any("隐藏" in note for note in sheet["issues"]):
        return "hidden"
    filename = normalized(Path(sheet["name"]).stem)
    if any(word in filename for word in _ROLES["prediction"]):
        return "prediction"
    title = normalized(sheet["sheet_name"] or filename)
    for role, terms in _ROLES.items():
        if any(word in title for word in terms):
            return role
    if set(sheet["mapping"].values()) & INDICATORS:
        return "survey"
    for role, terms in _ROLES.items():
        if any(word in col for col in sheet["columns"] for word in terms):
            return role
    fields = set(sheet["mapping"].values())
    if {"start_m", "end_m"} <= fields and {"as_of_year", "survey_date"} & fields:
        return "candidate"
    return "unknown"


def physical_rows(path, sheet):
    """Yield (physical first line, original cells), skipping only completely blank records."""
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream, strict=True)
            header = True
            while True:
                number = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    return
                if not row or (len(row) == 1 and not row[0].strip()):
                    continue
                if header:
                    header = False
                    continue
                yield number, row
    else:
        with closing(load_workbook(path, read_only=True, keep_links=False)) as book:
            page = book[sheet["sheet_name"]]
            page.reset_dimensions()
            start = sheet["header_rows"] + 1
            rows = islice(page.iter_rows(values_only=True), start - 1, None)
            for number, row in enumerate(rows, start):
                if any(v is not None for v in row):
                    yield number, row


def records(path, sheet):
    columns = sheet["columns"]
    for n, row in physical_rows(path, sheet):
        if len(row) > len(columns) and any(v is not None for v in row[len(columns):]):
            raise ValueError(f"第{n}行字段多于表头，无法核对列位置。")
        yield n, {col: row[i] if i < len(row) else None for i, col in enumerate(columns)}


def project_identity(path, sheet):
    """Apply the V5.5 project check only to retained rows and identity columns."""
    columns = [col for col in sheet["columns"] if normalized(col) in {"项目id", "projectid", "项目标识"}]
    if not columns:
        return None
    excluded = set(sheet["exclude_rows"])
    # All aliases declare the same identity. Append every cell to the canonical
    # column so punctuation variants neither disappear nor overwrite one another.
    values, formulas = [], []
    for number, row in records(path, sheet):
        if number in excluded:
            continue
        for col in columns:
            values.append(row[col])
            if text(row[col]).startswith("="):
                formulas.append((number, "项目ID"))
    return import_checks.check_project_identity({"项目ID": values}, formulas)


def row_unit(sheet, row, col):
    if _STATION.fullmatch(text(row.get(col))):
        return "K+m"
    header = sheet["units"].get(col)
    if "桩号单位" in row:
        declared = import_checks._unit(row["桩号单位"])
        return declared if not header or declared == header else None
    return header or sheet["stake_unit"]


_DISPLAY_FIELDS = INDICATORS | {
    "route_id", "raw_section", "direction_code", "lane_code", "start_m", "end_m", "as_of_year",
    "pavement_type", "survey_date", "rut_depth_mm", "iri_m_per_km", "dr_pct",
}
# Unmapped columns need an exact survey header and a compatible sample type.
# A numeric value or a generic word like “评分” alone cannot establish its purpose.
_STAKE_HEADERS = {"起始里程", "结束里程", "起始桩号", "结束桩号", "检测起点桩号", "检测终点桩号"}
_EXAMPLE_HEADERS = {
    "数值": _STAKE_HEADERS | {"破损评分", "路面破损评分", "损坏状况指数", "破损状况指数"},
    "桩号": _STAKE_HEADERS,
    "年份": {"路况调查年份", "路况评定年份", "路面检测年份", "道路检测年份"},
}


def _example_columns(sheet):
    """Allow only original survey fields and type-checked numeric survey candidates."""
    allowed = {}
    for index, column in enumerate(sheet["columns"], 1):
        kind = sheet["candidates"].get(column)
        if sheet["original_mapping"].get(column) in _DISPLAY_FIELDS:
            allowed[column] = (get_column_letter(index), None)
        elif normalized(column) in _EXAMPLE_HEADERS.get(kind, ()):
            allowed[column] = (get_column_letter(index), kind)
    return allowed


def _profile_row(profiles, examples, surface, number, row):
    asphalt = text(row.get(surface)).casefold() in ASPHALT_LABELS
    for col, value in row.items():
        label = text(value)
        if not label:
            continue
        entry = profiles[col]
        entry["nonempty"] += 1
        if not asphalt or col not in examples or "example" in entry:
            continue
        letter, kind = examples[col]
        if len(str(value)) > 64 or label.startswith("=") or private_payload(label):
            continue
        if kind and import_advice.candidate_type(col, [value]) != kind:
            continue
        entry["example"] = dict(cell=letter + str(number), raw_value=_raw(value))


def _profile(path, sheet):
    fields = {field: col for col, field in sheet["mapping"].items()}
    years = set()
    bounds = [None, None]
    observed_units = set()
    if sheet["selectable"]:
        sheet["profiles"] = {col: {"nonempty": 0} for col in sheet["columns"]}
        examples = _example_columns(sheet)
        surfaces = [c for c, field in sheet["original_mapping"].items() if field == "pavement_type"]
        surface = surfaces[0] if len(surfaces) == 1 else None
    for n, row in records(path, sheet):
        if sheet["selectable"]:
            _profile_row(sheet["profiles"], examples, surface, n, row)
        sheet["rows"] += 1
        sheet["last_row"] = n
        year = text(row.get(fields.get("as_of_year")))
        if not year:
            year = text(row.get(fields.get("survey_date")))[:4]
        if YEAR.fullmatch(year):
            years.add(int(year))
        for i, key in enumerate(("start_m", "end_m")):
            col = fields.get(key)
            unit = row_unit(sheet, row, col)
            if col and text(row.get(col)):
                observed_units.add(unit)
            value = distance(row.get(col), unit)
            if value is not None:
                bounds[i] = value if bounds[i] is None else (max if i else min)(bounds[i], value)
    if None in observed_units:
        sheet["issues"].append("请核对桩号单位，缺失或冲突的行须修正。")
    elif observed_units == {"K+m"}:
        sheet["unit_hint"] = "K+m"
    elif len(observed_units) == 1:
        sheet["stake_unit"] = next(iter(observed_units))
    sheet.update(years=sorted(years), range_m=bounds if None not in bounds else None)


def _recover_header(path, sheet):
    """A one-cell title or first twelve empty rows need not hide a full table."""
    if (path.suffix.lower() != ".xlsx" or sheet["selectable"]
            or any(any(k in note for k in ("重复", "隐藏")) for note in sheet["issues"])):
        return sheet
    with closing(load_workbook(path, read_only=True, keep_links=False)) as book:
        page = book[sheet["sheet_name"]]
        page.reset_dimensions()
        rows = page.iter_rows(values_only=True)
        for number, row in enumerate(islice(rows, 8), 1):
            if sum(bool(text(c)) for c in row) < 2:
                continue
            if not all(isinstance(v, str) and text(v) for v in row):
                break
            nonempty = (r for r in rows if any(v is not None for v in r))
            candidate = sheet_import._preview(path, page.title, chain([row], nonempty))
            if candidate["selectable"]:
                candidate.update(header_rows=number, layout=dict(kind="title", rows=number, columns=list(row)))
                return candidate
            break
    return sheet


def _check_disabled_grid(path, sheet):
    """Malformed headers and hidden tabs must obey the same physical size limits."""
    width = 0
    with closing(load_workbook(path, read_only=True, keep_links=False)) if path.suffix.lower() == ".xlsx" else path.open(
        encoding="utf-8-sig", newline=""
    ) as stream:
        if path.suffix.lower() == ".xlsx":
            page = stream[sheet["sheet_name"]]
            page.reset_dimensions()
            rows = page.iter_rows(values_only=True)
        else:
            rows = csv.reader(stream, strict=True)
        for n, row in enumerate(rows):
            width = max(len(row), width)
            import_checks.check_table_size(n, width)


def _sheet(path, sheet, meta, dictionary):
    sheet = _recover_header(path, sheet)
    sheet.update(meta, id=identity(meta["file_id"], sheet["sheet_name"]), rows=0, last_row=0,
                 manual=False, locked=False, exclude_rows=[], materials={}, resolutions={},
                 manual_mapping={}, manual_unit=False, years=[], range_m=None)
    sheet.setdefault("header_rows", 1)
    sheet.setdefault("candidates", {})
    wide = any("@" in field for field in sheet["mapping"].values())
    mapping = {}
    for col in sheet["columns"]:
        field = ALIASES.get(normalized(col), sheet["mapping"].get(col))
        if field in FIELDS:
            mapping[col] = field
    sheet.update(mapping=mapping, original_mapping=mapping.copy(), year=None)
    sheet["role"] = _role(sheet)
    sheet["signature"] = identity(sheet["columns"], sheet.get("layout"))
    sheet["reasons"] = {col: "本地字段别名" if col in mapping else "待核对或仅供查阅"
                        for col in sheet["columns"]}
    units = {c: header_unit(c) for c, k in mapping.items() if k in {"start_m", "end_m"}}
    sheet["units"] = units
    sheet["stake_unit"] = next(iter(units.values())) if len(set(units.values())) == 1 else None
    if sheet["role"] not in {"survey", "candidate"}:
        sheet["selectable"] = False
        sheet["issues"].append("仅作原资料盘点，不计入检测实测。")
    sheet["selected"] = False
    if wide:
        sheet["issues"].append("含跨年指标宽表，请转为每行一个检测期后重新盘点。")
        sheet["selectable"] = False
    if not sheet["columns"]:
        _check_disabled_grid(path, sheet)
        return sheet
    if path.suffix.lower() == ".csv":
        import_checks.csv_lines(path)
    else:
        import_checks.excel_cells(path, sheet["sheet_name"], layout=sheet.get("layout"))
    if sheet["selectable"] and (entry := dictionary.get(sheet["signature"])):
        if entry.get("conflicts"):
            sheet["issues"].append("项目字典决定冲突，请核对" + "、".join(entry["conflicts"]) + "。")
        proposed = deepcopy(sheet)
        try:
            _apply(proposed, {k: entry[k] for k in ("mapping", "stake_unit") if k in entry})
        except ValueError:
            sheet["issues"].append("项目字典与本表类型或单位不符，请人工核对。")
        else:
            sheet, mapping = proposed, proposed["mapping"]
            for col in entry.get("mapping", {}):
                sheet["reasons"][col] = "项目字典"
    fields = set(mapping.values())
    sheet["selected"] = (sheet["selectable"] and len(fields) == len(mapping)
                         and bool(fields & INDICATORS) and {"route_id", "start_m", "end_m"} <= fields)
    if any(normalized(c) == "pci" for c in mapping):
        sheet["issues"].append("请核对 PCI 口径，修补后和重算值应另列。")
    if not {"as_of_year", "survey_date"} & set(mapping.values()):
        sheet["issues"].append("请确认检测年份，文件名年份仅供参考。")
    _profile(path, sheet)
    return sheet


def inspect_file(path: Path, file_id: str, name: str, dictionary: dict | None = None) -> dict:
    try:
        if (not isinstance(name, str) or path.suffix.lower() != Path(name).suffix.lower()
                or path.stat().st_size > sources.PROJECT_MIB * sources.MIB):
            raise ValueError("请检查文件名称、格式和大小。")
        data = path.read_bytes()
        sources._file(name, data, {".csv", ".xlsx"}, sources.PROJECT_MIB)
        meta = dict(file_id=file_id, name=name, sha256=sha256(data).hexdigest())
        del data
        sheets = sheet_import.inspect_file(path)["sheets"]
        return dict(**meta, sheets=[_sheet(path, s, meta, dictionary or {}) for s in sheets])
    except (OSError, UnicodeError, csv.Error):
        raise ValueError("无法读取文件，请检查格式和 UTF-8 编码。") from None
