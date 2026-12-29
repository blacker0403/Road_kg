"""Review contracts for quantities, evidence, grades and cash flows."""
import json
import pandas as pd
import pytest
from pavement_knowledge.decision_v4_1 import load_config
from pavement_knowledge.decision_v4_1 import rolling_unified_planner as p
from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame
from pavement_knowledge.agent_v6.decision_template import planning_inputs


def test_rate_labels_lengths_and_means_use_one_denominator():
    units = [p.UnifiedUnit(str(i), "G4", length_m=n, highway_grade="expressway")
             for i, n in enumerate([100, 300, 100, 500])]
    report, groups = p.evaluate_year_kpis(units, [90, 80, 79.999, None], load_config())
    for row in [report, groups[0]]:
        assert row["excellent_rate_pct"] == 20 and row["good_rate_pct"] == 80
        assert row["excellent_m"] == 100 and row["good_m"] == 400
        assert row["total_m"] == 1000 and row["evaluated_m"] == 500
    cfg, req = planning_inputs({"rate_cutoff": 80, "target_good_rate": 98}, {}, 2025, 5, None)
    assert cfg["kpi_targets"]["高速公路"]["rate_label"] == "优良路率"


def test_fixed_mileage_deduplicates_lanes_and_preserves_discontinuities():
    from pavement_knowledge.decision_v4_1.engineering import network_scope
    items = [p.UnifiedUnit(str(i), "S14", route_name=part, highway_grade="expressway", direction="上行",
                           start_m=lo, end_m=lo+100, length_m=100, lane=lane)
             for i, (part, lane, lo) in enumerate([("东", "1", 0), ("东", "2", 0), ("西", "1", 200)])]
    summary = network_scope(items)
    assert summary["project_managed_km"] == .2 and summary["project_lane_km"] == .3
    assert summary["route_code_count"] == 1 and summary["management_section_count"] == 2


@pytest.mark.parametrize("ancillary", [True, False])
def test_section_setup_geometry_reconciliation_and_review(ancillary):
    cfg = load_config()
    method = next(k for k, m in cfg["treatments"].items() if m["category"] == "preventive")
    spec = cfg["treatments"][method]
    data = [dict(route_id="G4", segment_id=str(i), route_name="支线甲", lane_code="1", direction_code="上行",
                 source_locator=f"测试.xlsx#Sheet!R{i+1}", pavement_type="asphalt", highway_grade="expressway",
                 start_m=i*117, end_m=(i+1)*117, pci_standard_t=86., rqi_t=91., rdi_t=94., sri_t=95., pbi_t=90.,
                 distress_diagnosis=json.dumps({"transverse_crack": {"count": 1, "length_m": 3.5}}),
                 eligible_methods=[method]) for i in range(5)]
    req = p.RollingPlanRequest(mode="gradient_remediation", horizon_years=1, include_ancillary_cost=ancillary,
         gradient_thresholds=[dict(trigger_pci=100, single_rehab_pci=70, double_rehab_pci=60)])
    r = p.run_unified_rolling_plan(units_from_regional_frame(pd.DataFrame(data)), req, cfg)
    assert r.scheduled_sections == 1 and len({u["construction_section_id"] for u in r.unit_schedule}) == 1
    first = r.unit_schedule[0]
    assert first["area_m2"] == 438.75 and first["route_name"] == "支线甲"
    assert "横向裂缝" in first["distress_summary"] and "基层" in first["verification_note"]
    assert first["base_price_yuan_m2"] == spec["price_hi"] and first["marking_yuan_m2"] == (2 if ancillary else 0)
    assert first["cleaning_yuan_m2"] == (1 if ancillary else 0) and first["pretreatment_yuan_m2"] is None
    assert sum(u["setup_yuan"] for u in r.unit_schedule) == spec["setup_yuan"]
    assert sum(u["mobilizations"] for u in r.unit_schedule) == 1
    assert r.total_spend_yuan == round(438.75 * (spec["price_hi"] + (3 if ancillary else 0)) * 5 + spec["setup_yuan"], 2)
    assert r.metadata["present_value_yuan"] == round(r.total_spend_yuan / 1.04, 2)
    assert first["source_locator"] == data[0]["source_locator"] and first["implementation_pqi"] == first["yearly"][0]["post_pqi"]


def test_overlapping_source_rows_never_bridge_sections_by_filtering():
    from dataclasses import replace
    from tests.decision_v4_1.test_decision_v4_1 import unit, plan
    units = [unit(0), replace(unit(1), segment_id="重复1", pci_t=100, natural_paths={"pci": [100]}), unit(1)]
    result = plan(units, mode="unified_milp", enforce_min_length=False, allow_rehab=False)
    assert all(r["interval_conflict"] for r in result.unit_schedule[1:])
    assert len({r["construction_section_id"] for r in result.unit_schedule if r["scheduled_year"]}) == result.scheduled_sections


def test_exported_engineering_columns_are_unique_and_costs_reconcile():
    import csv
    from io import BytesIO, StringIO
    import openpyxl
    from tests.decision_v4_1.test_decision_v4_1 import plan, unit
    from pavement_knowledge.decision_v4_1.template_exporter import build_template_library, export_template_csv, export_template_xlsx
    library = build_template_library(result=plan([unit(i, source_locator="=unsafe") for i in range(3)], 5, "gradient_remediation",
                                                gradient_thresholds=[dict(trigger_pci=100, single_rehab_pci=70, double_rehab_pci=60)]))
    data = list(csv.DictReader(StringIO(export_template_csv(library).decode("utf-8-sig"))))
    book = openpyxl.load_workbook(BytesIO(export_template_xlsx(library)))
    detail, panel, admin, notes = book.worksheets
    labels = [c.value for c in detail[1]]
    assert len(labels) == len(set(labels))
    for title in ["标准路线名", "连续施工段编号", "原表定位", "实施年份", "实施当年养后PQI", "期末PQI",
                  "主要病害", "面层厚度（厘米）", "基层厚度（厘米）", "主体单价（元/㎡）", "本行进场费（元）",
                  "规划期进场次数", "名义支出（元）", "折现现值（元）", "施工前复核", "现状RDI", "现状PBI", "现状RQI"]:
        assert title in labels and title in data[0]
    assert all(r["路面类型"] == "沥青混凝土" and r["原表定位"] == "'=unsafe" for r in data)
    assert sum(int(r["规划期进场次数"]) for r in data) == 1
    assert sum(float(r["名义支出（元）"]) for r in data) == library["total_spend_yuan"]
    assert data[0]["实施年份"] == "2026" and data[0]["实施当年养后PQI"] != data[0]["期末PQI"]
    assert "≥80" in panel["U1"].value and "≥90" in panel["V1"].value
    for name in ("U2","V2","W2"):
        assert panel[name].data_type == "f" and "$H$2:" in panel[name].value
    assert notes["B12"].value == 0 and "未另计" in " ".join(str(c.value) for c in notes["B"])
    assert detail.cell(2,labels.index("原表定位")+1).data_type == "s"
    assert detail.auto_filter.ref


def test_close_target_displays_unrounded_evaluated_score_and_separate_readiness():
    from tests.decision_v4_1.test_decision_v4_1 import unit
    from pavement_knowledge.agent_v6.decision_template import decision_metrics
    from pavement_knowledge.agent_v6.engineering_summary import yearly_text
    scores = [94.999624]
    result, groups = p.evaluate_year_kpis([unit()], scores, load_config(), custom_target_mean=95)
    for r in [result, groups[0]]:
        assert r["mean_pqi_exact"] == pytest.approx(scores[0], abs=1e-9)
        assert r.get("mean_status", r.get("kpi_status")) == "fail"
    result.update(year=2026)
    assert "94.999624" in yearly_text({"policy_mode":"target_inversion", "yearly_panel":[result]})
    cfg, request = planning_inputs({"annual_budget_yuan":1_000_000}, {}, 2025, 1, None)
    plan = p.run_unified_rolling_plan([unit(i, l2_verified=False) for i in range(6)], request, cfg)
    metrics = decision_metrics(plan, request, {})
    assert metrics["scheduled_units"] > 0 and metrics["plan_level"] == "L1"
    assert metrics["verification_required_units"] == metrics["scheduled_units"]


def test_annual_budget_panel_distinguishes_total_only_yearly_and_uncapped():
    from io import BytesIO
    from openpyxl import load_workbook
    from tests.decision_v4_1.test_decision_v4_1 import plan, unit
    from pavement_knowledge.decision_v4_1.template_exporter import build_template_library, export_template_xlsx
    library = build_template_library(result=plan([unit()], 5, "gradient_remediation",
                                                gradient_thresholds=[dict(trigger_pci=100, single_rehab_pci=70, double_rehab_pci=60)]))
    for y, cap in zip(library["yearly_panel"], [None, 0, 500_000, None, None], strict=True):
        y["cap_yuan"] = cap
    for total, expected in [(2_000_000, "受总包约束"), (None, "未设硬上限")]:
        library["total_budget_yuan"] = total
        from contextlib import closing
        with closing(load_workbook(BytesIO(export_template_xlsx(library)), read_only=True)) as wb:
            assert [c[0].value for c in wb.worksheets[1].iter_rows(
                min_row=2, max_row=4, min_col=20, max_col=20)] == [expected, 0, 500_000]


def test_legacy_panel_carries_unrounded_weighted_pqi_only_with_coverage():
    from pavement_knowledge.decision_v4_1.template_exporter import build_template_library
    metrics = dict(metric="PQI", as_of_year=2025, library_years=2,
                   assessments=[dict(year=2026, evaluated_m=100, mean=90.123),
                                dict(year=2026, evaluated_m=200, mean=94.909)])
    old = build_template_library(rows=[dict(segment_id="old", length_m=300, skid_review_limit=76)],
                                 metrics=metrics)
    first, second = old["yearly_panel"]
    assert first["mean_pqi_exact"] == pytest.approx((90.123 + 2 * 94.909) / 3)
    assert first["mean_pqi"] == round(first["mean_pqi_exact"], 2)
    assert second["mean_pqi_exact"] is None
    assert old["unit_schedule"][0]["skid_review_limit"] == 76
