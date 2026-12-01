from pathlib import Path

from pavement_knowledge.retrieval import graph


def test_inspection_year_and_table_applied_before_path_cap(monkeypatch):
    queries = []

    class FakeClient:
        def __init__(self, config):
            pass

        def run_cypher_query(self, query, parameters):
            queries.append((query, parameters))
            return []

    monkeypatch.setattr(graph, "Neo4jGraphClient", FakeClient)
    result = graph.paths(
        Path.cwd(), [("Segment", "S1")], 2, 1, "2024-06-01", False,
        inspection_years=[2022, 2023], preferred_inspection_types=["PQI"],
    )

    assert result == {"status": "ok", "paths": []}
    inspection_queries = [pair for pair in queries if "[:HAS_INSPECTION]" in pair[0]]
    assert len(inspection_queries) == 2
    for query, parameters in inspection_queries:
        assert parameters["inspection_years"] == [2022, 2023]
        assert parameters["preferred_inspection_types"] == ["PQI"]
        assert parameters["year"] == 2023
        assert parameters["limit"] == 1
        assert query.index("b.evaluation_year IN $inspection_years") < query.index("RETURN")
        assert query.index("ORDER BY CASE WHEN b.source_table_type") < query.index("LIMIT $limit")

    other_queries = [query for query, _ in queries if "[:HAS_INSPECTION]" not in query]
    assert all("$inspection_years" not in query for query in other_queries)


def test_strict_graph_declines_when_availability_metadata_is_missing(monkeypatch):
    def unexpected_connection(*args):
        raise AssertionError("Strict historical queries should decline before Bolt access")

    monkeypatch.setattr(graph, "Neo4jGraphClient", unexpected_connection)
    result = graph.paths(
        Path.cwd(), [("Segment", "S1")], 2, 1, "2024-12-31", True,
        inspection_years=[2024], preferred_inspection_types=["PQI"],
    )

    assert result == {"status": "temporal_filter_deferred_to_facts_and_clauses", "paths": []}
