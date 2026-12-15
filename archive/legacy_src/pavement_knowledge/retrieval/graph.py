import re
from datetime import date

from neo4j.exceptions import Neo4jError, DriverError
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig, Neo4jGraphClient

# Each traversal starts at one indexed entity. No unbounded expansion.
PATHS = {
    "Segment": [
        "[:HAS_STRUCTURE]->(b:Structure)-[:HAS_LAYER]->(c:StructureLayer)-[:CONTAINS_MATERIAL]->(d:Material)",
        "[:COVERED_BY]->(b:TrafficSection)-[:HAS_TRAFFIC_RECORD]->(c:TrafficRecord)",
        "[:HAS_INSPECTION]->(b:Inspection)-[:DERIVED_FROM]->(c:Source)",
        "[:AFFECTED_BY]->(b:MaintenanceEvent)<-[:BASED_ON_EVENT]-(c:MaintenanceCase)-[:DERIVED_FROM]->(d:Source)",
    ],
    "Treatment": [
        "[:HAS_RULE]->(b:ApplicabilityRule)-[:SUPPORTED_BY]->(c:Clause)-[:EVALUATES_INDICATOR]->(d:PerformanceIndicator)",
        "[:APPLICABLE_TO]->(b:DistressType)",
    ],
    "DistressType": [
        "<-[:APPLICABLE_TO]-(b:Treatment)-[:HAS_RULE]->(c:ApplicabilityRule)-[:SUPPORTED_BY]->(d:Clause)"
    ],
    "Route": ["[:HAS_SEGMENT]->(b:Segment)"],
}


def paths(
    root, anchors, hops, limit, cutoff, strict,
    *, inspection_years=(), preferred_inspection_types=(),
):
    """Retrieve bounded paths with observation-year and table preferences for inspections."""
    if hops not in (1, 2, 3):
        raise ValueError("hops must be 1..3")
    if strict:
        # Graph projections omit row-level availability and clause version intervals.
        return {"status": "temporal_filter_deferred_to_facts_and_clauses", "paths": []}
    cutoff_date = date.fromisoformat(cutoff) if cutoff else None
    year = (
        cutoff_date.year - int((cutoff_date.month, cutoff_date.day) != (12, 31))
        if cutoff_date else 9999
    )
    params = {
        "limit": limit,
        "cutoff": cutoff,
        "end_key": "valid_to",
        "year": year,
        "inspection_years": list(inspection_years),
        "preferred_inspection_types": list(preferred_inspection_types),
    }
    client = Neo4jGraphClient(Neo4jConfig.from_env(root))
    found = {}
    try:
        for label, ident in anchors:
            for expression in PATHS[label]:
                if expression.startswith("["):
                    expression = "-" + expression
                steps = re.findall(r"(?:<-|-)\[:\w+\](?:->|-)\(\w+:\w+\)", expression)
                path = ""
                for step in steps[:hops]:
                    path += step
                    inspection = steps[0].startswith("-[:HAS_INSPECTION]")
                    year_filter = (
                        "AND (size($inspection_years) = 0 OR b.evaluation_year IN $inspection_years) "
                        if inspection else ""
                    )
                    priority = (
                        "CASE WHEN b.source_table_type IN $preferred_inspection_types THEN 0 ELSE 1 END, "
                        "CASE WHEN relationships(p)[0].confidence_status = 'verified_lane_unit' THEN 0 ELSE 1 END, "
                        "b.evaluation_year DESC, "
                        if inspection and (inspection_years or preferred_inspection_types) else ""
                    )
                    query = (
                        f"MATCH p=(a:{label} {{id:$anchor}}){path} "
                        "WHERE all(n IN nodes(p) WHERE $cutoff IS NULL OR ("
                        "coalesce(n.evaluation_year,n.reported_year,n.traffic_year,n.after_eval_year,0)<=$year "
                        "AND coalesce(n.after_eval_year,0)<=$year "
                        "AND (NOT (n:Clause OR n:ApplicabilityRule) OR (n.valid_from IS NOT NULL AND n.valid_from <= $cutoff AND (n[$end_key] IS NULL OR n[$end_key] >= $cutoff))))) "
                        "AND all(n IN nodes(p) WHERE NOT (n:Clause OR n:ApplicabilityRule) OR n.review_status IN ['active','approved']) "
                        f"{year_filter}"
                        "RETURN [n IN nodes(p)|n.id] AS nodes,[r IN relationships(p)|r.edge_key] AS edges, "
                        "[r IN relationships(p)|type(r)] AS relations, "
                        "[r IN relationships(p)|r.confidence_status] AS confidence, "
                        "[r IN relationships(p)|{source_id:r.evidence_source_id, locator:r.source_locator}] AS evidence "
                        f"ORDER BY {priority}edges LIMIT $limit"
                    )
                    for row in client.run_cypher_query(
                        query, {**params, "anchor": ident}
                    ):
                        found[tuple(row["edges"])] = row
    except (Neo4jError, DriverError, OSError) as exc:
        return {
            "status": "service_error",
            "error_type": type(exc).__name__,
            "paths": [],
        }
    return {"status": "ok", "paths": list(found.values())}
