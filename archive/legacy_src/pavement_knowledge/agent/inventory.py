"""A1: reconcile the lane grid, original inspection rows and the scoped S1 release."""

from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import duckdb
import json

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.knowledge_v3.decision_context import ORIGIN, exclusions
from pavement_knowledge.prediction_v2 import CFG

from .contracts import RunContext
from .preflight import check_s1
from .s1 import COMPONENTS, OBSERVED, authorize, read_route
from .tools import Rejected, digest

ACTIVE = ("full_5", "pci_fallback")
# A shifted historical grid may overlap several current rows. It does not add mileage.
GRID_SQL = """
SELECT s.segment_id, s.route_id, s.direction_code, s.lane_code, s.start_stake_m, s.end_stake_m,
       s.segment_length_m, s.is_canonical_non_overlapping_grid AS canonical, s.grid_variant_status,
       m.seg_insp_map_id, m.coverage_ratio, m.confidence_status, m.match_method,
       i.inspection_id, i.source_record_id, i.source_locator, i.pavement_type,
       i.inspection_date, i.date_precision, i.available_time_status, i.quality_flags,
       i.transform_version, i.pci_standard, i.rqi, i.rdi, i.pbi, i.sri, i.pwi, i.pqi,
       r.relative_path, r.file_sha256, r.sheet_name, r.row_number,
       count(m.inspection_id) OVER (PARTITION BY s.segment_id) AS matches
FROM segment_master s
LEFT JOIN segment_inspection_mapping m ON s.is_canonical_non_overlapping_grid
    AND s.segment_id=m.segment_id AND m.evaluation_year=? AND m.source_table_type='PQI'
LEFT JOIN inspections i ON m.inspection_id=i.inspection_id AND i.evaluation_year=m.evaluation_year
    AND i.source_table_type=m.source_table_type AND i.route_id=s.route_id
    AND i.direction_code=s.direction_code AND i.lane_code=s.lane_code
    AND i.start_stake_m=s.start_stake_m AND i.end_stake_m=s.end_stake_m
LEFT JOIN source_records r ON i.source_record_id=r.source_record_id AND i.route_id=r.route_id
    AND r.primary_entity_id=i.inspection_id AND r.source_locator=i.source_locator
WHERE s.route_id IN (SELECT unnest(?))
ORDER BY s.route_id, s.direction_code, s.lane_code, s.start_stake_m, s.segment_id
"""
ROUTES_SQL = """
SELECT a.route_id, a.route_code, a.raw_route_name, a.display_name, a.management_unit, a.lane_count,
       a.route_length_km, a.start_stake_m, a.end_stake_m, a.source_record_id, a.source_locator,
       r.relative_path, r.file_sha256
FROM routes a JOIN source_records r USING (source_record_id)
WHERE a.route_id IN (SELECT unnest(?)) ORDER BY a.route_id
"""


def records(cursor):
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def release(root: Path) -> dict:
    """Bind existing manifests, including the authoritative engineering DB, without rebuilding."""
    knowledge = root / "results/research/knowledge_v3/manifest.json"
    prediction = root / "results/research/prediction_v2/manifest.json"
    k, p = (json.loads(path.read_text()) for path in (knowledge, prediction))
    frozen = {CFG["database"]: k["inputs_sha256"][CFG["database"]]}
    for filename in ("panel_manifest_v2.json", f"operational_{ORIGIN}_v2.parquet"):
        key = "data/prediction_v2/" + filename
        frozen[key] = p["inputs_sha256"][key]
    if any(sha256(root / name) != expected for name, expected in frozen.items()):
        raise Rejected("release_mismatch")
    return dict(snapshot_id=k["snapshot_id"], inputs=frozen,
                knowledge_manifest=sha256(knowledge), prediction_manifest=sha256(prediction))


def raw_path(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to((root / "data/raw").resolve()) or path.suffix.lower() != ".xlsx":
        raise Rejected("invalid_source_path")
    return path


def _grid(root, routes):
    with closing(duckdb.connect(str(root / CFG["database"]), read_only=True)) as db:
        base = records(db.execute(ROUTES_SQL, [list(routes)]))
        rows = records(db.execute(GRID_SQL, [ORIGIN, list(routes)]))
    if not routes or sorted(routes) != [r["route_id"] for r in base]:
        raise Rejected("unknown_route")
    if len({r["segment_id"] for r in rows}) != len(rows):
        raise Rejected("ambiguous_grid_binding")
    return base, rows


def _file_hashes(root, entries):
    files = {}
    for r in entries:
        if not r["relative_path"]:
            continue
        path, expected = r["relative_path"], r["file_sha256"]
        if path not in files:
            files[path] = sha256(raw_path(root, path))
        if files[path] != expected:
            raise Rejected("source_hash_mismatch")
    return files


def context_sources(root, units, routes):
    """Resolve source pointers for S1 conflict flags. Do not treat annotations as events."""
    active = {u["segment_id"]: u for u in units if u["status"] in ACTIVE}
    refs = {}
    with closing(duckdb.connect(str(root / CFG["database"]), read_only=True)) as db:
        rows = db.execute("""
            SELECT segment_id, source_record_id, inspection_id, structure_source_record_ids,
                   maint_source_record_ids
            FROM read_parquet(?) WHERE route_id IN (SELECT unnest(?)) AND as_of_year=?
        """, [str(root / f"data/prediction_v2/operational_{ORIGIN}_v2.parquet"), list(routes), ORIGIN])
        for sid, source, inspection, structures, history in rows.fetchall():
            if sid not in active:
                continue
            unit = active[sid]
            if (source, inspection) != (unit["source_record_id"], unit["inspection_id"]):
                raise Rejected("snapshot_source_mismatch")
            unit["structure_refs"] = sorted(set(structures))
            unit["history_refs"] = sorted(set(history)) if unit["maintenance_conflict"] else []
            for ref in unit["structure_refs"] + unit["history_refs"]:
                if refs.setdefault(ref, unit["route_id"]) != unit["route_id"]:
                    raise Rejected("outside_scope")
        if any("structure_refs" not in u for u in active.values()):
            raise Rejected("snapshot_source_mismatch")
        if not refs:
            return {}
        entries = records(db.execute("""
            SELECT source_record_id, route_id, relative_path, file_sha256, sheet_name,
                   row_number, source_table_type, source_locator, transform_version
            FROM source_records WHERE source_record_id IN (SELECT unnest(?)) ORDER BY source_record_id
        """, [list(refs)]))
    if refs != {r["source_record_id"]: r["route_id"] for r in entries}:
        raise Rejected("unresolved_context_source")
    return {r["source_record_id"]: r for r in entries}


def reconcile(row, forecast, quarantined):
    """Project non-operational objects to location and provenance only."""
    result = {k: row[k] for k in (
        "route_id", "segment_id", "direction_code", "lane_code", "start_stake_m",
        "end_stake_m", "segment_length_m", "canonical", "grid_variant_status", "source_record_id",
        "inspection_id", "source_locator", "seg_insp_map_id", "transform_version", "relative_path",
        "file_sha256", "sheet_name", "row_number",
    )}
    result["evaluation_year"] = ORIGIN if row["canonical"] else None
    if not row["canonical"]:
        status = "historical_variant"
    elif row["segment_id"] in quarantined:
        status = "quality_blocked"
    elif not row["matches"]:
        status = "uncovered"
    elif (row["matches"] != 1 or not row["inspection_id"] or not row["file_sha256"]
          or row["match_method"] != "exact_lane_interval" or row["coverage_ratio"] != 1
          or row["confidence_status"] != "verified_lane_unit"):
        status = "source_conflict"
    elif row["pavement_type"] == "cement":
        status = "other_pavement"
    elif row["pavement_type"] != "asphalt":
        status = "source_conflict"
    elif forecast is None:
        status = "outside_snapshot"
    else:
        missing = [k for k in COMPONENTS if row[k] is None]
        mode = "pci_fallback" if missing else "full_5"
        identity = ("route_id", "lane_code", "direction_code", "source_record_id")
        if (row["pci_standard"] is None or mode != forecast["input_mode"]
                or any(row[k] != forecast[k] for k in identity)
                or any(row[k] != forecast["observed"][k] for k in COMPONENTS)):
            status = "source_conflict"
        else:
            status = mode
            result.update({k: row[k] for k in (
                *OBSERVED, "pavement_type", "inspection_date", "date_precision",
                "available_time_status", "coverage_ratio", "quality_flags",
            )})
            result.update({k: forecast[k] for k in (
                "thickness_conflict", "maintenance_conflict", "structure_time_unknown",
            )})
            result.update(missing_components=missing, component_extents_verified=False,
                          evidence_kind="observed_pqi_row", forecast_limit=(
                              "pci_trend_only" if missing else "full_5_not_prescreened"))
    if forecast is not None and status in ("historical_variant", "other_pavement", "quality_blocked"):
        raise Rejected("forbidden_snapshot_member")
    result["status"] = status
    return result


def summarize(route, units):
    rows = [r for r in units if r["canonical"]]
    if not rows:
        raise Rejected("empty_grid")
    lanes = defaultdict(list)
    for row in rows:
        if row["segment_length_m"] != row["end_stake_m"] - row["start_stake_m"]:
            raise Rejected("invalid_grid_length")
        lanes[row["direction_code"], row["lane_code"]].append((row["start_stake_m"], row["end_stake_m"]))
    gaps = False
    for intervals in lanes.values():
        end = route["start_stake_m"]
        for start, stop in sorted(intervals):
            if start < end or stop <= start or stop > route["end_stake_m"]:
                raise Rejected("invalid_grid_interval")
            gaps |= start > end
            end = stop
        gaps |= end != route["end_stake_m"]
    counts = Counter(r["status"] for r in rows)
    length = Counter()
    for row in rows:
        length[row["status"]] += row["segment_length_m"]
    return dict(route, grid_units=len(rows), grid_lane_m=sum(length.values()),
                lanes_in_grid=len(lanes), grid_has_gaps=gaps,
                scope_review=gaps or len(lanes) != route["lane_count"],
                units_by_status=dict(counts), lane_m_by_status=dict(length),
                variants=len(units)-len(rows))


def inventory(root, client, ctx: RunContext):
    ctx = RunContext.model_validate(ctx)
    if not ctx.allowed_routes:
        raise Rejected("outside_scope")
    for route in ctx.allowed_routes:
        authorize(ctx, "A1", "inventory_read", route)
    snapshot = release(root)
    if ctx.artifact_manifest != digest(snapshot):
        raise Rejected("release_mismatch")
    check_s1(client)
    base, rows = _grid(root, ctx.allowed_routes)
    quarantined = exclusions(root)
    by_route = defaultdict(list)
    for row in rows:
        by_route[row["route_id"]].append(row)
    units, summaries, pages = [], [], 0
    for route in base:
        rid = route["route_id"]
        grid = by_route[rid]
        ids = {r["segment_id"] for r in grid if r["canonical"]}
        forecasts, n = read_route(client, ctx, rid, ids)
        pages += n
        scope = [reconcile(row, forecasts.get(row["segment_id"]), quarantined) for row in grid]
        summaries.append(summarize(route, scope))
        units.extend(scope)
    sources = context_sources(root, units, ctx.allowed_routes)
    files = _file_hashes(root, [*base, *rows, *sources.values()])
    if snapshot != release(root):
        raise Rejected("release_mismatch")
    return dict(units=units, routes=summaries, context_sources=sources,
                raw_files=files, snapshot=snapshot, pages=pages)
