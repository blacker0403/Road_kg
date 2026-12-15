"""Unit and integration tests for Phase P4: Standards, Distresses, Treatments, Cost/Life, and Rules."""

from __future__ import annotations

import csv
import hashlib
import json
from copy import deepcopy
from pathlib import Path

import duckdb
import pyarrow.parquet as pq
import pytest
import yaml

from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.knowledge_extraction.rules_engine import (
    evaluate_treatment_rules,
    validate_condition_ast,
    validate_rule_record,
)


@pytest.fixture(scope="module")
def root() -> Path:
    return find_project_root()


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_p4_raw_and_standard_files_sha256_untouched(root: Path) -> None:
    cfg = load_config(root=root)
    manifest_path = root / cfg.paths.audit_output_dir / "source_manifest.csv"
    with manifest_path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 137
    # Spot-check all non-Excel standard/reference files + sample Excel files
    checked = 0
    for r in rows:
        if not r["relative_path"].endswith(".xlsx") or checked < 15:
            p = root / r["relative_path"]
            assert p.exists(), f"Missing {p}"
            assert hashlib.sha256(p.read_bytes()).hexdigest() == r["sha256"]
            checked += 1


def test_p4_standards_and_clauses_audit_integrity(root: Path) -> None:
    processed = root / "data/processed"
    standards = _load_jsonl(processed / "standards.jsonl")
    clauses = _load_jsonl(processed / "clauses.jsonl")

    assert len(standards) == 9
    std_map = {s["id"]: s for s in standards}

    # Critical conflict catch: JTG 5210-2018.md actually contains JTG 5211-2024 Rural Highway standard
    s5210 = std_map["STD_JTG_5210_2018"]
    assert s5210["claimed_standard_code"] == "JTG 5210-2018"
    assert s5210["standard_code"] == "JTG 5211-2024"
    assert s5210["has_filename_content_conflict"] is True
    assert s5210["review_status"] == "conflict"

    # Effective year checks for as-of historical filtering
    assert std_map["STD_JTGT_5310_2026"]["effective_year"] == 2026
    assert std_map["STD_JTG_5110_2023"]["effective_year"] == 2024
    assert std_map["STD_JTG_5142_2019"]["supersedes_code"] == "JTJ 073.2-2001"

    # Guangdong measure lacks issue date -> must not be marked unconditionally effective/approved
    gd = std_map["STD_GD_EXPRESSWAY_ADMIN"]
    assert gd["publish_date"] is None
    assert gd["review_status"] == "pending_review"

    # Clause hierarchy & context links
    assert len(clauses) > 2000
    clause_ids = {c["id"] for c in clauses}
    assert len(clause_ids) == len(clauses)
    for c in clauses:
        assert c["raw_text"].strip()
        assert c["page_or_location"].strip()
        if c["standard_id"] == "STD_JTG_5210_2018":
            assert c["review_status"] == "conflict"
        if c["parent_clause_id"] is not None:
            assert c["parent_clause_id"] in clause_ids
            assert c["parent_clause_id"] != c["id"]


def test_p4_distress_and_treatment_knowledge_constraints(root: Path) -> None:
    processed = root / "data/processed"
    distress = _load_jsonl(processed / "distress_knowledge.jsonl")
    treatments = _load_jsonl(processed / "treatment_knowledge.jsonl")

    assert len(distress) == 25
    assert sum(1 for d in distress if d["pavement_type"] == "asphalt") == 13
    assert sum(1 for d in distress if d["pavement_type"] == "cement") == 12
    for d in distress:
        assert "非具体路段确诊结论" in d["potential_causes_note"] or "严禁当作对具体路段的确诊结论" in d["potential_causes_note"]
        for ct in d["conditional_treatments"]:
            assert ct["is_unconditional_recommendation"] is False
            assert ct["evidence_source_id"].startswith("CLS_")

    # First 17 must be historical event treatments, followed by 14 reference/dictionary extensions
    assert len(treatments) == 31
    hist_flags = [t["in_historical_data"] for t in treatments]
    assert hist_flags[:17] == [True] * 17
    assert hist_flags[17:] == [False] * 14

    t_map = {t["id"]: t for t in treatments}
    assert t_map["TRT_UNVERIFIED_4CM_GAC16"]["review_status"] == "pending_review"
    assert t_map["TRT_CAP_FOG_SEAL"]["historical_event_count"] == 0
    assert t_map["TRT_HIGH_TOUGHNESS_ULTRA_THIN"]["historical_event_count"] > 0


def test_p4_cost_and_life_references_exact_traps(root: Path) -> None:
    processed = root / "data/processed"
    cost_rows = pq.read_table(processed / "cost_references.parquet").to_pylist()
    life_rows = pq.read_table(processed / "life_references.parquet").to_pylist()

    assert len(cost_rows) == 21
    assert len(life_rows) == 15
    assert all(r["is_reference_only"] is True and r["price_year"] is None for r in cost_rows)
    assert all(r["is_reference_only"] is True for r in life_rows)

    # Check checklist benchmark examples: 超级微表 1cm/35元/m²/4-5年; HET-P 2-3cm/70-75元/m²/6年以上
    sm_cost = [r for r in cost_rows if r["treatment_id"] == "TRT_SUPER_MICRO_SURFACING"]
    assert len(sm_cost) == 1 and sm_cost[0]["price_min"] == 35.0 and sm_cost[0]["reference_thickness_cm"] == 1.0
    sm_life = [r for r in life_rows if r["treatment_id"] == "TRT_SUPER_MICRO_SURFACING"]
    assert len(sm_life) == 1 and sm_life[0]["life_min_years"] == 4.0 and sm_life[0]["life_max_years"] == 5.0

    hetp_cost = [r for r in cost_rows if r["treatment_id"] == "TRT_HET_P"]
    assert len(hetp_cost) == 1 and hetp_cost[0]["price_min"] == 70.0 and hetp_cost[0]["price_max"] == 75.0
    hetp_life = [r for r in life_rows if r["treatment_id"] == "TRT_HET_P"]
    assert (
        len(hetp_life) == 1
        and hetp_life[0]["life_min_years"] == 6.0
        and hetp_life[0]["life_max_years"] is None
        and hetp_life[0]["is_open_upper_bound"] is True
    )

    # Check UTAC '元/m1' unit trap is preserved verbatim as pending_review
    utac_cost = [r for r in cost_rows if r["treatment_id"] == "TRT_UTAC"]
    assert len(utac_cost) == 1
    assert utac_cost[0]["raw_unit"] == "元/m1"
    assert utac_cost[0]["review_status"] == "pending_review"


def test_p4_rule_validator_and_four_state_reasoning(root: Path) -> None:
    rules_dir = root / "ontology/rules"
    verified = yaml.safe_load((rules_dir / "verified_standard_rules.yaml").read_text(encoding="utf-8"))["rules"]
    pending = yaml.safe_load((rules_dir / "docx_pending_rules.yaml").read_text(encoding="utf-8"))["rules"]
    conflicts = yaml.safe_load((rules_dir / "conflict_rules.yaml").read_text(encoding="utf-8"))["rules"]
    synthetics = yaml.safe_load((rules_dir / "synthetic_examples.yaml").read_text(encoding="utf-8"))["rules"]

    all_rules = verified + pending + conflicts + synthetics

    # 1. Synthetic rule cannot be marked active/approved
    bad_syn = deepcopy(synthetics[0])
    bad_syn["review_status"] = "active"
    with pytest.raises(ValueError, match="synthetic"):
        validate_rule_record(bad_syn, {"TRT_MICRO_SURFACING"}, set(), set())

    # 2. Invalid AST unit / bounds / undeclared field must raise ValueError
    for bad_ast in [
        {"field": "undeclared_var", "operator": "=", "value": 1},
        {"field": "pci", "operator": "between", "value": [95.0, 85.0]},
        {"field": "pci", "operator": ">=", "value": 90.0, "unit": "cm"},
        {"logic": "not", "conditions": [{"field": "pci", "operator": ">=", "value": 80}, {"field": "rqi", "operator": ">=", "value": 80}]},
    ]:
        with pytest.raises(ValueError):
            validate_condition_ast(bad_ast)

    # 3. Table A.1-5 rules must all be conflict & never enabled
    a15_rules = [r for r in all_rules if r.get("source_clause_number") == "表A.1-5"]
    assert len(a15_rules) >= 12
    assert all(r["review_status"] == "conflict" for r in a15_rules)

    # 4. Test all 4 states of deterministic rule evaluation:
    # (a) applicable
    res_ok = evaluate_treatment_rules(
        "TRT_MICRO_SURFACING",
        all_rules,
        {"highway_grade": "expressway", "pavement_type": "asphalt", "pci": 92.0, "rqi": 91.5, "rdi": 91.0, "rut_depth_mm": 8.0},
        as_of_year=2023,
    )
    assert res_ok["status"] == "applicable"
    assert res_ok["within_verified_rules_only"] is True

    # (b) not_applicable via exclusion condition (RD > 30mm)
    res_excl = evaluate_treatment_rules(
        "TRT_MICRO_SURFACING",
        all_rules,
        {"highway_grade": "expressway", "pavement_type": "asphalt", "pci": 92.0, "rqi": 91.5, "rdi": 91.0, "rut_depth_mm": 35.0},
        as_of_year=2023,
    )
    assert res_excl["status"] == "not_applicable"

    # (c) insufficient_information when required field RQI is missing (None)
    res_unk = evaluate_treatment_rules(
        "TRT_MICRO_SURFACING",
        all_rules,
        {"highway_grade": "expressway", "pavement_type": "asphalt", "pci": 92.0, "rqi": None, "rdi": 91.0},
        as_of_year=2023,
    )
    assert res_unk["status"] == "insufficient_information"
    assert "rqi" in res_unk["missing_fields"]

    # (d) conflict vs as-of historical resolution on 含砂雾封层 (PCI=91, RQI=91, RDI=91, SRI=78):
    # At as_of_year=2020 (only JTG 5142-2019 >=90/75 was effective) -> applicable!
    # At as_of_year=2023 (JTG 5142-2019 passes, JTG/T 5142-01-2021 >=93/80 fails) -> conflict!
    ctx_fog = {"highway_grade": "expressway", "pavement_type": "asphalt", "pci": 91.0, "rqi": 91.0, "rdi": 91.0, "sri": 78.0}
    assert evaluate_treatment_rules("TRT_CAP_FOG_SEAL", all_rules, ctx_fog, as_of_year=2020)["status"] == "applicable"
    res_conf = evaluate_treatment_rules("TRT_CAP_FOG_SEAL", all_rules, ctx_fog, as_of_year=2023)
    assert res_conf["status"] == "conflict"
    assert set(res_conf["unresolved_conflicts"]) == {"STD_JTG_5142_2019", "STD_JTGT_5142_01_2021"}
