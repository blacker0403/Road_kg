"""S02 B1/B4 over two confirmed synthetic snapshots.

DuckDB queries a pinned in-memory CSV without a mutable import step. The delivery
check and original-cell lookup read the CSV separately with Python's csv module.
"""

from __future__ import annotations

import csv
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path

import duckdb


_FIXTURES = Path(__file__).parent / "fixtures"
# Bind each version to its own reviewed bytes, independently of the caller's state.
_PROJECTS = {
    "west": ("青岚高速西段", "V1", "3a3c17a1eb29008ff902b4e8714c986246a50a57267d343fbb3f862240c7952d"),
    "east": ("青岚高速东段", "V1", "818e11287374db65211887100c99e4f062eebca25f0a0bfd28b3a20fcbcb1871"),
}
_REASONS = {
    "observed": "",
    "missing": "原表 PCI 为空，未提供分值。",
    "not_tested": "原表注明未检测。",
    "conflict": "原表有互相冲突的分值，待复核。",
}
_STATES = {"实测": "observed", "未提供": "missing", "未检测": "not_tested", "冲突": "conflict"}


def _snapshot(project_id: str, version: str) -> tuple[bytes, str]:
    if not isinstance(project_id, str) or project_id not in _PROJECTS or _PROJECTS[project_id][1] != version:
        raise ValueError("示例项目或资料版本无效。")
    try:
        raw = (_FIXTURES / f"{project_id}.csv").read_bytes()
    except OSError:
        raise ValueError("无法打开示例原表。") from None
    digest = sha256(raw).hexdigest()
    if digest != _PROJECTS[project_id][2]:
        raise ValueError("示例原表摘要与确认版本不一致。")
    return raw, digest


def _source_id(digest: str, line: int) -> str:
    # The digest includes project, version and all original cells.
    return "src_" + sha256(f"{digest}:{line}:J".encode()).hexdigest()[:32]


def _originals(project_id: str, version: str):
    raw, digest = _snapshot(project_id, version)
    reader = csv.DictReader(StringIO(raw.decode("utf-8"), newline=""))
    for fields in reader:
        if (fields["项目编号"], fields["资料版本"], fields["面层"]) != (project_id, version, "沥青"):
            raise ValueError("示例原表与授权范围不一致。")
        direction = fields["方向"]
        side = {"上行": "up", "下行": "down"}[direction]
        location = {
            "unit_id": f"{side}-{fields['起桩']}",
            "direction": direction,
            "station": f"K{fields['起桩']}–K{fields['终桩']}",
            "lane": fields["车道"],
        }
        yield fields, location, reader.line_num, digest


def _check_scope(unit_id: str, year: int):
    if not isinstance(unit_id, str) or type(year) is not int:
        raise ValueError("请核对路段与检测年份。")


def _require_equal(payload: dict, expected: dict) -> None:
    # JSON comparison preserves the distinction between False and zero.
    try:
        submitted = json.dumps(payload, sort_keys=True, allow_nan=False)
    except (ValueError, TypeError):
        raise ValueError("结果结构无效。") from None
    if submitted != json.dumps(expected, sort_keys=True):
        raise ValueError("取数结果与原表或委托范围不一致。")


# Preserve CSV order before filtering. A source anchor always uses the physical
# original row, even for a single selected unit or a second year of measurements.
_SELECT = """
WITH original AS (
    SELECT row_number() OVER () + 1 AS line, *,
           CASE 方向 WHEN '上行' THEN 'up-' WHEN '下行' THEN 'down-' END || 起桩 AS uid
    FROM sample
), selected AS (
    SELECT line, uid, 方向, 'K' || 起桩 || '–K' || 终桩 AS station, 车道,
           CASE WHEN 记录状态 = '实测' THEN CAST(PCI AS DECIMAL(4, 1)) END AS score,
           CASE 记录状态 WHEN '实测' THEN 'observed' WHEN '未提供' THEN 'missing'
                         WHEN '未检测' THEN 'not_tested' WHEN '冲突' THEN 'conflict' END AS state
    FROM original
    WHERE 项目编号 = ? AND 资料版本 = ? AND 面层 = '沥青'
      AND 检测年 = ? AND (? = 'all' OR uid = ?)
)
SELECT *, count(score) OVER (), round(avg(score) OVER (), 2)
FROM selected ORDER BY line
"""


class FactStore:
    """Only bundled examples are addressable. A session path cannot redirect a source."""

    def __init__(self, state_dir: Path):
        # The orchestrator owns session state. The facts layer never reads or writes it.
        self.state_dir = state_dir

    def projects(self) -> list[dict]:
        projects = []
        for project_id, (name, version, _) in _PROJECTS.items():
            units, years = {}, set()
            for fields, location, _, _ in _originals(project_id, version):
                years.add(int(fields["检测年"]))
                uid = location.pop("unit_id")
                units[uid] = dict(id=uid, **location)
            projects.append(
                dict(
                    id=project_id,
                    name=name,
                    version=version,
                    route="青岚高速",
                    as_of_year=2026,
                    units=list(units.values()),
                    years=sorted(years),
                )
            )
        return projects

    def query(self, project_id: str, version: str, unit_id: str, year: int) -> dict:
        _check_scope(unit_id, year)
        raw, digest = _snapshot(project_id, version)
        with duckdb.connect(":memory:", config={"threads": 1}) as db:
            db.read_csv(BytesIO(raw), header=True, all_varchar=True, parallel=False).create_view("sample")
            result = db.execute(_SELECT, [project_id, version, str(year), unit_id, unit_id]).fetchall()
        if not result:
            raise ValueError("示例没有该路段或年份。")
        rows = [
            dict(
                unit_id=uid,
                direction=direction,
                station=station,
                lane=lane,
                value=None if score is None else float(score),
                state=state,
                reason=_REASONS[state],
                source_id=_source_id(digest, line),
            )
            for line, uid, direction, station, lane, score, state, _, _ in result
        ]
        valid, mean = result[0][-2:]
        return dict(
            metric="PCI",
            year=year,
            unit_id=unit_id,
            unit="分",
            total=len(rows),
            valid=valid,
            mean=mean,
            rows=rows,
        )

    def trace(self, project_id: str, version: str, source_id: str) -> dict:
        for fields, location, line, digest in _originals(project_id, version):
            if _source_id(digest, line) == source_id:
                state = _STATES[fields["记录状态"]]
                return dict(
                    source_id=source_id,
                    file=f"{project_id}.csv",
                    sheet="CSV 正文",
                    row=line,
                    column="J",
                    cell=f"J{line}",
                    raw_value=fields["PCI"],
                    year=int(fields["检测年"]),
                    **location,
                    sha256=digest,
                    transform="PCI 原表值直读（分）" if state == "observed" else _REASONS[state],
                )
        raise ValueError("当前项目版本未找到该原始位置。")

    def verify_source(self, project_id: str, version: str, row: dict, year: int, source: dict) -> None:
        """Resolve the expected source by year and physical unit, never by the trace's claims."""
        if not isinstance(row, dict) or not isinstance(source, dict):
            raise ValueError("原行结构无效。")
        _check_scope(row.get("unit_id"), year)
        for fields, location, line, digest in _originals(project_id, version):
            if location["unit_id"] != row["unit_id"] or int(fields["检测年"]) != year:
                continue
            # Use the CSV header to derive the PCI column independently of the locator.
            column = chr(ord("A") + list(fields).index("PCI"))
            sid = _source_id(digest, line)
            state = _STATES[fields["记录状态"]]
            raw = fields["PCI"]
            value = float(Decimal(raw)) if state == "observed" else None
            _require_equal(
                row, dict(**location, source_id=sid, value=value, state=state, reason=_REASONS[state])
            )
            expected = dict(
                **location,
                year=year,
                source_id=sid,
                sha256=digest,
                file=f"{project_id}.csv",
                sheet="CSV 正文",
                row=line,
                column=column,
                cell=f"{column}{line}",
                raw_value=raw,
                transform="PCI 原表值直读（分）" if state == "observed" else _REASONS[state],
            )
            _require_equal(source, expected)
            return
        raise ValueError("当前资料中没有该路段与年份对应的原行。")

    def verify(self, project_id: str, version: str, unit_id: str, year: int, payload: dict) -> None:
        """Rebuild the expected delivery from original rows, not the SQL result."""
        _check_scope(unit_id, year)
        rows, scores = [], []
        for fields, location, line, digest in _originals(project_id, version):
            if int(fields["检测年"]) != year or unit_id not in ("all", location["unit_id"]):
                continue
            state = _STATES[fields["记录状态"]]
            score = None
            if state == "observed":
                score = Decimal(fields["PCI"])
                if not 0 <= score <= 100:
                    raise ValueError("PCI 原值超出范围。")
                scores.append(score)
            rows.append(
                dict(
                    **location,
                    value=float(score) if score is not None else None,
                    state=state,
                    reason=_REASONS[state],
                    source_id=_source_id(digest, line),
                )
            )
        if not rows or len(rows) != len({r["unit_id"] for r in rows}):
            raise ValueError("示例范围为空或单元重复。")
        mean = (
            (sum(scores) / len(scores)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if scores else None
        )
        expected = dict(
            metric="PCI",
            year=year,
            unit_id=unit_id,
            unit="分",
            total=len(rows),
            valid=len(scores),
            mean=float(mean) if mean is not None else None,
            rows=rows,
        )
        _require_equal(payload, expected)
