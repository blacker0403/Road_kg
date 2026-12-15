"""Regression against the original P8 labels and the normative input boundaries."""

import json

import duckdb
import pytest
import yaml

from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.reasoning.rule_engine import infer
from pavement_knowledge.retrieval.structured import rows


ROOT = find_project_root()
PREVENTIVE = "TRT_HOT_IN_PLACE_RECYCLING"
STRUCTURAL = "TRT_LOCAL_BASE_REPAIR_STRENGTHEN"


def measure(value, unit="mm"):
    return {"value": value, "unit": unit}


@pytest.fixture(scope="module")
def rule_judge():
    path = load_config(root=ROOT).paths.duckdb_path
    with duckdb.connect(str(ROOT / path), read_only=True) as conn:
        rules = rows(conn, "SELECT * FROM applicability_rules ORDER BY rule_id")
    for rule in rules:
        rule["conditions_ast"] = json.loads(rule["conditions_ast_json"])
    fields = yaml.safe_load(
        (ROOT / "ontology/rules/rule_dsl_schema.yaml").read_text("utf8")
    )["fields"]
    qualifier = yaml.safe_load(
        (ROOT / "configs/retrieval_weights.yaml").read_text("utf8")
    )["rule_qualification"]

    def judge(treatment, inputs, **options):
        return infer(
            treatment, inputs, rules, fields, qualification=qualifier, **options
        )

    return judge


@pytest.fixture(scope="module")
def frozen_probes():
    with (ROOT / "data/benchmark/benchmark.jsonl").open(encoding="utf8") as file:
        return {
            row["query_id"]: row
            for row in map(json.loads, file)
            if row["question_type"] == "rule"
        }


def test_frozen_p8_rule_regression(rule_judge, frozen_probes):
    mismatches = {}
    for query_id, probe in frozen_probes.items():
        result = rule_judge(probe["treatment_id"], probe["inputs"])
        if result["status"] != probe["answer"]:
            mismatches[query_id] = (probe["answer"], result["status"])
    assert frozen_probes
    assert not mismatches


def test_recycling_checks_both_operands_and_their_units(rule_judge, frozen_probes):
    data = frozen_probes["P8_0241"]["inputs"]
    valid = rule_judge(PREVENTIVE, data)
    assert valid["status"] == "applicable"
    comparison = next(
        check
        for rule in valid["rules"]
        for check in rule["checks"]
        if check["field"] == "original_asphalt_thickness_mm"
    )
    assert comparison["actual"] == comparison["expected"] == 70
    assert comparison["expected_from"]["field"] == "recycling_depth_mm"

    unknown = rule_judge(
        PREVENTIVE,
        data | {"original_asphalt_thickness_mm": None, "recycling_depth_mm": None},
    )
    assert unknown["status"] == "insufficient_information"
    assert {"original_asphalt_thickness_mm", "recycling_depth_mm"} <= set(
        unknown["missing_fields"]
    )

    wrong_unit = rule_judge(PREVENTIVE, data | {"recycling_depth_mm": measure(4, "cm")})
    assert wrong_unit["status"] == "insufficient_information"
    assert "recycling_depth_mm" in wrong_unit["missing_fields"]
    assert "original_asphalt_thickness_mm" not in wrong_unit["missing_fields"]
    assert (
        rule_judge(PREVENTIVE, data, cutoff="2021-11-30")["status"]
        == "insufficient_information"
    )
    assert rule_judge(PREVENTIVE, data, cutoff="2021-12-01")["status"] == "applicable"


def test_structural_layers_require_whole_count_and_verified_design(
    rule_judge, frozen_probes
):
    data = frozen_probes["P8_0249"]["inputs"]
    assert (
        rule_judge(STRUCTURAL, data | {"layer_count": measure(2.5, "count")})["status"]
        == "insufficient_information"
    )
    assert (
        rule_judge(STRUCTURAL, data | {"structural_design_verified": False})["status"]
        == "not_applicable"
    )
