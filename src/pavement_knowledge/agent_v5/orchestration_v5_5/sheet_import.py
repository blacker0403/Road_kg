"""Bounded header previews and independently validated V5.5 sheet selections."""
from __future__ import annotations

from contextlib import closing
import csv
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from unicodedata import normalize

from openpyxl import load_workbook
import pandas as pd

from .. import data_onboarding as onboarding
from ..import_fields import INDICATORS, LABELS, YEAR, label, normalized
from .import_advice import candidate_type
from .import_checks import (
    ProjectIdentityError, TableSizeError, _check_header, check_project_identity,
    check_table_size, csv_lines, excel_cells, metric_aliases, unit_hints,
)
from .sources import _EXTRA, _INDICATOR_NAMES, _NAMES, _SCORE_FIELDS
from .survey_headers import LAYOUT, apply_layout, prepare_rows
from .tabular import NAMES, SCORES, _key
from .tabular_comparisons import COMMON_BASIS

_SAMPLE = 12
_VERSION = "sheet_mapping_v1"
READ_NAMES = {
    **LABELS, **_NAMES, "iri_m_per_km": "IRI原列", "rut_depth_mm": "RD原列",
    "natural_traffic_veh_per_day": "交通量", "heavy_vehicle_veh_per_day": "重车交通量",
    "traffic_year": "交通量年份", "service_age_years": "服役年限", "maintenance_records": "养护记录",
    "dr_pct": "DR（%）",
    "raw_transverse": "横缝原列", "raw_longitudinal": "纵缝原列", "raw_pothole": "坑槽原列",
    **{score.lower() + "_grade": "原表" + score + "等级" for score in SCORES},
}
_BY_NAME = {name: field for field, name in _NAMES.items()}
_STABLE = {"行号", "原表行号", "文件物理行号", "年份", "单元编号", "路线", "路线名称", "方向",
           "车道", "起点m", "终点m", "长度m", "地区", "管理段", "路面", "技术等级", "构造物",
           "knowledge_kind", "_formula_missing", *SCORES}
_PROTECTED = {"knowledgekind", "项目id", "projectid", "项目标识", "桩号单位", "长度单位"}
_CONTEXT = {"knowledgekind": "knowledge_kind", "路段名称": "路段名称", "二级单位": "二级单位",
            "结构层类型": "结构层类型", "评定等级": "评定等级", "pci修补": "PCI（修补）",
            "修补pci": "PCI（修补）", "pci修补折减": "PCI（修补）", "修补后pci": "PCI（修补）",
            "修补后pci等级":"修补后PCI等级", "dr修补":"DR（修补）"}


class SheetImportError(ValueError):
    """A fixed diagnostic safe to show alongside a worksheet selector."""


def _basis(column):
    key = _key(normalize("NFKC", column))
    date = YEAR.search(key)
    if date:
        key = key.replace(date[0], "").strip("年_-")
    name = NAMES.get(key, (key,))[0]
    if (name in COMMON_BASIS or name in ("桩号单位", "长度单位")
            or (key in NAMES and name.endswith(("单位", "口径", "检测方法", "评分版本")))):
        return name, date[0] if date else ""
    return None


def _suggest(raw):
    # Use the same sample when confirming, including the legacy traffic-class disambiguation.
    mapping = onboarding._proposal(raw.head(_SAMPLE))[0]
    for col in raw:
        key = _key(normalize("NFKC", col))
        date = YEAR.search(key)
        if date:
            key = key.replace(date[0], "").strip("年_-")
        name = NAMES.get(key, (None,))[0]
        field = _EXTRA.get(col) or _BY_NAME.get(name)
        if field:
            mapping.setdefault(col, field + ("@" + date[0] if date and field in INDICATORS else ""))
    if "raw_section" not in mapping.values():
        section = next((c for c in raw if normalized(c) == "路段名称"), None)
        if section:
            mapping[section] = "raw_section"
    return mapping


def _location(fields):
    return "route_id" in fields and ("segment_id" in fields or {"start_m", "end_m"} <= fields)


def _disabled(sheet, issue):
    return dict(sheet_name=sheet, columns=[], mapping={}, year=None, year_from_data=False,
                stake_unit=None, issues=[issue], selectable=False, recommended=False)


def _preview(path, sheet, rows):
    header = list(next(rows, ()))
    while header and header[-1] is None:
        header.pop()
    check_table_size(0, len(header))
    if len(header) < 2:
        return _disabled(sheet, "没有可匹配的数据表头。")
    if any(not isinstance(c, str) or not c.strip() or c.startswith("=") for c in header):
        return _disabled(sheet, "首行含空列名、公式或非文字表头，请整理后重试。")
    try:
        _check_header(header)
    except ValueError:
        return _disabled(sheet, "表头重复，请为同名列指定不同名称及口径。")
    sample = list(islice(rows, _SAMPLE))
    if not any(any(v is not None and str(v).strip() for v in row) for row in sample):
        return _disabled(sheet, "未找到检测记录。")
    if any(any(v is not None for v in row[len(header):]) for row in sample):
        return _disabled(sheet, "数据列多于表头，请核对列位置。")
    raw = pd.DataFrame([list(r[:len(header)]) + [None] * (len(header) - len(r)) for r in sample],
                       columns=header, dtype=object)
    mapping = _suggest(raw)
    fields = set(mapping.values())
    dated = any("@" in field for field in fields)
    from_data = dated or "as_of_year" in fields
    year = None if from_data else onboarding._sheet_year(sheet) or onboarding._sheet_year(path.stem)
    issues = []
    measurement = any(v.partition("@")[0] in INDICATORS | {"dr_pct","iri_m_per_km","rut_depth_mm","distress_items"}
                      for v in fields)
    if not measurement:
        issues.append("未识别到检测指标。基础资料不作为检测记录，请核对用途和字段后再勾选。")
    if not _location(fields):
        issues.append("请匹配路线编码，以及单元编号或起终点桩号。")
    if not from_data and not year:
        issues.append("请填写检测年份或匹配年份列。")
    if dated and "as_of_year" in fields:
        issues.append("检测年份列和含年份的指标列并存，请先统一原表格式。")
    if len(mapping) != len(fields):
        issues.append("多列匹配同一字段，请核对同义列及口径。")
    if any(v.partition("@")[0] == "pci_standard_t" for v in fields):
        issues.append("请确认 PCI 为标准值，修补折减值应另列。")
    stake = None
    try:
        hints = unit_hints(raw, mapping, None)
        units = {v for col, v in hints.items() if mapping[col] != "segment_length_m"}
        if units == {"K+m"}:
            stake = "m"
        elif len(units) == 1 and "K+m" not in units:
            stake = next(iter(units))
        elif not units:
            stake = next(iter(hints.values()), "m")
        if None in hints.values():
            issues.append("请确认未标单位的桩号或长度按米还是公里读取。")
    except ValueError:
        issues.append("请核对表头与单位列是否一致。")
    candidates = {col: kind for col in header if col not in mapping and normalized(col) not in _PROTECTED
                  and normalized(col) not in _CONTEXT and not _basis(col) and _key(col) not in NAMES
                  and (kind := candidate_type(col, raw[col]))}
    return dict(sheet_name=sheet, columns=header, mapping=mapping, candidates=candidates,
                year=year, year_from_data=from_data,
                stake_unit=stake, issues=issues, selectable=True,
                recommended=measurement and _location(fields) and not (dated and "as_of_year" in fields))


def _csv_rows(stream):
    for row in csv.reader(stream, strict=True):
        if row and (len(row) != 1 or row[0].strip()):
            yield [v or None for v in row]


def _excel_preview(path, page):
    if page.sheet_state != "visible":
        return _disabled(page.title, "隐藏工作表不参与导入。")
    try:
        page.reset_dimensions()
        layout, rows = prepare_rows(page.iter_rows(values_only=True))
        result = _preview(path, page.title, rows)
        if layout and result["selectable"]:
            result["layout"] = layout
            result["header_rows"] = layout["rows"]
            note = ("MQI 分值和等级分列，按原表方向粒度核查。" if layout["kind"]=="directional"
                    else "标准 PCI、修补后 PCI 和计算权重分开读取。")
            result["issues"].insert(0, f"已识别 {layout['rows']} 行表头。"+note)
        return result
    except TableSizeError as exc:
        return _disabled(page.title, str(exc))


def inspect_file(path: Path) -> dict:
    """Return column headings and suggestions only. Never emit sample cells or parser errors."""
    try:
        path = onboarding._input_path(path)
        if path.suffix.lower() == ".xlsx":
            with closing(load_workbook(path, read_only=True, keep_links=False)) as book:
                sheets = [_excel_preview(path, page) for page in book.worksheets]
        elif path.suffix.lower() == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as stream:
                sheets = [_preview(path, None, _csv_rows(stream))]
        else:
            raise SheetImportError("仅支持 XLSX 和 UTF-8 CSV 文件。")
        options = {opt["key"]: opt["label"] for opt in onboarding.field_options()}
        years = {f.partition("@")[2] for item in sheets for f in item["mapping"].values() if "@" in f}
        for year in sorted(years):
            for field in sorted(INDICATORS):
                target = field + "@" + year
                options[target] = label(target)
        return dict(sheets=sheets, fields=[dict(value=k, label=v) for k, v in options.items()])
    except (SheetImportError, TableSizeError):
        raise
    except Exception:
        raise SheetImportError("无法预览，请检查文件格式、编码和表头。") from None


def _bindings(raw, suggested, changes, formulas, lines):
    # Validate the immutable original first. Deselecting a column must never mask a conflict.
    try:
        original = metric_aliases(raw, suggested, _INDICATOR_NAMES, formulas, lines)
    except ValueError:
        raise SheetImportError("原表同义列值冲突或指标越界，请核对原值和口径。") from None
    if not changes:
        return original, set()
    excluded = set(changes)
    # The original validation already ranked all aliases by coverage. Filtering
    # those small lists avoids copying millions of cells for one manual edit.
    for key in list(original):
        original[key] = [col for col in original[key] if col not in excluded]
        if not original[key]:
            del original[key]
    return original, excluded


def read_bindings(frame, mapping, overrides, formulas, lines):
    """Keep legacy alias resolution unchanged. Edited columns use the registered mapping only."""
    if _VERSION not in overrides:
        return metric_aliases(frame, onboarding._proposal(frame)[0], _INDICATOR_NAMES, formulas, lines), set()
    groups, excluded = _bindings(frame, _suggest(frame), overrides[_VERSION], formulas, lines)
    for col in excluded:
        field, _, year = mapping.get(col, "").partition("@")
        if field in INDICATORS:
            groups[_INDICATOR_NAMES[field], year].append(col)
    return groups, excluded


def finalize_record(record, original, overrides, latest, year):
    """A wide table's undated business facts belong only to its latest observation."""
    if _VERSION not in overrides:
        return
    if latest and str(year) != latest:
        for key in tuple(record):
            if key not in _STABLE and not _basis(key):
                del record[key]
    for col, key, date in overrides.get("sheet_context_v1", ()):
        if date and date != str(year):
            continue
        if latest and str(year) != latest and key in ("评定等级", "PCI（修补）") and not date:
            continue
        record[key] = original[col]


def _context(raw, mapping, edits, formulas):
    context = {}
    formula_cols = {col for _, col in formulas}
    for col in raw:
        key = _CONTEXT.get(normalized(col))
        basis = _basis(col)
        if col in edits or not (key or basis):
            continue
        if key == "路段名称" and mapping.get(col) == "raw_section":
            continue
        field, date = (key, "") if key else basis
        if col in formula_cols and (field == "knowledge_kind" or basis):
            raise SheetImportError("预测标记或检测口径含公式，请提供原始标记。")
        if any(field == other and (not date or not when or date == when) for other, when in context):
            raise SheetImportError("存在重复或混用年份的口径或来源标记，请核对原表。")
        context[field, date] = col
    return [[col, field, date] for (field, date), col in context.items()]


def _resolve(raw, changes, formulas, lines):
    suggested = _suggest(raw)
    if not isinstance(changes, dict) or changes.keys() - set(raw):
        raise SheetImportError("所选列不在原表中，请重新匹配。")
    allowed = {opt["key"] for opt in onboarding.field_options()}
    edits = {}
    for col, target in changes.items():
        source = suggested.get(col, "")
        if not isinstance(target, str):
            raise SheetImportError("请选择有效的目标字段。")
        if source == target and source:
            continue
        if normalized(col) in _PROTECTED or _basis(col):
            raise SheetImportError("项目标识、预测标记、单位和口径列须保留。")
        if "pci" in normalized(col) and "修补" in col and target:
            raise SheetImportError("修补 PCI 须单独保留，不可匹配为标准指标。")
        base, _, year = source.partition("@")
        field, sep, new_year = target.partition("@")
        if base == "as_of_year" or (year and (field not in INDICATORS or new_year not in ("", year))):
            raise SheetImportError("不能忽略或覆盖原表检测年份。")
        if target and (field not in allowed or (sep and (not year or new_year != year))):
            raise SheetImportError("请核对目标字段和原始指标年份。")
        edits[col] = field + ("@" + year if year else "")
    groups, _ = _bindings(raw, suggested, edits, formulas, lines)
    mapping = {c: f for c, f in suggested.items() if c not in edits}
    for (name, year), cols in groups.items():
        if name in _SCORE_FIELDS:
            for col in cols:
                mapping.pop(col, None)
            mapping[cols[0]] = _SCORE_FIELDS[name] + ("@" + year if year else "")
    mapping.update({col: target for col, target in edits.items() if target})
    fields = set(mapping.values())
    if len(fields) != len(mapping):
        raise SheetImportError("多列匹配同一字段，请只保留一列。")
    if not _location(fields):
        raise SheetImportError("请匹配路线编码，以及单元编号或起终点桩号。")
    dated = {name.partition("@")[0] for name in fields if "@" in name}
    if dated and ("as_of_year" in fields or dated & fields):
        raise SheetImportError("宽表不可混用年份列或同一指标的无年份列。")
    return mapping, edits, bool(dated or "as_of_year" in fields)


@dataclass(frozen=True)
class CheckedSheet:
    mapping: dict
    overrides: dict
    identity: str | None
    frame: pd.DataFrame
    formulas: set
    lines: list | None


def prepare_sheet(path: Path, *, sheet_name: str | None, stake_unit: str, year: int | None,
                  mapping: dict[str, str]) -> tuple[dict, dict, str | None]:
    checked = check_sheet(path, sheet_name=sheet_name, stake_unit=stake_unit, year=year, mapping=mapping)
    return checked.mapping, checked.overrides, checked.identity


def check_sheet(path: Path, *, sheet_name: str | None, stake_unit: str, year: int | None,
                mapping: dict[str, str]) -> CheckedSheet:
    """Reopen the selected sheet and confirm changes against its own original headers."""
    if stake_unit not in ("m", "km"):
        raise SheetImportError("请选择米或公里。")
    if year is not None and (type(year) is not int or not YEAR.fullmatch(str(year))):
        raise SheetImportError("请填写 1900 至 2099 之间的四位检测年份。")
    try:
        path = onboarding._input_path(path)
        formulas, lines = set(), None
        if path.suffix.lower() == ".xlsx":
            with closing(load_workbook(path, read_only=True, keep_links=False)) as book:
                if sheet_name is None and len(book.worksheets) == 1:
                    sheet_name = book.worksheets[0].title
                if sheet_name not in {page.title for page in book.worksheets}:
                    raise SheetImportError("请选择文件中的工作表。")
                preview = _excel_preview(path, book[sheet_name])
            if not preview["selectable"]:
                raise SheetImportError(preview["issues"][0])
            formulas = excel_cells(path, sheet_name, layout=preview.get("layout"))
        elif path.suffix.lower() == ".csv" and sheet_name is None:
            preview = inspect_file(path)["sheets"][0]
            if not preview["selectable"]:
                raise SheetImportError(preview["issues"][0])
            lines = csv_lines(path)
            check_table_size(len(lines), len(preview["columns"]))
        else:
            raise SheetImportError("请核对文件类型和工作表名称。")
        raw, sheet, _ = onboarding._read(path, sheet_name)
        if layout := preview.get("layout"):
            try:
                raw = apply_layout(raw, layout)
            except ValueError as exc:
                raise SheetImportError(str(exc)) from None
        check_table_size(*raw.shape)
        if list(raw) != preview["columns"] or (lines is not None and len(raw) != len(lines)):
            raise SheetImportError("无法核对原表列名或文件物理行号。")
        identity = check_project_identity(raw, formulas)
        final, edits, from_data = _resolve(raw, mapping, formulas, lines)
        if from_data and year is not None:
            raise SheetImportError("已有检测年份列或宽表年份，不能用整表年份覆盖。")
        try:
            hints = unit_hints(raw, final, stake_unit)
        except ValueError:
            raise SheetImportError("单位列缺失、单位不一致或与表头冲突，请核对。") from None
        opts = dict(stake_unit=stake_unit, unit_hints=hints, sheet_mapping_v1=edits,
                    sheet_context_v1=_context(raw, final, edits, formulas))
        if sheet:
            opts["sheet_name"] = sheet
        if layout:
            opts[LAYOUT] = layout
        if not from_data:
            opts["as_of_year"] = year or preview["year"]
            if not opts["as_of_year"]:
                raise SheetImportError("请为整张表填写检测年份或匹配年份列。")
        return CheckedSheet(final, opts, identity, raw, formulas, lines)
    except ProjectIdentityError as exc:
        raise SheetImportError(str(exc)) from None
    except (SheetImportError, TableSizeError):
        raise
    except Exception:
        raise SheetImportError("无法核对所选表格，请检查编码、表头与数据行。") from None
