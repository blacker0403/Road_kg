"""Local batch preflight only. No automatic promotion to facts or historical evidence."""

import base64
import csv
import io
import re
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256

from openpyxl import load_workbook

from pavement_knowledge.preprocessing.parsers import parse_stake_to_meters

from ..model import Pause
from ..workspace import report, row
from .evidence import index

HEADERS = ("管养路段", "方向", "车道", "起点桩号", "终点桩号", "检测年", "指标", "数值", "单位", "入档日期")
ALIASES = {
    "路段": "管养路段",
    "起点": "起点桩号",
    "终点": "终点桩号",
    "检测年份": "检测年",
    "测值": "数值",
    "资料入档日": "入档日期",
}
METRICS = {
    "标准PCI": "pci_standard",
    "PCI_STANDARD": "pci_standard",
    "SRI": "sri",
    "RQI": "rqi",
    "RDI": "rdi",
    "PBI": "pbi",
    "PQI": "pqi",
    "PWI": "pwi",
}


def clean(v):
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    return str(v).strip() if v is not None else ""


def rows_from(raw, kind):
    if kind == "csv":
        yield from csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
        return
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sum(x.file_size for x in archive.infolist()) > 32_000_000 or len(archive.infolist()) > 300:
            raise Pause("文件展开后过大，请按本次核查范围拆分。")
    book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    try:
        if len(book.worksheets) != 1:
            raise Pause("请一次提供一张表，保留每批独立来源。")
        sheet = book.active
        if (sheet.max_column or 0) > 40 or (sheet.max_row or 0) > 5001:
            raise Pause("单次预检限 5,000 条、40 列，请拆分材料。")
        yield from sheet.values
    finally:
        book.close()


def parse_batch(request):
    try:
        data = base64.b64decode(request.content, validate=True)
        if len(data) > 4_000_000:
            raise Pause("文件超过 4 MB，请拆分材料。")
        lines = rows_from(data, request.format)
        labels = [ALIASES.get(clean(k), clean(k)) for k in next(lines)]
        if len(labels) > 40 or len(labels) != len(set(labels)) or not set(HEADERS) <= set(labels):
            raise Pause(
                "表头不全或有重名。请按模板提供管养路段、方向、车道、起止桩号、检测年、指标、数值、单位和入档日期。"
            )
        entries = []
        for i, values in enumerate(lines, 2):
            if i > 5001 or len(values) != len(labels):
                raise Pause("单次上限 5,000 条。请核对来源行数和列数。")
            if not any(clean(v) for v in values):
                continue
            record = {k: clean(v) for k, v in zip(labels, values) if k in HEADERS}
            if any(len(s) > 120 for s in record.values()):
                raise Pause("单元格内容过长，请仅提供检测数据。")
            entries.append((i, record))
        if not entries:
            raise Pause("未读到有效数据行。")
    except Pause:
        raise
    except (
        ValueError,
        KeyError,
        TypeError,
        StopIteration,
        zipfile.BadZipFile,
        UnicodeError,
        csv.Error,
        OSError,
    ) as exc:
        raise Pause("预检无法解析，支持单表 XLSX 或 UTF-8 CSV。请核对编码、表头和文件类型。") from exc
    return sha256(data).hexdigest(), entries


def preflight(ws, route, request, previous=()):
    checksum, entries = parse_batch(request)
    scope = ws.scope(route)
    sources = index(ws)
    allowed = {ws.label(k): k for k in scope}
    units = {
        (u["route_id"], u["direction"], u["lane"], u["start_m"], u["end_m"]): u
        for u in ws.s["units"]
        if u["route_id"] in scope
    }
    seen = defaultdict(list)
    affected = set()
    evaluated = []
    for i, r in entries:
        rid = allowed.get(r["管养路段"])
        direction = {"上行": "UP", "下行": "DOWN", "UP": "UP", "DOWN": "DOWN"}.get(r["方向"])
        lane = r["车道"].upper().removesuffix("车道").strip()
        stakes = [parse_stake_to_meters(r[name]) for name in ("起点桩号", "终点桩号")]
        unit = units.get((rid, direction, lane, *(x.meters for x in stakes)))
        issues = []
        if not unit or any(x.has_chainage_flag or x.parse_error for x in stakes):
            issues.append("范围或车道不匹配")
            unit = None
        else:
            affected.add(unit["segment_id"])
            if unit["status"] in ("quality_blocked", "other_pavement"):
                issues.append("隔离或其他路面")
        year = r["检测年"]
        if not re.fullmatch(r"20\d\d", year):
            issues.append("检测年待核")
        elif int(year) > int(ws.s["fact_cutoff"][:4]):
            issues.append("晚于快照")
        metric = METRICS.get(r["指标"].upper().replace(" ", ""))
        if not metric:
            issues.append("指标口径待核")
        comparable_unit = r["单位"] in ("分", "index_0_100")
        if not comparable_unit:
            issues.append("单位冲突")
        try:
            number = Decimal(r["数值"])
            if not number.is_finite() or not 0 <= number <= 100:
                raise InvalidOperation
        except InvalidOperation:
            number = None
            issues.append("缺测" if not r["数值"] else "数值待核")
        try:
            available = date.fromisoformat(r["入档日期"])
            if available > date.fromisoformat(ws.s["fact_cutoff"]):
                issues.append("入档晚于截止日")
            if year.isdigit() and available.year < int(year):
                issues.append("时序冲突")
        except ValueError:
            issues.append("入档日未知")
        if unit and metric:
            key = (unit["segment_id"], year, metric)
            seen[key].append((i, number, r["单位"]))
            original = unit.get("scores", {}).get(metric)
            measured_year = sources[rid][unit["segment_id"]]["evaluation_year"]
            if year != str(measured_year):
                issues.append("无同年对照")
            elif (
                original is not None
                and comparable_unit
                and number is not None
                and number != Decimal(str(original))
            ):
                issues.append("与原测值不同")
        else:
            key = None
        evaluated.append((i, r, unit, key, issues))
    rows = []
    labels = Counter()
    for i, r, u, key, issues in evaluated:
        if checksum in previous:
            issues.append("重复交付")
        if key and len(seen[key]) > 1:
            values = {(v, unit) for _, v, unit in seen[key]}
            issues.append("重复行" if len(values) == 1 else "同一测项冲突")
        if any(k in issues for k in ("入档日未知", "入档晚于截止日", "时序冲突", "晚于快照")):
            issues.append("严格历史不可用")
        labels.update(issues)
        rows.append(
            dict(
                row(
                    i,
                    r["管养路段"],
                    r["方向"] + r["车道"],
                    r["起点桩号"] + "～" + r["终点桩号"],
                    r["检测年"],
                    r["指标"],
                    r["数值"] or "缺测",
                    r["单位"],
                    r["入档日期"] or "待核",
                    "、".join(issues) or "字段匹配，待审",
                ),
                _identity=("staged", [checksum, i]),
                issues=issues,
                subject=u["segment_id"] if u else None,
            )
        )
    text = f"已在本机暂存 {len(rows)} 行，匹配 {len(affected)} 个原网格。" + (
        "文件内容与先前批次相同，已标记重复交付。" if checksum in previous else ""
    )
    text += ("、".join(f"{k} {v} 行" for k, v in labels.items()) or "没有发现字段冲突") + "。"
    result = report(
        "intake",
        "新资料差异预检 · 未入库",
        text,
        ["来源行", "管养路段", "方向车道", "区间", "检测年", "指标", "数值", "单位", "入档日", "问题"],
        rows,
        note="文件仅在当前本机会话暂存，字段映射及入档凭据待复核。原测值、计划、历史证据与预测未更新。",
        signals=["staged_only"],
        sources=["暂存文件 SHA-256 · " + checksum],
    )
    return {
        **result,
        "kind": "staged_only",
        "released": False,
        "batch": {
            "sha256": checksum,
            "format": request.format,
            "affected": len(affected),
            "issues": dict(labels),
            "strict_history": request.strict_history,
            "historical_use": False,
            "promoted": False,
        },
    }
