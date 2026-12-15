"""Independent checks against the released panel and exact spatial keys, before issuing tasks."""

from collections import Counter, defaultdict
from contextlib import closing

import duckdb

from pavement_knowledge.knowledge_v3.decision_context import ORIGIN, exclusions
from pavement_knowledge.prediction_v2 import CFG

from .inventory import ACTIVE
from .s1 import COMPONENTS
from .tools import Rejected, digest

# Independent of the segment_inspection_mapping join and of S1 pagination.
REFERENCE_SQL = """
SELECT s.segment_id, s.is_canonical_non_overlapping_grid, s.route_id,
       i.pavement_type, i.source_record_id, i.inspection_date, i.available_time_status,
       b.input_mode, b.source_record_id, i.pci_standard, i.rqi, i.rdi, i.pbi, i.sri,
       b.structure_effective_time_unknown, b.has_thickness_conflict, b.has_maint_conflict_le_t,
       b.structure_source_record_ids, b.maint_source_record_ids
FROM segment_master s
LEFT JOIN inspections i ON i.source_table_type='PQI' AND i.evaluation_year=?
    AND (s.route_id, s.direction_code, s.lane_code, s.start_stake_m, s.end_stake_m)
      = (i.route_id, i.direction_code, i.lane_code, i.start_stake_m, i.end_stake_m)
LEFT JOIN read_parquet(?) b ON s.segment_id=b.segment_id AND b.as_of_year=?
WHERE s.route_id IN (SELECT unnest(?))
"""


def reference(root, routes):
    with closing(duckdb.connect(str(root / CFG["database"]), read_only=True)) as db:
        panel = root / f"data/prediction_v2/operational_{ORIGIN}_v2.parquet"
        rows = db.execute(REFERENCE_SQL, [ORIGIN, str(panel), ORIGIN, list(routes)]).fetchall()
    blocked = exclusions(root)
    expected, requirements = {}, {}

    def add(sid, kind, gaps, refs):
        requirements[sid, kind] = (tuple(sorted(gaps)), tuple(sorted(set(refs))))

    for row in rows:
        sid, canonical, rid, surface, ref, inspected, filing, mode, panel_ref = row[:9]
        if sid in expected:
            raise Rejected("ambiguous_reference")
        if not canonical:
            expected[sid] = (rid, "historical_variant", None)
            continue
        if sid in blocked:
            status = "quality_blocked"
        elif not ref:
            status = "uncovered"
        elif surface == "cement":
            status = "other_pavement"
        elif not mode:
            status = "outside_snapshot"
        elif ref != panel_ref or surface != "asphalt" or row[9] is None:
            status = "source_conflict"
        else:
            missing = [name for name, value in zip(COMPONENTS, row[9:14]) if value is None]
            status = "pci_fallback" if missing else "full_5"
            if mode != status:
                raise Rejected("reference_mode_conflict")
            if missing:
                add(sid, "components", missing, [ref])
            provenance = ["component_extents"]
            if inspected is None:
                provenance.append("inspection_date")
            if filing != "verified":
                provenance.append("filing_date")
            add(sid, "provenance", provenance, [ref])
            structure = (["structure_time_unknown"] if row[14] else [])
            if row[15]:
                structure.append("thickness_conflict")
            if structure:
                add(sid, "structure", structure, row[17])
            if row[16]:
                add(sid, "maintenance", ["maintenance_conflict"], row[18])
        if status not in ACTIVE:
            add(sid, status, [status], [ref] if ref else [])
        expected[sid] = (rid, status, ref)
    return expected, requirements


def verify_partition(groups, required):
    """Re-expand each saved group by key. Check membership, binding and references."""
    for key, table in (("task_id", "tasks"), ("fixed_group_id", "fixed_groups")):
        buckets = defaultdict(list)
        for member in groups["members"]:
            buckets[member[key]].append(member)
        actual = {}
        for group in groups[table]:
            members = buckets.pop(group[key], [])
            if not members or len(members) != group["member_count"] or digest(members) != group["evidence_hash"]:
                raise Rejected("membership_mismatch")
            for row in members:
                if any(row[k] != group[k] for k in ("task_id", "kind", "route_id", "gaps")):
                    raise Rejected("group_scope_mismatch")
                if table == "fixed_groups" and any(row[k] != group[k] for k in ("direction_code", "lane_code")):
                    raise Rejected("lane_scope_mismatch")
                item = (row["subject_id"], row["kind"])
                if item in actual:
                    raise Rejected("duplicate_obligation")
                actual[item] = (tuple(sorted(row["gaps"])), tuple(row["source_refs"]))
        if buckets or actual != required:
            raise Rejected("missing_or_extra_evidence")


def audit(root, data, groups):
    expected, required = reference(root, [route["route_id"] for route in data["routes"]])
    actual = {}
    for unit in data["units"]:
        actual[unit["segment_id"]] = unit["route_id"], unit["status"], unit["source_record_id"]
        if unit["status"] not in ACTIVE and set(unit).intersection((*COMPONENTS, "pqi", "pwi")):
            raise Rejected("blocked_value_exposed")
    if actual != expected or len(actual) != len(data["units"]):
        raise Rejected("disposition_mismatch")
    for route in data["routes"]:
        gaps = ["assessment_scope"]
        if route["lanes_in_grid"] != route["lane_count"] or route["grid_has_gaps"]:
            gaps.append("grid_lane_scope")
        required[route["route_id"], "scope"] = (tuple(gaps), (route["source_record_id"],))
    verify_partition(groups, required)
    counts = Counter(status for _, status, _ in expected.values())
    return dict(dispositions=dict(counts), reconciled=len(expected), required=len(required),
                fixed_groups=len(groups["fixed_groups"]), file_groups=len(groups["tasks"]),
                coverage_mismatches=0, disposition_mismatches=0, blocked_value_exposures=0)
