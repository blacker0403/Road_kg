from urllib.parse import quote

from fastapi.testclient import TestClient
from neo4j.exceptions import ServiceUnavailable
import pytest

from pavement_knowledge.api.main import create_app
from pavement_knowledge.api.service import OPERATIONS
from pavement_knowledge.config import find_project_root
from pavement_knowledge.graph.neo4j_connector import Neo4jGraphClient

ROOT = find_project_root()
SEGMENT = "S51_YUNLUO_UP_A_36400_36500"
CASE = "CASE_SUB_MEVT_00011_G0422_XINBO_UP_A_938000_938100"


@pytest.fixture(scope="module")
def client():
    with TestClient(create_app(ROOT)) as test_client:
        yield test_client


def post(client, operation, **payload):
    return client.post(f"/api/v1/{operation}", json=payload)


def test_adaptive_context_verifies_a_road_fact_antecedent(client):
    options = dict(segment_id=SEGMENT, retrieval_strategy="adaptive", treatment_id="TRT_MICRO_SURFACING")
    conditions = "若2023年 RDI {check}，校核微表处适用条件"
    true_reply = post(client, "get_knowledge_context", text=conditions.format(check="≥ 90"), **options)
    assert true_reply.status_code == 200
    true_result = true_reply.json()["data"]
    trace = true_result["route_trace"]
    assert trace["conditional_antecedent_status"] == "verified_true"
    assert trace["conditional_antecedent_inspection_id"]
    assert true_result["rule_trace"]
    assert trace["char_budget_used"] <= 6000

    false_reply = post(client, "get_knowledge_context", text=conditions.format(check="≥ 99"), **options)
    assert false_reply.status_code == 200
    false_result = false_reply.json()["data"]
    assert false_result["route_trace"]["conditional_antecedent_status"] == "verified_false"
    assert not false_result["rule_trace"]

    strict_reply = post(client, "get_knowledge_context", text=conditions.format(check="≥ 90"),
                        as_of_date="2023-12-31", knowledge_time_mode="strict_as_of", **options)
    assert strict_reply.status_code == 200
    strict_result = strict_reply.json()["data"]
    assert strict_result["route_trace"]["conditional_antecedent_status"] == "unknown"
    assert not strict_result["candidate_treatments"]
    assert not strict_result["inspection_history"]


def test_legacy_service_marks_unsupported_condition_as_hypothetical(client):
    payload = dict(text="如果现场监测有车辙，校核普通微表处的适用性", treatment_id="TRT_MICRO_SURFACING",
                   inputs={"highway_grade":"expressway", "pavement_type":"asphalt", "maintenance_stage":"general_maintenance",
                           "pci":{"value":92,"unit":"index_0_100"}, "rqi":{"value":93,"unit":"index_0_100"},
                           "rut_depth_mm":{"value":12,"unit":"mm"}, "untreated_severe_crack_or_pothole":False},
                   standard="JTG 5142-2019")
    response = post(client, "get_knowledge_context", **payload)
    assert response.status_code == 200
    result = response.json()["data"]
    assert result["rule_trace"][0]["conditional_status"] == "applicable"
    assert result["rule_trace"][0]["status"] == "insufficient_information"
    assert not result["candidate_treatments"]


def test_documented_operations_catalog_and_real_metrics(client):
    schema = client.get("/openapi.json").json()
    assert all(f"/api/v1/{name}" in schema["paths"] for name in OPERATIONS)
    catalog = client.get("/api/v1/catalog").json()["data"]
    assert (
        catalog["routes"] and catalog["example_cases"] and catalog["example_segments"]
    )
    exp = client.get("/api/v1/experiments").json()["data"]
    assert exp["version"] == "0.8.0-p8"
    assert {row["knowledge_time_mode"] for row in exp["summary"]} == {
        "retrospective",
        "strict_as_of",
    }
    figure_urls = {url for figure in exp["figures"] for url in figure["formats"].values()}
    expected_figures = {
        f"/research/figures/{quote(path.name)}"
        for path in (ROOT / "results/evaluation/figures").iterdir()
        if path.is_file() and path.suffix.lower() in {".pdf", ".png", ".svg"}
    }
    assert expected_figures
    assert figure_urls == expected_figures | {"/research/schema_paths.svg"}
    for url in figure_urls:
        assert client.get(url).status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/app/dashboard.js").status_code == 200


def test_read_only_road_queries_paginate_and_trace_original_cell(client):
    segment = post(client, "get_segment_info", segment_id=SEGMENT).json()
    assert segment["data"]["items"][0]["start_stake_m"] == 36400
    first = post(client, "get_inspection_history", segment_id=SEGMENT, limit=1).json()
    later = post(
        client, "get_inspection_history", segment_id=SEGMENT, limit=1, page=2
    ).json()
    assert (
        first["page"]["has_next"] and first["page"]["total"] == later["page"]["total"]
    )
    assert first["source_ids"] != later["source_ids"]
    history = post(
        client, "get_inspection_history", segment_id=SEGMENT, year=2023
    ).json()
    sample = next(
        item for item in history["data"]["items"] if item["source_table_type"] == "PQI"
    )
    assert sample["rdi"] == pytest.approx(97.33)
    raw = post(
        client, "get_source_evidence", source_id=sample["source_record_id"]
    ).json()
    assert raw["data"]["raw_values"]["RDI"] == pytest.approx(97.33)
    assert raw["data"]["sheet_name"] and raw["data"]["file_sha256"]
    locator = sample["source_locator"].rsplit("!", 1)[0] + "!V830"
    cell = post(client, "get_source_evidence", locator=locator).json()
    assert cell["data"]["cell"]["value"] == sample["rdi"]
    for name in (
        "get_distress_history",
        "get_structure_info",
        "get_traffic_history",
        "get_maintenance_history",
    ):
        response = post(client, name, segment_id=SEGMENT)
        assert response.status_code == 200
        assert isinstance(response.json()["data"]["items"], list)


def test_api_validates_identifiers_dates_and_scope(client):
    for payload in (
        {"segment_id": "x", "limit": 51},
        {"segment_id": "x", "as_of_date": "2023-02-30"},
        {"segment_id": "x", "knowledge_time_mode": "strict_as_of"},
        {"case_id": "x", "features": {"pre_pci_standard": 45}},
        {"features": {"pre_pci_standard": "low"}},
    ):
        response = post(client, "get_knowledge_context", **payload)
        assert (
            response.status_code == 422
            and response.json()["status"] == "invalid_request"
        )
    missing = post(client, "get_segment_info", segment_id="ABSENT").json()
    assert missing["status"] == "no_data"
    arbitrary = post(client, "get_source_evidence", locator="../.env").json()
    assert arbitrary["status"] == "no_data"


def test_strict_separates_engineering_sources_and_standard_availability(client):
    strict = dict(as_of_date="2023-12-31", knowledge_time_mode="strict_as_of")
    historical = post(
        client, "get_inspection_history", segment_id=SEGMENT, **strict
    ).json()
    assert historical["status"] == "no_data" and historical["source_ids"] == []
    rejected = post(
        client, "get_source_evidence", source_id="SREC_024411", **strict
    ).json()
    assert rejected["status"] == "no_data"
    future = post(
        client,
        "retrieve_standard",
        text="养护阈值",
        standard="JTG/T 5310-2026",
        **strict,
    ).json()
    assert future["status"] == "no_data"


def test_real_case_norm_rule_and_context(client):
    data = post(client, "retrieve_similar_cases", case_id=CASE, limit=3).json()
    assert (
        data["status"] == "ok"
        and len(data["data"]["items"]) == 3
        and data["source_ids"]
    )
    lookup = post(
        client, "retrieve_standard", text="普通微表处的路况条件", limit=3
    ).json()
    assert lookup["status"] == "ok" and lookup["source_ids"]
    clause = post(
        client, "get_source_evidence", source_id=lookup["data"]["items"][0]["id"]
    ).json()
    assert clause["data"]["kind"] == "clause" and clause["data"]["raw_text"]
    treatment = "TRT_LOCAL_BASE_REPAIR_STRENGTHEN"
    assert (
        post(client, "get_treatment_info", treatment_id=treatment).json()["status"]
        == "ok"
    )
    cost = post(client, "get_cost_reference", treatment_id="TRT_HET_Y_A").json()
    assert cost["data"]["reference_only"] is True and cost["data"]["items"]
    rules = post(
        client,
        "check_applicability",
        treatment_id=treatment,
        inputs={
            "highway_grade": "expressway",
            "maintenance_stage": "structural_rehab",
            "pavement_type": "asphalt",
            "structural_strength_adequate": False,
            "treatment_thickness_cm": {"value": 6, "unit": "cm"},
            "layer_count": {"value": 1, "unit": "count"},
            "structural_design_verified": True,
        },
    ).json()
    assert rules["data"]["items"][0]["status"] == "not_applicable"
    assert rules["source_ids"]
    context = post(client, "get_knowledge_context", segment_id=SEGMENT).json()
    assert context["data"]["inspection_history"] and context["source_ids"]


def test_case_display_fields_use_stored_years_and_observations(client):
    reference = "CASE_SUB_MEVT_00004_G0422_XINBO_DOWN_B_885800_885900"
    candidate = "CASE_SUB_MEVT_00184_G2518_YUNLUO_UP_A_329600_329700"
    expected = {
        "reported_year": 2022,
        "before_eval_year": 2021,
        "after_eval_year": 2023,
        "pre_pci_standard": 100.0,
        "post_pci_standard": 100.0,
        "observed_pci_delta": 0.0,
        "pre_sri": 83.36,
        "post_sri": 99.03,
        "observed_sri_delta": 15.67,
    }
    for operation, key in (
        ("retrieve_similar_cases", "items"),
        ("get_knowledge_context", "retrieved_cases"),
    ):
        response = post(client, operation, case_id=reference, limit=10).json()
        assert response["status"] in {"ok", "partial"}
        row = next(item for item in response["data"][key] if item["case_id"] == candidate)
        assert {field: row[field] for field in expected} == expected


def test_neo4j_failure_is_explicit_and_structured_channel_survives(client, monkeypatch):
    def broken(*args, **kwargs):
        raise ServiceUnavailable("simulated service outage")

    monkeypatch.setattr(Neo4jGraphClient, "run_cypher_query", broken)
    unavailable = post(client, "retrieve_knowledge_graph", segment_id=SEGMENT)
    assert (
        unavailable.status_code == 503 and unavailable.json()["status"] == "unavailable"
    )
    context = post(client, "get_knowledge_context", segment_id=SEGMENT).json()
    assert context["status"] == "partial" and context["data"]["inspection_history"]
    assert (
        post(client, "get_inspection_history", segment_id=SEGMENT).json()["status"]
        == "ok"
    )


def test_missing_duckdb_yields_503(tmp_path, monkeypatch):
    monkeypatch.setenv("PK_DUCKDB_PATH", str(tmp_path / "absent.duckdb"))
    with TestClient(create_app(ROOT)) as client:
        missing = post(client, "get_segment_info", segment_id=SEGMENT)
        assert missing.status_code == 503
        assert missing.json()["status"] == "unavailable"


def test_graph_paginates_requested_inspections_before_other_templates(
    client, monkeypatch
):
    from pavement_knowledge.retrieval import graph

    def matched(*args, **kwargs):
        return {
            "status": "ok",
            "paths": [
                {
                    "nodes": [SEGMENT, "STR_TEST"],
                    "relations": ["HAS_STRUCTURE"],
                    "evidence": [],
                },
                {
                    "nodes": [SEGMENT, "INSP_TEST", "SREC_TEST"],
                    "relations": ["HAS_INSPECTION", "DERIVED_FROM"],
                    "evidence": [],
                },
            ],
        }

    monkeypatch.setattr(graph, "paths", matched)
    reply = post(
        client,
        "retrieve_knowledge_graph",
        segment_id=SEGMENT,
        text="2023年 PQI",
        hops=2,
        limit=1,
    ).json()
    assert reply["data"]["items"][0]["nodes"][-1] == "SREC_TEST"
    assert reply["page"]["has_next"] and reply["source_ids"] == ["SREC_TEST"]
