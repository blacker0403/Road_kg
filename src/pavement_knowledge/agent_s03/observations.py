"""Convert one physical row at a time. Keep source cells separate from human decisions."""
from __future__ import annotations

from datetime import date, datetime, time
import math

from openpyxl.utils import get_column_letter

from ..agent_v5.import_fields import INDICATORS, YEAR, normalized
from .fields import distance, identity, text
from .inventory import _ROLES, records, row_unit

_TIMES = ("survey_date", "annotation_year", "construction_date", "document_year", "available_at")
_METRICS = INDICATORS | {"rut_depth_mm", "iri_m_per_km", "dr_pct"}
_STATES = {"": "blank", "空白": "blank", "未检": "not_tested", "未测": "not_tested",
           "未检测": "not_tested", "未提供": "not_provided", "冲突": "conflict"}
_MESSAGES = {
    "blank": "PCI 留空。", "not_tested": "PCI 未检测。", "not_provided": "PCI 未提供。",
    "formula": "公式没有可核准的实测原值。", "invalid": "指标原值无效，请核对原格。",
    "conflict": "原表标记冲突，请核对原值。", "excluded": "已按人工决定排除。",
    "non_asphalt": "非沥青材质已排除。", "unknown": "材质待核，请提供沥青材质依据。",
    "project_identity": "项目标识待核。",
    "basis": "非实测或指标口径待核，不作为标准 PCI。",
    "location": "请核对路线、起终桩、方向和桩号单位。", "period": "请核对检测日期与检测年份。",
    "mapping": "请核对字段映射，不能将多列绑定到同一字段。",
}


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


def _metric(value, key):
    raw = text(value)
    if raw in _STATES:
        return _STATES[raw], None
    if raw.startswith("="):
        return "formula", None
    try:
        number = float(raw)
    except ValueError:
        return "invalid", None
    if not math.isfinite(number) or number < 0 or (key in INDICATORS | {"dr_pct"} and number > 100):
        return "invalid", None
    return "observed", number


def _period(values, fallback):
    year = text(values.get("as_of_year", fallback))
    stamp = text(values.get("survey_date"))
    if stamp:
        try:
            survey = datetime.fromisoformat(stamp.replace("/", "-"))
        except ValueError:
            return None
        if year and year != str(survey.year):
            return None
        year, stamp = str(survey.year), _raw(survey)
    return (int(year), stamp or None) if YEAR.fullmatch(year) else None


def _material(raw, evidence):
    label = text(raw).casefold()
    if label in {"", "未知", "待核", "不明", "未提供", "未检测", "-", "--", "—"}:
        return None if evidence else "unknown"
    if evidence:
        raise ValueError("只能对缺失或未知的材质补充沥青依据。")
    if any(k in label for k in ("水泥", "非沥青", "混合材质", "砂石", "砖石", "非铺装", "cement")):
        return "non_asphalt"
    if label in {"沥青", "沥青路面", "沥青混凝土", "沥青混凝土路面", "沥青砼", "沥青砼路面", "asphalt", "ac"}:
        return None
    return "unknown"


def _basis(row):
    for col, value in row.items():
        name = normalized(col)
        if name in {"记录状态", "检测状态", "pci状态", "knowledgekind", "数据性质", "记录类型", "数据类型", "数据来源类型"}:
            if text(value).casefold() not in {"", "observed", "measurement", "正常", "已检测", "实测", "原始实测", "实测值"}:
                return False
        if name in {"评分版本", "pci评分版本"} and (
            text(value).startswith("=") or any(token in normalized(text(value)) for token in _ROLES["prediction"])
        ):
            return False
        if name in {"口径", "pci口径", "指标口径", "评分口径", "pci类型"}:
            if normalized(text(value)) not in {"标准", "原始", "标准pci", "规范", "规范pci", "实测", "标准值"}:
                return False
    return True


def issue(code, source, **extra):
    return dict(code=code, message=_MESSAGES[code], sheet_id=source["sheet_id"],
                row=source["row"], sources=[source], **extra)


def _source(sheet, n, row, columns, field):
    col = columns.get(field)
    letter = get_column_letter(sheet["columns"].index(col) + 1) if col else None
    cell = f"{letter}{n}" if letter else None
    return dict(id=identity(sheet["sha256"], sheet["sheet_name"], n, letter), file_id=sheet["file_id"],
                file=sheet["name"], sha256=sheet["sha256"], sheet_id=sheet["id"],
                sheet=sheet["sheet_name"] or "CSV", row=n, column=letter, cell=cell, header=col,
                field=field, raw_value=_raw(row.get(col)), unit="分" if field in INDICATORS else None,
                transform="s03-observation-v1")


def _observation(sheet, n, row, columns, excluded):
    raw = {field: _raw(row[col]) for field, col in columns.items()}
    field = next((k for k in ("pci_standard_t", *sorted(_METRICS)) if k in columns), None)
    source = _source(sheet, n, row, columns, field)
    evidence = sheet["materials"].get(str(n))
    material = _material(raw.get("pavement_type"), evidence)
    if material == "non_asphalt":
        source["raw_value"] = None
    if n in excluded:
        return None, issue("excluded", source)
    if material:
        return None, issue(material, source)
    if sheet.get("identity_issue"):
        problem = issue("project_identity", source)
        problem["message"] = sheet["identity_issue"]
        return None, problem
    if not field or len(columns) != len(sheet["mapping"]):
        return None, issue("mapping", source)
    for col, status in row.items():
        if normalized(col) in {"记录状态", "检测状态", "pci状态"} and text(status) in _STATES and text(status):
            return None, issue(_STATES[text(status)], source)
    if not _basis(row):
        return None, issue("basis", source)
    period = _period(raw, sheet["year"])
    if not period:
        return None, issue("period", source)
    year, survey_date = period
    positions, bounds = {}, {}
    for key in ("start_m", "end_m"):
        col = columns.get(key)
        value = raw.get(key)
        unit = row_unit(sheet, row, col)
        bounds[key] = distance(value, unit)
        if col:
            positions[key] = dict(cell=get_column_letter(sheet["columns"].index(col) + 1) + str(n),
                                  raw_value=value, unit=unit)
    keys = {k: text(raw.get(k)) for k in ("route_id", "raw_section", "direction_code", "lane_code", "raw_batch")}
    if (keys["route_id"] in {"", "总计", "合计", "小计", "汇总", "平均值"}
            or any(v.startswith("=") for v in keys.values())
            or None in bounds.values() or bounds["end_m"] <= bounds["start_m"]):
        return None, issue("location", source)
    state, value = _metric(raw[field], field)
    source.update(state=state, value=value, project_identity=sheet.get("project_identity"),
                  positions=positions, material=raw.get("pavement_type"),
                  material_evidence=evidence, times={k: raw[k] for k in _TIMES if k in raw},
                  metrics={}, references={})
    for key, col in columns.items():
        if key in _METRICS and key != field:
            status, number = _metric(raw[key], key)
            source["metrics"][key] = dict(state=status, value=number, raw_value=raw[key],
                                          cell=get_column_letter(sheet["columns"].index(col) + 1) + str(n))
    for i, col in enumerate(sheet["columns"], 1):
        if "pci" in normalized(col) and col not in sheet["mapping"]:
            source["references"][col] = dict(raw_value=_raw(row[col]), cell=get_column_letter(i) + str(n))
    direction, lane = keys["direction_code"] or None, keys["lane_code"] or None
    if lane in {"全车道", "方向汇总", "合计", "全部车道", "全部"}:
        lane = None
    if direction in {"全线", "双向", "全路", "双向汇总"}:
        direction = None
    source["raw_location"] = keys
    location = dict(section=keys["raw_section"] or None, route=keys["route_id"], direction=direction,
                    lane=lane, granularity="lane" if lane else "direction" if direction else "route", **bounds)
    key = dict(**location, year=year, survey_date=survey_date,
               batch=keys["raw_batch"] or None, indicator=field,
               score_version=text(row.get("评分版本")) or None)
    fact = dict(**key, id=identity(key), pci=value if field == "pci_standard_t" else None, state=state,
                primary_source_id=source["id"], sources=[source])
    return fact, None if state == "observed" else issue(state, source, fact_id=fact["id"])


def observations(path, sheet):
    columns = {field: col for col, field in sheet["mapping"].items()}
    excluded = set(sheet["exclude_rows"])
    decisions = set(map(int, sheet["materials"])) | excluded
    for n, row in records(path, sheet):
        decisions.discard(n)
        yield _observation(sheet, n, row, columns, excluded)
    if decisions:
        raise ValueError("所选物理行不存在，请检查行号。")
