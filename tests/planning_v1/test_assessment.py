"""Acceptance examples for an explicit, versioned lane-metre commission."""
from io import BytesIO

import pytest
from openpyxl import load_workbook

from pavement_knowledge.agent_v6.decision_template import planning_inputs, decision_metrics
from pavement_knowledge.agent_v6.engineering_summary import funding_text
from pavement_knowledge.agent_v6.rolling_library import replay_inputs
from pavement_knowledge.agent_v6.server_v6 import _route_workbench
from pavement_knowledge.agent_v6.tools import PlanV41
from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner
from pavement_knowledge.decision_v4_1.template_exporter import build_template_library, export_template_xlsx


def segment(key, start, length, score, **overrides):
    value = 95.0 if score is None else float(score)
    parts = dict.fromkeys(("pci", "rqi", "rdi", "pbi", "sri"), value)
    if score is None:
        parts["sri"] = None
    return planner.UnifiedUnit(**(dict(
        segment_id=key, route_id="G99", highway_grade="expressway", is_special=True,
        length_m=length, start_m=start, end_m=start + length, area_m2=length*3.75,
        pqi_t=score, input_mode="full_5" if score is not None else "pci_fallback",
        natural_paths={k: [v]*5 for k, v in parts.items()},
        **{k + "_t": v for k, v in parts.items()}) | overrides))


def strict_plan(units, horizon=1, **kwargs):
    args = dict(library_years=horizon, target_good_rate=88, rate_cutoff=90,
                assessment_rule="gt_gt", funding_basis="minimum", policy_mode="target_inversion") | kwargs
    cfg, request = planning_inputs(args, {}, 2025, horizon, None)
    result = planner.run_unified_rolling_plan(units, request, cfg)
    return result, request, args


@pytest.mark.parametrize("text,rule", [
    ("PQI大于90为优等路。优等路率需要高于88%", "gt_gt"),
    ("按可评车道公里，每年PQI>90的优等路率要高于88％", "gt_gt"),
    ("PQI ＞ 90，优等率 > 88%", "gt_gt"),
    ("PQI大于90为优等路，优等路率不低于88%", "gt_ge"),
    ("PQI≥90为优等路，优等率高于88%", "ge_gt"),
    ("优等路率高于88%", "ge_gt"),
])
def test_host_retains_two_operators_without_inventing_a_mean(text, rule):
    a = _route_workbench("2026年一年期，" + text + "，反求最低养护资金。", origin=2025)
    assert (a.get("assessment_rule"), a.get("rate_cutoff"), a.get("target_good_rate")) == (rule, 90, 88)
    assert "target_pqi" not in a
    assert "assessment_rule" not in PlanV41.model_json_schema()["properties"]
    assert replay_inputs(a, {})["arguments"]["assessment_rule"] == rule
    assert PlanV41.model_validate(a).assessment_rule == rule
    cfg, r = planning_inputs(a, {"target_pqi": 95}, 2025, 1, None)
    assert r.target_mean_pqi is None and all(spec["PQI_mean"] is None for spec in cfg["kpi_targets"].values())


@pytest.mark.parametrize("text", ["优等率>88%，优等率≥88%", "PQI>80为优等路，优等率>88%",
                                  "优等路率需要高于，反求最低资金", "优等路率＞101%"])
def test_conflicting_or_unbound_floor_requires_confirmation(text):
    with pytest.raises(ValueError):
        _route_workbench("2026年，" + text + "，反求最低投入", origin=2025)


@pytest.mark.parametrize("good,bad,expected", [(2200, 300, False), (2201, 299, True), (2199, 301, False)])
def test_exact_rate_and_one_metre(good, bad, expected):
    r, _, _ = strict_plan([segment("a", 0, good, 95), segment("b", good, bad, 89)])
    y = r.yearly_panel[0]
    assert y["evaluated_target_met"] is expected
    assert y["kpi_status"] == ("pass" if expected else "fail")
    assert y["shortfall_km"] == max(2201 - good, 0)/1000
    assert r.metadata["funding_constraints"][0]["required_m"] == 2201
    assert r.metadata["minimum_required_yuan"] == (0 if expected else None)


def test_score_at_cutoff_fails_and_legacy_equality_still_passes():
    units = [segment("a", 0, 100, 90)]
    r, _, _ = strict_plan(units)
    assert r.metadata["funding_status"] == "infeasible"
    assert r.yearly_panel[0]["rate_pct"] == 0
    assert r.yearly_panel[0]["excellent_rate_pct"] == 100
    old, _, _ = strict_plan(units, assessment_rule=None)
    assert old.yearly_panel[0]["evaluated_target_met"] is True
    assert "assessment" not in old.metadata


def test_raw_score_and_unknown_support_have_one_receipt_across_screens_and_xlsx():
    units = [segment("a", 0, 415, 90.004), segment("b", 415, 600, None),
             segment("c", 1015, 50, 95, quarantined=True), segment("d", 1065, 40, 92, pavement_type="cement")]
    r, req, args = strict_plan(units)
    y = r.yearly_panel[0]
    assert (y["evaluated_m"], y["unknown_m"], y["total_m"]) == (415, 690, 1105)
    assert y["evaluated_target_met"] and y["kpi_status"] == "undetermined"
    assert y["rate_lo_pct"] == pytest.approx(37.56, abs=.01)
    evidence = r.metadata["assessment"]
    record = evidence["years"][0]
    assert (record["good_m"], record["required_m"], record["unknown_required_good_m"]) == (415, 366, 558)
    assert evidence["coverage"]["quality_m"] == 50 and evidence["coverage"]["cement_m"] == 40
    assert evidence["funding"]["indicator_only_yuan"] == 0
    assert evidence["funding"]["increment_yuan"] == 0
    assert evidence["funding"]["base_yuan"] == 0
    assert r.scheduled_sections == 0
    m = decision_metrics(r, req, args)
    assert "PQI > 90" in funding_text(m) and "88%" in funding_text(m)
    w = load_workbook(BytesIO(export_template_xlsx(build_template_library(result=r))))
    assert len(w.worksheets) == 4
    detail, panel = w.worksheets[:2]
    index = next(c.column for c in detail[1] if c.value == "2026年研究口径优等车道米")
    assert detail.cell(2, index).value == 415
    assert detail.cell(3, index).value is None
    assert panel.cell(2, 12).value == 100
    assert panel.cell(2, 13).value == pytest.approx(100*415/1105)
    assert any("PQI > 90" in str(c.value) for row in w.worksheets[-1] for c in row)


def test_no_support_never_returns_false_zero_or_full_network_claim():
    r, _, _ = strict_plan([segment("c", 0, 80, None)])
    assert r.metadata["funding_status"] == "not_evaluable"
    assert r.metadata["assessment"]["funding"]["indicator_only_yuan"] is None
    assert r.yearly_panel[0]["evaluated_target_met"] is None


def test_rate_floor_changes_the_cheapest_eligible_selection_in_both_solver_paths():
    units = [segment("a", 0, 2200, 97),
             segment("b", 2200, 300, 90, is_special=False, eligible_methods=["TRT_MICRO_SURFACING"])]
    for options in ({}, {"funding_basis":"capped", "budget_yuan":200000}):
        r, _, _ = strict_plan(units, **options)
        assert r.scheduled_sections == 1 and r.total_spend_yuan > 0
        assert r.metadata["assessment"]["funding"]["base_yuan"] == 0
        assert r.metadata["assessment"]["funding"]["increment_yuan"] == r.total_spend_yuan
        assert r.yearly_panel[0]["rate_pct"] == 100


def test_priority_spend_can_be_positive_with_no_increment():
    r, _, _ = strict_plan([segment("a", 0, 300, 93, is_special=False, safety_recheck=True,
                                  eligible_methods=["TRT_MICRO_SURFACING"])])
    assert r.total_spend_yuan > 0
    costs = r.metadata["assessment"]["funding"]
    assert costs["indicator_only_yuan"] == costs["increment_yuan"] == 0
    assert costs["base_yuan"] == r.total_spend_yuan


def test_forecast_review_and_dual_bounds_survive_both_exports():
    import csv
    from io import StringIO
    from pavement_knowledge.decision_v4_1.template_exporter import export_template_csv
    args = dict(library_years=1, target_good_rate=88, rate_cutoff=90,
                assessment_rule="gt_gt", funding_basis="minimum", policy_mode="target_inversion")
    cfg, req = planning_inputs(args, {}, 2025, 1, None)
    req.forecast_evidence = {"long_model":"long","short_model":"annual","input_digest":"a"*64}
    req.forecast_comparison = {"a": (90.,.45)}
    r = planner.run_unified_rolling_plan([segment("a",0,300,90.004)],req,cfg)
    library = build_template_library(result=r)
    detail = load_workbook(BytesIO(export_template_xlsx(library))).worksheets[0]
    headers = [c.value for c in detail[1]]
    assert detail.cell(2,headers.index("首年过线分歧")+1).value == "复核"
    record = next(csv.DictReader(StringIO(export_template_csv(library).decode("utf-8-sig"))))
    assert record["首年过线分歧"] == "复核"
    assert float(record["首年短期PQI"]) == 90
    assert float(record["P(PQI≤90)未校准"]) == .45
    assert "0.300" in funding_text(decision_metrics(r,req,args))


def test_integer_mm_support_and_subset_of_pqi_components_are_preserved():
    units = [segment("a",0,88.001,91), segment("b",88.001,12,90), segment("c",100.001,99.999,None)]
    result, _, _ = strict_plan(units)
    year = result.metadata["assessment"]["years"][0]
    assert (year["required_m"],year["good_m"],year["met"])==(88.001,88.001,True)
    assert result.unit_schedule[0]["length_m"] == 88.001
    assert result.yearly_panel[0]["unknown_m"] == 99.999
    item = result.unit_schedule[-1]["yearly"][0]
    lo,hi = item["natural_pqi_bounds"]
    assert hi-lo == pytest.approx(10)
    assert item["assessment_good_m"] is None


def test_builtin_assessment_accounts_for_withheld_without_doubling_coverage(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
    from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager
    from pavement_knowledge.decision_v4_1 import network_loader as net
    from tests.agent_v6.test_server_v6 import DEFAULT
    adapter = DomainAdapter("workspace",UnifiedProjectManager(tmp_path/"projects"),DEFAULT,
                            forecast_version="v3_4", decision_version="v4_1")
    def network(**kwargs):
        return [segment("a",0,100,93),segment("b",100,25,91,pavement_type="cement")]
    def reviews(*args,**kwargs):
        return [dict(segment_id=sid,route="G99",start_m=i,end_m=i+25,highway_grade="expressway",year=2025,
                     pavement_type=kind,quarantined=flag,is_special=False,special_kind=None)
                for sid,i,kind,flag in [("b",100,"cement",False),("c",125,"asphalt",True)]]
    monkeypatch.setattr(net,"load_seed_network_units",network)
    monkeypatch.setattr(net,"seed_review_rows",reviews)
    args = _route_workbench("2026年PQI>90的优等路率高于88%，反求最低资金",origin=2025)
    result = adapter._template_plan(args,{},2025)
    a = result.metrics["template_metadata"]["assessment"]
    assert result.metrics["scope_inventory_units"]==len(result.rows)==3
    assert a["coverage"]["quality_m"]==a["coverage"]["cement_m"]==25
    assert a["years"][0]["unknown_m"]==50 and a["years"][0]["evaluated_m"]==100
    assert result.metrics["spend_yuan"]==0


def test_network_can_pass_with_a_weak_route_and_no_route_floor_is_added():
    items = [segment("main",0,900,97), segment("weak",0,80,90,route_id="G1"),
             segment("missing",80,20,None,route_id="G1")]
    result,req,args = strict_plan(items)
    m=decision_metrics(result,req,args)
    assert m["minimum_required_yuan"]==0 and result.yearly_panel[0]["evaluated_target_met"]
    warning,=m["route_watch"]
    assert warning["route_id"]=="G1" and warning["year"]==2026
    assert warning["rate_pct"]==0 and warning["gross_hi_pct"]==20
    assert warning["upper_can_reach"] is False and warning["diagnostic_only"] is True
    assert warning["evaluated_m"]==80 and warning["unknown_m"]==20
    assert "G1" in funding_text(m) and "未设置分路线" in funding_text(m)
    workbook=load_workbook(BytesIO(export_template_xlsx(build_template_library(result=result))))
    assert any("分路线提示" in str(c.value) for row in workbook.worksheets[3] for c in row)


def test_comparison_of_management_sections_retains_strict_equality_and_zero_support():
    items = [segment("a",0,88,95,management_unit="东"),segment("b",88,12,90,management_unit="东"),
             segment("c",100,150,95,management_unit="西"),segment("d",250,50,None,management_unit="北")]
    result,req,args = strict_plan(items)
    warnings=decision_metrics(result,req,args)["route_watch"]
    by_name = {x["management_unit"]:x for x in warnings}
    assert set(by_name)=={"东","北"}
    assert by_name["东"]["rate_pct"]==88 and by_name["东"]["upper_can_reach"] is False
    assert by_name["北"]["rate_pct"] is None and by_name["北"]["upper_can_reach"] is True
    result,req,args = strict_plan(items,assessment_rule="gt_ge")
    assert [x["management_unit"] for x in decision_metrics(result,req,args)["route_watch"]]==["北"]

