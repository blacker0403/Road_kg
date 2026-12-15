"""Unit and integration tests for Phase P5: Temporal Maintenance Knowledge Graph & Q01-Q14."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pavement_knowledge.config import find_project_root
from pavement_knowledge.graph.builder import IdempotentLocalGraphStore
from pavement_knowledge.graph.cypher_templates import (
    CYPHER_QUERY_TEMPLATES,
    generate_constraints_and_indexes_cypher,
)
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig, Neo4jGraphClient
from pavement_knowledge.ingestion.locator import fetch_excel_cell


@pytest.fixture(scope="module")
def root() -> Path:
    return find_project_root()


def test_p5_idempotent_graph_store_semantics() -> None:
    store = IdempotentLocalGraphStore()
    store.merge_node("Route", {"id": "S51_YUNLUO", "display_name": "云罗高速"}, "0.5.0-p5")
    store.merge_node("Lane", {"id": "LANE_S51_YUNLUO_UP_A", "lane_code": "A"}, "0.5.0-p5")
    store.merge_edge("HAS_LANE", "S51_YUNLUO", "LANE_S51_YUNLUO_UP_A", "HAS_LANE|S51_YUNLUO|LANE_S51_YUNLUO_UP_A|", {}, "0.5.0-p5")

    # Replay exact MERGE: node and edge counts must not increase
    store.merge_node("Route", {"id": "S51_YUNLUO", "display_name": "云罗高速"}, "0.5.0-p5")
    store.merge_edge("HAS_LANE", "S51_YUNLUO", "LANE_S51_YUNLUO_UP_A", "HAS_LANE|S51_YUNLUO|LANE_S51_YUNLUO_UP_A|", {}, "0.5.0-p5")
    assert len(store.nodes) == 2
    assert len(store.edges) == 1

    # Dangling tail and label conflict must be rejected
    with pytest.raises(ValueError, match="Dangling"):
        store.merge_edge("HAS_LANE", "S51_YUNLUO", "MISSING_LANE", "k2", {}, "0.5.0-p5")
    with pytest.raises(ValueError, match="Conflicting label"):
        store.merge_node("Segment", {"id": "S51_YUNLUO"}, "0.5.0-p5")


def test_p5_cypher_templates_and_offline_neo4j_honesty(root: Path) -> None:
    assert set(CYPHER_QUERY_TEMPLATES.keys()) == {f"Q{i:02d}" for i in range(1, 15)}
    for qid, spec in CYPHER_QUERY_TEMPLATES.items():
        cypher = spec["cypher"]
        assert "RETURN" in cypher
        for param in spec["parameters"]:
            assert f"${param}" in cypher, f"{qid} missing parameter ${param}"

    ddl = generate_constraints_and_indexes_cypher(["Route", "Segment", "Inspection", "Clause"])
    assert any("FOR (e:Entity) REQUIRE e.id IS UNIQUE" in s for s in ddl)

    # Unconfigured credentials must report not_executed_service_unavailable, never faking live import
    unconfigured_client = Neo4jGraphClient(Neo4jConfig(uri="bolt://127.0.0.1:7687", password=""))
    sync = unconfigured_client.import_graph(["Route"], {"Route": []}, {}, "0.5.0-p5")
    assert sync.executed is False
    assert sync.status == "not_executed_service_unavailable"


def test_p5_graph_artifacts_invariants_and_s51_subgraph(root: Path) -> None:
    graph_dir = root / "results/graph"
    stats = json.loads((graph_dir / "graph_stats.json").read_text(encoding="utf-8"))
    q_ver = json.loads((graph_dir / "q01_q14_verification.json").read_text(encoding="utf-8"))
    s51 = json.loads((graph_dir / "subgraph_s51_k36400_36800.json").read_text(encoding="utf-8"))

    # Global graph invariants
    inv = stats["quality_invariants"]
    assert inv["dangling_references"] == 0
    assert inv["duplicate_node_ids"] == 0
    assert inv["duplicate_edge_keys"] == 0
    assert inv["idempotent_merge_verified"] is True
    assert inv["synthetic_rules_in_graph"] == 0
    assert stats["active_node_labels"] == 22 + int("MaintenanceCase" in stats["node_counts"])
    assert stats["active_edge_types"] == 29 + sum(name in stats["edge_counts"] for name in ("PART_OF_CASE", "BASED_ON_EVENT"))
    assert stats["total_nodes"] > 300000
    assert stats["total_edges"] > 900000

    # Q01-Q14 verification checks
    assert set(q_ver.keys()) == {f"Q{i:02d}" for i in range(1, 15)}
    assert q_ver["Q01"]["row_count"] == 8
    assert q_ver["Q06"]["s6_events"] == []
    assert "严禁解释为确认未养护" in q_ver["Q06"]["s6_maintenance_history_status"]
    assert q_ver["Q07"]["cap_fog_seal_event_count"] == 0
    assert q_ver["Q10"]["queried_treatments"]["TRT_UTAC"]["cost_references"][0]["raw_unit"] == "元/m1"
    assert q_ver["Q10"]["queried_treatments"]["TRT_FINE_SURFACE_TREATMENT"]["status"] == "no_reference_in_cost_docx"

    # Q13 as-of=2021 must exclude 2024 and 2026 standards
    eff_2021_ids = {s["id"] for s in q_ver["Q13"]["effective_standards_at_2021"]}
    assert "STD_JTG_5142_2019" in eff_2021_ids
    assert "STD_JTGT_5142_01_2021" in eff_2021_ids
    assert "STD_JTG_5110_2023" not in eff_2021_ids
    assert "STD_JTGT_5310_2026" not in eff_2021_ids

    # Real S51 K36+400-36800 subgraph checks
    nodes_by_id = {n["id"]: n for n in s51["nodes"]}
    assert "MEVT_00687" in nodes_by_id
    assert "MEVT_00740" in nodes_by_id
    assert "TRT_HIGH_TOUGHNESS_ULTRA_THIN" in nodes_by_id

    # Verify no AFTER_INSPECTION edges exist for 2020 S51 events (same-year order unknown, 2019 pre-survey)
    s51_before_edges = [e for e in s51["edges"] if e["type"] == "BEFORE_INSPECTION"]
    s51_after_edges = [e for e in s51["edges"] if e["type"] == "AFTER_INSPECTION"]
    assert len(s51_after_edges) == 0
    assert len(s51_before_edges) > 0
    for e in s51_before_edges:
        insp_node = nodes_by_id[e["tail"]]
        assert insp_node["evaluation_year"] > 2020
        assert e["year_gap"] == insp_node["evaluation_year"] - 2020

    # End-to-end live Excel cell verification from subgraph provenance
    assert len(s51["verified_excel_cells"]) >= 2
    first_cell = s51["verified_excel_cells"][0]
    live = fetch_excel_cell(root, first_cell["source_locator"])
    assert "1.2cm高韧超薄磨耗层" in str(live.value)
