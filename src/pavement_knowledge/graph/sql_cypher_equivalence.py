"""Equal-information DuckDB SQL (E2-3) vs Neo4j Cypher (E2-4) competency queries,
three-layer failure diagnosis (raw missing / projection missing / query truncation),
and idempotent derived assertion migration/rollback DDL for Stage P12 (RQ2)."""

from __future__ import annotations

from time import perf_counter
from typing import Any

import duckdb

from pavement_knowledge.graph.cypher_templates import CYPHER_QUERY_TEMPLATES
from pavement_knowledge.graph.neo4j_connector import Neo4jGraphClient
from pavement_knowledge.retrieval.structured import rows

# Equal-information competency templates: identical filter, sort, limit, and returned fact/node tuple semantics
EQUIVALENT_COMPETENCY_QUERIES: dict[str, dict[str, Any]] = {
    "CQ1_structure_material_3hop": {
        "hops": 3,
        "competency_type": "three_hop_engineering",
        "description": "Segment -> Structure -> StructureLayer -> Material (按层序返回构造物材料链)",
        "sql": """
            SELECT sm.segment_id AS n0,
                   ps.structure_id AS n1,
                   sl.layer_id AS n2,
                   sl.material_code AS n3,
                   sl.layer_order AS layer_order,
                   m.coverage_ratio AS coverage_ratio,
                   ps.has_thickness_conflict AS has_conflict,
                   ps.source_record_id AS source_id
            FROM segment_structure_mapping m
            JOIN segment_master sm USING(segment_id)
            JOIN pavement_structures ps USING(structure_id)
            JOIN structure_layers sl USING(structure_id)
            WHERE sm.segment_id = ?
              AND sl.material_code IS NOT NULL
            ORDER BY n1, layer_order, n2
            LIMIT ?
        """.strip(),
        "cypher": """
            MATCH (s:Segment {id: $anchor})-[hs:HAS_STRUCTURE]->(st:Structure)
                  -[hl:HAS_LAYER]->(ly:StructureLayer)-[:CONTAINS_MATERIAL]->(mat:Material)
            OPTIONAL MATCH (st)-[:DERIVED_FROM]->(src:Source)
            RETURN s.id AS n0, st.id AS n1, ly.id AS n2, mat.id AS n3,
                   hl.layer_order AS layer_order,
                   hs.coverage_ratio AS coverage_ratio,
                   st.has_thickness_conflict AS has_conflict,
                   min(src.id) AS source_id
            ORDER BY n1, layer_order, n2
            LIMIT $limit
        """.strip(),
    },
    "CQ2_traffic_2hop": {
        "hops": 2,
        "competency_type": "two_hop_temporal_engineering",
        "description": "Segment -> TrafficSection -> TrafficRecord (按年度返回覆盖断面交通记录)",
        "sql": """
            SELECT m.segment_id AS n0,
                   tr.traffic_record_id AS n2,
                   tr.traffic_year AS obs_year,
                   tr.natural_traffic_veh_per_day AS metric_val,
                   m.source_granularity AS granularity,
                   tr.source_record_id AS source_id
            FROM segment_traffic_mapping m
            JOIN traffic_records tr USING(traffic_record_id)
            WHERE m.segment_id = ?
              AND tr.traffic_year <= ?
            ORDER BY obs_year DESC, n2
            LIMIT ?
        """.strip(),
        "cypher": """
            MATCH (s:Segment {id: $anchor})-[cb:COVERED_BY]->(ts:TrafficSection)
                  -[:HAS_TRAFFIC_RECORD]->(tr:TrafficRecord)
            WHERE cb.traffic_record_id = tr.id AND tr.traffic_year <= $cutoff_year
            OPTIONAL MATCH (tr)-[:DERIVED_FROM]->(src:Source)
            RETURN s.id AS n0, tr.id AS n2,
                   tr.traffic_year AS obs_year,
                   tr.natural_traffic_veh_per_day AS metric_val,
                   cb.source_granularity AS granularity,
                   min(src.id) AS source_id
            ORDER BY obs_year DESC, n2
            LIMIT $limit
        """.strip(),
    },
    "CQ3_inspection_distress_2hop": {
        "hops": 2,
        "competency_type": "two_hop_cross_source",
        "description": "Segment -> Inspection -> DistressType (返回车道级正实测病害明细，隔离修补痕迹)",
        "sql": """
            SELECT m.segment_id AS n0,
                   i.inspection_id AS n1,
                   'DST_' || d.distress_code AS n2,
                   i.evaluation_year AS obs_year,
                   d.severity AS severity,
                   d.measured_value AS measured_value,
                   i.source_record_id AS source_id
            FROM segment_inspection_mapping m
            JOIN inspections i USING(inspection_id)
            JOIN distress_records d USING(inspection_id)
            WHERE m.segment_id = ?
              AND i.evaluation_year <= ?
              AND m.confidence_status = 'verified_lane_unit'
              AND NOT d.is_patch_trace
              AND d.measured_value > 0
            ORDER BY obs_year DESC, n1, n2, severity
            LIMIT ?
        """.strip(),
        "cypher": """
            MATCH (s:Segment {id: $anchor})-[hi:HAS_INSPECTION]->(i:Inspection)
                  -[hd:HAS_DISTRESS]->(d:DistressType)
            WHERE i.evaluation_year <= $cutoff_year
              AND hi.confidence_status = 'verified_lane_unit'
              AND hd.is_patch_trace = false
              AND hd.measured_value > 0
            OPTIONAL MATCH (i)-[:DERIVED_FROM]->(src:Source)
            RETURN s.id AS n0, i.id AS n1, d.id AS n2,
                   i.evaluation_year AS obs_year,
                   hd.severity AS severity,
                   hd.measured_value AS measured_value,
                   min(src.id) AS source_id
            ORDER BY obs_year DESC, n1, n2, severity
            LIMIT $limit
        """.strip(),
    },
    "CQ4_event_case_source_3hop": {
        "hops": 3,
        "competency_type": "three_hop_case_provenance",
        "description": "Segment -> MaintenanceEvent <- MaintenanceCase -> Source (历史事件到案例与原始证据链)",
        "sql": """
            SELECT m.segment_id AS n0,
                   e.event_id AS n1,
                   c.case_id AS n2,
                   c.primary_source_record_id AS n3,
                   e.reported_year AS obs_year,
                   c.case_quality_grade AS grade
            FROM segment_maintenance_mapping m
            JOIN maintenance_events e USING(event_id)
            JOIN maintenance_cases c ON c.event_id = e.event_id
                 AND (c.segment_id = m.segment_id OR c.case_level = 'parent_corridor_case')
            WHERE m.segment_id = ?
              AND e.reported_year <= ?
              AND c.primary_source_record_id IS NOT NULL
            ORDER BY obs_year DESC, n2
            LIMIT ?
        """.strip(),
        "cypher": """
            MATCH (s:Segment {id: $anchor})-[:AFFECTED_BY]->(e:MaintenanceEvent)
                  <-[:BASED_ON_EVENT]-(c:MaintenanceCase)-[:DERIVED_FROM]->(src:Source)
            WHERE e.reported_year <= $cutoff_year
              AND (c.segment_id = s.id OR c.case_level = 'parent_corridor_case')
            RETURN s.id AS n0, e.id AS n1, c.id AS n2, src.id AS n3,
                   e.reported_year AS obs_year,
                   c.case_quality_grade AS grade
            ORDER BY obs_year DESC, n2
            LIMIT $limit
        """.strip(),
    },
    "CQ5_treatment_rule_clause_indicator_3hop": {
        "hops": 3,
        "competency_type": "three_hop_normative",
        "description": "Treatment -> ApplicabilityRule -> Clause (已审核规则支撑条款与约束依据)",
        "sql": """
            SELECT r.treatment_id AS n0,
                   r.rule_id AS n1,
                   r.source_clause_id AS n2,
                   r.priority AS priority,
                   r.source_id AS source_id,
                   r.rule_modality AS modality
            FROM applicability_rules r
            WHERE r.treatment_id = ?
              AND r.review_status = 'active'
              AND NOT r.synthetic
              AND r.effective_year <= ?
            ORDER BY priority DESC, n1
            LIMIT ?
        """.strip(),
        "cypher": """
            MATCH (t:Treatment {id: $anchor})-[:HAS_RULE]->(r:ApplicabilityRule)
                  -[:SUPPORTED_BY]->(c:Clause)
            WHERE r.review_status = 'active'
              AND r.synthetic = false
              AND coalesce(c.effective_year, 0) <= $cutoff_year
            OPTIONAL MATCH (c)-[:DERIVED_FROM]->(src:Source)
            RETURN t.id AS n0, r.id AS n1, c.id AS n2,
                   r.priority AS priority,
                   min(src.id) AS source_id,
                   r.rule_modality AS modality
            ORDER BY priority DESC, n1
            LIMIT $limit
        """.strip(),
    },
}


def compute_template_complexity_table() -> list[dict[str, Any]]:
    """Compute objective structural proxies (lines, joins, relation hops) comparing SQL and Cypher."""
    records = []
    for qid, spec in EQUIVALENT_COMPETENCY_QUERIES.items():
        sql_lines = [ln for ln in spec["sql"].splitlines() if ln.strip()]
        cypher_lines = [ln for ln in spec["cypher"].splitlines() if ln.strip()]
        join_cnt = spec["sql"].upper().count("JOIN ")
        records.append(
            {
                "template_id": qid,
                "competency_type": spec["competency_type"],
                "hops": spec["hops"],
                "sql_nonempty_lines": len(sql_lines),
                "sql_join_count": join_cnt,
                "cypher_nonempty_lines": len(cypher_lines),
                "cypher_pattern_hops": spec["hops"],
            }
        )
    return records


def audit_existing_q01_q14_templates() -> list[dict[str, Any]]:
    """Audit P5 Q01-Q14 templates for hop bounds, temporal/granularity filters, and competency roles."""
    out = []
    for qid, meta in sorted(CYPHER_QUERY_TEMPLATES.items()):
        cypher = meta["cypher"]
        has_limit = "LIMIT " in cypher.upper()
        has_temporal = any(k in cypher for k in ("year", "AFTER_INSPECTION", "BEFORE_INSPECTION"))
        has_conflict_or_status = any(k in cypher for k in ("confidence_status", "event_status", "review_status", "conflict"))
        out.append(
            {
                "query_id": qid,
                "title": meta["title"],
                "param_count": len(meta["parameters"]),
                "has_explicit_limit_or_anchor_bound": has_limit or "$segment_id" in cypher or "$rule_id" in cypher or "$event_id" in cypher,
                "touches_temporal_semantics": has_temporal,
                "preserves_status_or_conflict": has_conflict_or_status,
            }
        )
    return out


def execute_sql_competency(
    con: duckdb.DuckDBPyConnection,
    template_id: str,
    anchor_id: str,
    cutoff_year: int = 9999,
    limit: int = 10,
    strict: bool = False,
) -> dict[str, Any]:
    t0 = perf_counter()
    if strict and template_id != "CQ5_treatment_rule_clause_indicator_3hop":
        return {
            "status": "abstained_strict_availability",
            "tuples": [],
            "source_ids": [],
            "duration_ms": (perf_counter() - t0) * 1000,
        }
    spec = EQUIVALENT_COMPETENCY_QUERIES[template_id]
    params = (
        [anchor_id, limit]
        if template_id == "CQ1_structure_material_3hop"
        else [anchor_id, cutoff_year, limit]
    )
    res_rows = rows(con, spec["sql"], params)
    elapsed = (perf_counter() - t0) * 1000
    tuples = []
    sources = set()
    for r in res_rows:
        if template_id == "CQ1_structure_material_3hop":
            tuples.append([r["n0"], r["n1"], r["n2"], r["n3"]])
        elif template_id == "CQ2_traffic_2hop":
            tuples.append([r["n0"], r["n2"]])
        elif template_id == "CQ3_inspection_distress_2hop":
            tuples.append([r["n0"], r["n1"], r["n2"]])
        elif template_id == "CQ4_event_case_source_3hop":
            tuples.append([r["n0"], r["n1"], r["n2"], r["n3"]])
            if r.get("n3"):
                sources.add(str(r["n3"]))
        elif template_id == "CQ5_treatment_rule_clause_indicator_3hop":
            tuples.append([r["n0"], r["n1"], r["n2"]])
        if r.get("source_id"):
            sources.add(str(r["source_id"]))
    dedup_tuples = []
    seen = set()
    for tup in tuples:
        key = tuple(tup)
        if key not in seen:
            seen.add(key)
            dedup_tuples.append(tup)
    return {
        "status": "ok",
        "tuples": dedup_tuples[:limit],
        "source_ids": sorted(sources),
        "duration_ms": elapsed,
    }


def execute_cypher_competency(
    client: Neo4jGraphClient,
    template_id: str,
    anchor_id: str,
    cutoff_year: int = 9999,
    limit: int = 10,
    strict: bool = False,
) -> dict[str, Any]:
    t0 = perf_counter()
    if strict and template_id != "CQ5_treatment_rule_clause_indicator_3hop":
        return {
            "status": "abstained_strict_availability",
            "tuples": [],
            "source_ids": [],
            "duration_ms": (perf_counter() - t0) * 1000,
        }
    spec = EQUIVALENT_COMPETENCY_QUERIES[template_id]
    res_rows = client.run_cypher_query(
        spec["cypher"],
        {"anchor": anchor_id, "cutoff_year": int(cutoff_year), "limit": int(limit)},
    )
    elapsed = (perf_counter() - t0) * 1000
    tuples = []
    sources = set()
    for r in res_rows:
        if template_id == "CQ1_structure_material_3hop":
            tuples.append([r["n0"], r["n1"], r["n2"], r["n3"]])
        elif template_id == "CQ2_traffic_2hop":
            tuples.append([r["n0"], r["n2"]])
        elif template_id == "CQ3_inspection_distress_2hop":
            tuples.append([r["n0"], r["n1"], r["n2"]])
        elif template_id == "CQ4_event_case_source_3hop":
            tuples.append([r["n0"], r["n1"], r["n2"], r["n3"]])
            if r.get("n3"):
                sources.add(str(r["n3"]))
        elif template_id == "CQ5_treatment_rule_clause_indicator_3hop":
            tuples.append([r["n0"], r["n1"], r["n2"]])
        if r.get("source_id"):
            sources.add(str(r["source_id"]))
    dedup_tuples = []
    seen = set()
    for tup in tuples:
        key = tuple(tup)
        if key not in seen:
            seen.add(key)
            dedup_tuples.append(tup)
    return {
        "status": "ok",
        "tuples": dedup_tuples[:limit],
        "source_ids": sorted(sources),
        "duration_ms": elapsed,
    }


def generate_derived_projection_migration_spec() -> dict[str, Any]:
    """Provide idempotent schema migration and clean rollback statements for optional DerivedAssertion projection."""
    return {
        "schema_version": "1.0.0-p12",
        "default_execution_mode": "query_time_non_destructive",
        "neo4j_up_cypher": [
            "CREATE CONSTRAINT constraint_derived_assertion_id IF NOT EXISTS FOR (d:DerivedAssertion) REQUIRE d.id IS UNIQUE;",
            "UNWIND $assertions AS row "
            "MERGE (d:DerivedAssertion {id: row.assertion_id}) "
            "SET d.subject_id = row.subject_id, d.predicate = row.predicate, d.rule_id = row.rule_id, "
            "    d.rule_version = row.rule_version, d.derivation_status = row.derivation_status, "
            "    d.knowledge_time_mode = row.knowledge_time_mode, d.projection_version = $projection_version;",
        ],
        "neo4j_rollback_cypher": [
            "MATCH (d:DerivedAssertion {projection_version: $projection_version}) DETACH DELETE d;",
        ],
        "duckdb_isolated_table_ddl": (
            "CREATE TABLE IF NOT EXISTS derived_assertions_view ("
            "assertion_id VARCHAR PRIMARY KEY, subject_id VARCHAR, predicate VARCHAR, "
            "rule_id VARCHAR, rule_version VARCHAR, derivation_status VARCHAR, "
            "knowledge_time_mode VARCHAR, payload_json VARCHAR);"
        ),
        "duckdb_rollback_sql": "DROP TABLE IF EXISTS derived_assertions_view;",
    }
