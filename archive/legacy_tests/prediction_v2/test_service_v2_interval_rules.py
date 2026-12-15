import json
import shutil

import duckdb
import pytest
from fastapi.testclient import TestClient

from pavement_knowledge.prediction_v2 import DATA, POST, ROOT
from pavement_knowledge.prediction_v2.api_v2 import create_v2_unified_app
from pavement_knowledge.prediction_v2.interval_rules import TypedRuleInput, load_rules, prescreen
from pavement_knowledge.prediction_v2.service_v2 import PredictionServiceV2, positive_contributors


FACTS = {"highway_grade":"expressway", "pavement_type":"asphalt"}


@pytest.mark.parametrize("lo,hi,expected", [
    (80, 84.99, "certain_trigger"), (84.99, 85, "boundary_uncertain"), (85, 90, "certain_pass"),
    (None, None, "insufficient_data"), (87, 83, "rule_conflict"),
])
def test_five_verdict_states_do_not_replace_conformal_with_raw(lo, hi, expected):
    reg = load_rules()
    assert len(reg["rules"]) == 26
    data = TypedRuleInput(observed_facts={**FACTS, "pci":100, "rqi":95},
        model_predictions={"pci_standard":{"raw_p10":90, "raw_p90":98, "conformal_lo":lo, "conformal_hi":hi}},
        structural_maintenance_context={"maintenance_stage":"general_maintenance", "rut_depth_mm":12,
                                        "untreated_severe_crack_or_pothole":False})
    result = prescreen(data, reg, "TRT_MICRO_SURFACING")
    assert result["normative_status"] == expected
    assert len(result["rules"]) == 2
    for rule in result["rules"]:
        assert rule["standard_code"] and rule["clause"] and rule["review_status"] == "active"
        assert rule["applicable_scope"] and rule["source_locator"]
    if expected in ("insufficient_data", "boundary_uncertain", "rule_conflict"):
        assert any("PCI" in x for x in result["field_inspection_checklist"])


def test_scope_qualifications_and_contradictory_readings():
    d = TypedRuleInput(observed_facts={**FACTS, "pci":95, "rqi":95, "rdi":80, "rut_depth_mm":4,
                                        "untreated_severe_crack_or_pothole":False})
    target = "TRT_MICRO_SURFACING"
    assert prescreen(d, treatment_id=target)["normative_status"] == "insufficient_data"
    d.structural_maintenance_context["maintenance_stage"] = "preventive"
    assert prescreen(d, treatment_id=target)["normative_status"] == "insufficient_data"
    d.observed_facts["rut_filled_before_sealing"] = True
    assert prescreen(d, treatment_id=target)["normative_status"] == "certain_pass"
    d.structural_maintenance_context["rut_depth_mm"] = 35
    assert prescreen(d, treatment_id=target)["normative_status"] == "rule_conflict"
    d = TypedRuleInput(observed_facts={**FACTS, "structure_category":"bridge",
        "original_asphalt_paving_thickness_cm":6, "proposed_overlay_thickness_cm":7})
    result = prescreen(d, treatment_id="TRT_BRIDGE_MILLING_REPAVING")
    assert result["rules"][0]["modality"] == "recommendation"
    assert result["normative_status"] == "insufficient_data"
    assert result["rules"][0]["verdict"] != "certain_trigger"
    assert result["recommendation_status"] == result["rules"][0]["recommendation_status"] == "not_met"
    d.observed_facts["proposed_overlay_thickness_cm"] = 6
    assert prescreen(d, treatment_id="TRT_BRIDGE_MILLING_REPAVING")["recommendation_status"] == "met"
    d.missing_unknown_fields = ["original_asphalt_paving_thickness_cm"]
    assert prescreen(d, treatment_id="TRT_BRIDGE_MILLING_REPAVING")["normative_status"] == "insufficient_data"


def test_offline_service_paging_and_k2(monkeypatch):
    original = duckdb.connect
    calls = []

    def observe(*args, **kwargs):
        calls.append(kwargs["read_only"])
        return original(*args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", observe)
    service = PredictionServiceV2()
    query = dict(route_id="S6_HEHUIGUAN", lane_code="D", limit=2, evaluation_limit=1)
    reply = service.query(query)
    first, other = reply["items"]
    assert first["cold_start_unit"] and first["model_age_years"] == 5
    assert "not_verified_construction_age" in first["age_basis"] and "service_age_years" not in first
    assert first["pqi_risk_status"] == "unavailable_pci_only" and first["prob_pqi_lt90"] is None
    assert "pqi" not in first["model_predictions"] and first["field_inspection_checklist"]
    assert first["normative_status"] != "not_evaluated"
    assert other["normative_status"] == "not_evaluated" and not other["rules"]
    assert all(r["normative_status"] == "not_evaluated" for r in service.query(dict(**query, page=2))["items"])
    assert first["k2_contributors"] and all(c["weight"] > 0 for c in first["k2_contributors"])
    assert positive_contributors([{"weight":w} for w in (-2, 0, .2)]) == [{"weight":.2}]
    full = service.query({"input_mode":"full_5", "limit":1})["items"][0]
    b = full["model_predictions"]["pci_standard"]
    assert (b["raw_p10"], b["raw_p90"]) != (b["conformal_lo"], b["conformal_hi"])
    assert 0 <= full["prob_pqi_lt90"] <= 1
    assert len(service.envelope(first["segment_id"])["items"]) == 80
    assert calls and all(calls)


def test_service_respects_endpoint_exclusions():
    service = PredictionServiceV2()
    audit = json.loads((DATA/"panel_manifest_v2.json").read_text())["audit"]
    segment = audit["dropped_guangyun_segment_ids"][0]
    for year, total in [(2024, 11052), (2025, 14090)]:
        assert service.query({"as_of_year": year, "limit": 1})["total"] == total
        assert service.query({"as_of_year": year, "segment_id": segment})["total"] == 0
    assert service.query({"as_of_year": 2023, "segment_id": segment})["total"] == 1
    assert service.envelope(segment)["items"] == []
    assert {row["units"] for row in service.envelope()["items"]} == {14090}


def test_unified_app_preserves_v1_v3_and_supports_v2():
    with TestClient(create_v2_unified_app()) as client:
        assert client.get("/api/v1/prediction_catalog").status_code == 200
        assert client.get("/api/v1/health").status_code == 200
        assert "prediction_v2_panel.js" in client.get("/app/prediction_view.js").text
        assert client.get("/app/prediction_v2_panel.js").status_code == 200
        health = client.get("/api/v2/health").json()
        assert health["active_rules"] == 26 and health["planning_available"]
        assert health["status"] == "ok" and all(health["artifacts"].values())
        assert "TRT_MICRO_SURFACING" in health["treatments"]
        res = client.post("/api/v2/prediction/query", json={"as_of_year":2024, "limit":1})
        assert res.status_code == 200
        row = res.json()["items"][0]
        assert row["regime_tag"] == POST and row["advisory_only"] and row["knowledge_kind"] == "model_prediction"
        sid = row["segment_id"]
        assert client.post("/api/v1/predict_performance", json={"segment_id":sid}).status_code == 200
        env = client.get("/api/v2/envelope/2026_2030", params={"segment_id":sid}).json()
        assert {r["target_year"] for r in env["items"]} == set(range(2026, 2031))
        assert client.get("/api/v2/envelope/2026_2030").json()["scope"] == "network"
        r = client.post("/api/v2/normative/prescreen?treatment_id=TRT_HOT_PATCH", json={
            "observed_facts":{**FACTS, "pothole_maximum_depth_cm":6, "dedicated_hot_patch_equipment":True}})
        assert r.json()["normative_status"] == "certain_pass"
        for path in ("query", "rag_query"):
            result = client.post("/api/v2/knowledge/"+path, json={"segment_id":sid, "as_of_date":"2024-12-31",
                                 "text":"表5.2.5", "use_v2_index":False, "limit":2})
            assert result.status_code == 200 and "evidence" in result.json()


def test_clear_exclusion_alone_does_not_grant_pass():
    d = TypedRuleInput(observed_facts={**FACTS, "rut_depth_mm":3, "untreated_severe_crack_or_pothole":False},
                       structural_maintenance_context={"maintenance_stage":"structural_rehab"})
    target = "TRT_MICRO_SURFACING"
    result = prescreen(d, treatment_id=target)
    assert [r["modality"] for r in result["rules"]] == ["exclusion_condition"]
    assert result["normative_status"] == "insufficient_data" and result["field_inspection_checklist"]
    assert result["recommendation_status"] == "not_applicable"
    d.observed_facts["rut_depth_mm"] = 31
    assert prescreen(d, treatment_id=target)["normative_status"] == "certain_trigger"


def test_registry_integer_and_category_alias():
    d = TypedRuleInput(observed_facts={**FACTS, "structural_strength_adequate":False, "layer_count":2.5,
        "maintenance_stage":"structural_rehab", "treatment_thickness_cm":6, "structural_design_verified":True})
    target = "TRT_LOCAL_BASE_REPAIR_STRENGTHEN"
    result = prescreen(d, treatment_id=target)
    assert result["normative_status"] == "insufficient_data"
    assert "核实铺装层数" in result["field_inspection_checklist"]
    d.observed_facts["layer_count"] = 2
    assert prescreen(d, treatment_id=target)["normative_status"] == "certain_pass"
    d = TypedRuleInput(observed_facts={**FACTS, "maintenance_stage":"general_maintenance",
        "pci":95, "rqi":95, "rdi":95, "sri":95, "aggregate_type":"limestone"})
    result = prescreen(d, treatment_id="TRT_CAP_FOG_SEAL")
    assert result["normative_status"] == "certain_pass"
    checks = [c for r in result["rules"] for c in r["checks"] if c["field"] == "aggregate_type"]
    assert checks[0]["bounds"][0] == "alkaline_crushed_stone"


@pytest.mark.parametrize("second,status", [
    ({"value":7, "unit":"cm"}, "rule_conflict"),
    ({"value":70, "unit":"mm"}, "rule_conflict"),
    ({"value":30, "unit":"mm"}, "certain_pass"),
    ({"value":.03, "unit":"m"}, "certain_pass"),
    ({"value":30, "unit":"kg"}, "insufficient_data"),
])
def test_structured_measurements_use_canonical_units(second, status):
    readings = {"values":[{"value":3, "unit":"cm"}, second]}
    d = TypedRuleInput(observed_facts={**FACTS, "pothole_maximum_depth_cm":readings,
                                      "dedicated_hot_patch_equipment":True})
    result = prescreen(d, treatment_id="TRT_HOT_PATCH")
    assert result["normative_status"] == status
    if status != "certain_pass":
        assert any("坑槽" in check for check in result["field_inspection_checklist"])


def test_both_comparison_operands_and_missing_alias():
    bridge = "TRT_BRIDGE_MILLING_REPAVING"
    d = TypedRuleInput(observed_facts={**FACTS, "structure_category":"bridge"})
    result = prescreen(d, treatment_id=bridge)
    assert result["recommendation_status"] == "insufficient_data"
    assert {"核对拟加铺厚度（cm）", "钻芯核实原沥青铺装厚度（cm）"} <= set(result["field_inspection_checklist"])
    d.observed_facts["proposed_overlay_thickness_cm"] = [3, 7]
    assert prescreen(d, treatment_id=bridge)["normative_status"] == "rule_conflict"
    hir = "TRT_HOT_IN_PLACE_RECYCLING"
    d = TypedRuleInput(observed_facts={**FACTS, "maintenance_stage":"preventive", "pci":92, "rqi":92, "rdi":92,
        "aged_asphalt_penetration_01mm":30, "aged_asphalt_content_pct":4, "structural_strength_adequate":True,
        "distress_within_recycling_depth":True})
    result = prescreen(d, treatment_id=hir)
    assert {"钻芯核实原沥青层厚度（mm）", "核对再生深度（mm）"} <= set(result["field_inspection_checklist"])
    d.observed_facts.update(existing_asphalt_thickness_mm=90, recycling_depth_mm=50)
    assert prescreen(d, treatment_id=hir)["normative_status"] == "certain_pass"
    d.missing_unknown_fields = ["existing_asphalt_thickness_mm"]
    assert prescreen(d, treatment_id=hir)["normative_status"] == "insufficient_data"
    d.observed_facts["original_asphalt_thickness_mm"] = 90
    assert prescreen(d, treatment_id=hir)["normative_status"] == "insufficient_data"


def test_historical_support_uses_only_cutoff_maintenance(monkeypatch):
    from pavement_knowledge.prediction.models.markov_chain import cutoff_maintenance_flag
    from pavement_knowledge.prediction_v2 import service_v2

    service = PredictionServiceV2()
    year = 2023
    rows = service.training[service.training.after_eval_year <= year]
    flags = cutoff_maintenance_flag(rows, ROOT/"databases/pavement_knowledge.duckdb", year)
    expected = rows[~flags]
    assert expected.eval_only_has_t_or_t1_maint.any()  # evidence first entered after the cutoff
    seen = []

    def capture(selected, history):
        seen.append(history.index)
        return {}

    monkeypatch.setattr(service_v2, "support", capture)
    service.query({"as_of_year": year, "limit":1})
    assert len(seen) == 1 and seen[0].equals(expected.index)


def test_missing_v2_directory_returns_degraded_health_and_503(tmp_path):
    with TestClient(create_v2_unified_app(tmp_path)) as client:
        info = client.get("/api/v2/health").json()
        assert info["status"] == "degraded" and not any(info["artifacts"].values())
        assert not info["planning_available"] and not info["active_rules"]
        for path in ("prediction/query", "normative/prescreen"):
            assert client.post("/api/v2/"+path, json={}).status_code == 503
        for params in ({}, {"segment_id":"missing"}):
            assert client.get("/api/v2/envelope/2026_2030", params=params).status_code == 503
        assert client.post("/api/v2/prediction/query", json={"page":0}).status_code == 422


def test_corrupt_artifacts_do_not_break_health_or_expose_paths(tmp_path):
    for directory in ("prediction_v2", "markov_5yr_v2"):
        folder = tmp_path/"results/research"/directory
        folder.mkdir(parents=True)
        shutil.copyfile(ROOT/folder.relative_to(tmp_path)/"manifest.json", folder/"manifest.json")
    for key in ["prediction_v2/runtime_v2_bundle_2024.pkl", "knowledge_v3/active_rules_v3.json",
                "prediction_v2/predictions.parquet", "markov_5yr_v2/planning_envelope.csv"]:
        path = tmp_path/"results/research"/key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"corrupt")
    with TestClient(create_v2_unified_app(tmp_path)) as client:
        flags = client.get("/api/v2/health").json()["artifacts"]
        assert not any(flags[k] for k in ("runtime_bundle", "active_rules", "historical_predictions", "planning_envelope"))
        for reply in (client.post("/api/v2/normative/prescreen", json={}), client.get("/api/v2/envelope/2026_2030")):
            assert reply.status_code == 503 and str(tmp_path) not in reply.text
