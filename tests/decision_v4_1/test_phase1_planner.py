"""Offline regressions for the planner's L1, budget and safety contracts."""
from dataclasses import replace

import pytest

from pavement_knowledge.decision_v4_1 import load_config
from pavement_knowledge.decision_v4_1 import rolling_unified_planner as planner

MODES = ("target_inversion", "gradient_remediation", "unified_milp")
CFG = load_config()


def road(**fields):
    return planner.UnifiedUnit(**(dict(
        segment_id="u", route_id="G80", highway_grade="unknown",
        length_m=500, start_m=0, end_m=500, area_m2=500,
        pci_t=60, rqi_t=92, rdi_t=95, pbi_t=98, sri_t=98,
        eligible_methods=["TRT_MICRO_SURFACING"], l2_verified=True,
    ) | fields))


def run(units, mode="unified_milp", h=1, **kwargs):
    return planner.run_unified_rolling_plan(
        units, planner.RollingPlanRequest(mode=mode, horizon_years=h, **kwargs), CFG)


@pytest.mark.parametrize("route, source, inferred", [
    ("G80", "", True), ("广云G80_东", "", True), ("S51-1", "", True),
    ("R20", "某高速公路检测表", True), ("某高速", "", True),
    ("X001", "", False), ("AGS80H", "", False), ("G", "普通公路", False),
])
def test_inference_requires_a_route_or_source_assumption(route, source, inferred):
    from pavement_knowledge.decision_v4_1.grade_assumptions import infer_highway_grade

    assert infer_highway_grade(route, source) == ("expressway" if inferred else None)


@pytest.mark.parametrize("mode", MODES)
def test_l1_inference_reaches_demand_selection_and_kpi_without_certifying_grade(mode):
    u = road()
    assert planner.classify_theoretical_demand(u, 91, 92, 95, CFG) == "预防性养护"
    assert planner._is_eligible_asphalt(u)
    assert planner._target_group(u, CFG) == "高速公路"
    result = run([u], mode, target_rate_pct=100, target_mean_pqi=87)
    row, = result.unit_schedule
    assert row["scheduled_year"] == 2026
    assert row["grade_source"] == "route_inferred_l1"
    assert row["grade_note"] == "公路等级按项目默认前提暂定（待L2复核）"
    assert row["highway_grade_code"] == "expressway"
    assert "公路技术等级待L2核认" in row["l2_missing"] and not row["l2_verified"]
    assert result.yearly_panel[0]["evaluated_m"] == u.length_m
    assert u.highway_grade == "unknown" and u.l2_verified and not u.l2_missing


def test_total_and_annual_envelopes_are_independent():
    request = planner.RollingPlanRequest(horizon_years=3, total_budget_yuan=90000)
    assert planner._annual_budget_caps(request) == (90000, [None, None, None])
    assert planner._annual_budget_caps(replace(request, annual_caps_yuan=[0, 15000])) == (
        90000, [0, 15000, None])
    assert not request.include_ancillary_cost


def test_row_safety_and_scope_counts_include_excluded_units():
    units = [
        road(segment_id="cement", highway_grade="expressway", pavement_type="cement", sri_t=74.9),
        road(segment_id="blocked", quarantined=True, safety_recheck=True),
        road(segment_id="bridge", is_special=True, special_kind="bridge",
             l2_missing=["现场核查、安全专项复核"]),
        road(segment_id="projected", natural_paths={"sri": [76, 74]}),
        road(segment_id="missing", sri_t=None), road(segment_id="normal"),
    ]
    result = run(units, h=2, total_budget_yuan=0)
    assert [r["safety_status"] for r in result.unit_schedule] == [
        "需安全专项复核", "需安全专项复核", "需安全专项复核", "规划期抗滑待核", "缺抗滑指标待核", "正常"]
    assert result.metadata["safety_status_counts"] == {
        "需安全专项复核": 3, "规划期抗滑待核": 1, "缺抗滑指标待核": 1, "正常": 1}
    assert result.metadata["cement_isolated_units"] == 1
    assert result.metadata["special_structure_units"] == 1
    assert result.metadata["quarantined_units"] == 1
    assert result.metadata["safety_signal_units"] == 1
    assert result.metadata["safety_review_units"] == 4


@pytest.mark.parametrize("fields, expected", [
    ({"route_id": "Y22", "grade_context": "高速公路检测报告"}, "route_inferred_l1"),
    ({"route_id": "Y22", "grade_source": "project_default"}, "route_inferred_l1"),
    ({"route_id": "Y22", "highway_grade": "expressway", "grade_source": "route_inferred_l1"},
     "route_inferred_l1"),
    ({"highway_grade": "class_2", "grade_source": "engineer_confirmed"}, "engineer_confirmed"),
    ({"highway_grade": "class_1"}, "source_table"),
])
def test_grade_provenance_and_precedence(fields, expected):
    unit = road(**fields)
    row, = run([unit], total_budget_yuan=0).unit_schedule
    assert row["grade_source"] == expected
    if expected == "route_inferred_l1":
        assert row["highway_grade_code"] == "expressway" and not row["l2_verified"]
        assert row["l2_missing"].count("公路技术等级待L2核认") == 1
    else:
        assert row["highway_grade_code"] == unit.highway_grade and row["l2_verified"]
        assert row["grade_note"] is None and row["l2_missing"] == []


@pytest.mark.parametrize("fields, reason", [
    ({"quarantined": True}, "quality_blocked"),
    ({"pavement_type": "cement"}, "cement_separate_audit"),
    ({"pavement_type": "unknown"}, "pavement_type_unknown"),
    ({"is_special": True, "special_kind": "tunnel"}, "structure_special_review"),
    ({"grade_source": "invalid"}, "highway_grade_unknown"),
    ({"grade_source": "conflict"}, "highway_grade_unknown"),
    ({"highway_grade": "class_20"}, "highway_grade_unknown"),
    ({"route_id": "X26"}, "highway_grade_unknown"),
])
def test_l1_grade_does_not_override_exclusions(fields, reason):
    result = run([road(**fields)])
    row, = result.unit_schedule
    assert result.metadata["eligible_asphalt_units"] == result.total_spend_yuan == 0
    assert row["excluded_reason"] == reason and row["scheduled_year"] is None


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("total, caps, expected", [
    (55_000, [0, 24_000, None], [0, 24_000, 24_000]),
    (24_000, [24_000, 24_000, 0], [24_000, 0, 0]),
    (None, [0, 24_000, 48_000], [0, 24_000, 48_000]),
    (0, [None, 24_000, 48_000], [0, 0, 0]),
    (24_000, None, [24_000, 0, 0]),
])
def test_caps_bind_on_real_competing_offers_in_all_three_modes(mode, total, caps, expected):
    # One 500 m² micro-surfacing offer costs 500 × 35 + 6,500. Independent directions
    # prevent a shared setup from making two offers affordable at the single-offer ceiling.
    units = [road(segment_id=f"s{i}", direction=f"lane-{i}", pci_t=46) for i in range(4)]
    result = run(units, mode, h=3, total_budget_yuan=total, annual_caps_yuan=caps,
                 target_rate_pct=100, target_mean_pqi=90)
    assert result.total_budget_yuan == total and result.total_spend_yuan == sum(expected)
    assert [y["spend_yuan"] for y in result.yearly_panel] == expected
    assert [y["cap_yuan"] for y in result.yearly_panel] == (caps or [None] * 3)
    assert result.metadata["annual_caps_yuan"] == (caps or [None] * 3)
    assert not result.metadata["include_ancillary_cost"]


def test_ancillary_cost_must_be_explicitly_enabled():
    base = run([road()])
    extra = run([road()], include_ancillary_cost=True)
    assert extra.metadata["include_ancillary_cost"]
    assert extra.total_spend_yuan - base.total_spend_yuan == 500 * sum(CFG["ancillary_per_m2"].values())


@pytest.mark.parametrize("changes, expected", [
    ({"safety_recheck": True, "baseline_sri": None}, "需安全专项复核"),
    ({"baseline_sri": 74.999}, "需安全专项复核"),
    ({"baseline_sri": 0}, "需安全专项复核"),
    ({"baseline_sri": 75}, "正常"),
    ({"baseline_sri": None, "baseline_pwi": 74}, "需安全专项复核"),
    ({"baseline_sri": None, "baseline_pwi": 75}, "正常"),
    ({"baseline_sri": 74, "highway_grade_code": "class_2"}, "正常"),
    ({"baseline_sri": float("nan")}, "缺抗滑指标待核"),
    ({"baseline_sri": 105}, "缺抗滑指标待核"),
    ({"yearly": [{"year": 2026}, {"year": 2027, "demand_class": "安全专项复核"}]}, "需安全专项复核"),
    ({"yearly": [{"year": 2027, "l2_missing": ["安全专项复核"]}]}, "需安全专项复核"),
    ({"l2_missing": "规划期抗滑专项复核"}, "规划期抗滑待核"),
    ({"l2_missing": ["安全专项复核", "规划期抗滑专项复核"]}, "需安全专项复核"),
    ({"yearly": [{"year": 2027, "natural_sri": 74.999}]}, "规划期抗滑待核"),
    ({"category": "安全专项复核", "scheduled_year": 2026}, "需安全专项复核"),
])
def test_safety_priority_is_independent_of_funding(changes, expected):
    row = {"highway_grade_code": "expressway", "pavement_type": "asphalt", "baseline_sri": 96}
    assert planner.safety_status_for_row(row | changes) == expected


def test_safety_counts_share_identifiers_and_retain_unrounded_threshold():
    result = run([road(sri_t=74.999)], freeze_non_pci=True)
    row, = result.unit_schedule
    assert row["baseline_sri"] == 75 and not row["safety_recheck"]
    assert row["safety_status"] == "需安全专项复核" and row["safety_review_required"]
    assert row["scheduled_year"] and row["safety_review_years"] == [2026]
    duplicate = {"segment_id": row["segment_id"], "baseline_sri": 98}
    more = [{"segment_id": "v", "l2_missing": ["规划期抗滑专项复核"]}, {}, {}]
    assert planner.safety_status_counts([row, duplicate, *more]) == {
        "需安全专项复核": 1, "规划期抗滑待核": 1, "正常": 0, "缺抗滑指标待核": 2}


def test_repeated_scope_identifiers_do_not_inflate_review_counts():
    unit = road(is_special=True, special_kind="bridge", quarantined=True, safety_recheck=True,
                pavement_type="cement")
    result = run([unit, replace(unit)], total_budget_yuan=0)
    for key in ("cement_isolated_units", "special_structure_units", "quarantined_units",
                "safety_review_units", "scope_inventory_units"):
        assert result.metadata[key] == 1


def test_conflicting_grade_provenance_blocks_even_a_parseable_candidate():
    u = road(highway_grade="expressway", grade_source="conflict")
    assert not planner._is_eligible_asphalt(u)
    result = run([u])
    assert result.unit_schedule[0]["excluded_reason"] == "highway_grade_unknown"


def test_pci_only_l1_can_schedule_without_fabricating_pqi_or_skid_evidence():
    unit = road(input_mode="pci_fallback", rqi_t=None, rdi_t=None, pbi_t=None, sri_t=None)
    result = run([unit])
    row, = result.unit_schedule
    assert row["scheduled_year"] == 2026 and not row["l2_verified"]
    assert row["yearly"][0]["post_pqi"] is None and result.yearly_panel[0]["evaluated_m"] == 0
    assert row["safety_status"] == "缺抗滑指标待核"


def test_local_template_preserves_invalid_grade_and_explicit_skid_indicator(tmp_path):
    import openpyxl

    path = tmp_path / "高速检测表.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["路线编号", "路幅", "公路等级", "起点桩号", "终点桩号", "路段长度（m）",
                  "路面类型", "MQI", "SCI", "PQI", "PCI", "SRI"])
    for route, grade in (("G80", "class_20"), ("W02", None)):
        sheet.append([route, "上行", grade, 0, 500, 500, "沥青", None, None, None, 70, 64])
    book.save(path)
    book.close()
    units = planner.load_template_workbook_units(path)
    blocked, inferred = run(units, total_budget_yuan=0).unit_schedule
    assert blocked["grade_source"] == "invalid" and blocked["excluded_reason"] == "highway_grade_unknown"
    assert inferred["grade_source"] == "route_inferred_l1" and inferred["baseline_sri"] == 64
    assert inferred["safety_status"] == "需安全专项复核"
