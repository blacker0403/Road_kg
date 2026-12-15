"""Independent review regressions against source-backed P1 counterexamples."""

import duckdb
import pytest

from pavement_knowledge.knowledge_v3 import ROOT, encode
from pavement_knowledge.knowledge_v3.grounding_v3 import verify_answer_grounding_v3
from pavement_knowledge.knowledge_v3.rule_registry_v3 import evaluate_rules_v3
from pavement_knowledge.knowledge_v3.unified_core_v3 import KnowledgeCoreV3, TemporalContext

XINBO = "G0422_XINBO_DOWN_B_885800_885900"
SCOPE = dict(pavement_type="asphalt", highway_grade="expressway")


@pytest.fixture(scope="module")
def core():
    return KnowledgeCoreV3()


def test_backfilled_maintenance_not_visible_at_decision(core):
    case = "CASE_SUB_MEVT_00179_G2518_YUNLUO_UP_A_308800_308900"
    result = core.execute(dict(case_id=case, as_of_date="2021-12-31"))
    inspections = result["engineering_facts"]["inspection_history"]
    ids = [i["inspection_id"] for i in inspections if i["evaluation_year"] == 2020]
    with duckdb.connect(str(ROOT / "databases/pavement_knowledge.duckdb"), read_only=True) as db:
        raw = db.execute("select maintenance_history_raw from inspections where inspection_id in (select unnest(?))",
                         [ids]).fetchall()
    assert ("2022年1cm超级微表",) in raw
    assert "2022年1cm超级微表" not in encode(result)
    assert "maint_backfilled_future_year" not in encode(inspections)
    assert all(not i.get("maintenance_history_raw") for i in inspections)


@pytest.mark.parametrize("cutoff,last", [("2023-01-01", 2022), ("2023-12-30", 2022), ("2023-12-31", 2023)])
def test_only_completed_annual_facts(core, cutoff, last):
    result = core.execute(dict(segment_id=XINBO, as_of_date=cutoff, metric="rqi"))
    context = result["temporal_context"]
    assert context["calendar_year"] == 2023 and context["annual_cutoff_year"] == last
    assert result["structured_state"]["observation"]["evaluation_year"] == last
    facts = result["engineering_facts"]
    for key, field in (("inspection_history", "evaluation_year"), ("traffic", "traffic_year"),
                       ("maintenance_history", "reported_year"), ("distress", "evaluation_year")):
        assert all(r[field] <= last for r in facts[key])
    assert facts["traffic"] and facts["inspection_history"]


def test_exact_dates_respect_both_inspection_and_availability():
    ctx = TemporalContext.resolve("2023-04-30", None)
    assert ctx.visible(dict(evaluation_year=2023, inspection_date="2023-04-30"), "evaluation_year")
    assert not ctx.visible(dict(evaluation_year=2023, inspection_date="2023-05-01"), "evaluation_year")
    assert not ctx.visible(dict(evaluation_year=2022, available_date="2023-05-01"), "evaluation_year")
    assert not ctx.visible(dict(evaluation_year=2023), "evaluation_year")


def test_all_wp1_rules_require_asphalt_and_valid_grade(core):
    approved = [r for r in core.registry["rules"] if r["id"].startswith("WP1_DRAFT_")]
    assert len(approved) == 5
    for rule in approved:
        scope = rule["applicable_scope"]
        assert scope["pavement_type"] == ["asphalt"]
        assert scope["highway_grade"] == core.standards[rule["standard_id"]]["highway_grades_applicable"]
        for bad in (dict(pavement_type="cement"), dict(highway_grade="unknown_grade")):
            assert not evaluate_rules_v3(rule["treatment_id"], SCOPE | bad, core.registry)["rules"]
    inputs = dict(pothole_maximum_depth_cm=4, dedicated_hot_patch_equipment=True)
    assert evaluate_rules_v3("TRT_HOT_PATCH", inputs)["status"] == "insufficient_information"
    assert evaluate_rules_v3("TRT_HOT_PATCH", inputs | SCOPE)["status"] == "applicable"
    for supplied in (inputs, inputs | SCOPE):
        result = core.execute(dict(segment_id="G80_GUANGYUN_UP_A_52373_52500", year=2025,
                                   treatment_id="TRT_HOT_PATCH", inputs=supplied))
        assert result["engineering_facts"]["inspection_history"][-1]["pavement_type"] == "cement"
        assert result["rule_trace"][0]["status"] != "applicable"
        assert "条件满足" not in result["answer_markdown"]


def test_unresolved_stage_is_not_a_rule_conflict(core):
    inputs = SCOPE | {k: {"value": v, "unit": "index_0_100"}
                      for k, v in dict(pci=87, rqi=95, rdi=95, sri=95).items()}
    result = core.execute(dict(treatment_id="TRT_MICRO_SURFACING", inputs=inputs))
    trace = result["rule_trace"][0]
    assert trace["status"] == "insufficient_information" and trace["missing_fields"] == ["maintenance_stage"]
    assert not result["conflicts"] and "条件冲突" not in encode(result)
    assert set(trace["scoped_verdicts"]) == {"preventive", "general_maintenance"}
    for stage, verdict in trace["scoped_verdicts"].items():
        scoped = evaluate_rules_v3("TRT_MICRO_SURFACING", inputs | dict(maintenance_stage=stage))
        assert verdict == scoped
        assert next(t["matched"] for t in verdict["rules"] if t["modality"] == "required_condition") is (
            stage == "general_maintenance")
    dk07, = [a for a in result["derived_assertions"] if a["rule_id"] == "DK07"]
    assert dk07["value"] == ["maintenance_stage"]


@pytest.mark.parametrize("text,treatment,candidate", [
    ("微表处", "TRT_MICRO_SURFACING", False), ("含砂雾封层", "TRT_CAP_FOG_SEAL", False),
    ("雾封层", "TRT_CAP_FOG_SEAL", True), ("贴缝", "TRT_CRACK_TAPE", False),
])
def test_specific_and_generic_routing(core, text, treatment, candidate):
    result = core.execute({"text": text})
    trace, = result["rule_trace"]
    assert trace["treatment_id"] == treatment and trace["rules"]
    assert trace["candidate_only"] is candidate
    rules = [c for c in result["evidence"]["cards"] if c["kind"] == "rule"]
    assert rules and all(c["candidate_only"] is candidate for c in rules)
    if candidate:
        assert "条件满足" not in result["answer_markdown"]


def test_multisegment_lane_and_source_spans(core):
    result = core.execute({"text": "2023年新博下行B车道 K885+800至K886+000 RQI"})
    top = [c for c in result["evidence"]["cards"] if c["priority"] == 1]
    assert [c["rqi"] for c in top] == [94.92, 95.57]
    assert all(c["lane_code"] == "B" and c["source_table_type"] == "PQI" for c in top)
    assert [(c["source_start_m"], c["source_end_m"]) for c in top] == [(885800, 885900), (885900, 886000)]
    assert "observation" not in result["structured_state"]
    assert all(str(v) in result["answer_markdown"] for v in (94.92, 95.57, 885800, 886000))
    assert "95.22" not in result["answer_markdown"] and result["grounding"]["grounding_verified"]


def test_point_mqi_only_overlapping_source_and_unverified_direction(core):
    result = core.execute({"text": "2021年河惠莞上行A车道 K217+750 MQI"})
    top = [c for c in result["evidence"]["cards"] if c["priority"] == 1]
    assert top and all(c["source_start_m"] <= 217750 < c["source_end_m"] for c in top)
    assert all(c["confidence_status"] == "conflict_unverified_direction" for c in top)
    assert all(c["mqi"] == 98.31 for c in top)
    assert "conflict_unverified_direction" in encode(result["conflicts"])
    assert "96.78" not in result["answer_markdown"]
    assert not result["grounding"]["grounding_verified"] and "observation" not in result["structured_state"]


@pytest.mark.parametrize("claim,expected", [
    ("PCI=88，RQI=95", False), ("PCI为90", False), ("PCI为95，RQI=88", True),
    ("PCI≥95", False), ("PCI为95%", False), ("PCI_STANDARD=95", True),
    ("PCI_REPAIRED=95", False), ("RQI为95", False),
])
def test_indicator_comparator_value_and_unit_are_bound(claim, expected):
    result = verify_answer_grounding_v3(claim + "[E1]", [dict(id="E1", text="PCI=95，RQI=88")])
    assert result["L3_deterministic_consistency"] is expected
    assert result["grounding_verified"] is expected


def test_all_configured_aliases_keep_their_route_and_candidate_scope(core):
    for group in ("specific", "generic"):
        for term, targets in core.aliases[group].items():
            trace = core.execute({"text": term, "allowed_modules": [3]})["rule_trace"]
            expected = targets if isinstance(targets, list) else [targets]
            assert {r["treatment_id"] for r in trace} == set(expected)
            assert all(r["candidate_only"] == (group == "generic") for r in trace)


def test_source_boundary_is_half_open():
    from pavement_knowledge.knowledge_v3.evidence_packer_v3 import overlaps_request
    point = dict(req_start_m=217712, req_end_m=217712)
    assert not overlaps_request(dict(source_start_m=217000, source_end_m=217712), point)
    assert overlaps_request(dict(source_start_m=217712, source_end_m=218228), point)
    assert not overlaps_request({}, point)


def test_embedded_mixed_and_undated_annotations_fail_closed():
    from pavement_knowledge.knowledge_v3.unified_core_v3 import _redact_annotations
    for raw in ("未标明年份", "2020年微表处,2022年补强", "2020年微表处,补强"):
        row = dict(maintenance_history_raw=raw, maintenance_history_status="present",
                   quality_flags="maint_backfilled_future_year;other")
        _redact_annotations(row, 2021)
        assert "maintenance_history_raw" not in row and "maintenance_history_status" not in row
        assert row["quality_flags"] == "other"
    row = dict(maintenance_history_raw="2020年微表处")
    _redact_annotations(row, 2021)
    assert row["maintenance_history_raw"] == "2020年微表处"
