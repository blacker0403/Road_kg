import json

import duckdb
import pytest

from pavement_knowledge.knowledge_eval import eval_k5_cases as cases
from pavement_knowledge.knowledge_eval import sources


def test_case_oracle_pairs_by_year_and_checks_children_before_grade_filter(monkeypatch):
    direct = {("pqi", 2025), ("pci2", 2024)}
    monkeypatch.setattr(sources, "seed_quality_keys", lambda: direct)
    with duckdb.connect() as db:
        assert sources.blocked_keys(db) == direct
        db.execute("""CREATE TABLE inspections AS SELECT * FROM (VALUES
            ('pci', 'pqi', 2025), ('pci2', 'pqi2', 2024), ('different', 'pqi', 2023))
            AS t(inspection_id, paired_pqi_inspection_id, evaluation_year)""")
        keys = sources.blocked_keys(db)
    assert keys == direct | {("pci", 2025), ("pqi2", 2024)}
    parent = {"before_eval_year": 2023, "after_eval_year": 2025, "case_quality_grade": "B"}
    child = dict(parent, case_quality_grade="C", after_pci_inspection_id="pci", parent_case_id="parent")
    other_year = dict(child, after_eval_year=2024)
    cases._tag_h1({"parent": parent, "child": child, "other": other_year}, keys, direct)
    assert "h1_hits" not in other_year
    assert parent["h1_kind"] == "parent_corridor" and child["h1_kind"] == "paired_pci"
    assert [h["child_case_id"] for h in parent["h1_hits"]] == ["child"]


def test_paired_h1_never_enters_local_fixture(tmp_path):
    cfg = json.loads((cases.CONFIG / "case_retrieval_suite.json").read_bytes())
    ref, keys = cases._load_reference(cases.mounted_database())
    paired = {k for k, r in ref.items() if r.get("h1_kind") == "paired_pci"}
    assert len(paired) == 10 and paired.isdisjoint(cfg["local_source_case_ids"])
    assert len(cfg["local_source_case_ids"]) == 144
    for k in paired:
        with pytest.raises(ValueError, match=k):
            cases._local(tmp_path, {"local_source_case_ids": [k]}, ref, keys)
    assert not any(tmp_path.iterdir())
