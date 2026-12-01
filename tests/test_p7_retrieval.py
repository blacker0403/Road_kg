import pytest
import yaml
import duckdb

from pavement_knowledge.config import find_project_root
from pavement_knowledge.ingestion.locator import fetch_excel_cell
from pavement_knowledge.reasoning.rule_engine import evaluate, infer
from pavement_knowledge.retrieval.query_parser import parse
from pavement_knowledge.retrieval.similarity import compare, distress_similarity
from pavement_knowledge.retrieval.text import read_lines
from pavement_knowledge.retrieval.structured import facts
from pavement_knowledge.retrieval.fusion import Retrieval


ROOT = find_project_root()
SETTINGS = yaml.safe_load((ROOT / "configs/retrieval_weights.yaml").read_text("utf8"))
RULES = yaml.safe_load(
    (ROOT / "ontology/rules/verified_standard_rules.yaml").read_text("utf8")
)["rules"]
FIELDS = yaml.safe_load(
    (ROOT / "ontology/rules/rule_dsl_schema.yaml").read_text("utf8")
)["fields"]


def test_route_alias_ambiguity_and_raw_grades():
    routes = [
        dict(route_id="east", route_code="S14", display_name="新阳东 S14"),
        dict(route_id="west", route_code="S14", display_name="新阳西 S14"),
    ]
    config = yaml.safe_load(
        (ROOT / "ontology/treatment_taxonomy.yaml").read_text("utf8")
    )
    concepts = yaml.safe_load(
        (ROOT / "ontology/concept_dictionary.yaml").read_text("utf8")
    )
    assert parse("S14", routes, config["treatments"], concepts)["route_ambiguous"]
    r = parse(
        "新阳东 S14 下行B车道 K36+450 2023年2cmHET-Y(A)钢渣 修补PCI",
        routes,
        config["treatments"],
        concepts,
    )
    assert (
        r["route_ids"] == ["east"] and r["lane"] == "B" and r["directions"] == ["DOWN"]
    )
    assert (
        r["years"] == [2023]
        and r["stakes"] == [36450]
        and "PCI_REPAIRED" in r["indicators"]
    )
    assert r["treatment_ids"] == ["TRT_HET_Y_A_STEEL_SLAG"]


def test_similarity_zero_missing_and_partial_coverage():
    assert compare({}, {}, SETTINGS, {})["similarity"] is None
    row = {"pre_pci_standard": 0}
    scored = compare(row, row, SETTINGS, {})
    assert scored["similarity"] == 1 and scored["coverage"] == pytest.approx(0.30 / 4)
    known = {"pre_distress_observation_status": "inspected_no_distress"}
    assert distress_similarity(known, known) == 1
    assert distress_similarity({}, known) is None
    d = {
        "distress_code": "CRACK",
        "severity": "light",
        "unit": "m",
        "measured_value": 2,
    }
    assert distress_similarity({"pre_distress_items": [d]}, known) == 0
    assert (
        distress_similarity(
            {"pre_distress_items": [d]},
            {"pre_distress_items": [d | {"measured_value": 4}]},
        )
        == 0.5
    )


@pytest.mark.parametrize(
    "pci,expected",
    [(90, "applicable"), (89.99, "not_applicable"), (None, "insufficient_information")],
)
def test_real_rule_boundary(pci, expected):
    inputs = dict(
        highway_grade="expressway",
        pavement_type="asphalt",
        maintenance_stage="preventive",
        pci={"value": pci, "unit": "index_0_100"},
        rqi={"value": 90, "unit": "index_0_100"},
        rdi={"value": 95, "unit": "index_0_100"},
        rut_depth_mm={"value": 0, "unit": "mm"},
        untreated_severe_crack_or_pothole=False,
    )
    result = infer(
        "TRT_MICRO_SURFACING",
        inputs,
        RULES,
        FIELDS,
        qualification=SETTINGS["rule_qualification"],
    )
    assert result["status"] == expected
    inputs["pci"]["unit"] = "pct"
    assert (
        infer(
            "TRT_MICRO_SURFACING",
            inputs,
            RULES,
            FIELDS,
            qualification=SETTINGS["rule_qualification"],
        )["status"]
        == "insufficient_information"
    )
    inputs["rut_depth_mm"]["value"] = 31
    assert (
        infer(
            "TRT_MICRO_SURFACING",
            inputs,
            RULES,
            FIELDS,
            qualification=SETTINGS["rule_qualification"],
        )["status"]
        == "not_applicable"
    )
    assert (
        infer(
            "TRT_MICRO_SURFACING",
            inputs,
            RULES,
            FIELDS,
            "2010-01-01",
            qualification=SETTINGS["rule_qualification"],
        )["status"]
        == "insufficient_information"
    )


def test_operator_combinations_and_unreviewed():
    a = {
        "field": "pci",
        "operator": "between",
        "value": [80, 90],
        "unit": "index_0_100",
    }
    b = {"field": "pavement_type", "operator": "in", "value": ["cement"]}
    data = {"pavement_type": "asphalt"}
    assert evaluate({"logic": "all", "conditions": [a, b]}, data, FIELDS, []) is False
    assert evaluate({"logic": "any", "conditions": [a, b]}, data, FIELDS, []) is None
    assert evaluate({"logic": "not", "conditions": [b]}, data, FIELDS, []) is True
    for changes in (dict(synthetic=True), dict(review_status="conflict")):
        assert not infer(
            RULES[0]["treatment_id"],
            {},
            [RULES[0] | changes],
            FIELDS,
            qualification=SETTINGS["rule_qualification"],
        )["rules"]


def test_micro_surfacing_rut_filling_footnote():
    rule = next(r for r in RULES if r["id"] == "RULE_JTGT5142_2021_MICRO_EXP_COND")
    inputs = dict(
        highway_grade="expressway",
        pavement_type="asphalt",
        maintenance_stage="preventive",
        pci={"value": 90, "unit": "index_0_100"},
        rqi={"value": 90, "unit": "index_0_100"},
        rdi={"value": 60, "unit": "index_0_100"},
    )
    for filled, expected in [
        (None, "insufficient_information"),
        (False, "not_applicable"),
        (True, "applicable"),
    ]:
        result = infer(
            rule["treatment_id"],
            inputs | {"rut_filled_before_sealing": filled},
            [rule],
            FIELDS,
            qualification=SETTINGS["rule_qualification"],
        )
        assert result["status"] == expected


def test_saved_live_acceptance():
    records = read_lines(ROOT / "results/retrieval/retrieval_examples.jsonl")
    road, treatment, case, strict, tunnel, combined = records
    assert road["segment_id"] == "S51_YUNLUO_UP_A_36400_36500"
    assert len({i["evaluation_year"] for i in road["inspection_history"]}) > 1
    assert any(
        i["pci_standard"] is not None and i["source_locator"]
        for i in road["inspection_history"]
    )
    assert road["graph"]["status"] == "ok" and any(
        len(p["edges"]) == 3 for p in road["graph"]["paths"]
    )
    assert any(
        set(c["ranks"]) == {"dense", "bm25"} for c in treatment["retrieved_clauses"]
    )
    assert treatment["rule_trace"][0]["status"] == "conflict"
    assert (
        len({c["case_group_id"] for c in case["retrieved_cases"]})
        == len(case["retrieved_cases"])
        > 0
    )
    assert case["case_filter_counts"]["self_or_related_group"] > 0
    assert (
        not strict["inspection_history"]
        and not strict["maintenance_history"]
        and strict["missing_information"]
    )
    assert (
        not tunnel["retrieved_cases"]
        and tunnel["case_filter_counts"]["incompatible_engineering_context"]
    )
    assert all(
        combined[k]
        for k in (
            "inspection_history",
            "retrieved_clauses",
            "retrieved_cases",
            "rule_trace",
            "evidence_sources",
        )
    )
    assert all(i["evaluation_year"] == 2023 for i in combined["inspection_history"])
    states = read_lines(ROOT / "results/retrieval/rule_inference_examples.jsonl")
    assert {r["rule_trace"][0]["status"] for r in states} == {
        "applicable",
        "not_applicable",
        "insufficient_information",
        "conflict",
    }


def test_live_retrieval_to_source_workbook():
    unit = [{"segment_id": "S51_YUNLUO_UP_A_36400_36500"}]
    with duckdb.connect(
        str(ROOT / "databases/pavement_knowledge.duckdb"), read_only=True
    ) as db:
        data = facts(db, unit, 2023, [2023])
        assert not any(facts(db, unit, 2023, [2023], "2023-12-31").values())
    row = next(i for i in data["inspection_history"] if i["source_table_type"] == "PQI")
    locator = row["source_locator"].rsplit("!", 1)[0]
    assert fetch_excel_cell(ROOT, locator + "!V1").value == "RDI"
    assert row["rdi"] == fetch_excel_cell(ROOT, locator + "!V830").value == 97.33


def test_real_case_cutoff_cross_road_and_standard_version():
    service = Retrieval(ROOT)
    try:
        source = read_lines(ROOT / "results/retrieval/retrieval_examples.jsonl")[2][
            "case_id"
        ]
        before = service.query(case_id=source, as_of_date="2018-12-31")
        assert not before["retrieved_cases"] and not before["rule_inputs"]
        result = service.query(
            case_id=source, level="parent_corridor_case", cross_road=True, hops=1
        )
        assert result["retrieved_cases"]
        route = service.cases[source]["retrospective_pre_state_features"]["route_id"]
        for item in result["retrieved_cases"]:
            candidate = service.cases[item["case_id"]]
            assert candidate["case_level"] == "parent_corridor_case"
            assert candidate["retrospective_pre_state_features"]["route_id"] != route
            assert candidate["case_group_id"] != service.cases[source]["case_group_id"]
        assert not service.index.search(
            "普通微表处", "2023-12-31", "JTG/T 5310-2026", strict=True
        )
        valid = service.index.search(
            "普通微表处", "2023-12-31", "JTG 5142-2019", "asphalt", strict=True
        )
        assert valid and all(c["standard"] == "JTG 5142-2019" for c in valid)
    finally:
        service.close()
