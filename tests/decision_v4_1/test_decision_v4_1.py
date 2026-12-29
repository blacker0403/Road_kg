"""Phase 1 acceptance tests. All source files are read-only, all exports stay in memory."""
import csv
from collections import Counter
from dataclasses import replace
from io import BytesIO, StringIO
from math import isclose

import duckdb
import openpyxl
import pandas as pd
import pytest
from openpyxl.utils import get_column_letter

from pavement_knowledge.decision_v4_1 import ROOT, load_config
from pavement_knowledge.decision_v4_1.admin_summary import build_admin_summary
from pavement_knowledge.decision_v4_1.rolling_unified_planner import (
    RollingPlanRequest, UnifiedUnit, _gradient_schedule, build_natural_paths,
    compute_pqi, evaluate_year_kpis, load_template_workbook_units, run_unified_rolling_plan,
)
from pavement_knowledge.decision_v4_1.template_exporter import (
    build_template_library, export_template_csv, export_template_xlsx,
)

BOOK = ROOT / "data/8、/决策设计模板.xlsx"
if not BOOK.is_file():
    # The same reference workbook is also kept with the read-only example inputs.
    BOOK = ROOT / "data/raw/示例/决策设计模板.xlsx"
MODES = ("target_inversion", "gradient_remediation", "unified_milp")
THIN = "TRT_TEMPLATE_THIN_OVERLAY"
CFG = load_config()


def unit(i=0, pci=75.0, *, length=100.0, start=None, **overrides):
    """Constant-state, one-square-metre-per-metre analytic fixture."""
    start = i * 100.0 if start is None else start
    defaults = dict(
        segment_id=f"U{i}", route_id="G55", direction="上行", lane="A",
        management_unit="甲", start_m=start, end_m=start + length, length_m=length,
        area_m2=length, pci_t=pci, rqi_t=80.0, rdi_t=92.0, pbi_t=95.0, sri_t=96.0,
        sci_t=91.0, bci_t=92.0, tci_t=93.0, eligible_methods=[THIN],
        natural_paths={"pci": [pci] * 30, "rqi": [80.0] * 30},
    )
    return UnifiedUnit(**(defaults | overrides))


def plan(units, h=1, mode="target_inversion", **options):
    return run_unified_rolling_plan(units, RollingPlanRequest(
        horizon_years=h, mode=mode, **options,
    ), CFG)


@pytest.fixture(scope="module")
def workbook_units():
    before = BOOK.stat()
    units = load_template_workbook_units(BOOK)
    assert (BOOK.stat().st_size, BOOK.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    return units


def test_original_workbook_baselines_and_pavement(workbook_units):
    assert len(workbook_units) == 436
    assert Counter(u.pavement_type for u in workbook_units) == {"asphalt": 428, "cement": 8}
    assert Counter(u.highway_grade for u in workbook_units) == {
        "class_1": 78, "class_2": 240, "class_3": 91, "class_4": 27,
    }
    assert sum(u.length_m for u in workbook_units) == 385903
    assert sum(u.length_m for u in workbook_units if u.pavement_type == "cement") == 3557
    first = workbook_units[0]
    assert (first.start_m, first.end_m, first.length_m) == (104, 1000, 896)
    # H2 is the measured MQI. BJ2 is a design formula under the same header.
    assert (first.mqi_t, first.pqi_t, first.pci_t, first.rqi_t) == (98.65, 98.07, 99.11, 96.52)
    for u in workbook_units:
        if u.pavement_type != "asphalt":
            continue
        comp = dict(pci=u.pci_t, rqi=u.rqi_t, rdi=u.rdi_t, pbi=u.pbi_t, pwi=u.pwi_t)
        if u.highway_grade == "class_1":
            want = .35*u.pci_t + .30*u.rqi_t + .15*u.rdi_t + .10*u.pbi_t + .10*u.pwi_t
        else:
            want = .60*u.pci_t + .40*u.rqi_t
        assert compute_pqi(comp, "asphalt", u.highway_grade, CFG) == pytest.approx(want)


@pytest.mark.parametrize("mode", MODES)
def test_workbook_rolling_kpis_and_reconciliation(workbook_units, mode):
    result = plan(workbook_units, 5, mode, decay_model="weibull_template")
    assert result.metadata["cement_isolated_units"] == 8
    assert result.metadata["eligible_asphalt_units"] == 428
    assert result.years == list(range(2026, 2031))
    assert result.total_spend_yuan > 0
    assert result.total_spend_yuan == result.admin_summary["grand_total"]["spend_yuan"]
    assert result.total_treated_km == result.admin_summary["grand_total"]["treated_km"]
    assert len(result.unit_schedule) == 436
    for u, row in zip(workbook_units, result.unit_schedule, strict=True):
        assert row["segment_id"] == u.segment_id
        if u.pavement_type == "cement":
            assert row["excluded_reason"] == "cement_separate_audit"
            assert not row["total_spend_yuan"] and row["scheduled_year"] is None
            assert all(y["post_pci"] is None and y["post_pqi"] is None for y in row["yearly"])
    for t, panel in enumerate(result.yearly_panel):
        values = [(row["length_m"], row["yearly"][t]["post_pqi"])
                  for row in result.unit_schedule if row["pavement_type"] == "asphalt"]
        assert (panel["total_m"], panel["evaluated_m"], panel["unknown_m"]) == (385903, 382346, 3557)
        assert panel["mean_pqi"] == pytest.approx(sum(m*p for m, p in values) / 382346, abs=.011)
        assert panel["rate_pct"] == pytest.approx(100*sum(m for m, p in values if p >= 80)/382346, abs=.006)
        assert panel["spend_yuan"] == pytest.approx(sum(row["yearly"][t]["spend_yuan"]
                                                       for row in result.unit_schedule))
    if mode == "target_inversion":
        assert result.yearly_panel[0]["spend_yuan"] == 0
        assert all(g["gap_pp"] == 0 for g in result.group_assessments)


def test_secant_tail_clamp_missing_knots_and_provenance():
    u = unit(pci=99, natural_paths={"pci": [98, 96, 97, 94, 89], "rqi": [78, 76]})
    paths = build_natural_paths(u, 8, "modified_s", CFG)
    assert paths["pci"] == [98, 96, 96, 94, 89, 87, 85, 83]
    assert paths["rqi"] == [78, 76, 74, 72, 70, 68, 66, 64]
    assert build_natural_paths(unit(pci=70, natural_paths={"pci": [40]}), 5, "modified_s", CFG)["pci"] == [
        40, 10, 0, 0, 0,
    ]
    assert build_natural_paths(unit(pci=98, natural_paths={"pci": [101]}), 3, "modified_s", CFG)["pci"] == [98]*3
    five = replace(u, natural_paths={"pci": [98, 96, 95, 94, 89]})
    assert plan([five], 8).metadata["extrapolated_after_horizon"] == 5
    assert plan([five], 5).metadata["extrapolated_after_horizon"] is None
    # H+1 future values are not automatically a time-zero-inclusive path.
    assert build_natural_paths(five, 4, "modified_s", CFG)["pci"] == [98, 96, 95, 94]
    anchored = replace(u, natural_paths={"pci": [99, 98, 96]}, natural_paths_include_origin=True)
    assert build_natural_paths(anchored, 2, "modified_s", CFG)["pci"] == [98, 96]
    assert five.natural_paths["pci"] == [98, 96, 95, 94, 89]


@pytest.mark.parametrize("bad", [False, True, 0, -1, 31, 1.5, 5.0, "3"])
def test_horizon_is_a_bounded_integer_everywhere(bad):
    with pytest.raises(ValueError):
        plan([unit()], bad)
    with pytest.raises(ValueError):
        build_natural_paths(unit(), bad, "modified_s", CFG)
    with pytest.raises(ValueError):
        build_admin_summary([], bad)
    with pytest.raises(ValueError):
        build_template_library(rows=[], horizon_years=bad)


def test_parallel_untreated_path_survives_jump_and_new_baseline_without_changing_excel():
    u = unit(pci=75., natural_paths={"pci": [73., 71., 69.], "rqi": [78., 76., 74.]})
    result = plan([u], 3, mode="gradient_remediation", enforce_min_length=False)
    row, = result.unit_schedule
    assert row["scheduled_year"] == 2027
    before, treatment, after = row["yearly"]
    assert [p["natural_pci"] for p in row["yearly"]] == [73, 71, 69]
    assert [p["natural_pqi"] for p in row["yearly"]] == [
        round(compute_pqi(dict(pci=pci, rqi=rqi), u.pavement_type, u.highway_grade, CFG), 2)
        for pci, rqi in zip([73, 71, 69], [78, 76, 74])]
    for metric in ("pci", "pqi"):
        assert before["post_"+metric] == before["natural_"+metric]
        assert treatment["post_"+metric] > treatment["natural_"+metric]
        assert treatment["post_"+metric] > after["post_"+metric] > after["natural_"+metric]
    assert after["initial_pci"] == after["post_pci"] != after["natural_pci"]

    library = build_template_library(result=result)
    legacy = library | {"unit_schedule": [row | {"yearly": [
        {k: v for k, v in p.items() if k not in ("natural_pci", "natural_pqi")} for p in row["yearly"]]}]}

    def sheets(data):
        book = openpyxl.load_workbook(BytesIO(export_template_xlsx(data)), data_only=False)
        return {s.title: list(s.values) for s in book}

    assert sheets(library) == sheets(legacy)
    assert export_template_csv(library) == export_template_csv(legacy)


def test_legacy_trajectory_uses_only_available_paths():
    raw = dict(route_id="G25", length_m=400, pci_path=[70., 68.], pci_plan_path=[89., 85.],
               pqi_path=[75., None], plan_path=[92., 90.], year=2026, method="薄层罩面", allocated_yuan=100)
    metrics = dict(metric="PQI", as_of_year=2025, horizon_years=2)
    row, = build_template_library(rows=[raw], metrics=metrics)["unit_schedule"]
    first, last = row["yearly"]
    assert (first["natural_pci"], first["natural_pqi"], first["post_pci"], first["post_pqi"]) == (70, 75, 89, 92)
    assert last["natural_pci"] == 68 and last["natural_pqi"] is None
    old, = build_template_library(rows=[raw | {"pci_path": None, "pqi_path": []}], metrics=metrics)["unit_schedule"]
    assert all(p["natural_pci"] is p["natural_pqi"] is None for p in old["yearly"])


def test_gradient_presets_and_interpolation_use_configured_endpoints():
    for h in range(1, 31):
        rules = _gradient_schedule(RollingPlanRequest(horizon_years=h), CFG)
        triggers = [r["trigger_pci"] for r in rules]
        assert len(rules) == h and triggers == sorted(triggers)
        if h in CFG["gradient_presets"]:
            assert rules == CFG["gradient_presets"][h]
        else:
            assert (triggers[0], triggers[-1]) == (62, 80)
            assert all(a < b for a, b in zip(triggers, triggers[1:]))
    custom = load_config()
    custom["gradient_presets"][5][0]["trigger_pci"] = 50.0
    custom["gradient_presets"][5][-1]["trigger_pci"] = 86.0
    assert [r["trigger_pci"] for r in _gradient_schedule(RollingPlanRequest(horizon_years=3), custom)] == [50, 68, 86]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("h", [1, 2, 3, 5, 8, 10, 30])
def test_isomorphic_layout_all_horizons(h, mode):
    units = [unit(i) for i in range(3)]
    result = plan(units, h, mode)
    library = build_template_library(result=result)
    years = list(range(2026, 2026+h))
    assert library["years"] == years
    assert [r["year"] for r in library["yearly_panel"]] == years
    assert [r["year"] for r in library["group_assessments"]] == years
    assert all([y["year"] for y in row["yearly"]] == years for row in library["unit_schedule"])
    assert library["admin_summary"]["horizon_label"] == f"{h}年总计"
    assert set(result.yearly_panel[0]) == set(plan(units).yearly_panel[0])
    assert set(result.unit_schedule[0]) == set(plan(units).unit_schedule[0])
    assert set(result.admin_summary) == set(plan(units).admin_summary)
    book = openpyxl.load_workbook(BytesIO(export_template_xlsx(library)))
    assert book.sheetnames == ["养护项目库明细", "年度目标与资金看板", "行政上报汇总表", "模型参数与合规声明"]
    detail, panel, admin, notes = book.worksheets
    from pavement_knowledge.decision_v4_1.template_exporter import ENGINEERING_COLUMNS, CSV_COMPONENTS
    assert (detail.max_row, detail.max_column) == (4, 25 + len(ENGINEERING_COLUMNS) + 8*h)
    assert len(set(c.value for c in detail[1])) == detail.max_column
    assert [panel.cell(t+2, 1).value for t in range(h)] == years
    assert panel.cell(h+2, 1).value == f"{h}年合计"
    assert admin.cell(admin.max_row, 2).value == f"{h}年总计"
    assert notes["B4"].value == f"{h} 年（2026–{2025+h}）"
    for ws in book:
        assert all("#REF!" not in str(c.value) and c.data_type != "e" for row in ws for c in row)
    raw = export_template_csv(library)
    assert raw.startswith(b"\xef\xbb\xbf")
    table = list(csv.reader(StringIO(raw.decode("utf-8-sig"))))
    assert len(table) == 4 and all(len(r) == 18+8*h+len(ENGINEERING_COLUMNS)+len(CSV_COMPONENTS) for r in table)
    assert len(set(table[0])) == len(table[0])
    assert table[0][-4] == f"{h}年累计养护里程（m）"
    for t, year in enumerate(years):
        assert detail.cell(1, 26+6*t).value == table[0][19+6*t] == f"{year}年设计后PCI"
        assert detail.cell(1, 21+6*h+t).value == table[0][14+6*h+t] == f"{year}年设计后PQI"
        for i in range(2, 5):
            assert float(table[i-1][19+6*t]) == detail.cell(i, 26+6*t).value
        assert panel.cell(t+2, 5).value == f"=SUM('养护项目库明细'!${get_column_letter(24+6*t)}$2:${get_column_letter(24+6*t)}$4)/1000"
        assert panel.cell(t+2, 8).value == f"=SUM('养护项目库明细'!${get_column_letter(25+6*t)}$2:${get_column_letter(25+6*t)}$4)/10000"
    book.close()


def test_target_minimum_budget_monotonicity_and_unspent_balance():
    # Four disconnected units each cost 100*64 + 12000 = 18400 yuan.
    units = [unit(i, start=200*i) for i in range(4)]
    knobs = dict(enforce_min_length=False, allow_rehab=False, target_mean_pqi=0)
    for target, count in [(0, 0), (25, 1), (26, 2), (50, 2), (75, 3), (100, 4)]:
        result = plan(units, target_rate_pct=target, **knobs)
        panel = result.yearly_panel[0]
        assert panel["treated_units"] == count
        assert panel["rate_pct"] == 25 * count
        assert result.total_spend_yuan == 18400 * count
        assert panel["shortfall_pp"] == panel["shortfall_km"] == 0
        assert panel["additional_budget_needed_yuan"] == 0
    for cap, n in [(0, 0), (18399.99, 0), (20000, 1), (36800, 2), (55200, 3), (90000, 3)]:
        result = plan(units, target_rate_pct=75, annual_caps_yuan=[cap], total_budget_yuan=80000, **knobs)
        panel = result.yearly_panel[0]
        assert result.total_spend_yuan == 18400 * n
        assert panel["shortfall_pp"] == 75-25*n
        assert panel["shortfall_km"] == pytest.approx((3-n)*.1)
        # The unspent part of the cap remains available for a redesigned plan.
        assert panel["additional_budget_needed_yuan"] == pytest.approx(max(55200-cap, 0))


def test_inversion_uses_unrounded_length_and_can_choose_cheaper_discrete_solution():
    # 1/3 passes. Computing the deficit from the displayed 33.33% would buy a wasted run.
    units = [unit(0, pci=95), unit(1), unit(2)]
    result = plan(units, target_rate_pct=33.332, target_mean_pqi=0, enforce_min_length=False)
    assert result.total_spend_yuan == 0 and result.yearly_panel[0]["trigger_pci"] is None
    # 400 m required. A 300 m run has the best gain/yuan but buying it first
    # forces another run. The exact solution is one slightly dearer 400 m run.
    choices = [unit(0, length=300, area_m2=100), unit(1, start=1000, length=400, area_m2=250)]
    result = plan(choices, target_rate_pct=400/7, target_mean_pqi=0, allow_rehab=False)
    assert result.total_spend_yuan == 28000
    assert [r["scheduled_year"] for r in result.unit_schedule] == [None, 2026]
    mean = plan([unit(0), unit(1)], target_rate_pct=0, target_mean_pqi=85,
                enforce_min_length=False, allow_rehab=False)
    assert mean.yearly_panel[0]["treated_units"] == 1
    assert mean.yearly_panel[0]["mean_pqi"] == pytest.approx((77 + 94.76) / 2)


def test_already_met_target_only_preempts_safety_and_does_not_spend_on_unknowns():
    units = [unit(0, pci=98), unit(1, pci=95), unit(2, pci=94, input_mode="pci_fallback")]
    knobs = dict(enforce_min_length=False, target_rate_pct=100, target_mean_pqi=85)
    assert plan(units, **knobs).total_spend_yuan == 0
    units[1].safety_recheck = True
    result = plan(units, **knobs)
    assert [r["scheduled_year"] for r in result.unit_schedule] == [None, 2026, None]
    assert result.total_spend_yuan == 18400
    assert result.yearly_panel[0]["additional_budget_needed_yuan"] == 0


def test_pci_fallback_bounds_and_quality_mask_are_length_weighted():
    units = [unit(0, pci=95), unit(1, length=200), unit(2, start=300, length=700, input_mode="pci_fallback"),
             unit(3, start=1000, length=500, quarantined=True)]
    result = plan(units, total_budget_yuan=0)
    panel = result.yearly_panel[0]
    assert (panel["total_m"], panel["evaluated_m"], panel["unknown_m"]) == (1000, 300, 700)
    assert (panel["rate_pct"], panel["rate_lo_pct"], panel["rate_hi_pct"]) == (33.33, 10, 80)
    assert (panel["mean_pqi"], panel["mean_lo"], panel["mean_hi"]) == (81, 24.3, 94.3)
    assert panel["kpi_status"] == "undetermined"
    assert result.unit_schedule[2]["yearly"][0]["post_pqi"] is None
    assert result.unit_schedule[3]["yearly"][0]["post_pci"] is None
    no_pqi, _ = evaluate_year_kpis([units[2]], [None], CFG)
    assert no_pqi["rate_pct"] is None and (no_pqi["rate_lo_pct"], no_pqi["rate_hi_pct"]) == (0, 100)


@pytest.mark.parametrize("mode", MODES)
def test_non_asphalt_special_and_quarantine_never_enter_work_zones(mode):
    units = [unit(0, safety_recheck=True, quarantined=True),
             unit(1, safety_recheck=True, pavement_type="cement"),
             unit(2, safety_recheck=True, is_special=True, special_kind="bridge"),
             unit(3, safety_recheck=True, is_special=True, special_kind="tunnel"),
             unit(4, safety_recheck=True, pavement_type="unknown"), unit(5)]
    result = plan(units, 2, mode, enforce_min_length=False, target_rate_pct=100)
    assert [r["scheduled_year"] for r in result.unit_schedule[:5]] == [None]*5
    assert result.unit_schedule[5]["scheduled_year"] is not None
    assert result.metadata["eligible_asphalt_units"] == 1
    assert sum(r["total_spend_yuan"] for r in result.unit_schedule[:5]) == 0


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("ratio", "n_safe"), [(0.0, 0), (.45, 0), (.50, 1), (1.0, 2)])
def test_safety_priority_is_strict_and_cannot_bypass_the_reserve(mode, ratio, n_safe):
    units = [unit(0, pci=99, safety_recheck=True),
             unit(1, pci=98, start=200, safety_recheck=True),
             unit(2, start=400, pci=73)]
    result = plan(units, mode=mode, enforce_min_length=False, allow_rehab=False,
                  total_budget_yuan=40000, safety_budget_cap_ratio=ratio,
                  target_rate_pct=100, target_mean_pqi=0)
    safety = result.unit_schedule[:2]
    assert sum(r["scheduled_year"] is not None for r in safety) == n_safe
    assert sum(r["total_spend_yuan"] for r in safety) <= 40000 * ratio
    assert result.total_spend_yuan == 18400 * (n_safe + (n_safe < 2))


def test_milp_lexicographic_safety_beats_unbounded_discretionary_gain():
    # The large optional benefit overwhelms any static safety bonus of 1,000.
    units = [unit(0, pci=99, safety_recheck=True),
             unit(1, pci=50, start=200, length=100000, area_m2=100)]
    result = plan(units, mode="unified_milp", enforce_min_length=False, allow_rehab=False,
                  total_budget_yuan=18400, safety_budget_cap_ratio=1)
    assert [r["scheduled_year"] for r in result.unit_schedule] == [2026, None]
    blocked = unit(safety_recheck=True, eligible_methods=["TRT_HOT_IN_PLACE_RECYCLING"])
    assert not plan([blocked], mode="unified_milp", enforce_min_length=False, allow_rehab=False).total_spend_yuan


@pytest.mark.parametrize("mode", MODES)
def test_contiguous_minimum_length_and_long_run_single_setup(mode):
    opts = dict(allow_rehab=False, target_rate_pct=100)
    assert plan([unit(0), unit(1)], mode=mode, **opts).total_spend_yuan == 0
    assert plan([unit(0), unit(1), unit(2, lane="B")], mode=mode, **opts).total_spend_yuan == 0
    assert plan([unit(0), unit(1), unit(2, start=201)], mode=mode, **opts).total_spend_yuan == 0
    twelve = [unit(i) for i in reversed(range(12))]
    result = plan(twelve, mode=mode, **opts)
    assert (result.scheduled_sections, result.total_treated_km) == (1, 1.2)
    assert result.total_spend_yuan == 12*6400 + 12000
    assert [r["total_spend_yuan"] for r in result.unit_schedule] == [6400]*11 + [18400]
    no_setup = plan(twelve, mode=mode, include_setup_cost=False, **opts)
    assert (no_setup.scheduled_sections, no_setup.total_spend_yuan) == (1, 12*6400)


def test_milp_can_merge_adjacent_sections_under_an_exact_budget():
    units = [unit(i) for i in range(11)]
    result = plan(units, mode="unified_milp", total_budget_yuan=82400, allow_rehab=False)
    assert result.total_spend_yuan == 82400 and result.scheduled_sections == 1
    assert result.yearly_panel[0]["treated_units"] == 11
    # New demand is not retroactively made eligible for the first period.
    units = [unit(i, pci=99, natural_paths={"pci": [98, 96, 89]}) for i in range(3)]
    result = plan(units, 3, "unified_milp", allow_rehab=False)
    assert [y["spend_yuan"] for y in result.yearly_panel] == [0, 0, 31200]


@pytest.mark.parametrize("options", [dict(safety_budget_cap_ratio=-.1), dict(safety_budget_cap_ratio=1.1),
                                     dict(total_budget_yuan=-1), dict(annual_caps_yuan=[float("nan")]),
                                     dict(target_rate_pct=101), dict(target_mean_pqi=-.1)])
def test_invalid_policy_parameters_are_rejected(options):
    with pytest.raises(ValueError):
        plan([unit()], **options)


def test_external_project_mapping_preserves_zero_missing_geometry_and_flags():
    from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame

    frame = pd.DataFrame([
        dict(segment_id="A", route_id="G10", highway_grade="一级公路", direction_code="UP", lane_code="1",
             start_stake_m=10, end_stake_m=130, pavement_type="沥青混凝土", pci_standard_t=0, rqi_t=91,
             area_m2=450, management_unit="甲", safety_recheck=True, structure_category="subgrade"),
        dict(segment_id="B", route_id="S88", highway_grade="class_3", direction_code="DOWN", lane_code="2",
             start_stake_m=0, end_stake_m=300, pavement_type="水泥混凝土", pci_standard_t=67,
             management_unit="乙", structure_category="桥梁", quality_blocked=True),
    ])
    supplied = {"A": {"pci_standard": [0.0, 0.0]}, "B": {"pci": [65.0, 60.0]}}
    old = frame.copy(deep=True)
    a, b = units_from_regional_frame(frame, supplied)
    pd.testing.assert_frame_equal(frame, old)
    assert (a.segment_id, a.direction, a.lane, a.highway_grade, a.length_m) == ("A", "UP", "1", "class_1", 120)
    assert (a.pci_t, a.area_m2, a.management_unit, a.natural_paths["pci"]) == (0, 450, "甲", [0., 0.])
    assert a.safety_recheck and not a.quarantined and not a.is_special
    assert (b.pavement_type, b.is_special, b.special_kind, b.quarantined) == ("cement", True, "bridge", True)
    assert b.area_m2 is None and b.rqi_t is None and not b.safety_recheck and not b.natural_paths
    assert all(u.management_unit == "覆盖" for u in units_from_regional_frame(frame, management_unit="覆盖"))
    with pytest.raises(ValueError):
        units_from_regional_frame(pd.concat([frame, frame]))


def test_external_project_direction_only_does_not_manufacture_lane_continuity():
    from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame

    records = pd.DataFrame([dict(segment_id=f"s{i}", route_id="S220", direction="下行", start_m=i*100,
                                 segment_length_m=100, pci_t=71, rqi_t=81, highway_grade="class_2",
                                 structure_category="路基", pavement_type="asphalt") for i in range(3)])
    units = units_from_regional_frame(records)
    assert all(u.end_m == u.start_m + 100 and not u.lane for u in units)
    assert not plan(units, mode="gradient_remediation").total_spend_yuan
    assert plan(units, mode="gradient_remediation", enforce_min_length=False).total_spend_yuan > 0


@pytest.fixture(scope="module")
def seed_units():
    from pavement_knowledge.decision_v4_1.network_loader import load_seed_network_units

    paths = [ROOT / name for name in (
        "databases/pavement_knowledge.duckdb", "data/prediction_v2/operational_2025_v2.parquet",
        "data/prediction_v3_3/operational_5yr_multi_index_v3_3.parquet",
        "data/operational_inputs/h1/units.jsonl", "data/operational_inputs/h2/assessments.jsonl",
    )]
    before = [(p.stat().st_size, p.stat().st_mtime_ns) for p in paths]
    units = load_seed_network_units()
    assert before == [(p.stat().st_size, p.stat().st_mtime_ns) for p in paths]
    return units


def test_seed_real_grid_lineage_and_cement_mapping(seed_units):
    asphalt = [u for u in seed_units if u.pavement_type == "asphalt"]
    cement = [u for u in seed_units if u.pavement_type == "cement"]
    assert len(asphalt) == 14090 and len(cement) == 80
    assert len({u.segment_id for u in seed_units}) == len(seed_units)
    assert len({u.source_record_id for u in cement}) == 80
    assert len({sid for u in cement for sid in u.mapped_segment_ids}) == 88
    assert sum(u.length_m for u in cement) == 8012 and all(not u.natural_paths for u in cement)
    assert sum(u.length_m for u in asphalt) == 1409388
    assert {u.route_id: u.management_unit for u in asphalt} == {
        "G80_GUANGYUN": "广云", "G0422_XINBO": "新博", "S51_YUNLUO": "云罗", "G2518_YUNLUO": "云罗",
        "S14_XINYANG_EAST": "新阳东", "S14_XINYANG_WEST": "新阳西", "S6_HEHUIGUAN": "河惠莞",
    }
    assert Counter(u.input_mode for u in asphalt) == {"pci_fallback": 5456, "full_5": 8634}
    assert all(u.highway_grade == "expressway" and u.area_m2 > 0 for u in asphalt)
    assert sum(u.safety_recheck for u in asphalt) == 147
    assert sum(u.is_special for u in asphalt) == 5020
    assert Counter(u.special_kind for u in asphalt if u.is_special) == {"bridge": 4357, "tunnel": 657, "boundary": 6}
    assert all(len(u.natural_paths["pci"]) == 5 for u in asphalt)
    assert all(not any(v is not None for v in u.natural_paths.get("rqi", []))
               for u in asphalt if u.input_mode == "pci_fallback")
    with duckdb.connect(str(ROOT / "databases/pavement_knowledge.duckdb"), read_only=True) as db:
        blocked = db.execute("""SELECT segment_id FROM read_json(?, format='newline_delimited',
            columns={segment_id:'VARCHAR',status:'VARCHAR'}) WHERE status='quality_blocked'""",
                             [str(ROOT / "data/operational_inputs/h1/units.jsonl")]).fetchall()
        assert len(blocked) == 654 and not {x[0] for x in blocked}.intersection(u.segment_id for u in asphalt)
        # Compare a complete trajectory to the frozen baseline, independently of the loader.
        sid = "G0422_XINBO_DOWN_B_836598_836700"
        rows = db.execute("""SELECT pci_standard, rqi, rdi, pbi, sri FROM read_parquet(?)
             WHERE segment_id=? AND model='appendix_c_modified_s_age' AND scenario='baseline'
                 AND as_of_year=2025 ORDER BY target_year""",
                          [str(ROOT / "data/prediction_v3_3/operational_5yr_multi_index_v3_3.parquet"), sid]).fetchall()
        sample = next(u for u in asphalt if u.segment_id == sid)
        for j, key in enumerate(("pci", "rqi", "rdi", "pbi", "sri")):
            assert sample.natural_paths[key] == pytest.approx([r[j] for r in rows])


def test_seed_origin_and_horizon_guard():
    from pavement_knowledge.decision_v4_1.network_loader import load_seed_network_units

    for kwargs in (dict(as_of_year=2024), dict(horizon_years=0), dict(horizon_years=31)):
        with pytest.raises(ValueError):
            load_seed_network_units(**kwargs)


def test_seed_rolling_plan_new_demand_is_not_frozen_at_2026(seed_units):
    # At 92 the predeclared expressway preventive threshold admits new deteriorating
    # units each year. No annual cap or forced spending masks a frozen candidate set.
    rules = [dict(trigger_pci=92, double_rehab_pci=60, single_rehab_pci=70)]
    result = plan(seed_units, 5, "gradient_remediation", gradient_thresholds=rules, enforce_min_length=False)
    assert result.years == list(range(2026, 2031))
    assert result.metadata["eligible_asphalt_units"] == 9070
    assert result.metadata["extrapolated_after_horizon"] is None
    assert result.metadata["forecast_model"] == "appendix_c_modified_s_age"
    assert result.total_spend_yuan == result.admin_summary["grand_total"]["spend_yuan"]
    assert all(row["spend_yuan"] > 0 and row["treated_units"] > 0 for row in result.yearly_panel)
    assert all(row["evaluated_m"] == 863504 and row["unknown_m"] == 545884 + 8012
               for row in result.yearly_panel)
    newly = Counter()
    for u, row in zip(seed_units, result.unit_schedule, strict=True):
        if u.pavement_type == "cement" or u.is_special or u.quarantined:
            assert row["scheduled_year"] is None and not row["total_spend_yuan"]
        elif not u.safety_recheck:
            trigger = next((2026+j for j, value in enumerate(u.natural_paths["pci"]) if value <= 92), None)
            assert row["scheduled_year"] == trigger
            if trigger is not None and u.natural_paths["pci"][0] > 92:
                newly[trigger] += 1
    assert set(newly) == {2027, 2028, 2029, 2030}
    sample = next(u for u in seed_units if u.input_mode == "full_5" and not u.is_special)
    extended = plan([sample], 8, "gradient_remediation")
    assert extended.metadata["extrapolated_after_horizon"] == 5
    last = sample.natural_paths["pci"][-1]
    assert extended.unit_schedule[0]["yearly"][7]["initial_pci"] == round(max(0, last+3*(last-sample.pci_t)/5), 2)


def test_default_milp_rechecks_full_seed_each_year_with_minimum_lengths(seed_units):
    result = plan(seed_units, 5, "unified_milp")
    assert result.solver_status == "certified" and result.mip_gap == pytest.approx(0)
    assert all(y["spend_yuan"] > 0 for y in result.yearly_panel)
    assert all(y["kpi_status"] == "undetermined" for y in result.yearly_panel)
    assert all(y["rate_lo_pct"] < y["rate_pct"] < y["rate_hi_pct"] for y in result.yearly_panel)
    new = Counter()
    for u, row in zip(seed_units, result.unit_schedule, strict=True):
        year = row["scheduled_year"]
        if year is None:
            continue
        assert not (u.quarantined or u.is_special) and u.pavement_type == "asphalt"
        if not u.safety_recheck:
            assert row["yearly"][year-2026]["demand_class"] != "无需养护"
            if row["yearly"][0]["demand_class"] == "无需养护":
                new[year] += 1
    assert all(new[y] > 0 for y in (2028, 2029, 2030))
    assert result.total_spend_yuan == result.admin_summary["grand_total"]["spend_yuan"]


def test_met_target_never_adds_unflagged_filler_to_a_short_safety_run():
    units = [unit(i, pci=95, safety_recheck=(i == 1)) for i in range(3)]
    result = plan(units)
    assert result.total_spend_yuan == 0
    assert all(r["scheduled_year"] is None for r in result.unit_schedule)


@pytest.mark.parametrize("h", [1, 3, 5, 8, 10, 30])
def test_live_formulas_are_on_the_correct_row_and_year(h):
    units = [unit(0, route_id="G3", highway_grade="class_1"),
             unit(1, route_id="S2", highway_grade="class_2"),
             unit(2, route_id="G4", highway_grade="class_2", management_unit="乙")]
    library = build_template_library(result=plan(units, h, "gradient_remediation", enforce_min_length=False))
    book = openpyxl.load_workbook(BytesIO(export_template_xlsx(library)), data_only=False)
    detail, panel, admin, _ = book.worksheets
    for row in range(2, 5):
        for t in range(h):
            pci_col = get_column_letter(26+6*t)
            pqi_col = get_column_letter(21+6*h+t)
            pqi = detail.cell(row, 21+6*h+t)
            mqi = detail.cell(row, 21+7*h+t)
            assert pqi.data_type == mqi.data_type == "f"
            assert f"{pci_col}{row}" in pqi.value and f"{pqi_col}{row}" in mqi.value
            assert f"O{row}" in pqi.value and f"L{row}" in mqi.value
            if row == 2:
                assert "0.35*" in pqi.value and all(f"{letter}{row}" in pqi.value for letter in "PQR")
            else:
                assert "0.6*" in pqi.value and "0.4*" in pqi.value
            assert "0.7*" in mqi.value
        for base_col, total in ((24, 21+8*h), (25, 22+8*h)):
            refs = ",".join(f"{get_column_letter(base_col+6*t)}{row}" for t in range(h))
            assert detail.cell(row, total).value == f"=SUM({refs})"
    assert panel["C"+str(h+2)].value == f"=SUM(C2:C{h+1})"
    # 甲 has two administrative classes, 乙 has one. No subtotal includes another unit.
    assert [admin.cell(i, 2).value for i in range(3, 9)] == ["国道", "合计", "国道", "省道", "合计", f"{h}年总计"]
    for j in range(3, admin.max_column+1):
        col = get_column_letter(j)
        assert admin.cell(4, j).value == f"=SUM({col}3:{col}3)"
        assert admin.cell(7, j).value == f"=SUM({col}5:{col}6)"
        assert admin.cell(8, j).value == f"=SUM({col}4,{col}7)"
    for row in (3, 5, 6):
        for j in range(3, admin.max_column-1):
            value = admin.cell(row, j).value
            ref = get_column_letter(21+8*h+(j-3)%2)
            assert value.startswith("=SUMIFS(") and f"${ref}$2:${ref}$4" in value
            assert f"$A{row}" in value and f"$B{row}" in value
    book.close()


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r", "  =", " \t"])
def test_xlsx_and_csv_escape_untrusted_text_and_keep_numeric_zero(prefix):
    attack = prefix + "danger"
    raw = dict(route_id=attack, direction=attack, lane=attack, station_range=attack,
               management_unit=attack, method=attack, pavement_type=attack, length_m=100, baseline_pci=0,
               year=2026, allocated_yuan=123.45, l2_missing=[attack])
    lib = build_template_library(rows=[raw], metrics={"strategy": attack, "model": attack})
    book = openpyxl.load_workbook(BytesIO(export_template_xlsx(lib)))
    detail, panel, admin, notes = book.worksheets
    for cell in [detail[f"{col}2"] for col in ("A", "B", "C", "F", "I", "J", "W")] + [
            detail.cell(2, detail.max_column), panel["B2"], admin["A3"], notes["B5"]]:
        assert cell.data_type == "s" and cell.value == "'" + attack
    assert detail["N2"].value == 0
    csv_row = list(csv.reader(StringIO(export_template_csv(lib).decode("utf-8-sig"), newline="")))[1]
    assert all(csv_row[j] == "'" + attack for j in [0, 1, 2, 5, 8, 9, 16, -1])
    assert float(csv_row[13]) == 0
    book.close()


@pytest.mark.parametrize("family", ["v3", "v4", "regional", "v4_1"])
@pytest.mark.parametrize("h", [1, 3, 5])
def test_universal_adapter_preserves_years_costs_and_grain(family, h):
    end = 2025+h
    if family == "v4_1":
        u = unit(pci=99, natural_paths={"pci": [99]*(h-1)+[71]})
        lib = build_template_library(result=plan([u], h, "gradient_remediation", enforce_min_length=False))
        expected = 18400
    else:
        metrics = dict(decision_version=family, as_of_year=2025, library_years=h)
        if family == "v3":
            rows = [dict(section_id="sec", route_id="G80", direction="UP", lane="A", start_m=100,
                         end_m=200, primary_treatment_id=THIN, total_cost_yuan=8000, year=end)]
        elif family == "v4":
            rows = [dict(route="G80", section="广云", direction="UP", lane="A", start_m=100, end_m=200,
                         year=end, method_id=THIN, allocated_yuan=8000, segment_ids=["u1", "u2"],
                         unit_allocations=[dict(segment_id="u1", start_m=100, end_m=140, allocated_yuan=5000),
                                           dict(segment_id="u2", start_m=140, end_m=200, allocated_yuan=3000)])]
        else:
            metrics.update(metric="PQI", years=list(range(2026, end+1)),
                           assessments=[dict(year=end, evaluated_m=100, total_m=200, mean=85,
                                             percent=70, target_percent=80, target_mean=82)])
            rows = [dict(segment_id="s", route_id="S12", direction_code="UP", lane_code="A", length_m=100,
                         status="拟安排", year=str(end), demand_year=2026, method="薄层罩面", estimate_yuan=7400,
                         allocated_yuan=8000, pci=70, before=77, after=85, pci_plan_path=[70]*(h-1)+[94]),
                    dict(segment_id="b", route_id="S12", status="储备", year=end, method="挖补", length_m=100,
                         estimate_yuan=6000, allocated_yuan=0)]
        lib = build_template_library(rows=rows, metrics=metrics)
        expected = 8000
    assert lib["years"] == list(range(2026, end+1))
    assert lib["horizon_years"] == h and lib["scheduled_sections"] == 1
    assert lib["total_spend_yuan"] == lib["admin_summary"]["grand_total"]["spend_yuan"] == expected
    assert [y["spend_yuan"] for y in lib["yearly_panel"]] == [0]*(h-1)+[expected]
    assert lib["total_treated_km"] == .1
    assert all(len(r["yearly"]) == h for r in lib["unit_schedule"])
    assert lib["unit_schedule"][0]["scheduled_year"] == end
    if family == "v4":
        assert [(r["segment_id"], r["length_m"], r["total_spend_yuan"]) for r in lib["unit_schedule"]] == [
            ("u1", 40, 5000), ("u2", 60, 3000)]
    if family == "regional":
        r = lib["unit_schedule"][0]["yearly"][-1]
        assert (r["initial_pci"], r["post_pci"], r["post_pqi"]) == (70, 94, 85)
        assert lib["unit_schedule"][1]["scheduled_year"] is None
        p = lib["yearly_panel"][-1]
        assert (p["rate_pct"], p["mean_pqi"], p["rate_lo_pct"], p["rate_hi_pct"]) == (70, 85, 35, 85)
    prototype = plan([unit()], h, "gradient_remediation")
    assert set(lib["yearly_panel"][0]) == set(prototype.yearly_panel[0])
    assert set(lib["unit_schedule"][0]) == set(prototype.unit_schedule[0])
    assert set(lib["unit_schedule"][0]["yearly"][0]) == set(prototype.unit_schedule[0]["yearly"][0])
    assert len(openpyxl.load_workbook(BytesIO(export_template_xlsx(lib))).worksheets) == 4
    assert len(list(csv.reader(StringIO(export_template_csv(lib).decode("utf-8-sig"))))) == 1+len(lib["unit_schedule"])


def test_adapter_and_export_never_move_an_explicit_year_to_year_one():
    with pytest.raises(ValueError):
        build_template_library(rows=[dict(year=2031, method_id=THIN, allocated_yuan=100)], horizon_years=5)
    lib = build_template_library(rows=[dict(year=2033, method_id=THIN, allocated_yuan=100)], horizon_years=8)
    assert lib["years"][-1] == 2033 and lib["yearly_panel"][-1]["spend_yuan"] == 100
    lib["unit_schedule"][0]["yearly"].reverse()
    for export in (export_template_xlsx, export_template_csv):
        with pytest.raises(ValueError):
            export(lib)


def test_no_cross_grade_cancellation_or_early_rounding_of_fractional_shortfall():
    # A long passing class-2 unit cannot clear the separate class-3 target.
    units = [unit(0, pci=95, length=900), unit(1, pci=75, length=101, start=900, highway_grade="class_3")]
    result = plan(units, target_rate_pct=80, target_mean_pqi=0, total_budget_yuan=0,
                  enforce_min_length=False)
    row = result.yearly_panel[0]
    assert row["shortfall_km"] == pytest.approx(.0808)
    assert row["shortfall_pp"] == pytest.approx(100*80.8/1001)
    assert row["additional_budget_needed_yuan"] == 12000 + 64*101
    assert result.group_assessments[1]["shortfall_km"] == pytest.approx(.0808)


def test_cheaper_eligible_skid_method_is_reserved_before_discretionary_work():
    safety = unit(pci=99, safety_recheck=True, eligible_methods=[THIN, "TRT_MICRO_SURFACING"])
    ordinary = unit(1, start=1000)
    result = plan([safety, ordinary], mode="unified_milp", enforce_min_length=False,
                  total_budget_yuan=20000, safety_budget_cap_ratio=.5)
    assert result.unit_schedule[0]["scheduled_method_id"] == "TRT_MICRO_SURFACING"
    assert result.total_spend_yuan == 10000
    assert result.unit_schedule[1]["scheduled_year"] is None


def test_safety_cap_covers_the_whole_minimum_run_and_cannot_reset_each_year():
    mixed = [unit(i, safety_recheck=(i == 1)) for i in range(3)]
    assert plan(mixed, mode="unified_milp", total_budget_yuan=60000,
                safety_budget_cap_ratio=.5).total_spend_yuan == 0
    assert plan(mixed, mode="unified_milp", total_budget_yuan=62400,
                safety_budget_cap_ratio=.5).total_spend_yuan == 31200
    two = [unit(0, safety_recheck=True), unit(1, start=500, safety_recheck=True)]
    for mode in MODES:
        result = plan(two, 3, mode, enforce_min_length=False, total_budget_yuan=40000,
                      annual_caps_yuan=[40000]*3, safety_budget_cap_ratio=.5)
        assert [p["spend_yuan"] for p in result.yearly_panel] == [18400, 0, 0]


def test_target_distinguishes_unbuildable_from_budget_limited_and_rounds_up_to_cents():
    short = plan([unit()], total_budget_yuan=1000, target_rate_pct=100)
    assert short.yearly_panel[0]["additional_budget_needed_yuan"] == "infeasible"
    assert short.yearly_panel[0]["shortfall_km"] == .1
    # An extra 61333.33 would still yield only 18399.999 under the 30% cap.
    limited = plan([unit(safety_recheck=True)], total_budget_yuan=0, target_rate_pct=100,
                   safety_budget_cap_ratio=.3, enforce_min_length=False)
    assert limited.yearly_panel[0]["additional_budget_needed_yuan"] == 61333.34


def test_target_inversion_matches_exhaustive_sections_and_annual_cost():
    # Independent 2^7 enumeration, including a gap that forbids treating the first two alone.
    from itertools import product
    lengths = [70, 110, 140, 120, 100, 90, 160]
    areas = [65, 175, 105, 49, 105, 175, 94]
    units = [unit(i, length=length, start=sum(lengths[:i]), area_m2=areas[i])
             for i, length in enumerate(lengths)]
    legal = []
    for bits in product((False, True), repeat=len(units)):
        metres = bill = run = 0
        for i, selected in enumerate(bits+(False,)):
            if selected:
                bill += (0 if run else 12000) + 64*areas[i]
                metres += lengths[i]
                run += lengths[i]
            else:
                if 0 < run < 300:
                    break
                run = 0
        else:
            legal.append((metres, bill))
    for rate, cap in [(30, 20000), (55, 41000), (80, 51700), (88, 70000)]:
        target = sum(lengths)*rate/100
        minimum = min(bill for metres, bill in legal if metres >= target)
        gap, best_bill = min((max(0, target-metres), bill) for metres, bill in legal if bill <= cap)
        result = plan(units, target_rate_pct=rate, target_mean_pqi=0, total_budget_yuan=cap)
        assert result.total_spend_yuan == best_bill
        assert result.yearly_panel[0]["additional_budget_needed_yuan"] == max(0, minimum-cap)
        assert result.yearly_panel[0]["shortfall_km"] == pytest.approx(gap/1000)


def test_gradient_respects_smaller_next_annual_reserve_when_total_is_almost_exhausted():
    # Ordinary work uses 18,400 in year one, leaving 21,600 overall.
    # 50% of the second annual cap is only 15,000 despite the 20,000 total reserve.
    ordinary = unit(0, pci=55)
    safety = unit(1, start=500, pci=98, safety_recheck=True, natural_paths={"pci": [None, 98]})
    result = plan([ordinary, safety], 2, "gradient_remediation", enforce_min_length=False,
                  annual_caps_yuan=[20000, 30000], total_budget_yuan=40000, safety_budget_cap_ratio=.5)
    assert [p["spend_yuan"] for p in result.yearly_panel] == [18400, 0]


def test_uncapped_separate_lanes_equal_independent_optima_across_30_years():
    lanes = [[unit(i, lane=str(j), segment_id=f"L{j}-{i}", safety_recheck=(i == 2 and j % 2 == 0),
                   natural_paths={"pci": [95, 88, 86, 85, 82]}) for i in range(12)] for j in range(5)]
    full = plan([u for lane in lanes for u in lane], 30, "unified_milp")
    pieces = [plan(lane, 30, "unified_milp") for lane in lanes]
    assert full.solver_status == "certified"
    assert full.total_spend_yuan == sum(p.total_spend_yuan for p in pieces)
    assert full.scheduled_sections == sum(p.scheduled_sections for p in pieces)
    assert full.total_treated_km == pytest.approx(sum(p.total_treated_km for p in pieces))


def test_template_live_weighted_dashboard_and_sheet_four_totals(workbook_units):
    lib = build_template_library(result=plan(workbook_units, 5, "gradient_remediation",
                                            decay_model="weibull_template"))
    book = openpyxl.load_workbook(BytesIO(export_template_xlsx(lib)))
    detail, panel, admin, notes = book.worksheets
    assert detail.max_row == 437
    for t in range(5):
        col = get_column_letter(51+t)
        for key in ("L", "M", "N", "P"):
            cell = panel[f"{key}{t+2}"]
            assert cell.data_type == "f" and f"${col}$2:${col}$437" in cell.value
            assert "$H$2:$H$437" in cell.value
        assert "SUMPRODUCT" in panel[f"P{t+2}"].value
    assert notes["B8"].data_type == notes["B9"].data_type == "f"
    assert "'年度目标与资金看板'!H7" in notes["B8"].value
    assert "'年度目标与资金看板'!E7" in notes["B9"].value
    assert admin["C5"].value == "=SUM(C3:C4)"
    for i, unit_row in enumerate(lib["unit_schedule"], 2):
        for t in range(5):
            y = unit_row["yearly"][t]
            pqi = detail.cell(i, 51+t)
            if y["post_pqi"] is None:
                assert pqi.value is None
            else:
                assert pqi.data_type == "f" and f"{get_column_letter(26+t*6)}{i}" in pqi.value
                assert f"{get_column_letter(51+t)}{i}" in detail.cell(i, 56+t).value
    assert not any("#REF!" in str(cell.value) for ws in book for row in ws for cell in row)
    book.close()


MICRO = "TRT_MICRO_SURFACING"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("safety", [False, True])
def test_all_methods_compete_within_budget_including_safety(mode, safety):
    # Thin overlay is preferred but only micro-surfacing fits the envelope.
    u = unit(eligible_methods=[THIN, MICRO], safety_recheck=safety)
    result = plan([u], mode=mode, enforce_min_length=False, total_budget_yuan=10000,
                  safety_budget_cap_ratio=1, target_rate_pct=100, target_mean_pqi=0)
    assert result.total_spend_yuan == 10000
    assert result.unit_schedule[0]["scheduled_method_id"] == MICRO
    assert result.yearly_panel[0]["treated_units"] == result.scheduled_sections == 1
    assert result.yearly_panel[0]["kpi_status"] == "pass"
    if safety:
        blocked = replace(u, eligible_methods=["TRT_HOT_IN_PLACE_RECYCLING"])
        assert not plan([blocked], mode=mode, enforce_min_length=False).total_spend_yuan


@pytest.mark.parametrize("mode", MODES)
def test_preference_breaks_only_exact_ties_and_cannot_split_a_unit(mode):
    cfg = load_config()
    cfg["treatments"][MICRO] = dict(cfg["treatments"][THIN])
    req = RollingPlanRequest(mode=mode, horizon_years=1, enforce_min_length=False,
                             target_rate_pct=100, target_mean_pqi=0)
    u = unit(eligible_methods=[MICRO, THIN, THIN])
    result = run_unified_rolling_plan([u], req, cfg)
    assert result.unit_schedule[0]["scheduled_method_id"] == THIN
    assert result.total_spend_yuan == 18400
    cfg["treatments"][MICRO]["price_hi"] -= .0001  # one cent per unit
    cheaper = run_unified_rolling_plan([u], req, cfg)
    assert cheaper.unit_schedule[0]["scheduled_method_id"] == MICRO
    assert cheaper.total_spend_yuan == 18399.99


def test_inversion_credits_only_the_gain_of_the_method_actually_selected():
    # The cheaper micro-surfacing crosses 80 but cannot attain a mean of 93.
    u = unit(eligible_methods=[THIN, MICRO])
    knobs = dict(target_rate_pct=100, target_mean_pqi=93, enforce_min_length=False)
    result = plan([u], total_budget_yuan=10000, **knobs)
    assert result.yearly_panel[0]["additional_budget_needed_yuan"] == 8400
    assert result.yearly_panel[0]["kpi_status"] == "fail"
    funded = plan([u], total_budget_yuan=18400, **knobs)
    assert funded.unit_schedule[0]["scheduled_method_id"] == THIN
    assert funded.yearly_panel[0]["kpi_status"] == "pass"


def test_additional_budget_rechecks_each_newly_affordable_safety_commitment():
    # The 31,200 target run unlocks one safety unit. 41,200 unlocks the second.
    units = [unit(0, area_m2=300)] + [
        unit(i, pci=98, start=500*i, safety_recheck=True, eligible_methods=[MICRO]) for i in (1, 2)]
    opts = dict(target_rate_pct=100, target_mean_pqi=0, enforce_min_length=False,
                safety_budget_cap_ratio=.5)
    initial = 5000
    p = plan(units, total_budget_yuan=initial, **opts).yearly_panel[0]
    funded_cap = initial + p["additional_budget_needed_yuan"]
    assert funded_cap == 51200
    funded = plan(units, total_budget_yuan=funded_cap, **opts).yearly_panel[0]
    assert funded["treated_units"] == 3 and funded["kpi_status"] == "pass"
    assert funded["additional_budget_needed_yuan"] == 0
    below = plan(units, total_budget_yuan=funded_cap-.01, **opts).yearly_panel[0]
    assert below["kpi_status"] == "fail" and below["additional_budget_needed_yuan"] == .01


@pytest.mark.parametrize("mode", MODES)
def test_touching_management_units_have_independent_minima_and_setups(mode):
    def pair(length):
        return [unit(0, length=length), unit(1, length=length, start=length, management_unit="乙")]
    assert plan(pair(200), mode=mode, target_rate_pct=100).total_spend_yuan == 0
    result = plan(pair(300), mode=mode, target_rate_pct=100)
    assert result.scheduled_sections == 2
    assert [r["total_spend_yuan"] for r in result.unit_schedule] == [31200, 31200]


@pytest.mark.parametrize("mode", MODES)
def test_unknown_labels_retain_l1_support_without_imputation_or_funding(mode):
    from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame

    base = dict(route_id="G12", start_m=0, end_m=500, pci=65, rqi=71, safety_recheck=True)
    rows = [dict(base, segment_id="a"), dict(base, segment_id="b", pavement_type="沥青砼", grade="class_20"),
            dict(base, segment_id="c", pavement_type="未登记", grade="二级公路")]
    units = units_from_regional_frame(pd.DataFrame(rows))
    assert [(u.pavement_type, u.highway_grade) for u in units] == [
        ("unknown", "unknown"), ("asphalt", "unknown"), ("unknown", "class_2")]
    result = plan(units, mode=mode)
    assert result.total_spend_yuan == result.metadata["eligible_asphalt_units"] == 0
    assert all(r["baseline_pci"] == 65 and r["yearly"][0]["post_pqi"] is None for r in result.unit_schedule)
    p = result.yearly_panel[0]
    assert (p["total_m"], p["unknown_m"], p["evaluated_m"]) == (1500, 1500, 0)
    assert p["target_rate_pct"] is p["target_mean_pqi"] is None
    assert all(g["target_rate_pct"] is None and g["target_mean_pqi"] is None for g in result.group_assessments)


@pytest.mark.parametrize("mode", MODES)
def test_unfunded_demand_and_verification_are_independent(mode):
    units = [unit(0, l2_missing=["结构核验"]), unit(1, pci=99, l2_missing=["资料核对"]),
             unit(2, pci=99, safety_recheck=True), unit(3, pci=99, l2_verified=True)]
    result = plan(units, mode=mode, total_budget_yuan=0, enforce_min_length=False)
    for row, u, label in zip(result.unit_schedule, units, ["未获资金安排", "无需养护", "未获资金安排", "无需养护"]):
        assert row["scheduled_method_name"] == row["yearly"][0]["action_name"] == label
        assert row["l2_missing"] == u.l2_missing
        assert row["l2_verified"] is (u.l2_verified and not u.l2_missing)


def test_explicit_origin_preserves_flat_first_forecast_regardless_of_horizon():
    from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame

    frame = pd.DataFrame([dict(segment_id="a", route_id="G12", start_m=0, end_m=100,
                               highway_grade="二级公路", pavement_type="沥青砼", pci=75)])
    (u,) = units_from_regional_frame(frame, {"a": {"pci": [75, 72, 69]}})
    assert u.natural_paths_include_origin is False
    assert build_natural_paths(u, 2, "modified_s", CFG)["pci"] == [75, 72]
    anchored = replace(u, natural_paths_include_origin=True)
    assert build_natural_paths(anchored, 4, "modified_s", CFG)["pci"] == [72, 69, 66, 63]
    assert build_natural_paths(anchored, 1, "modified_s", CFG)["pci"] == [72]


def test_final_grade_uses_unrounded_pqi_in_csv_and_live_excel():
    value = 89.999
    u = unit(pci=value, rqi_t=value, natural_paths={"pci": [value], "rqi": [value]})
    lib = build_template_library(result=plan([u], total_budget_yuan=0))
    row = lib["unit_schedule"][0]
    assert row["yearly"][0]["post_pqi"] == 90 and row["end_pqi_grade"] == "良"
    assert list(csv.reader(StringIO(export_template_csv(lib).decode("utf-8-sig"))))[1][-2] == "良"
    ws = openpyxl.load_workbook(BytesIO(export_template_xlsx(lib))).worksheets[0]
    assert ws["Z2"].value == value
    assert "AA2>=90" in ws.cell(2, ws.max_column-1).value


def test_legacy_group_bounds_and_deficits_are_combined_after_each_assessment():
    rows = [dict(year=2026, group="一级", total_m=1000, evaluated_m=1000, percent=100, mean=98,
                 target_percent=80, target_mean=80),
            dict(year=2026, group="三级", total_m=1000, evaluated_m=1000, percent=60, mean=62,
                 target_percent=80, target_mean=80)]

    def assess():
        return build_template_library(rows=[], metrics=dict(metric="PQI", assessments=rows,
                                                            jtg5110_kpi_status="pass"))["yearly_panel"][0]
    p = assess()
    assert p["mean_pqi"] == p["rate_pct"] == 80
    assert (p["kpi_status"], p["shortfall_pp"], p["shortfall_km"]) == ("fail", 10, .2)
    rows[1].update(total_m=2000)
    p = assess()
    assert (p["rate_lo_pct"], p["rate_hi_pct"], p["kpi_status"]) == (53.33, 86.67, "undetermined")
    rows[1].update(total_m=1000, percent=100)
    assert assess()["kpi_status"] == "fail"  # only the mean for grade 3 is below target


def test_legacy_mqi_management_and_verification_survive_template_export():
    rows = [dict(route_id="G25", section="养护甲", construction_section="工程1", year=2026, length_m=500,
                 method="薄层罩面", allocated_yuan=1234, after=87.123, review=["现场核验"], pending="宽度待核",
                 L2="verify_pricing", baseline_sci=90, baseline_bci=93, baseline_tci=95)]
    metrics = dict(metric="MQI", decision_version="regional_library",
                   assessments=[dict(year=2026, total_m=500, evaluated_m=500, mean=87.123, target_mean=85)])
    lib = build_template_library(rows=rows, metrics=metrics)
    row = lib["unit_schedule"][0]
    assert row["management_unit"] == lib["admin_summary"]["rows"][0]["management_unit"] == "养护甲"
    assert not row["l2_verified"] and {"现场核验", "宽度待核", "计价待核"} <= set(row["l2_missing"])
    p = lib["yearly_panel"][0]
    assert p["metric"] == "MQI" and p["mean_pqi"] is None and p["target_mean_pqi"] is None
    assert p["mean_mqi"] == 87.12 and p["target_mean_mqi"] == 85
    detail, dashboard, *_ = openpyxl.load_workbook(BytesIO(export_template_xlsx(lib))).worksheets
    assert detail["AB2"].value == pytest.approx(87.123)
    assert all(label in detail.cell(2, detail.max_column).value for label in row["l2_missing"])
    assert "MQI" in dashboard["P1"].value and dashboard["P2"].value == 87.12
    assert dashboard["S2"].value == "未反演" and p["additional_budget_needed_yuan"] is None


@pytest.mark.parametrize(("mode", "cap", "expected", "display"), [
    ("target_inversion", 0, "infeasible", "不可达"),
    ("target_inversion", 18400, 0, 0), ("target_inversion", 1000, 17400, 1.74),
    ("gradient_remediation", 0, None, "未反演"), ("unified_milp", 0, None, "未反演")])
def test_annual_counterfactuals_are_distinct_and_never_summed(mode, cap, expected, display):
    result = plan([unit()], h=2, mode=mode, target_rate_pct=100, target_mean_pqi=0,
                  total_budget_yuan=cap, enforce_min_length=expected == "infeasible")
    assert result.yearly_panel[0]["additional_budget_needed_yuan"] == expected
    ws = openpyxl.load_workbook(BytesIO(export_template_xlsx(build_template_library(result=result)))).worksheets[1]
    assert ws["S2"].value == display and ws["S4"].value == "—"


def test_admin_sumifs_escapes_literal_management_wildcards():
    names = ["养护*", "养护甲", "养护?", "养护~"]
    result = plan([unit(i, management_unit=name) for i, name in enumerate(names)],
                  target_rate_pct=100, enforce_min_length=False)
    ws = openpyxl.load_workbook(BytesIO(export_template_xlsx(build_template_library(result=result)))).worksheets[2]
    checked = set()
    for row in range(3, ws.max_row):
        if ws.cell(row, 1).value in names and ws.cell(row, 3).value.startswith("=SUMIFS("):
            checked.add(ws.cell(row, 1).value)
            formula = ws.cell(row, 3).value
            assert f'SUBSTITUTE(SUBSTITUTE(SUBSTITUTE($A{row},"~","~~"),"*","~*"),"?","~?")' in formula
    assert checked == set(names)


def test_regional_scalar_verification_never_lost_on_unfunded_rows():
    from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame

    base = dict(route_id="G55", start_m=0, end_m=500, highway_grade="二级公路", pavement_type="沥青砼",
                pci=65, rqi=75, l2_verified=True)
    frame = pd.DataFrame([dict(base, segment_id="A", l2_missing="结构核验"), dict(base, segment_id="B")])
    rows = plan(units_from_regional_frame(frame), total_budget_yuan=0).unit_schedule
    assert rows[0]["l2_missing"] == ["结构核验"] and not rows[0]["l2_verified"]
    assert rows[1]["l2_missing"] == [] and rows[1]["l2_verified"]


def test_inverse_safety_reserve_is_infeasible_when_share_is_zero():
    p = plan([unit(safety_recheck=True)], target_rate_pct=100, target_mean_pqi=0, total_budget_yuan=0,
             enforce_min_length=False, safety_budget_cap_ratio=0).yearly_panel[0]
    assert p["kpi_status"] == "fail" and p["additional_budget_needed_yuan"] == "infeasible"


def test_integer_bill_replays_at_year_21():
    units = [UnifiedUnit(str(i), "G101", direction=str(i), pci_t=50+i, rqi_t=85) for i in range(18)]
    caps = [123456.78] * 30
    options = dict(h=30, annual_caps_yuan=caps, target_rate_pct=92.3, target_mean_pqi=88.5)
    gap = plan(units, **options).yearly_panel[20]["additional_budget_needed_yuan"]
    assert gap == 4026293.22
    caps[20] = round(caps[20] + gap, 2)
    replay = plan(units, **options).yearly_panel[20]
    assert replay["kpi_status"] == "pass" and replay["spend_yuan"] == caps[20] == 4149750
    assert replay["additional_budget_needed_yuan"] == 0


@pytest.mark.parametrize("label,expected", [
    ("沥青砼", "asphalt"), ("水泥砼", "cement"), ("非沥青路面", "unknown"),
    ("沥青/水泥待核", "unknown"), ("non-asphalt", "unknown"), ("not asphalt", "unknown"),
    ("水泥沥青", "unknown"), ("沥青？", "unknown"), ("AC", "asphalt"), ("PCC", "cement"),
    ("沥青表面处治", "asphalt"), ("沥青贯入式碎、砾石", "asphalt"),
])
def test_material_requires_an_affirmative_label(label, expected):
    from pavement_knowledge.decision_v4_1.rolling_unified_planner import normalize_pavement_type
    assert normalize_pavement_type(label) == expected
    trial = plan([unit(length=500, pavement_type=label)], mode="unified_milp")
    assert (trial.total_spend_yuan > 0) is (expected == "asphalt")


def test_l2_evidence_survives_funding():
    from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame
    frame = pd.DataFrame([dict(route_id="G101", segment_id="A", start_m=0, end_m=500,
        highway_grade="class_2", pavement_type="沥青砼", pci=65, rqi=85, eligible_methods=[THIN],
        l2_verified=True, rut_depth_mm=5, asphalt_thickness_mm=150, deflection_001mm=20,
        core_thickness_mm=125, base_modulus_mpa=800)])
    (u,) = units_from_regional_frame(frame)
    assert (u.rut_depth_mm, u.asphalt_thickness_mm, u.deflection_001mm,
            u.core_thickness_mm, u.base_modulus_mpa) == (5, 150, 20, 125, 800)
    for budget in (0, 500000):
        row, = plan([u], mode="unified_milp", total_budget_yuan=budget).unit_schedule
        assert bool(row["scheduled_year"]) == bool(budget)
        assert row["l2_verified"] and not row["l2_missing"]
    partial = replace(u, l2_verified=False, rut_depth_mm=None)
    row, = plan([partial], mode="unified_milp").unit_schedule
    assert not row["l2_verified"] and row["l2_missing"] == ["rut_depth_mm"]
    measured = replace(partial, rut_depth_mm=0, l2_missing=["rut_depth_mm", "现场复核"])
    for budget in (0, 500000):
        row, = plan([measured], mode="unified_milp", total_budget_yuan=budget).unit_schedule
        assert row["l2_missing"] == ["现场复核"] and not row["l2_verified"]
