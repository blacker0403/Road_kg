"""Boundary, counterevidence, temporal and modality controls for H2."""

from collections import Counter
from datetime import date
import json

from langchain_core.language_models.fake_chat_models import FakeListChatModel
import pytest

pytest.importorskip("langgraph.checkpoint.sqlite", reason="H2 uses environments/agent")

from pavement_knowledge.agent.condition import direction_result
from pavement_knowledge.agent.diagnosis import investigation
from pavement_knowledge.agent.needs import assess, calendar, decline, demand_reference, freshness, grade, reference, time_reference
from pavement_knowledge.agent.preventive import methods, observed_screen
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.prediction_v2 import ROOT
from pavement_knowledge.prediction_v2.interval_rules import load_rules

DAY = date(2026, 12, 12)
POLICY = reference(ROOT)
SCOPED = methods(load_rules(ROOT), DAY)


def observed(pci=94, rqi=93, rdi=82, sri=72, pwi=None):
    return dict(pci_standard=pci, rqi=rqi, rdi=rdi, pbi=100, sri=sri, pwi=pwi, pqi=None)


def assess_one(obs, items=(), day=DAY):
    u = dict(obs, evaluation_year=2025, inspection_date=None, source_record_id="R",
             pci_repaired=5, service_age_years=4, rut_filled_before_sealing=True)
    return assess(u, {"items": items}, {}, POLICY, day)


@pytest.mark.parametrize("metric,value,expected", [
    ("pci_standard", 92, "优"), ("pci_standard", 91.99, "良"), ("pci_standard", 80, "良"),
    ("rqi", 90, "优"), ("pqi", 89.99, "良"), ("sri", 70, "中"), ("sri", 60, "次"),
    ("mqi", 77.57, "中"), ("pbi", 0, "差"), ("pbi", None, None),
])
def test_grade(metric, value, expected):
    assert grade(metric, value) == expected


@pytest.mark.parametrize("value", [True, -1, 101, float("nan"), float("inf"), "92"])
def test_invalid_observation(value):
    with pytest.raises(Rejected, match="invalid_observation"):
        grade("pci_standard", value)


@pytest.mark.parametrize("values,status,rows", [
    ((94, 93, 82, 74.99), "yes", [1]), ((94, 93, 82, 75), "no", []),
    ((94, 85, 80, None), "yes", [2]), ((94, 89, 92, 74.9), "yes", [3]),
    ((85, 85, 80, None), "yes", [4]), ((84.99, None, None, None), "no", []),
    ((95, 90, 85, 75), "endpoint_review", []), ((90, 94, 90, 75), "endpoint_review", []),
    ((95, 87, 90, 78), "endpoint_review", []), ((94, 87, 90, 74), "yes", [3]),
    ((96, None, None, None), "unknown", []), ((98, 95, 95, None, 74.9), "yes", [1]),
    ((98, 95, 95, 70, 84), "conflict", []), ((98, 95, 95, 0), "yes", [1]),
])
def test_reference_combinations(values, status, rows):
    result = demand_reference(observed(*values), POLICY)
    assert result["status"] == status
    assert [i for i, v in enumerate(result["half_open"], 1) if v == "yes"] == rows


def test_pwi_not_a_substitute_for_sri_in_methods():
    need = assess_one(observed(rdi=94, sri=None, pwi=73))
    assert need["preventive_reference"]["status"] == "yes"
    assert need["observed"]["sri"] is None
    assert "sri" in observed_screen(need, SCOPED)["TRT_CAP_FOG_SEAL"]["gaps"]


@pytest.mark.parametrize("year,when,days,expected", [
    (2026, "2026-04-12", 12, "within_window"), (2026, "2026-04-12", 6, "expired"),
    (2026, "2026-06-12", 6, "within_window"), (2025, "2025-12-12", 12, "within_window"),
    (2025, None, 12, "date_needed"), (2025, None, 6, "expired"), (2024, None, 12, "expired"),
])
def test_independent_windows(year, when, days, expected):
    assert freshness(year, when, DAY, days) == expected


def test_calendar_month_and_future_guard():
    assert freshness(2024, "2024-02-29", date(2024, 8, 31), 6) == "within_window"
    for y, when in ((2027, None), (2026, "2026-12-13"), (2025, "2026-01-01")):
        with pytest.raises(Rejected):
            freshness(y, when, DAY, 12)


def test_time_trigger_requires_verified_qualified_restart():
    event = dict(type="construction", verified_latest=True, available_on="2023-01-01",
                 operating_from="2022-12-12", source_record_id="verified")
    cutoff = date(2025, 12, 31)
    window = time_reference(event, DAY, cutoff, POLICY)
    assert window["status"] == "timing_only"
    assert "微表处" in window["windows"] and "雾封层" not in window["windows"]
    for v in (None, {}, dict(event, type="patch"), dict(event, verified_latest=False),
              dict(event, available_on="2026-01-01"), dict(event, source_record_id=None)):
        assert not time_reference(v, DAY, cutoff, POLICY).get("windows")
    assert assess_one(observed())["time_trigger"]["status"] == "verified_event_needed"


def test_decline_uses_two_complete_intervals_without_rounding():
    h = {2023: dict(source_record_id="a", pci_standard=100, rqi=100),
         2024: dict(source_record_id="b", pci_standard=95, rqi=98)}
    last = dict(source_record_id="c", evaluation_year=2025, pci_standard=92, rqi=95.99)
    assert decline(h, last)["above_reference"] == ["rqi"]
    assert not decline({2023: h[2023]}, last)["annual_drop"]
    assert decline(h, dict(last, pci_standard=91.99, rqi=96))["above_reference"] == ["pci_standard"]
    n = assess_one(observed(), day=date(2026, 10, 31))
    assert n["design_note"] == "not_effective" and n["decline"] is None


def test_calendar_is_template_not_claims_of_execution():
    entries = list(calendar([dict(route_id="R", management_unit="owner")], 2024))
    counts = Counter(r["task"] for r in entries)
    assert counts["日间巡查"] == 366 and counts["季度损坏调查"] == 4
    assert counts["夜间巡查"] == counts["经常检查"] == counts["编制月度维修计划"] == 12
    assert counts["异常事件响应"] == counts["抗滑检测周期核查"] == counts["路面定期检查"] == 1
    assert all("待查" in r["status"] and r["window_start"] <= r["window_end"] for r in entries)


def test_medium_direction_cannot_be_averaged_away_and_withheld_parent_is_suppressed():
    row = dict(quality_flags="", overlaps=["s"], pavement_type="asphalt", mqi=77.57, raw_mqi_grade="中", pqi=94.15)
    assert direction_result(row.copy(), {"s": "full_5"})["result"] == "below_good"
    held = direction_result(row.copy(), {"s": "quality_blocked"})
    assert held["result"] == "withheld" and not {"pqi", "mqi", "raw_mqi_grade"} & held.keys()


def test_heavy_positive_patch_and_zero_are_not_interchangeable():
    d = dict(distress_code="ASPHALT_POTHOLE", severity="heavy", is_patch_trace=False, measured_value=1)
    none = assess_one(observed(sri=90, rdi=95), [dict(d, is_patch_trace=True), dict(d, measured_value=0)])
    assert "repair_inspection" not in none["actions"] and not none["diagnosis_keys"]
    true = assess_one(observed(), [d])
    assert set(true["actions"]) >= {"safety_recheck", "repair_inspection", "preventive_review", "rehab_review", "routine"}
    assert true["released"] is False and true["design_note"] == "5410_92_review"


def test_preventive_uses_reviewed_stage_and_never_infers_completed_rut_fill():
    tid = "TRT_MICRO_SURFACING"
    selected = {r["rule_id"] for r in SCOPED[tid]["rules"]}
    assert selected == {"RULE_JTG5142_2019_MICRO_RUT_EXCL", "RULE_JTGT5142_2021_MICRO_EXP_COND"}
    item = observed_screen(assess_one(observed()), SCOPED)[tid]
    assert "rut_filled_before_sealing" in item["gaps"] and "rut_depth_mm" in item["gaps"]
    assert item["precondition"] == "verify_rut_fill_before_sealing" and item["status"] == "insufficient_data"
    high = observed_screen(assess_one(observed(rdi=90)), SCOPED)[tid]
    assert "rut_filled_before_sealing" not in high["gaps"] and "precondition" not in high
    for obs in (observed(pci=89.99), observed(rqi=88), observed(rdi=59.99)):
        assert observed_screen(assess_one(obs), SCOPED)[tid]["status"] == "certain_trigger"
    low = observed_screen(assess_one(observed(pci=87.82, rqi=88.71, rdi=87.7)), SCOPED)[tid]
    assert low["obstacles"] == ["pci", "rqi"] and "precondition" not in low
    with pytest.raises(Rejected):
        observed_screen({"knowledge_kind": "model_prediction"}, SCOPED)


def test_model_selects_check_only_and_cannot_override_safety():
    need = assess_one(observed(rqi=87, rdi=83, sri=91))
    assert need["diagnosis_keys"] == ["ride", "rut"]
    cmd = dict(issue_id="Q1", revision=1, evidence_refs=["E1"], option_id="C2")
    def choice(payload, n=need):
        model = FakeListChatModel(responses=[json.dumps(payload)])
        return investigation(n, POLICY["checks"], "check", model)
    assert choice(cmd) == {"first": "rut", "reason": "model"}
    assert choice(dict(cmd, option_id="approve"))["first"] == "defer"
    assert choice(dict(cmd, evidence_refs=["E2"]))["first"] == "defer"
    assert choice(dict(cmd, rut_filled_before_sealing=True))["first"] == "defer"
    assert choice(cmd, assess_one(observed()))["first"] == "safety_recheck"
    assert investigation(need, POLICY["checks"], "check", object())["reason"] == "model_unavailable"
    assert need["diagnosis_keys"] == ["ride", "rut"]
