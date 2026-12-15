"""Read H2, check PCI areas, and separate whole-roadbed trials from boundary reviews."""

from collections import Counter, defaultdict
from contextlib import closing
import csv
import json
import warnings

import duckdb
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from pavement_knowledge.prediction_v2 import CFG

from .condition import verify_sources
from .economics import amount, yuan
from .inventory import ACTIVE, raw_path, records
from .portfolio import road_km
from .s1 import authorize
from .tools import Rejected, digest
from .workbook import _same


def candidates(bound):
    rows, counts, seen = [], Counter(), set()
    ctx = bound["ctx"]
    with (bound["directory"] / "assessments.jsonl").open() as stream:
        for r in map(json.loads, stream):
            authorize(ctx, "A3", "compare_investment", r["route_id"])
            sid = r["segment_id"]
            if sid in seen or (r["status"] in ACTIVE) != ("need" in r):
                raise Rejected("invalid_h2_inventory")
            seen.add(sid)
            if "need" not in r:
                continue
            need, methods = r["need"], r["conditional_options"]
            status = need["preventive_reference"]["status"]
            counts[status] += 1
            if (need["released"] is not False or r["approved_options"] or not r["human_review_required"]
                    or need["knowledge_kind"] != "observed_comparison" or len(set(methods)) != len(methods)
                    or any(r["observed_methods"][t]["status"] not in ("certain_pass", "insufficient_data")
                           for t in methods)):
                raise Rejected("unverified_h2_option")
            if status == "yes":
                rows.append(r)
            elif methods:
                raise Rejected("unexpected_h2_option")
    if counts != bound["audit"]["reference"] or len(seen) != sum(
            r["grid_units"] + r["variants"] for r in bound["routes"]):
        raise Rejected("incomplete_h2_inventory")
    return rows


def _check_areas(root, rows, measurements):
    sheets = defaultdict(dict)
    for r in rows:
        d = r["detail"]
        sheets[d["relative_path"], d["sheet_name"]][d["row_number"]] = r
    checked = 0
    for (name, sheet), wanted in sheets.items():
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Workbook contains no default style.*", category=UserWarning)
            book = load_workbook(raw_path(root, name), data_only=True, read_only=True)
        with closing(book):
            ws = book[sheet]
            ws.reset_dimensions()
            data = ws.iter_rows(max_row=max(wanted), values_only=True)
            header = next(data)
            columns = ("面积(㎡)", "构造物", "结构层类型", "收费站间断面", "起点桩号", "终点桩号", "路线方向", "车道")
            if any(header.count(k) != 1 for k in columns):
                raise Rejected("ambiguous_area_header")
            indices = [header.index(k) for k in columns]
            for n, cells in enumerate(data, 2):
                if n not in wanted:
                    continue
                row = wanted.pop(n)
                m = measurements[row["segment_id"]]
                expected = (m["area_m2"], m["asset"], m["layer"], m["section"], row["start_stake_m"],
                            row["end_stake_m"], {"UP": "上行", "DOWN": "下行"}[row["direction_code"]], row["lane_code"])
                if any(not _same(cells[i], v) for i, v in zip(indices, expected)):
                    raise Rejected("area_source_mismatch")
                m["area_locator"] = f"{name}#sheet={sheet}!{get_column_letter(indices[0]+1)}{n}"
                checked += 1
    if checked != len(rows):
        raise Rejected("incomplete_area_check")


AREA = """
SELECT m.segment_id, i.inspection_id, i.source_record_id, i.source_locator, i.inspected_area_m2 AS area_m2,
       i.route_id, i.direction_code, i.lane_code, i.start_stake_m, i.end_stake_m, r.raw_values_json
FROM inspections i JOIN segment_inspection_mapping m USING(inspection_id)
JOIN source_records r ON i.source_record_id=r.source_record_id AND r.primary_entity_id=i.inspection_id
WHERE i.evaluation_year=? AND i.source_table_type='asphalt_PCI' AND i.pavement_type='asphalt'
  AND NOT i.has_quality_flag AND m.match_method='exact_lane_interval'
  AND m.confidence_status='verified_lane_unit' AND m.segment_id IN (SELECT unnest(?))
"""
STRUCTURE = """
SELECT m.segment_id, p.structure_id, p.raw_structure_category, p.structure_layer_type, p.effective_time_status,
       m.coverage_ratio, m.overlap_length_m, m.has_thickness_conflict, m.confidence_status, m.match_method,
       p.source_record_id, p.source_locator, r.relative_path, r.file_sha256
FROM segment_structure_mapping m JOIN pavement_structures p USING(structure_id, route_id, direction_code)
JOIN source_records r ON r.source_record_id=p.source_record_id AND r.source_locator=p.source_locator
WHERE m.segment_id IN (SELECT unnest(?)) ORDER BY m.segment_id, p.structure_id
"""
TRAFFIC = """
SELECT m.segment_id, m.traffic_year, t.traffic_record_id, t.natural_traffic_veh_per_day, t.traffic_metric_unit,
       t.spatial_granularity, t.toll_section_name, t.source_record_id, t.source_locator, r.relative_path, r.file_sha256
FROM segment_traffic_mapping m JOIN traffic_records t USING(traffic_record_id, route_id, direction_code, traffic_year)
JOIN source_records r ON r.source_record_id=t.source_record_id AND r.source_locator=t.source_locator
WHERE m.segment_id IN (SELECT unnest(?)) AND m.traffic_year=? AND NOT t.has_quality_flag
  AND m.confidence_status='verified_section_direction' AND m.coverage_ratio=1
  AND t.spatial_granularity='toll_section_direction' AND t.traffic_metric_unit='veh/day_natural_not_esal'
  AND t.natural_traffic_veh_per_day IS NOT NULL
ORDER BY m.segment_id, t.traffic_record_id
"""


def price_index(price_source, records):
    checked = price_source["checked"]
    index = {}
    for p in records:
        cid, tid = p["cost_ref_id"], p["treatment_id"]
        if cid not in checked:
            continue
        if (p["review_status"] != "approved" or p["is_reference_only"] is not True
                or p["knowledge_kind"] != "reference_parameter" or p["pavement_type"] != "asphalt"
                or p["normalized_unit_status"] != "verified_yuan_per_m2"
                or p["file_sha256"] != price_source["sha256"] or p["relative_path"] != price_source["path"]
                or [tid, p["reference_thickness_cm"], p["price_min"], p["price_max"]] != checked[cid]
                or amount(p["price_min"]) > amount(p["price_max"]) or tid in index):
            raise Rejected("price_reference_mismatch")
        index[tid] = p
    if len(index) != len(checked):
        raise Rejected("price_reference_missing")
    return index


def read_sources(root, bound, rows):
    ids = {r["segment_id"]: r for r in rows}
    year = bound["ctx"].fact_cutoff.year
    files, measurements = {}, {}
    with closing(duckdb.connect(str(root / CFG["database"]), read_only=True)) as db:
        prices = price_index(bound["policy"]["price_source"], records(db.execute("SELECT * FROM cost_references")))
        if not ids:
            return dict(prices=prices, files={}, measurements={})
        for m in records(db.execute(AREA, [year, list(ids)])):
            sid = m.pop("segment_id")
            r = ids[sid]
            d = r["detail"]
            raw = json.loads(m.pop("raw_values_json"))
            if (sid in measurements or any(m[k] != d[k] for k in ("inspection_id", "source_record_id", "source_locator"))
                    or any(m[k] != r[k] for k in ("route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m"))
                    or not _same(raw.get("面积(㎡)"), m["area_m2"])
                    or (m["area_m2"] is not None and amount(m["area_m2"]) <= 0)):
                raise Rejected("area_pair_mismatch")
            measurements[sid] = dict(m, asset=raw.get("构造物"), layer=raw.get("结构层类型"),
                                     section=raw.get("收费站间断面"), structures=[], traffic=[])
        if measurements.keys() != ids.keys():
            raise Rejected("missing_pci_source")
        for key, sql, params in (("structures", STRUCTURE, [list(ids)]), ("traffic", TRAFFIC, [list(ids), year])):
            for entry in records(db.execute(sql, params)):
                name, checksum = entry.pop("relative_path"), entry.pop("file_sha256")
                if files.setdefault(name, checksum) != checksum:
                    raise Rejected("source_hash_conflict")
                measurements[entry.pop("segment_id")][key].append(entry)
    verify_sources(root, files)
    _check_areas(root, rows, measurements)
    return dict(prices=prices, files=files, measurements=measurements)


def scope_gaps(m):
    gaps = []
    if m["area_m2"] is None:
        gaps.append("missing_area")
    if m["asset"] != "路基":
        gaps.append("special_asset")
    structures = m["structures"]
    if (len(structures) != 1 or structures[0]["coverage_ratio"] != 1
            or structures[0]["match_method"] != "full_direction_containment"):
        gaps.append("structure_boundary")
    elif not m["layer"] or (structures[0]["raw_structure_category"], structures[0]["structure_layer_type"]) != (
            m["asset"], m["layer"]):
        gaps.append("structure_disagreement")
    if any(s["has_thickness_conflict"] or s["confidence_status"] != "verified_direction_interval"
           for s in structures):
        gaps.append("structure_conflict")
    return gaps


def draft(r, m, owner, prices, labels, h2_tasks):
    """One atomic work scope. All options share a need, never additive billing lines."""
    sid = r["segment_id"]
    need_id = "N-" + digest(["preventive_reference", sid])[:20]
    project_id = "P-" + digest([owner, need_id])[:20]
    gaps = scope_gaps(m)
    options = []
    for tid in r["conditional_options"]:
        screen = r["observed_methods"][tid]
        price = prices.get(tid)
        trial = None
        if price and not gaps:
            area = amount(m["area_m2"])
            trial = dict(low_yuan=yuan(area*amount(price["price_min"])),
                         high_yuan=yuan(area*amount(price["price_max"])))
        options.append(dict(option_id="O-" + digest([project_id, tid])[:20], treatment_id=tid,
                            treatment=labels.get(tid, tid), observed_check=screen["status"],
                            method_gaps=screen["gaps"], precondition=screen.get("precondition"),
                            cost_ref_id=price["cost_ref_id"] if price else None,
                            reference_gap=gaps + ([] if price else ["no_checked_price"]),
                            main_trial=trial, extra_yuan=None, contract_coverage=None,
                            approved_quantity=None, approved_cost_yuan=None, released=False))
    needs = r["need"]
    condition = dict(needs["observed"])
    condition["pbi_bump"] = condition.pop("pbi")
    return dict(project_id=project_id, need_id=need_id, segment_id=sid, owner=owner,
                route_id=r["route_id"], direction_code=r["direction_code"], lane_code=r["lane_code"],
                start_stake_m=r["start_stake_m"], end_stake_m=r["end_stake_m"], lane_m=r["segment_length_m"],
                measurement=m, area_gaps=gaps, condition=condition, score_source=r["source_record_id"],
                actions=needs["actions"], h1_tasks=r["h1_tasks"], h2_tasks=h2_tasks,
                distress_ids=[x["distress_record_id"] for x in r["detail"]["items"]
                              if x["measured_value"] > 0 and not x["is_patch_trace"]],
                options=options, priority_review="unverified", year=None, pool=None, window=None,
                mri=None, status="research_only", released=False)


def contiguous(projects, *, possible=False):
    """Return compatible runs. Exploratory adjacency never authorizes a merge."""
    runs = []
    previous = None
    for p in sorted(projects, key=lambda r: (r["route_id"], r["direction_code"], r["lane_code"], r["start_stake_m"])):
        m = p["measurement"]
        key = (p["owner"], p["route_id"], p["direction_code"], p["lane_code"], m["layer"], m["section"],
               tuple(s["structure_id"] for s in m["structures"]), tuple(p["actions"]),
               tuple((o["treatment_id"], o["precondition"]) for o in p["options"]), p["year"], p["pool"], p["window"])
        eligible = (not p["area_gaps"] and m["section"] and p["options"]
                    and (possible or (p["window"] and p["pool"] and p["year"] and p["released"])))
        if eligible and previous == (key, p["start_stake_m"]):
            runs[-1].append(p)
        else:
            runs.append([p])
        previous = (key, p["end_stake_m"]) if eligible else None
    return [dict(status="verify_window_and_boundaries" if possible else "compatible",
                 project_ids=[p["project_id"] for p in run], route_id=run[0]["route_id"],
                 direction=run[0]["direction_code"], lane=run[0]["lane_code"],
                 start_m=run[0]["start_stake_m"], end_m=run[-1]["end_stake_m"],
                 lane_m=sum(p["lane_m"] for p in run),
                 area_m2=sum(p["measurement"]["area_m2"] for p in run))
            for run in runs if len(run) > 1]


def daily_accounts(root, bound):
    """Keep program obligations and quantities separate from billable work."""
    directory = bound["directory"]
    ctx = bound["ctx"]
    windows, repairs = defaultdict(Counter), defaultdict(list)
    with (directory / "calendar.csv").open(encoding="utf-8-sig", newline="") as stream:
        for w in csv.DictReader(stream):
            authorize(ctx, "A3", "compare_investment", w["路段"])
            windows[w["路段"]][w["事项"]] += 1
    with (directory / "repairs.csv").open(encoding="utf-8-sig", newline="") as stream:
        for r in csv.DictReader(stream):
            authorize(ctx, "A3", "compare_investment", r["路段"])
            repairs[r["路段"]].append(dict(segment_id=r["单元ID"], distress_id=r["明细ID"],
                                          source_cell=r["原始单元格"], verified_quantity=None))
    with closing(duckdb.connect(str(root / CFG["database"]), read_only=True)) as db:
        sections = records(db.execute("""
            SELECT p.route_id, p.direction_code, p.structure_id, p.structure_category, p.start_stake_m,
                   p.end_stake_m, p.reported_length_m, p.effective_time_status, p.source_record_id,
                   p.source_locator, r.relative_path, r.file_sha256
            FROM pavement_structures p JOIN source_records r ON r.source_record_id=p.source_record_id
                AND r.primary_entity_id=p.structure_id AND r.route_id=p.route_id AND r.source_locator=p.source_locator
            WHERE p.route_id IN (SELECT unnest(?))
            ORDER BY p.route_id, p.direction_code, p.start_stake_m""", [list(ctx.allowed_routes)]))
    files = {s["relative_path"]: s["file_sha256"] for s in sections}
    verify_sources(root, files)
    accounts = []
    for route in bound["routes"]:
        rid = route["route_id"]
        authorize(ctx, "A3", "compare_investment", rid)
        parts = [s for s in sections if s["route_id"] == rid]
        last = {"UP": route["start_stake_m"], "DOWN": route["start_stake_m"]}
        lengths = Counter()
        road = []
        for s in parts:
            d, a, b = s["direction_code"], s["start_stake_m"], s["end_stake_m"]
            if (last.get(d) != a or b <= a or not _same(s["reported_length_m"], b-a)
                    or s["structure_category"] not in ("subgrade", "bridge", "tunnel")):
                raise Rejected("structure_geometry_conflict")
            last[d] = b
            lengths[s["structure_category"]] += b-a
            if s["structure_category"] == "subgrade":
                road.append((rid, d, None, a, b))
        if set(last.values()) != {route["end_stake_m"]} or not windows[rid]:
            raise Rejected("incomplete_account_scope")
        accounts.append(dict(route_id=rid, road_km=str(road_km(road)) if road else "0",
                             bridge_m=lengths["bridge"], tunnel_m=lengths["tunnel"],
                             structures=parts, calendar=dict(windows[rid]), repair_checks=repairs[rid],
                             inspection_yuan=None, routine_yuan=None, engineering_yuan=None,
                             contract=None, basis=None, pool=None, periodic_lane_km=None))
    return dict(accounts=accounts, files=files)
