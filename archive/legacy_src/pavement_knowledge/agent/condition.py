"""Bind H2 observations to H1, PCI detail cells and independent direction-level assessments."""

from collections import defaultdict
from contextlib import closing
import warnings

import duckdb
from openpyxl import load_workbook
from openpyxl.utils import coordinate_to_tuple

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.prediction_v2 import CFG

from .inventory import ACTIVE, raw_path, records
from .needs import grade
from .s1 import ORIGIN
from .tools import Rejected
from .workbook import _same

DETAIL = """
SELECT m.segment_id, p.inspection_id AS pqi_id, i.inspection_id, i.source_record_id,
       i.source_locator, i.transform_version, i.pci_standard, i.pci_standard_grade,
       i.distress_observation_status, i.distress_item_count, i.patch_trace_item_count,
       r.relative_path, r.file_sha256, r.sheet_name, r.row_number
FROM inspections p
JOIN inspections i ON i.inspection_id=p.paired_pqi_inspection_id
    AND i.paired_pqi_inspection_id=p.inspection_id AND i.pavement_type='asphalt'
    AND NOT i.has_quality_flag AND i.source_table_type='asphalt_PCI'
    AND (i.route_id,i.direction_code,i.lane_code,i.start_stake_m,i.end_stake_m,i.evaluation_year)
      = (p.route_id,p.direction_code,p.lane_code,p.start_stake_m,p.end_stake_m,p.evaluation_year)
JOIN segment_inspection_mapping m ON m.inspection_id=i.inspection_id
    AND m.match_method='exact_lane_interval' AND m.confidence_status='verified_lane_unit'
JOIN source_records r ON r.source_record_id=i.source_record_id AND r.primary_entity_id=i.inspection_id
    AND r.source_locator=i.source_locator AND r.route_id=i.route_id
WHERE p.source_table_type='PQI' AND p.evaluation_year=? AND m.segment_id IN (SELECT unnest(?))
"""
ITEMS = """
SELECT inspection_id, source_record_id, distress_record_id, distress_code, distress_name_cn,
       severity, is_patch_trace, measured_value, unit, value_state, source_locator, transform_version
FROM distress_records WHERE evaluation_year=? AND inspection_id IN (SELECT unnest(?))
ORDER BY inspection_id, distress_record_id
"""
HISTORY = """
SELECT s.segment_id, i.evaluation_year, i.inspection_id, i.source_record_id, i.source_locator,
       i.transform_version, i.pci_standard, i.rqi, r.relative_path, r.file_sha256
FROM segment_master s
JOIN inspections i ON (i.route_id,i.direction_code,i.lane_code,i.start_stake_m,i.end_stake_m)
    = (s.route_id,s.direction_code,s.lane_code,s.start_stake_m,s.end_stake_m)
JOIN source_records r ON r.source_record_id=i.source_record_id AND r.primary_entity_id=i.inspection_id
WHERE s.segment_id IN (SELECT unnest(?)) AND i.pavement_type='asphalt' AND i.source_table_type='PQI'
    AND i.evaluation_year BETWEEN ? AND ? AND NOT i.has_quality_flag
ORDER BY s.segment_id, i.evaluation_year
"""
DIRECTIONS = """
SELECT i.route_id, i.inspection_id, i.source_record_id, i.source_locator, i.transform_version,
       i.direction_code, i.start_stake_m, i.end_stake_m, i.segment_length_m, i.pavement_type,
       i.quality_flags, i.mqi, i.raw_mqi_grade, i.pqi, r.relative_path, r.file_sha256,
       r.sheet_name, r.row_number,
       list(s.segment_id ORDER BY s.segment_id) FILTER (WHERE s.segment_id IS NOT NULL) AS overlaps
FROM inspections i
JOIN source_records r ON r.source_record_id=i.source_record_id AND r.primary_entity_id=i.inspection_id
LEFT JOIN segment_master s ON s.route_id=i.route_id AND s.direction_code=i.direction_code
    AND s.is_canonical_non_overlapping_grid AND s.start_stake_m < i.end_stake_m AND s.end_stake_m > i.start_stake_m
WHERE i.evaluation_year=? AND i.source_table_type='MQI' AND i.route_id IN (SELECT unnest(?))
GROUP BY ALL ORDER BY i.route_id,i.inspection_id
"""


def direction_result(row, statuses):
    """Never infer a direction rating from lane grades. Retain locators for withheld parents."""
    reasons = []
    if row["quality_flags"] or not row["overlaps"]:
        reasons.append("unverified_source")
    if row["pavement_type"] != "asphalt":
        reasons.append("other_pavement")
    if any(statuses.get(s) not in ACTIVE for s in row["overlaps"] or []):
        reasons.append("overlap_withheld")
    if reasons:
        for name in ("mqi", "raw_mqi_grade", "pqi"):
            row.pop(name)
        row.update(hold=reasons, result="withheld")
    else:
        mqi, pqi = grade("mqi", row["mqi"]), grade("pqi", row["pqi"])
        if mqi is None or pqi is None or mqi != row["raw_mqi_grade"]:
            raise Rejected("direction_grade_conflict")
        row.update(hold=[], pqi_comparison=pqi, result=(
            "below_good" if {mqi, pqi} & {"中", "次", "差"} else "no_observed_exception"))
    return row


def verify_sources(root, files):
    for name, expected in files.items():
        if sha256(raw_path(root, name)) != expected:
            raise Rejected("h2_source_changed")


def _verify_cells(root, active, details, directions):
    """Read the PCI and MQI exports, including numeric zeros. Never expose excluded parent scores."""
    sheets = defaultdict(dict)
    for sid, detail in details.items():
        sheets[detail["relative_path"], detail["sheet_name"], "pci"][detail["row_number"]] = (active[sid], detail)
    for row in directions:
        if not row["hold"]:
            sheets[row["relative_path"], row["sheet_name"], "mqi"][row["row_number"]] = (row, row)
    checked = 0
    for (name, sheet, kind), wanted in sheets.items():
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Workbook contains no default style.*", category=UserWarning)
            book = load_workbook(raw_path(root, name), data_only=True, read_only=True)
        with closing(book):
            ws = book[sheet]
            ws.reset_dimensions()
            rows = ws.iter_rows(max_row=max(wanted), values_only=True)
            header = next(rows)
            keys = {"评定年份": "evaluation_year", "路线方向": "direction",
                    "起点桩号": "start_stake_m", "终点桩号": "end_stake_m"}
            if kind == "pci":
                keys["车道"] = "lane_code"
            positions = {key: header.index(label) for label, key in keys.items()}
            if kind == "mqi":
                score = header.index("MQI")
                positions.update(mqi=score, raw_mqi_grade=score+1, pqi=header.index("PQI"))
            for n, values in enumerate(rows, 2):
                if n not in wanted:
                    if kind == "pci" and "规范PCI" in values and n < min(wanted):
                        score = values.index("规范PCI")
                        if values.count("规范PCI") != 1 or values[score+1] != "评定等级":
                            raise Rejected("ambiguous_pci_columns")
                        positions.update(pci_standard=score, raw_grade=score+1)
                    continue
                u, detail = wanted.pop(n)
                expected = dict(u, evaluation_year=ORIGIN, direction={"UP": "上行", "DOWN": "下行"}[u["direction_code"]])
                if kind == "pci":
                    if "raw_grade" not in positions:
                        raise Rejected("missing_pci_columns")
                    expected["raw_grade"] = grade("pci_standard", u["pci_standard"])
                if any(not _same(values[i], expected[k]) for k, i in positions.items()):
                    raise Rejected("h2_workbook_mismatch")
                if kind == "pci":
                    for item in detail["items"]:
                        cell = item["source_locator"].rsplit("!", 1)[-1]
                        cell_row, col = coordinate_to_tuple(cell)
                        if cell_row != n or col > len(values) or not _same(values[col-1], item["measured_value"]):
                            raise Rejected("distress_cell_mismatch")
                checked += 1
        if wanted:
            raise Rejected("h2_workbook_missing")
    if checked != len(details) + sum(not r["hold"] for r in directions):
        raise Rejected("h2_duplicate_source")
    return checked


def read_condition(root, units, routes):
    active = {u["segment_id"]: u for u in units if u["status"] in ACTIVE}
    statuses = {u["segment_id"]: u["status"] for u in units}
    details, inspection, files = {}, {}, {}
    history = defaultdict(dict)
    with closing(duckdb.connect(str(root / CFG["database"]), read_only=True)) as db:
        for d in records(db.execute(DETAIL, [ORIGIN, list(active)])):
            sid = d.pop("segment_id")
            u = active[sid]
            if (sid in details or d["inspection_id"] in inspection or d["pqi_id"] != u["inspection_id"]
                    or d["pci_standard"] != u["pci_standard"]):
                raise Rejected("pci_pair_conflict")
            d["items"] = []
            details[sid] = inspection[d["inspection_id"]] = d
        if details.keys() != active.keys():
            raise Rejected("pci_pair_missing")
        for item in records(db.execute(ITEMS, [ORIGIN, list(inspection)])):
            d = inspection[item["inspection_id"]]
            value = item["measured_value"]
            if (item["source_record_id"] != d["source_record_id"] or value is None or value < 0
                    or item["value_state"] != ("measured_positive" if value > 0 else "measured_zero")
                    or item["source_locator"].split("!")[0] != d["source_locator"].split("!")[0]):
                raise Rejected("distress_evidence_conflict")
            d["items"].append(item)
        for h in records(db.execute(HISTORY, [list(active), ORIGIN-5, ORIGIN-1])):
            sid, year = h.pop("segment_id"), h["evaluation_year"]
            if year in history[sid]:
                raise Rejected("ambiguous_history")
            history[sid][year] = h
        directions = [direction_result(r, statuses) for r in records(db.execute(DIRECTIONS, [ORIGIN, list(routes)]))]
    for d in details.values():
        for patch, count in ((True, "patch_trace_item_count"), (False, "distress_item_count")):
            if sum(i["is_patch_trace"] is patch and i["measured_value"] > 0 for i in d["items"]) != d[count]:
                raise Rejected("distress_count_conflict")
    for r in [*directions, *details.values(), *(h for v in history.values() for h in v.values())]:
        if files.setdefault(r["relative_path"], r["file_sha256"]) != r["file_sha256"]:
            raise Rejected("inconsistent_source_hash")
    verify_sources(root, files)
    checked = _verify_cells(root, active, details, directions)
    return dict(details=details, history=dict(history), directions=directions, files=files, checked_rows=checked)
