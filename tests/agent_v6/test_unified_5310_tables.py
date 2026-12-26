"""Offline V6.5 seven-slot imports, point-in-time joins and project-local evidence."""
from hashlib import sha256
import json

import pandas as pd
import pytest
from pydantic import ValidationError

from pavement_knowledge.agent_v6 import supplemental_tables as tables
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.case_prototypes import search_historical_cases
from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.schemas import SupplementalTablesSummary, ToolReceipt
from pavement_knowledge.agent_v6.tools import ToolRegistry, export_openai_tools
from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress
from test_supplemental_tables import STRUCTURE, TRAFFIC, commit, inspections, panel, project, sheet

SLOTS = {"inspection_append", "distress_detail", "section", "structure", "traffic", "maintenance_history", "environment"}
LOCATION = ["路线编码", "路线方向", "车道", "起点桩号", "终点桩号"]
HERE = ["S14", "上行", "1", 587000, 587100]
MAINTENANCE = [*LOCATION, "养护年份", "养护措施", "厚度（cm）", "合同编号", "费用（元）", "费用口径"]
ENV = ["路线编码", "路线方向", "起点桩号", "终点桩号", "观测年份", "气候区", "冻融区", "年降雨量（mm）",
       "年冻融循环次数", "最低气温（℃）", "最高气温（℃）", "水文风险", "地质类型", "海拔（m）"]


def normalized(manager, result):
    return pd.read_parquet(manager.project_dir("test") / "supplemental/normalized" /
                           (result["item"]["table_id"] + ".parquet"))


def test_seven_slots_legacy_summary_strict_public_projection_and_19_tools():
    assert set(tables.ROLES) == SLOTS
    legacy = SupplementalTablesSummary.model_validate({"roles_present": ["section"], "section_matched_rows": 1})
    assert legacy.local_case_count == legacy.environment_matched_rows == legacy.distress_matched_rows == 0
    assert legacy.maintenance_history_matched_rows == 0 and not legacy.jtg5310_coverage
    assert not (legacy.has_maintenance_history or legacy.has_environment_data or legacy.has_distress_detail)
    full = SupplementalTablesSummary(roles_present=sorted(SLOTS - {"inspection_append"}),
                                     jtg5310_coverage=dict.fromkeys(SLOTS, True)).model_dump()
    receipt = ToolReceipt(ok=True, status="complete", tool_name="inspect_project_inventory", summary="项目",
                          artifact_kind="inventory", metrics={"supplemental_tables": full})
    assert sanitize_receipt_for_egress(receipt).metrics["supplemental_tables"] == full
    for invalid in ({"roles_present": ["inspection_append"]}, {"jtg5310_coverage": {"内部合同号": True}},
                    {"jtg5310_coverage": {"environment": "内部信息"}}, {"local_case_count": -1}):
        with pytest.raises(ValidationError):
            SupplementalTablesSummary.model_validate(invalid)
        receipt.metrics["supplemental_tables"] = invalid
        assert "supplemental_tables" not in sanitize_receipt_for_egress(receipt).metrics
    assert len(export_openai_tools()) == 19
    assert ContextManager().prefix_sha256 == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"


def test_append_preserves_real_day_and_year_only_section_geometry_and_esal(tmp_path):
    manager = project(tmp_path, inspections(2022))
    day = inspections(2023)
    day[0].append("检测日期")
    day[1].append("2023-03-14")
    result = commit(manager, sheet(tmp_path, "有日期", day))
    assert normalized(manager, result).iloc[0].inspection_date == "2023-03-14"
    result = commit(manager, sheet(tmp_path, "仅有年份", inspections(2024)))
    assert normalized(manager, result).iloc[0].inspection_date_precision == "year_only"
    extra = ["pavement_width_m", "highway_grade", "geometry_grade_pct", "bridge_clearance_m",
             "tunnel_clearance_m", "joint_spacing_m"]
    section = [["路线编码", "起点桩号", "终点桩号", *extra], ["S14", 587000, 587100, 11.5, "高速公路", -2, 5, 4.5, 6]]
    assert commit(manager, sheet(tmp_path, "几何", section))["role"] == "section"
    traffic = [TRAFFIC[:5] + ["measured_cumulative_esal"], ["S14", "S", 587000, 587100, 2023, 98123]]
    assert commit(manager, sheet(tmp_path, "累计轴载", traffic))["matched_rows"] == 2
    raw = panel(manager)
    assert raw.pavement_width_m.eq(11.5).all() and raw.geometry_grade_pct.eq(-2).all()
    assert raw.bridge_clearance_m.eq(5).all() and raw.tunnel_clearance_m.eq(4.5).all() and raw.joint_spacing_m.eq(6).all()
    assert pd.isna(raw.iloc[0].measured_cumulative_esal) and raw.measured_cumulative_esal.iloc[1:].eq(98123).all()
    assert "design_cumulative_axle_loads" not in raw or raw.design_cumulative_axle_loads.isna().all()


def test_wide_distress_expands_physical_cells_and_long_multiple_signs_are_not_ties(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import diagnose_unit_distresses
    manager = project(tmp_path, inspections(2024, count=2))
    wide = [[*LOCATION, "评定年份", "路面类型", "龟裂（轻）（m²）", "重度纵裂（m）", "横裂", "块裂", "坑槽", "松散",
             "修补痕迹（m²）", "检测面积（m²）"],
            [*HERE, 2024, "沥青", 2, 3, 4, 0, None, 1, 5, 375]]
    path = sheet(tmp_path, "病害宽表", wide)
    proposal = tables.sheet_preview(path)
    assert proposal["role"] == "distress_detail"
    assert set(proposal["proposal"]["mapping"].values()) <= set(proposal["canonical_fields"])
    result = commit(manager, path, mapping=proposal["proposal"]["mapping"])
    raw = normalized(manager, result)
    assert len(raw) == 6 and raw.source_locator.nunique() == 6 and raw.source_row.eq(2).all()
    assert set(raw.distress_code) == {"ASPHALT_" + s for s in (
        "ALLIGATOR_CRACK", "LONG_CRACK", "TRANS_CRACK", "BLOCK_CRACK", "RAVELING", "PATCH_BLOCK")}
    assert raw.inspected_area_m2.eq(375).all() and raw.is_patch_trace.sum() == 1
    diagnosis = diagnose_unit_distresses(raw.to_dict("records"))
    assert diagnosis["has_alligator_crack"] and diagnosis["has_patch_trace"]
    assert diagnosis["requires_pretreatment"] and diagnosis["requires_dual_point_coring"]
    assert "路基结构不稳定" in diagnosis["candidate_cause_types"]
    assert diagnosis["distress"]["block_crack"]["measured_zero_count"] == 1
    assert diagnosis["distress"]["longitudinal_crack"]["length_m"] == 3
    patch = diagnose_unit_distresses(raw[raw.is_patch_trace].to_dict("records"))
    assert patch["has_patch_trace"] and not patch["has_non_patch_distress"]
    assert not patch["requires_pretreatment"] and not patch["requires_dual_point_coring"]
    long = [[*LOCATION, "评定年份", "病害名称", "严重程度", "实测值", "单位"],
            [*HERE, 2024, "坑槽", "中", 0.8, "m²"], [*HERE, 2025, "龟裂", "重", 0.3, "m²"],
            ["S14", "下行", "1", 587100, 587200, 2024, "纵裂", "轻", 1.7, "m"],
            ["S14", "上行", "2", 587100, 587200, 2024, "块裂", "轻", 0.9, "m²"]]
    result = commit(manager, sheet(tmp_path, "病害长表", long))
    assert result["role"] == "distress_detail" and result["matched_rows"] == 1
    assert result["summary"]["distress_matched_rows"] == 1 and not result["summary"]["ambiguous_count"]
    a, b = panel(manager).to_dict("records")
    assert a["distress_detail_count"] == 7 and a["requires_dual_point_coring"]
    assert pd.isna(b["distress_detail_source_locator"])
    inventory = DomainAdapter("workspace", manager, "test").execute("inspect_project_inventory", {}, {"segment_id": "A0"})
    assert sum(s["role"] == "distress_detail" for s in inventory.rows) == 2


def test_environment_half_open_cutoff_and_non_overriding_risk_tags(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import environment_risk_tags
    manager = project(tmp_path, inspections(2024, count=3))
    records = [ENV,
        ["S14", "UP", 587000, 587100, 2023, "多雨区", "季节冻土", 2200, 18, -18, 36, "高降雨", "软土", 420],
        ["S14", "UP", 587100, 587200, 2024, "干旱区", "无", 230, 0, 5, 36, "无", "岩石", 100],
        ["S14", "UP", 587200, 587300, 2025, "未来", "冻融", 3200, 12, -25, 40, "洪涝", "软土", 230]]
    result = commit(manager, sheet(tmp_path, "气象", records))
    assert result["role"] == "environment" and result["summary"]["environment_matched_rows"] == 2
    assert result["summary"]["has_environment_data"] and result["summary"]["jtg5310_coverage"]["environment"]
    hints = environment_risk_tags(normalized(manager, result).iloc[:1].to_dict("records"))
    assert {"freeze_thaw", "high_rainfall", "soft_subgrade"} <= set(hints)
    a, b, c = panel(manager).to_dict("records")
    assert a["annual_rainfall_mm"] == 2200 and a["min_temp_c"] == -18 and a["structure_category"] == "subgrade"
    assert b["annual_rainfall_mm"] == 230 and "freeze_thaw" not in b["environment_risk_tags"]
    assert pd.isna(c["environment_source_locator"]) and pd.isna(c["annual_rainfall_mm"])
    scoped = DomainAdapter("workspace", manager, "test").execute("inspect_project_inventory", {}, {"segment_id": "A2"})
    # With only a future record for this unit the public view must equal a project without attachments.
    assert scoped.metrics["supplemental_tables"] == SupplementalTablesSummary().model_dump()
    assert all(row["role"] != "environment" for row in scoped.rows)


def test_project_history_cost_provenance_local_priority_and_reversible_publication(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import jtg5310_coverage
    manager = project(tmp_path, inspections(2022))
    root = manager.project_dir("test")
    commit(manager, sheet(tmp_path, "后测", inspections(2025)))
    path = sheet(tmp_path, "养护履历", [MAINTENANCE, [*HERE, 2023, "普通微表处", 1, "内部合同", 12345.67, "参考报价"]])
    meta = manager.get_project("test")
    before = {f: sha256(f.read_bytes()).digest() for f in root.rglob("*") if f.is_file()}
    preview = tables.preview_join(manager, meta, path)
    assert preview["summary"]["local_case_count"] == 1
    assert before == {f: sha256(f.read_bytes()).digest() for f in root.rglob("*") if f.is_file()}
    result = commit(manager, path)
    assert result["summary"]["maintenance_history_matched_rows"] == result["summary"]["local_case_count"] == 1
    row, = normalized(manager, result).to_dict("records")
    assert row["event_status"] == "same_year_order_unknown" and row["treatment_id"] == "TRT_MICRO_SURFACING"
    assert row["cost_basis"] == "参考报价" and row["cost_yuan"] == 12345.67 and row["contract_no"] == "内部合同"
    meta = manager.get_project("test")
    manifest = tables.read_manifest(manager, meta)
    coverage = jtg5310_coverage(root, meta, manifest)
    assert set(coverage) == SLOTS and coverage["inspection_append"] and coverage["maintenance_history"]
    assert sum(coverage.values()) == 2 and coverage == result["summary"]["jtg5310_coverage"]
    path = root / "tables/local_cases.parquet"
    case, = pd.read_parquet(path).to_dict("records")
    assert case["case_origin"] == "project_local" and not case["is_causal_effect_claimed"]
    assert (case["before_eval_year"], case["reported_year"], case["after_eval_year"]) == (2022, 2023, 2025)
    assert case["observed_pci_delta"] == -6 and case["cost_yuan"] == 12345.67
    assert case["primary_source_locator"] == row["source_locator"]
    adapter = DomainAdapter("workspace", manager, "test")
    earlier = adapter.execute("inspect_project_inventory", {}, {"as_of_year": 2022}).metrics["supplemental_tables"]
    assert not earlier["local_case_count"] and not earlier["has_maintenance_history"]
    registry = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "test")
    receipt = registry.call("search_historical_cases", {"as_of_year": 2025})
    assert receipt.ok and receipt.metrics["case_source"] == "project_local" and receipt.metrics["cohort_total"] == 1
    public = sanitize_receipt_for_egress(receipt)
    assert public.preview[0]["case_origin"] == public.metrics["case_source"] == "project_local"
    assert all(s not in public.model_dump_json() for s in ("内部合同", "12345.67", "参考报价", "source_locator", "587000"))
    for params in ({"as_of_year": 2024}, {"exclude_route_id": "S14"}, {"exclude_spatial_block_id": "S14_KM587"}):
        assert not search_historical_cases(local_cases_path=path, case_source="project_local", **params).rows
    table_id = result["item"]["table_id"]
    off = tables.set_table_active(manager, meta, table_id, False)
    assert pd.read_parquet(path).empty and not off["summary"]["local_case_count"]
    assert not off["summary"]["jtg5310_coverage"]["maintenance_history"]
    tables.set_table_active(manager, manager.get_project("test"), table_id, True)
    assert pd.read_parquet(path).case_id.tolist() == [case["case_id"]]


def test_unmapped_blank_same_year_and_intervening_maintenance_do_not_create_clean_pairs(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import build_local_cases
    manager = project(tmp_path, inspections(2021))
    commit(manager, sheet(tmp_path, "后测", inspections(2025)))
    source = [MAINTENANCE, [*HERE, 2022, "普通微表处", 1, None, None, None],
              [*HERE, 2023, "不明处治甲", None, None, None, None], [*HERE, 2024, None, None, None, None, None]]
    result = commit(manager, sheet(tmp_path, "含未映射养护", source))
    raw = normalized(manager, result)
    assert raw.iloc[1].review_status == "pending_review" and pd.isna(raw.iloc[1].treatment_id)
    assert raw.iloc[2].event_status == "unknown"
    assert result["summary"]["has_maintenance_history"] and not result["summary"]["local_case_count"]
    base = panel(manager)
    isolated = tmp_path / "isolated"
    for y in (2021, 2025):
        assert build_local_cases(isolated, base, raw.iloc[:1].assign(reported_year=y)).empty
    valid = build_local_cases(isolated, base, raw.iloc[[0, 2]])
    assert len(valid) == 1 and pd.read_parquet(isolated / "tables/local_cases.parquet").case_id.equals(valid.case_id)
    cross = raw.iloc[:1].assign(lane_code="2")
    assert build_local_cases(isolated, base, cross).empty
    assert build_local_cases(isolated, base, raw.iloc[1:]).empty


def test_conflict_ledger_persists_and_replaces_current_project_evidence(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import ConflictLedger
    ledger = ConflictLedger(tmp_path / "unit")
    for kind in ("thickness", "overlap", "structure_category", "indicator", "traffic", "maintenance_date"):
        for _ in range(2):
            ledger.add(kind, segment_id="A", as_of_year=2024, source_locator="sheet!R2")
    ledger.save()
    assert len(ConflictLedger(tmp_path / "unit").records) == 6
    assert all(n == 1 for n in ledger.aggregate().values())
    with pytest.raises(ValueError):
        ledger.add("invented", segment_id="A")
    manager = project(tmp_path, inspections(2024, natural=1000))
    commit(manager, sheet(tmp_path, "结构冲突", [STRUCTURE,
        ["S14", "UP", 587000, 587100, "沥青", "桥梁", 12, 30, 4, 55, "AC", "基层", "桥一"]]))
    commit(manager, sheet(tmp_path, "交通冲突", [TRAFFIC, ["S14", "UP", 587000, 587100, 2024, 4000, 500, 12.5, "甲"]]))
    result = commit(manager, sheet(tmp_path, "日期冲突", [MAINTENANCE + ["开工日期", "完工日期"],
        [*HERE, 2023, "微表处", 1, "C1", 200, "报价", "2023-05-03", "2023-05-01"]]))
    root = manager.project_dir("test")
    assert set(ConflictLedger(root).aggregate()) >= {"traffic", "thickness", "structure_category", "maintenance_date"}
    assert not result["summary"]["local_case_count"]
    tables.set_table_active(manager, manager.get_project("test"), result["item"]["table_id"], False)
    assert "maintenance_date" not in ConflictLedger(root).aggregate()


def test_workbench_round_trips_unpivot_targets_without_turning_them_into_years(tmp_path):
    from pathlib import Path
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    wide = [[*LOCATION, "评定年份", "重度纵裂（m）", "修补痕迹（m²）"], [*HERE, 2024, 1.1, 0.2]]
    proposal = tables.sheet_preview(sheet(tmp_path, "病害录入", wide))["proposal"]
    program = Path("app/agent_v6/project_dialogs.js").read_text() + """
const input = JSON.parse(process.argv[2]);
const draft = makeTableDraft(input, "distress_detail");
const spec = buildTableSheetSpec("工程表", draft, "distress_detail");
console.log(JSON.stringify(spec.mapping));
"""
    result = subprocess.run([node, "--input-type=module", "-", json.dumps(proposal)], input=program, text=True,
                            capture_output=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == proposal["mapping"]


def test_all_seven_slots_share_one_version_and_survive_rollback(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v6.transport import _check_egress
    from pavement_knowledge.agent_v6.verifiers import _unsafe_message
    manager = project(tmp_path, inspections(2022))
    root = manager.project_dir("test")
    files = {
        "inspection_append": inspections(2024),
        "distress_detail": [[*LOCATION, "检测年份", "龟裂", "修补痕迹"], [*HERE, 2024, 1, 2]],
        "section": [["路线编码", "起点桩号", "终点桩号", "通车年份"], ["S14", 587000, 587100, 2018]],
        "structure": [STRUCTURE, ["S14", "UP", 587000, 587100, "沥青", "路基", 12, 30, 8, 50, "AC", "基层", None]],
        "traffic": [TRAFFIC, ["S14", "UP", 587000, 587100, 2022, 2000, 200, 10, "甲乙"]],
        "environment": [ENV, ["S14", "UP", 587000, 587100, 2023, "多雨区", "季冻区", 2000, 1, -5, 35, "洪涝", "软土", 200]],
        "maintenance_history": [MAINTENANCE, [*HERE, 2023, "普通微表处", 1, "内部合同", 12345, "参考报价"]],
    }
    for role, rows in files.items():
        published = commit(manager, sheet(tmp_path, role, rows))
        assert published["role"] == role
    summary = published["summary"]
    assert summary["jtg5310_coverage"] == dict.fromkeys(SLOTS, True)
    assert summary["local_case_count"] == 1 and summary["active_table_count"] == 6
    assert set(summary["roles_present"]) == SLOTS - {"inspection_append"}
    adapter = DomainAdapter("workspace", manager, "test")
    registry = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "test")
    local = registry.call("inspect_project_inventory", {})
    public = sanitize_receipt_for_egress(local)
    assert local.ok and len(local.model_dump_json()) <= 2500
    assert public.metrics["supplemental_tables"] == summary
    message = {"role": "tool", "tool_call_id": "lookup", "content": public.model_dump_json()}
    _check_egress([message])
    assert not _unsafe_message(message, ())
    assert all(s not in message["content"] for s in ("内部合同", "参考报价", "12345", "xlsx", "source_locator"))
    originals = {f: sha256(f.read_bytes()).hexdigest() for f in root.rglob("*") if f.is_file()}
    replace = tables.os.replace
    def fail_metadata(src, dst):
        if dst == root / "metadata.json":
            raise OSError("simulated failure")
        return replace(src, dst)
    with monkeypatch.context() as patch:
        patch.setattr(tables.os, "replace", fail_metadata)
        with pytest.raises(OSError, match="simulated"):
            tables.set_table_active(manager, manager.get_project("test"), published["item"]["table_id"], False)
    assert originals == {f: sha256(f.read_bytes()).hexdigest() for f in root.rglob("*") if f.is_file()}
    source = root / "tables/local_cases.parquet"
    source.write_bytes(source.read_bytes() + b"drift")
    with pytest.raises(ValueError, match="摘要"):
        adapter.execute("search_historical_cases", {}, {})
    with pytest.raises(ValueError, match="绑定"):
        adapter.execute("search_historical_cases", {"local_cases_path": str(source)}, {})


def test_later_maintenance_is_censored_and_cross_kilometre_exclusions_use_the_entire_interval(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import build_local_cases
    place = dict(route_id="S14", direction_code="UP", lane_code="1", start_m=950, end_m=1050)
    surveys = [dict(place, segment_id="X", pavement_type="asphalt", as_of_year=year, pci_standard_t=pci)
               for year, pci in ((2019, 70), (2021, 73), (2023, 65))]
    events = [dict(place, reported_year=year, treatment_id="TRT_MICRO_SURFACING", source_locator=f"sheet!R{year}")
              for year in (2020, 2022)]
    frame = build_local_cases(tmp_path, surveys, events)
    assert frame.reported_year.tolist() == [2020, 2022]
    assert frame.re_maintenance_year.iloc[0] == 2022
    local = tmp_path / "tables/local_cases.parquet"
    def search(**params):
        return search_historical_cases(local_cases_path=local, case_source="project_local", **params)
    first, = search(as_of_year=2021).rows
    assert first["truncation_status"] == "right_censored_at_as_of_year" and "re_maintenance_year" not in first
    assert search(as_of_year=2023).metrics["cohort_total"] == 2
    for block in ("S14_KM0", "S14_KM1"):
        report = search(exclude_spatial_block_id=block)
        assert not report.rows and report.metrics["excluded_block_count"] == 2
    assert search(exclude_spatial_block_id="S14_KM2").metrics["cohort_total"] == 2
    assert search(exclude_route_id="S14", exclude_spatial_block_id="S14_KM1").metrics["excluded_block_count"] == 0
    assert search_historical_cases(local_cases_path=local, as_of_year=2018).metrics["case_source"] == "reference_cohort"
    assert search_historical_cases(local_cases_path=local, case_source="reference_cohort").metrics["cohort_total"] == 303
    assert not search_historical_cases(case_source="project_local").rows


def test_no_implicit_rainfall_grade_or_environment_match_from_blank_values(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import environment_risk_tags
    assert not environment_risk_tags([dict(annual_rainfall_mm=1800)])
    assert environment_risk_tags([dict(annual_rainfall_mm=1800)], high_rainfall_mm=1700) == ["high_rainfall"]
    assert not environment_risk_tags([dict(geology_type="非软土", freeze_thaw_zone="无冻融", annual_freeze_thaw_cycles=0)])
    manager = project(tmp_path)
    path = sheet(tmp_path, "环境缺测", [ENV, ["S14", "UP", 587000, 587100, 2024] + [None] * 9])
    result = commit(manager, path)
    assert not result["summary"]["has_environment_data"] and result["matched_rows"] == 0


def test_unknown_ids_and_cancelled_records_are_kept_but_not_counted_as_completed_works(tmp_path):
    manager = project(tmp_path, inspections(2022))
    commit(manager, sheet(tmp_path, "后测", inspections(2025)))
    data = [[*LOCATION, "养护年份", "工法编码", "事件状态"],
            [*HERE, 2023, "TRT_NOT_IN_TAXONOMY", None], [*HERE, 2024, "TRT_MICRO_SURFACING", "已取消"]]
    result = commit(manager, sheet(tmp_path, "养护状态", data))
    raw = normalized(manager, result)
    assert raw.iloc[0].raw_treatment_id == "TRT_NOT_IN_TAXONOMY" and raw.iloc[0].review_status == "pending_review"
    assert raw.iloc[1].event_status == "已取消" and not result["summary"]["local_case_count"]
    last = panel(manager).iloc[-1]
    assert last.maintenance_history_count == 1 and last.maintenance_event_status == "pending_review"


def test_asphalt_diagnosis_does_not_cross_pavement_or_interval_boundaries(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import diagnose_unit_distresses
    assert not diagnose_unit_distresses([dict(pavement_type="cement", distress_code="ASPHALT_ALLIGATOR_CRACK",
                                              measured_value=2, unit="m2")])["requires_dual_point_coring"]
    manager = project(tmp_path, inspections(2024, count=2))
    source = [[*LOCATION, "评定年份", "龟裂"], ["S14", "上行", "1", 587000, 587200, 2024, 10]]
    result = commit(manager, sheet(tmp_path, "跨单元面积", source))
    assert not result["summary"]["has_distress_detail"]
    assert result["summary"]["ambiguous_count"] == 2 and result["matched_rows"] == 0


def test_conflicting_same_year_treatments_cannot_silently_win_by_input_order(tmp_path):
    manager = project(tmp_path, inspections(2022))
    commit(manager, sheet(tmp_path, "后测", inspections(2025)))
    rows = [MAINTENANCE, [*HERE, 2023, "普通微表处", 1, "甲", 123, "报价"],
            [*HERE, 2023, "超级微表处", 1, "乙", 456, "报价"]]
    result = commit(manager, sheet(tmp_path, "同年两项", rows))
    latest = panel(manager).iloc[-1]
    assert latest.maintenance_history_count == 2 and pd.isna(latest.maintenance_treatment_id)
    assert latest.maintenance_event_status == "same_year_order_unknown" and not result["summary"]["local_case_count"]


def test_ambiguous_environment_retains_both_sources_in_the_ledger(tmp_path):
    from pavement_knowledge.agent_v6.unified_knowledge_store import ConflictLedger
    manager = project(tmp_path)
    env = [ENV[:6], ["S14", "UP", 587000, 587100, 2024, "多雨区"], ["S14", "UP", 587000, 587100, 2024, "干旱区"]]
    result = commit(manager, sheet(tmp_path, "环境冲突", env))
    assert not result["summary"]["has_environment_data"] and result["summary"]["ambiguous_count"] == 1
    event, = ConflictLedger(manager.project_dir("test")).records
    assert event["kind"] == "overlap" and {x.rsplit("!", 1)[1] for x in event["source_locators"]} == {"R2", "R3"}
