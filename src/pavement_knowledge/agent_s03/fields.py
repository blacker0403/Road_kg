"""Validated per-sheet decisions. Only mappings and units can cross sheet boundaries."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
import re

from ..agent_v5.import_fields import INDICATORS, LABELS, normalized
from ..agent_v5.orchestration_v5_5.import_advice import _SCORE_CODES, _allowed

FIELDS = {k: LABELS[k] for k in sorted(INDICATORS | {
    "route_id", "raw_section", "direction_code", "lane_code", "start_m", "end_m",
    "as_of_year", "pavement_type", "iri_m_per_km", "rut_depth_mm", "dr_pct", "raw_batch",
})}
FIELDS.update(raw_section="管理段", survey_date="检测日期", annotation_year="养护标注年份",
              construction_date="施工日期", document_year="资料年份", available_at="资料实际可用时间")
ALIASES = {
    "行别": "direction_code", "面层": "pavement_type",
    "规范pci": "pci_standard_t", "实测pci": "pci_standard_t", "材质": "pavement_type",
    "面层材质": "pavement_type", "管理区段": "raw_section", "管养段": "raw_section",
    "检测日期": "survey_date", "检测时间": "survey_date", "养护标注年": "annotation_year",
    "施工时间": "construction_date", "资料所属年份": "document_year", "资料可用时间": "available_at",
    **{normalized(label): key for key, label in FIELDS.items()},
}
# An identified source dimension is part of the original observation. Only
# genuinely missing dimensions may be assigned from candidate columns.
PROTECTED_FIELDS = {
    "route_id", "raw_section", "direction_code", "lane_code", "start_m", "end_m", "raw_batch",
    "as_of_year", "survey_date", "pavement_type", "annotation_year", "construction_date",
    "document_year", "available_at",
}
ASPHALT_LABELS = {"沥青", "沥青路面", "沥青混凝土", "沥青混凝土路面", "沥青砼", "沥青砼路面", "asphalt", "ac"}
_STATION = re.compile(r"[Kk]?(\d+)\+(\d{1,3}(?:\.\d+)?)")
_KEYS = {"mapping", "stake_unit", "selected", "locked", "year", "exclude_rows", "materials", "resolutions"}


def identity(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def text(value):
    return "" if value is None else str(value).strip()


def _raw(value):
    if isinstance(value, datetime) and value.time() == time.min:
        return value.date().isoformat()
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if value is not None and not isinstance(value, (str, float, int)):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def distance(raw, unit):
    value = text(raw)
    match = _STATION.fullmatch(value)
    if not match and unit not in ("m", "km"):
        return None
    try:
        number = (Decimal(match[1]) * 1000 + Decimal(match[2]) if match
                  else Decimal(value) * (1000 if unit == "km" else 1))
        result = float(number)
        return result if math.isfinite(result) and result >= 0 else None
    except (InvalidOperation, OverflowError):
        return None


def header_unit(column):
    name = normalized(column)
    if name.endswith(("km", "千米", "公里")):
        return "km"
    if name.endswith(("m", "米")):
        return "m"
    return None


def _bindings(sheet, changes):
    if not isinstance(changes, dict):
        raise ValueError("请按原列名提交字段映射。")
    mapping = sheet["mapping"]
    for col, field in changes.items():
        if col not in sheet["columns"] or not isinstance(field, str):
            raise ValueError("请核对原表列名和目标字段。")
        original = sheet["original_mapping"].get(col)
        if original == field:
            mapping[col] = field
            continue
        if original in PROTECTED_FIELDS:
            raise ValueError("不能忽略或替换原表已识别的路段、批次、时间或材质字段。")
        if field:
            kind = sheet["candidates"].get(col)
            manual_score = (field == "pci_standard_t" and kind == "数值"
                            and not any(word in normalized(col) for word in ("分级", "等级", "权重", "系数"))
                            and not any(code in normalized(col) for code in (*_SCORE_CODES, "iri", "rd", "dr")))
            if original or field not in FIELDS or not kind or not (manual_score or field in _allowed(col, kind)):
                raise ValueError("原列语义或类型与目标字段不符。")
            mapping[col] = field
        else:
            mapping.pop(col, None)
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("多列匹配同一字段，请核对原表口径。")


def _apply(sheet, edits):
    for key in ("locked", "selected"):
        if key in edits and type(edits[key]) is not bool:
            raise ValueError("请选择有效的勾选状态。")
    if not sheet["selectable"] and (edits.get("selected") or edits.keys() - {"locked", "selected"}):
        raise ValueError("此表不能作为检测明细。")
    if "mapping" in edits:
        _bindings(sheet, edits["mapping"])
    if "year" in edits and (year := edits["year"]) is not None:
        if (type(year) is not int or not 1900 <= year <= 2099
                or {"as_of_year", "survey_date"} & set(sheet["mapping"].values())):
            raise ValueError("检测年份须为四位整数且不得覆盖原检测期。")
    if "stake_unit" in edits and (unit := edits["stake_unit"]) is not None:
        if unit not in ("m", "km") or any(u and u != unit for u in sheet["units"].values()):
            raise ValueError("桩号单位须为米或公里，且不能与表头冲突。")
    excluded, materials = edits.get("exclude_rows", []), edits.get("materials", {})
    if not isinstance(excluded, list) or not isinstance(materials, dict):
        raise ValueError("请按行提交排除和材质决定。")
    if any(type(n) is not int or n <= sheet["header_rows"] or n > sheet["last_row"] for n in excluded):
        raise ValueError("请核对排除行号。")
    for key, reason in materials.items():
        if (not isinstance(key, str) or not re.fullmatch("[1-9][0-9]{0,8}", key)
                or not sheet["header_rows"] < int(key) <= sheet["last_row"]
                or not isinstance(reason, str) or not reason.strip() or len(reason) > 512):
            raise ValueError("补充沥青材质须注明原表行号和依据。")
    choices = edits.get("resolutions", {})
    if not isinstance(choices, dict) or any(
        not isinstance(item, str) or not re.fullmatch("[a-f0-9]{64}", item)
        for pair in choices.items() for item in pair
    ):
        raise ValueError("请核对采信的事实及来源编号。")
    sheet.update({k: deepcopy(v) for k, v in edits.items() if k != "mapping"})


def apply_edits(sheets: list[dict], sheet_id: str, edits: dict, *, batch: bool = False) -> list[dict]:
    if not isinstance(edits, dict) or edits.keys() - _KEYS or type(batch) is not bool:
        raise ValueError("存在未知或无效的修改选项。")
    result = deepcopy(sheets)
    target = next((s for s in result if s["id"] == sheet_id), None)
    if target is None or (target["locked"] and edits.get("locked") is not False):
        raise ValueError("工作表不存在或已锁定，请先解除锁定。")
    shared = {k: v for k, v in edits.items() if k in {"mapping", "stake_unit"}}
    for sheet in result:
        if sheet is not target and (not batch or not shared or sheet["locked"] or sheet["manual"]
                                    or not sheet["selectable"] or sheet["signature"] != target["signature"]):
            continue
        change = edits if sheet is target else shared
        _apply(sheet, change)
        if change.keys() - {"locked"}:
            sheet["manual"] = True
        for col in change.get("mapping", {}):
            sheet["reasons"][col] = "人工核对"
            sheet["manual_mapping"][col] = change["mapping"][col]
        if "stake_unit" in change:
            sheet["manual_unit"] = True
    return result


def dictionary_for(sheets: list[dict]) -> dict:
    decisions = defaultdict(lambda: defaultdict(set))
    for sheet in sheets:
        signature = sheet["signature"]
        for column, field in sheet["manual_mapping"].items():
            if sheet["original_mapping"].get(column) not in PROTECTED_FIELDS:
                decisions[signature][column].add(field)
        if sheet["manual_unit"]:
            decisions[signature][None].add(sheet["stake_unit"])
    result = {}
    for signature, columns in decisions.items():
        entry = {"mapping": {}}
        conflicts = []
        for column, options in columns.items():
            if len(options) != 1:
                conflicts.append(column if column is not None else "桩号单位")
            elif column is None:
                entry["stake_unit"] = next(iter(options))
            else:
                entry["mapping"][column] = next(iter(options))
        if conflicts:
            entry["conflicts"] = sorted(conflicts)
        result[signature] = entry
    return result
