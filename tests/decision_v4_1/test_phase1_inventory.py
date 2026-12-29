"""Phase 1 scope, grade provenance and review exports, using synthetic local observations."""
import csv
from io import BytesIO, StringIO

import openpyxl
import pandas as pd
import pytest

from pavement_knowledge.decision_v4_1.network_loader import units_from_regional_frame
from pavement_knowledge.decision_v4_1.rolling_unified_planner import (
    RollingPlanRequest, run_unified_rolling_plan,
)
from pavement_knowledge.decision_v4_1.template_exporter import (
    build_template_library, export_template_csv, export_template_xlsx,
)


COUNTS = ("cement_isolated_units", "special_structure_units", "quarantined_units", "safety_review_units")


def observation(i, **fields):
    return dict(segment_id=f"u{i}", route_id="X001", direction_code="上行", lane_code="A",
                start_m=i * 500, end_m=(i + 1) * 500, as_of_year=2025,
                pavement_type="asphalt", highway_grade="expressway", structure_category="subgrade",
                pci_standard_t=78, rqi_t=86, rdi_t=88, pbi_t=85, sri_t=91) | fields


def test_grade_overlay_preserves_source_and_interval_without_mutating_inputs():
    frame = pd.DataFrame([observation(0, highway_grade=None), observation(1, highway_grade=None),
                          observation(2, highway_grade="class_2", grade_source="source_table")])
    original = frame.copy(deep=True)
    units = units_from_regional_frame(frame, highway_grades=[
        dict(route_id="X001", start_m=0, end_m=500, highway_grade="class_1", grade_source="engineer_confirmed")
    ])
    assert [(u.highway_grade, u.grade_source) for u in units][::2] == [
        ("class_1", "engineer_confirmed"), ("class_2", "source_table")]
    assert units[1].highway_grade == "unknown"
    pd.testing.assert_frame_equal(frame, original)


@pytest.mark.parametrize("marker,kind", [
    ({"supplemental_structure_category": "bridge"}, "bridge"),
    ({"section_structure_category": "隧道"}, "tunnel"),
    ({"bridge_tunnel_name": "测试大桥"}, "bridge"),
    ({"start_stake": "K0+000（隧道）"}, "tunnel"),
    ({"structure_category": "桥"}, "bridge"),
    ({"structure_category": "隧"}, "tunnel"),
])
def test_local_structure_markers_override_generic_roadbed(marker, kind):
    unit, = units_from_regional_frame(pd.DataFrame([observation(0, **marker)]))
    assert unit.is_special and unit.special_kind == kind
    assert not run_unified_rolling_plan([unit], RollingPlanRequest(horizon_years=1)).scheduled_sections


def test_no_project_wide_structure_inference_and_no_false_zero_for_legacy_subset():
    unit, = units_from_regional_frame(pd.DataFrame([
        observation(0, bridge_tunnel_name="无", route_name="某大桥高速公路", bridge_clearance_m=5),
    ]))
    assert not unit.is_special
    legacy = build_template_library(rows=[dict(route_id="X001", method="薄层罩面", allocated_yuan=2)])
    assert all(legacy["metadata"].get(key) is None for key in COUNTS)
    book = openpyxl.load_workbook(BytesIO(export_template_xlsx(legacy)))
    assert [book.worksheets[3].cell(i, 2).value for i in range(12, 16)] == ["未提供"] * 4


def test_inventory_uses_all_current_units_even_when_classes_overlap_and_budget_is_zero():
    rows = [observation(0, pavement_type="cement", supplemental_structure_category="bridge"),
            observation(1, quality_blocked=True, structure_category="tunnel"),
            observation(2, safety_recheck=True), observation(3, sri_t=65), observation(4)]
    result = run_unified_rolling_plan(units_from_regional_frame(pd.DataFrame(rows)),
                                     RollingPlanRequest(horizon_years=1, total_budget_yuan=0))
    library = build_template_library(result=result)
    assert [library["metadata"][k] for k in COUNTS] == [1, 2, 1, 2]
    assert all(r["scheduled_year"] is None for r in library["unit_schedule"][:2])
    check_exports(library, [1, 2, 1, 2])


def check_exports(library, counts):
    book = openpyxl.load_workbook(BytesIO(export_template_xlsx(library)))
    detail, _, _, parameters = book.worksheets
    assert [parameters.cell(i, 2).value for i in range(12, 16)] == counts
    exported = list(csv.reader(StringIO(export_template_csv(library).decode("utf-8-sig"))))
    for idx, item in enumerate(library["unit_schedule"], 2):
        assert item["safety_status"] in detail.cell(idx, detail.max_column).value
        assert item["safety_status"] in exported[idx - 1][-1]


def test_legacy_rows_merge_h2_sri_and_yearly_gaps_once_per_unit():
    rows = [observation(0, safety_recheck=True), observation(0, safety_recheck=True),
            observation(1, sri_t=60, quality_blocked=True),
            observation(2, pavement_type="cement", supplemental_structure_category="bridge"),
            observation(3, yearly=[{"year": 2026, "demand_class": "安全专项复核"}]),
            observation(4, pending=["安全专项复核"])]
    library = build_template_library(rows=rows, metrics={"as_of_year": 2025})
    assert [library["metadata"][k] for k in COUNTS] == [1, 1, 1, 4]
    check_exports(library, [1, 1, 1, 4])


def test_export_respects_full_scope_counts_over_selected_subset_and_keeps_annual_caps():
    metrics = dict(as_of_year=2025, horizon_years=2, total_budget_yuan=300,
                   annual_caps_yuan=[100, 200], include_ancillary_cost=True,
                   template_metadata=dict(zip(COUNTS, [3, 2, 0, 11])))
    library = build_template_library(rows=[observation(0)], metrics=metrics)
    assert [library["metadata"][k] for k in COUNTS] == [3, 2, 0, 11]
    assert library["total_budget_yuan"] == 300
    assert [p["cap_yuan"] for p in library["yearly_panel"]] == [100, 200]
    check_exports(library, [3, 2, 0, 11])


def test_same_geometry_without_matching_source_cannot_inherit_another_surveys_quarantine(tmp_path):
    from pavement_knowledge.agent_v6.source_reviews import match_reviews
    from hashlib import sha256

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "合表"
    sheet.append(["来源文件", "原始行号"])
    sheet.append(["甲/已判异常.xlsx", 9])
    sheet.append(["乙/其他来源.xlsx", 9])
    sheet.append(["甲/已判异常.xlsx", 9])
    original = tmp_path / "originals" / "merged.xlsx"
    original.parent.mkdir()
    book.save(original)
    digest = sha256(original.read_bytes()).hexdigest()
    source = {"source_file": original.name, "source_sha256": digest}
    reference = dict(observation(0), file_sha256="a"*64, source_sheet="原表", source_row=9,
                     relative_path="项目/甲/已判异常.xlsx", quality_blocked=True, safety_recheck=False)
    frame = pd.DataFrame([observation(0, source_file=original.name, source_sheet="合表", source_row=2),
                          observation(0, source_file=original.name, source_sheet="合表", source_row=3),
                          observation(0, source_file=original.name, source_sheet="合表", source_row=4,
                                      pci_standard_t=77)])
    before = frame.copy(deep=True)
    stamped = match_reviews(frame, [source], tmp_path, [reference])
    assert stamped.quality_blocked.tolist() == [True, False, False]
    pd.testing.assert_frame_equal(frame, before)
    assert sha256(original.read_bytes()).hexdigest() == digest


def test_direct_digest_must_match_sheet_row_and_year(tmp_path):
    from pavement_knowledge.agent_v6.source_reviews import match_reviews
    from hashlib import sha256

    original = tmp_path / "originals" / "survey.csv"
    original.parent.mkdir()
    original.write_bytes(b"synthetic source")
    digest = sha256(original.read_bytes()).hexdigest()
    source = {"source_file": original.name, "source_sha256": digest}
    reference = dict(observation(0), file_sha256=digest, source_sheet="甲", source_row=9,
                     relative_path="甲/survey.csv", quality_blocked=True, safety_recheck=True)
    base = dict(observation(0), source_file=original.name, source_sheet="甲", source_row=9)
    frame = pd.DataFrame([base, base | dict(as_of_year=2024), base | dict(source_sheet="乙"),
                          base | dict(source_row=10), base | dict(source_file="other.csv")])
    stamped = match_reviews(frame, [source], tmp_path, [reference])
    assert stamped.quality_blocked.tolist() == stamped.safety_recheck.tolist() == [True, False, False, False, False]


def test_marginal_structure_overlap_needs_review_without_assigning_thickness():
    from pavement_knowledge.agent_v6 import supplemental_tables as tables
    frame = pd.DataFrame([observation(0), observation(1), observation(2)])
    items = [dict(table_id="tables", source_locator="R2", route_id="X001", start_m=480, end_m=500,
                  structure_category="bridge", effective_year=2025, surface_thickness_cm=23),
             dict(table_id="tables", source_locator="R3", route_id="X001", start_m=500, end_m=700,
                  structure_category="tunnel", effective_year=2026, surface_thickness_cm=16)]
    joined, events, _ = tables._join(frame, {"structure": items})
    assert events[0]["code"] == "structure_ambiguous_boundary"
    assert "original_asphalt_thickness_mm" not in joined
    assert [u.is_special for u in units_from_regional_frame(joined)] == [True, False, False]


def test_import_keeps_explicit_structure_on_a_chainage(tmp_path):
    from pavement_knowledge.agent_v5 import data_onboarding
    from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager
    path = tmp_path / "single.csv"
    pd.DataFrame([{"路线编码": "G90", "单元编号": "s", "方向": "上行", "车道": "1",
                   "起点桩号": "K1+200（桥梁）", "终点桩号": "K1+700", "路面类型": "沥青",
                   "检测年份": 2025, "技术等级": "高速公路", "PCI": 75}]).to_csv(path, index=False)
    manager = UnifiedProjectManager(tmp_path / "projects")
    data_onboarding.confirm_and_ingest("survey", path, data_onboarding.propose_schema_mapping(path),
                                        purpose="assessment", projects_root=manager.projects_root)
    row, = units_from_regional_frame(manager.units("survey"))
    assert (row.start_m, row.end_m, row.special_kind) == (1200, 1700, "bridge")


def test_stale_normal_status_cannot_mask_safety_gap_in_native_export():
    result = run_unified_rolling_plan(units_from_regional_frame(pd.DataFrame([observation(0)])),
                                      RollingPlanRequest(horizon_years=1))
    row, = result.unit_schedule
    assert row["safety_status"] == "正常"
    row["yearly"][0]["l2_missing"] = ["安全专项复核"]
    library = build_template_library(result=result)
    assert library["unit_schedule"][0]["safety_status"] == "需安全专项复核"
    assert library["metadata"]["safety_review_units"] == 1
    check_exports(library, [0, 0, 0, 1])
