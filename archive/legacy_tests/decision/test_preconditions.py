import json

import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.prediction_v2 import DATA
from pavement_knowledge.prediction_v2.decision_api import create_decision_app
from pavement_knowledge.prediction_v2.decision_service import screen_forecast
from pavement_knowledge.prediction_v2.interval_rules import load_rules

FULL = "G0422_XINBO_DOWN_B_859800_859900"
FALLBACK = "S6_HEHUIGUAN_DOWN_D_215500_215600"
EXCLUDED = json.loads((DATA / "panel_manifest_v2.json").read_text())["audit"]["dropped_guangyun_segment_ids"][0]
MICRO = "TRT_MICRO_SURFACING"
QUERY = "/api/v2/prediction/query"
SCREEN = "/api/v2/normative/prescreen"
PLAN = "/api/v2/envelope/2026_2030"
KNOWLEDGE = "/api/v2/knowledge/query"


@pytest.fixture(scope="module")
def client():
    with TestClient(create_decision_app()) as c:
        yield c


def test_marginal_pass_changes_to_joint_boundary(client):
    q = dict(segment_id=FULL, as_of_year=2024, treatment_id=MICRO, maintenance_stage="general_maintenance")
    item = client.post(QUERY, json=q).json()["items"][0]
    bands = item["model_predictions"]
    assert all(bands[k]["conformal_lo"] >= 85 for k in ("pci_standard", "rqi"))
    rule = next(r for r in item["rules"] if r["modality"] == "required_condition")
    assert rule["verdict"] == "boundary_uncertain"
    for check in rule["checks"]:
        if check["field"] in ("pci", "rqi"):
            b = bands["pci_standard" if check["field"] == "pci" else "rqi"]
            assert check["bounds"] == [b["joint_lo"], b["joint_hi"]]
            assert check["interval_basis"] == "joint_5"
    assert "joint_lo" not in bands["pqi"]
    q["structural_maintenance_context"] = dict(rut_depth_mm=10, untreated_severe_crack_or_pothole=False)
    assert client.post(SCREEN, json=q).json()["normative_status"] == "boundary_uncertain"


@pytest.mark.parametrize("lo,expected", [(None, "insufficient_data"), (96, "rule_conflict"), (85, "certain_pass")])
def test_missing_or_invalid_joint_never_uses_marginal(lo, expected):
    b = dict(point=92, conformal_lo=90, conformal_hi=95, joint_lo=85, joint_hi=95)
    item = dict(input_mode="full_5", as_of_year=2025, model_predictions={"pci_standard": b, "rqi": dict(b, joint_lo=lo)},
                observed_facts=dict(highway_grade="expressway", pavement_type="asphalt", rqi=99),
                structural_maintenance_context=dict(maintenance_stage="general_maintenance", rut_depth_mm=10,
                                                    untreated_severe_crack_or_pothole=False), missing_unknown_fields=[])
    assert screen_forecast(item, load_rules(), MICRO)["normative_status"] == expected
    assert b["conformal_lo"] == 90


def test_quarantine_retains_source_only_and_respects_year(client):
    q = dict(segment_id=EXCLUDED, year=2025, metric="pci", treatment_id=MICRO)
    result = client.post(KNOWLEDGE, json=q).json()
    assert result["data_quality"]["status"] == "quarantined"
    assert result["quarantined_observations"][0]["source_record_id"]
    assert result["structured_state"]["abstain"] and not result["rule_trace"]
    assert not result["derived_assertions"] and not result["evidence"]["cards"]
    for year in [2023, 2024]:
        earlier = client.post(KNOWLEDGE, json=dict(q, year=year)).json()
        assert earlier["data_quality"]["status"] == "not_flagged"
        assert "quarantined_observations" not in earlier
    for path in (QUERY, SCREEN):
        result = client.post(path, json=dict(segment_id=EXCLUDED, as_of_year=2025, treatment_id=MICRO)).json()
        assert result["data_quality"]["status"] == "quarantined" and not result.get("items")
    assert client.get(PLAN, params=dict(segment_id=EXCLUDED)).json()["data_quality"]["status"] == "quarantined"
    old = client.post(QUERY, json=dict(segment_id=EXCLUDED, as_of_year=2024)).json()
    assert old["total"] == 0 and "quarantined" not in str(old)


def test_no_bypass_through_strict_or_incomplete_year(client):
    for mode, cutoff in [("strict_as_of", "2025-12-31"), ("operational_forecast", "2025-12-30")]:
        q = dict(segment_id=FULL, knowledge_time_mode=mode, as_of_date=cutoff)
        for path in (QUERY, SCREEN):
            result = client.post(path, json={**q, "as_of_year":2025, "treatment_id":MICRO}).json()
            assert result["status"] == "time_unavailable" and not result.get("items") and not result.get("rules")
        result = client.get(PLAN, params=q).json()
        assert result["status"] == "time_unavailable" and not result["items"]
    assert client.post(QUERY, json={"knowledge_time_mode":"strict_as_of"}).status_code == 422
    assert client.post(QUERY, json={"knowledge_time_mode":"operational_forecast","as_of_year":2024}).status_code == 422
    assert client.post(KNOWLEDGE, json=dict(segment_id=FULL, knowledge_time_mode="strict_as_of",
                       as_of_date="2025-12-31", metric="pci")).json()["structured_state"]["abstain"]


def test_fallback_has_no_positive_clearance_even_with_complete_user_context(client):
    q = dict(segment_id=FALLBACK, as_of_year=2025, treatment_id="TRT_HOT_PATCH")
    for limit in [0, 1]:
        item = client.post(QUERY, json=dict(q, evaluation_limit=limit)).json()["items"][0]
        assert not item["decision_limits"]["can_rule_out_maintenance"]
        assert item["decision_limits"]["pci_trend_only"] and item["field_inspection_checklist"]
        assert item["normative_status"] != "certain_pass" and not item["rules"]
        assert "pqi" not in item["model_predictions"] and item["prob_pqi_lt90"] is None
    result = client.post(SCREEN, json=dict(q, structural_maintenance_context={
        "pothole_maximum_depth_cm":6, "dedicated_hot_patch_equipment":True})).json()
    assert result["normative_status"] == "insufficient_data" and not result["rules"]
    assert client.post(SCREEN, json=dict(q, model_predictions={"rqi":{"point":99}})).status_code == 422
    assert client.get(PLAN, params={"segment_id":FALLBACK}).json()["decision_limits"]["pci_trend_only"]


def test_case_pool_excludes_contaminated_aggregates():
    from pavement_knowledge.knowledge_v3.decision_context import DecisionKnowledge
    from pavement_knowledge.prediction_v2.decision_service import DecisionService

    core = DecisionKnowledge()
    with DecisionService().connect() as db:
        affected = db.execute("""SELECT case_id,parent_case_id FROM maintenance_cases WHERE
            segment_id IN (SELECT unnest(?)) AND after_eval_year=2025 AND post_pci_standard IS NOT NULL""",
            [sorted(core.excluded)]).fetchall()
    assert affected and not {key for pair in affected for key in pair}.intersection(core.cases)
    assert core.cases


def test_context_cannot_reintroduce_future_records_or_override_bands(client):
    q = dict(segment_id=EXCLUDED, year=2024, metric="pci", as_of_date="2025-12-31")
    result = client.post("/api/v2/knowledge/rag_query", json=q).json()
    assert result["temporal_context"]["annual_cutoff_year"] == 2024
    assert max(r["evaluation_year"] for r in result["engineering_facts"]["inspection_history"]) == 2024
    assert client.post(KNOWLEDGE, json=dict(q, allowed_modules=[3])).status_code == 422
    assert client.post(KNOWLEDGE, json=dict(q, inputs={"pci":99}, knowledge_time_mode="strict_as_of")).status_code == 422
    payload = dict(segment_id=FULL, as_of_year=2024, treatment_id=MICRO,
                   structural_maintenance_context={"pci_standard":100})
    assert client.post(SCREEN, json=payload).status_code == 422
    assert client.get(PLAN, params=dict(knowledge_time_mode="retrospective")).json()["items"] == []


def test_archived_routes_and_pagination_are_preserved(client):
    health = client.get("/api/v2/health").json()
    assert health["decision_contract"] == "s1" and health["artifacts"]["quality_manifest"]
    assert client.get("/api/v1/prediction_catalog").status_code == 200
    q = dict(input_mode="full_5", limit=2, evaluation_limit=1)
    first, second = client.post(QUERY, json=q).json()["items"]
    assert first["rules"] and second["normative_status"] == "not_evaluated" and not second["rules"]
    assert all(row["normative_status"] == "not_evaluated"
               for row in client.post(QUERY, json=dict(q, page=2)).json()["items"])
    assert all("pqi_lt90_lower_bound" not in row and row["prob_pqi_lt90"] is None
               for row in client.get(PLAN, params={"segment_id":FALLBACK}).json()["items"])


def test_quality_manifest_is_rechecked_after_warmup(tmp_path):
    import shutil
    from pavement_knowledge.prediction_v2 import ROOT

    for name in ["data/prediction_v2/panel_manifest_v2.json", "results/research/prediction_v2/manifest.json"]:
        (tmp_path/name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT/name, tmp_path/name)
    with TestClient(create_decision_app(tmp_path)) as c:
        assert c.post(QUERY, json={"segment_id":EXCLUDED}).json()["status"] == "quality_blocked"
        (tmp_path/"data/prediction_v2/panel_manifest_v2.json").write_text("{}")
        assert c.post(QUERY, json={"segment_id":EXCLUDED}).status_code == 503
        assert not c.get("/api/v2/health").json()["artifacts"]["quality_manifest"]


def test_mixed_range_is_blocked_before_derivation(client, monkeypatch):
    from pavement_knowledge.knowledge_v3 import unified_core_v3

    def unexpected(*args, **kwargs):
        pytest.fail("quarantined evidence reached rule or derived reasoning")

    monkeypatch.setattr(unified_core_v3, "_derived", unexpected)
    monkeypatch.setattr(unified_core_v3, "evaluate_rules_v3", unexpected)
    q = dict(route_id="G80_GUANGYUN", lane_code="B", direction_code="DOWN", year=2025,
             text="K54+376 至 K54+600", metric="pci", treatment_id=MICRO)
    result = client.post(KNOWLEDGE, json=q).json()
    assert len(result["segments"]) > 1 and result["status"] == "quality_blocked"
    assert result["grounding"]["abstention_verified"]


def test_operational_queries_share_cutoff_and_source(client):
    q = dict(segment_id=FALLBACK, knowledge_time_mode="operational_forecast", as_of_date="2026-04-01")
    knowledge = client.post(KNOWLEDGE, json={**q, "metric":"pci"}).json()
    prediction = client.post(QUERY, json=q).json()
    assert knowledge["temporal_context"]["effective_as_of_date"] == "2025-12-31"
    assert prediction["temporal_context"]["effective_as_of_date"] == "2025-12-31"
    source = prediction["items"][0]["observed_facts"]["source_record_id"]
    assert source in {row["source_record_id"] for row in knowledge["engineering_facts"]["inspection_history"]}
