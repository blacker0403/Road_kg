"""Unit and integration tests for Stage P14 Normative Clause Relations & Expansion Retrieval (RQ4)."""

from __future__ import annotations

import json

from pavement_knowledge.config import find_project_root
from pavement_knowledge.retrieval.clause_graph import (
    build_and_audit_clause_edges,
    clause_allowed_at_query_scope,
)


def test_p14_mislabeled_rural_standard_and_strict_cutoff_blocked_at_every_hop():
    root = find_project_root()
    edges, adj = build_and_audit_clause_edges(root)
    assert len(edges) >= 100

    # Zero approved edges may originate from or point to STD_JTG_5210_2018 (mislabeled rural JTG 5211-2024)
    for e in edges:
        if e["review_status"] == "approved":
            assert not e["from_clause_id"].startswith("CLS_JTG_5210_2018")
            assert not e["to_clause_id"].startswith("CLS_JTG_5210_2018")
            assert not e["to_clause_id"].startswith("EXT_STD_")

    # Verify per-hop cutoff check blocks 2021 standard when querying strict_as_of 2020-12-31
    standards = {
        "STD_JTGT_5142_01_2021": {
            "id": "STD_JTGT_5142_01_2021",
            "standard_code": "JTG/T 5142-01-2021",
            "review_status": "approved",
            "highway_grades_applicable": ["expressway"],
            "publish_date": "2021-08-17",
        }
    }
    clause_2021 = {
        "id": "CLS_JTGT_5142_01_2021_0086_5_2_5",
        "standard_id": "STD_JTGT_5142_01_2021",
        "review_status": "approved",
        "pavement_type": "asphalt",
        "valid_from": "2021-12-01",
    }
    assert (
        clause_allowed_at_query_scope(
            clause_2021, standards, cutoff="2020-12-31", strict=True
        )
        is False
    )
    assert (
        clause_allowed_at_query_scope(
            clause_2021, standards, cutoff="2022-01-01", strict=True
        )
        is True
    )


def test_p14_evaluation_artifacts_and_zero_violations():
    root = find_project_root()
    p14_dir = root / "results/research/standard_retrieval"
    manifest_file = p14_dir / "run_manifest.json"
    assert manifest_file.is_file(), "Run scripts/experiments/evaluate_standard_retrieval.py first"
    manifest = json.loads(manifest_file.read_text("utf-8"))

    assert manifest["gate_status"] == "PASS"
    assert manifest["total_version_or_scope_violations"] == 0
    assert manifest["clause_edges_approved"] >= 100
    assert (
        manifest["neo4j_migration_verification"]["final_imported"]
        == manifest["neo4j_migration_verification"]["idempotent_replay"]
    )
