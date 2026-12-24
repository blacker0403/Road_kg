"""Regional attachments use measured rows, stable source cells and reversible joins."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import stat
from zipfile import ZipFile

import pandas as pd
from openpyxl import Workbook
import pytest

from pavement_knowledge.agent_v5 import data_onboarding, project_management, project_parameters
from pavement_knowledge.agent_v5.schemas import ProjectMetadata, SheetMapping
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.agent_v6 import supplemental_tables as tables
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter

TRAFFIC = ["路线编码", "路线方向", "起点桩号", "终点桩号", "年份", "交通量（自然数）（辆/日）",
           "重车数量（辆/日）", "重车比例（%）", "收费站间断面"]
STRUCTURE = ["路线编码", "路线方向", "起点桩号", "终点桩号", "路面类型", "构造物", "面层厚度（cm）",
             "基层厚度（cm）", "垫层厚度（cm）", "总厚度（cm）", "上面层", "基层类型", "桥隧名称"]
SECTION = ["路线编码", "起点桩号", "终点桩号", "通车时间", "车道数", "管养单位", "路段名称"]
INSPECTION = ["路线编码", "单元编号", "路线方向", "车道", "起点桩号", "终点桩号", "评定年份", "PCI",
              "技术等级", "路面类型", "构造物", "交通量"]


def inspections(year, *, count=1, start=587000, natural=None):
    return [INSPECTION.copy(), *[["S14", f"A{i}", "上行", "1", start + i*100, start + (i+1)*100, year,
                            94 - i - (year - 2023)*2, "高速公路", "沥青", "路基", natural] for i in range(count)]]


def excel(path, sheets, *, broken=False):
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        page = book.create_sheet(name)
        for row in rows:
            page.append(row)
        if broken:
            page.cell(1, 16384).number_format = "0.00"
    data = BytesIO()
    book.save(data)
    if not broken:
        path.write_bytes(data.getvalue())
        return path
    with ZipFile(data) as original, ZipFile(path, "w") as out:
        for name in original.namelist():
            content = original.read(name)
            if name.startswith("xl/worksheets/sheet"):
                content = re.sub(b'<dimension ref="[^"]+"', b'<dimension ref="A1:A1"', content)
            out.writestr(name, content)
    return path


def sheet(tmp_path, name, rows, **kwargs):
    return excel(tmp_path / (name + ".xlsx"), {"工程表": rows}, **kwargs)


def project(tmp_path, rows=None):
    path = sheet(tmp_path, "初始检测", rows if rows is not None else inspections(2024))
    manager = WorkspaceManager(tmp_path / "projects")
    data_onboarding.confirm_and_ingest("test", path, data_onboarding.propose_schema_mapping(path),
                                       projects_root=manager.projects_root)
    originals = manager.project_dir("test") / "originals"
    originals.mkdir()
    (originals / path.name).write_bytes(path.read_bytes())
    return manager


def commit(manager, path, **options):
    return tables.commit_table(manager, manager.get_project("test"), path, **options)


def panel(manager):
    return manager.units("test", history=True).sort_values(["as_of_year", "segment_id"]).reset_index(drop=True)


def audit(manager):
    return [json.loads(line) for line in (manager.project_dir("test") / "supplemental" / "join_audit.jsonl")
            .read_text().splitlines()]


@pytest.mark.parametrize("role,rows,key", [
    ("traffic", [TRAFFIC + [f"{n}型车" for n in range(1, 7)] + ["其他", "管养单位", "路段名称"],
                 ["S14", "S", 587000, 587100, 2025, 4000, 400, 10, "甲乙"] + [1]*7 + ["甲", "东段"]],
     "natural_traffic_veh_per_day"),
    ("structure", [STRUCTURE, ["S14", "顺向", 587000, 587100, "沥青", "路基", 12, 30, 8, 50, "AC", "半刚性", ""]],
     "surface_thickness_cm"),
    ("section", [SECTION, ["S14", 587000, 632982, 2018, 4, "东区", "东段"]], "opening_year"),
    ("inspection_append", inspections(2025), "pci_standard_t"),
])
def test_broken_excel_role_mapping_and_blank_trimming(tmp_path, role, rows, key):
    path = sheet(tmp_path, role, [rows[0], [], *rows[1:], ["", None]], broken=True)
    raw = tables.read_table(path)
    assert raw.shape == (1, len(rows[0]))
    assert tables.detect_role(raw.columns) == role
    proposal = tables.propose_table_mapping(path)
    assert proposal["role"] == role and key in proposal["mapping"].values()
    assert proposal["profile"]["sheet_names"] == ["工程表"] and not proposal["missing_fields"]
    assert proposal["profile"]["row_count"] == 1 and str(tmp_path) not in json.dumps(proposal)
    assert key in {f["key"] for f in tables.role_field_options(role)}
    if role == "traffic":
        assert set(proposal["mapping"].values()) >= {f"vehicle_type_{i}" for i in range(1, 7)} | {"vehicle_type_other"}


@pytest.mark.parametrize("encoding", ["utf-8-sig", "gb18030", "parquet"])
def test_tabular_formats_and_distance_units(tmp_path, encoding):
    manager = project(tmp_path)
    frame = pd.DataFrame([["S14", "K587+000", "K587+100", "2018年", 4]], columns=[*SECTION[:5]])
    if encoding == "parquet":
        path = tmp_path / "section.parquet"
        frame.to_parquet(path)
    else:
        path = tmp_path / "section.csv"
        frame.to_csv(path, index=False, encoding=encoding)
    proposal = tables.propose_table_mapping(path)
    assert proposal["unit_hints"]["起点桩号"] == "K+m"
    assert tables.preview_join(manager, manager.get_project("test"), path)["matched_rows"] == 1
    assert not (manager.project_dir("test") / "supplemental").exists()
    commit(manager, path)
    assert panel(manager).iloc[0].service_age_years == 6


def test_reader_rejects_links_empty_unknown_sheet_and_protected_repository(tmp_path):
    source = sheet(tmp_path, "空表", [TRAFFIC])
    link = tmp_path / "redirect.xlsx"
    link.symlink_to(source)
    for path in (source, link, Path("data/raw/云罗/路面交通流量.xlsx")):
        with pytest.raises(ValueError):
            tables.read_table(path)
    with pytest.raises(ValueError):
        tables.propose_table_mapping(sheet(tmp_path, "表", inspections(2025)), sheet_name="无此表")


def test_wide_section_expands_only_populated_blocks_without_duplicate_parent(tmp_path):
    manager = project(tmp_path, inspections(2024, count=2))
    columns = ["路段", "路线编码", "通车时间", "起点桩号", "终点桩号", "路段长度（km）",
               "设计弯沉（0.01mm）", "设计年限内累计轴载次数", "车道数"]
    wide = [name + suffix for suffix in "一二三四五" for name in columns]
    path = sheet(tmp_path, "分段", [SECTION + wide,
        ["S14", 587000, 587200, 2010, 4, "甲单位", "全段"] +
        ["东一", "S14", 2018, 587000, 587100, .1, 18, 100000, 4] + [None]*27 +
        ["东五", "S14", 2020, 587100, 587200, .1, 21, 90000, 6]], broken=True)
    result = commit(manager, path)
    assert result["item"]["row_count"] == 2
    joined = panel(manager)
    assert list(joined.service_age_years) == [6, 4]
    assert list(joined.design_deflection_001mm) == [18, 21]
    assert list(joined.design_cumulative_axle_loads) == [100000, 90000]
    assert list(joined.route_lane_count) == [4, 6]
    assert list(joined.management_unit) == ["甲单位", "甲单位"]
    assert joined.section_source_locator.nunique() == 2 and not audit(manager)


def test_traffic_causal_cutoff_direction_and_disjoint_corridors(tmp_path):
    manager = project(tmp_path, [*inspections(2024), *inspections(2025)[1:]])
    first = sheet(tmp_path, "断面2025", [TRAFFIC,
        ["S14", "S", 587000, 632982, 2025, 2000, 200, 10, "上行收费站"],
        ["S14", "下行", 587000, 632982, 2024, 9999, 990, 10, "反向"],
        ["S14", "顺向", 665775, 705570, 2024, 8888, 880, 10, "同线西段"]])
    second = sheet(tmp_path, "断面2024", [TRAFFIC, ["S14", "UP", 587000, 632982, 2024, 1000, 120, 12, "东段"]])
    latest = commit(manager, first)
    frame = panel(manager)
    assert pd.isna(frame.iloc[0].natural_traffic_veh_per_day) and frame.iloc[1].heavy_vehicle_veh_per_day == 200
    commit(manager, second)
    frame = panel(manager)
    assert list(frame.traffic_year) == [2024, 2025] and list(frame.natural_traffic_veh_per_day) == [1000, 2000]
    assert list(frame.direction_code) == ["上行"]*2
    assert set(frame.traffic_spatial_granularity) == {"toll_section_direction"}
    assert frame.traffic_overlap_ratio.eq(1).all() and frame.traffic_source_locator.str.contains("!R2").all()
    tables.set_table_active(manager, manager.get_project("test"), latest["item"]["table_id"], False)
    joined = panel(manager)
    assert list(joined.traffic_year_gap) == [0, 1] and list(joined.heavy_vehicle_veh_per_day) == [120, 120]
    assert list(joined.traffic_toll_section) == ["东段", "东段"]


@pytest.mark.parametrize("role", ["traffic", "structure", "section"])
@pytest.mark.parametrize("lengths", [[50, 50], [40]])
def test_ambiguous_boundary_never_supplies_a_value(tmp_path, role, lengths):
    manager = project(tmp_path)
    col, canonical = {"traffic": ("重车数量（辆/日）", "heavy_vehicle_veh_per_day"),
                      "structure": ("面层厚度（cm）", "surface_thickness_cm"),
                      "section": ("通车时间", "opening_year")}[role]
    header = ["路线编码", "起点桩号", "终点桩号", col, "年份"]
    rows = [["S14", 587000 + 50*i, 587000 + 50*i + length, 2019 if role == "section" else 15, 2024]
            for i, length in enumerate(lengths)]
    commit(manager, sheet(tmp_path, role, [header] + rows), role=role)
    assert pd.isna(panel(manager).iloc[0].get(canonical))
    assert [event["code"] for event in audit(manager)] == [role + "_ambiguous_boundary"]


def test_measured_values_conflicts_and_provenance(tmp_path):
    manager = project(tmp_path, inspections(2024, natural=100))
    commit(manager, sheet(tmp_path, "交通", [TRAFFIC, ["S14", "上行", 587000, 587100, 2023, 1000, 150, 15, "甲"]]))
    commit(manager, sheet(tmp_path, "结构", [STRUCTURE,
        ["S14", "UP", 587000, 587100, "水泥", "桥梁", 10, 20, 5, 36, "AC", "刚性", "某桥"]]))
    commit(manager, sheet(tmp_path, "基本", [SECTION, ["S14", 587000, 587100, 2026, 4, "东区", "东段"]]))
    row = panel(manager).iloc[0]
    assert row.natural_traffic_veh_per_day == 100 and row.supplemental_natural_traffic_veh_per_day == 1000
    assert pd.isna(row.heavy_vehicle_veh_per_day) and pd.isna(row.get("traffic_year"))
    assert row.supplemental_traffic_year == 2023
    assert row.pavement_type == "asphalt" and row.structure_category == "subgrade" and row.structure_thickness_conflict
    assert pd.isna(row.get("original_asphalt_thickness_mm")) and pd.isna(row.get("service_age_years"))
    assert row.structure_effective_time_status == "unknown" and row.structure_spatial_granularity == "structure_direction_interval"
    assert {r["code"] for r in audit(manager)} == {"traffic_value_conflict", "traffic_heavy_exceeds_measured_natural",
        "structure_thickness_conflict", "structure_pavement_type_conflict", "structure_category_conflict",
        "opening_year_after_survey"}


def test_snapshots_metadata_management_and_repeatable_toggles(tmp_path):
    manager = project(tmp_path)
    root = manager.project_dir("test")
    before = manager.get_project("test")
    renamed = project_management.change(manager, "test", "rename", project_management.Rename(
        expected_version=before.management_version, display_name="已改名"))
    params = before.parameters.model_copy(update={"budget_yuan": 250000.})
    before = project_parameters.save_parameters(manager, manager.get_project("test"), project_parameters.ParameterChange(
        expected_version=before.parameter_version, parameters=params))
    source = sheet(tmp_path, "结构", [STRUCTURE, ["S14", "S", 587000, 587100, "沥青", "路基", 10, 30, 5, 45, "AC", "甲", ""]])
    raw = (root / "units.parquet").read_bytes()
    result = commit(manager, source)
    added = manager.get_project("test")
    assert added.data_version != before.data_version and added.parameter_version != before.parameter_version
    assert added.parameters == before.parameters and added.management_version == renamed.management_version
    assert added.display_name == "已改名" and added.mapping == before.mapping and added.source_sha256 == before.source_sha256
    stored = ProjectMetadata.model_validate_json((root / "metadata.json").read_bytes())
    assert stored.parameter_version == project_parameters.version(stored, stored.parameters)
    assert stored.columns == panel(manager).columns.tolist()
    assert stored.input_coverage == added.input_coverage and stored.estimated_area_count == added.estimated_area_count
    assert stored.history_coverage["observations"] == 1
    assert (root / "supplemental/base_panel.parquet").read_bytes() == raw
    assert (root / "supplemental/base_units.parquet").read_bytes() == raw
    key = result["item"]["table_id"]
    assert re.fullmatch("tbl_[a-f0-9]{16}", key)
    assert (root / "supplemental/normalized" / f"{key}.parquet").is_file()
    joined = panel(manager)
    assert joined.original_asphalt_thickness_mm.tolist() == [100.]
    tables.set_table_active(manager, added, key, False)
    withdrawn = manager.get_project("test")
    assert withdrawn.data_version != added.data_version
    pd.testing.assert_frame_equal(panel(manager), pd.read_parquet(root / "supplemental/base_panel.parquet"))
    tables.set_table_active(manager, withdrawn, key, True)
    assert manager.get_project("test").data_version not in {added.data_version, withdrawn.data_version}
    pd.testing.assert_frame_equal(panel(manager), joined)
    tables.rebuild_project_panel(manager, manager.get_project("test"))
    pd.testing.assert_frame_equal(panel(manager), joined)


def test_multi_sheet_append_reuses_mappings_interpolation_and_identity_guards(tmp_path):
    manager = project(tmp_path, inspections(2022))
    root = manager.project_dir("test")
    xlsx = excel(tmp_path / "追加.xlsx", {"检测2024": inspections(2024), "检测2025": inspections(2025)}, broken=True)
    specs = [SheetMapping(sheet_name=name, mapping=tables.propose_table_mapping(
        xlsx, sheet_name=name)["mapping"]) for name in ("检测2024", "检测2025")]
    result = commit(manager, xlsx, role="inspection_append", sheets=specs)
    assert result["item"]["row_count"] == 2
    meta = manager.get_project("test")
    assert meta.years == [2022, 2024, 2025] and meta.unit_count == 1 and not meta.sheets
    assert meta.history_coverage["interpolation"]["missing_rows"] == 1
    assert list(panel(manager).as_of_year) == [2022, 2024, 2025]
    assert pd.read_parquet(root / "interpolations.parquet").iloc[0].as_of_year == 2023
    saved = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="重复"):
        commit(manager, sheet(tmp_path, "重复", inspections(2024)))
    with pytest.raises(ValueError, match="位置不一致"):
        commit(manager, sheet(tmp_path, "位置变化", inspections(2026, start=665775)))
    assert saved == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    commit(manager, sheet(tmp_path, "补回实测", inspections(2023)))
    assert manager.get_project("test").history_coverage["interpolation"]["cells"] == 0
    assert not (root / "interpolations.parquet").exists() or pd.read_parquet(root / "interpolations.parquet").empty


def test_annual_append_rejoins_sources_inventory_trace_screen_and_forecast(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v5 import regional_forecast
    from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
    from pavement_knowledge.agent_v6.context_manager import ContextManager
    from pavement_knowledge.agent_v6.tools import ToolRegistry, _REGISTRY
    from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress, _check_egress
    from pavement_knowledge.agent_v6.verifiers import _unsafe_message
    from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening

    manager = project(tmp_path, inspections(2023, count=12))
    root = manager.project_dir("test")
    adapter = DomainAdapter("workspace", manager, "test")
    assert adapter.execute("inspect_project_inventory", {}, {}).metrics["supplemental_tables"]["table_count"] == 0
    commit(manager, sheet(tmp_path, "内部断面", [TRAFFIC, ["S14", "UP", 587000, 632982, 2023, 3000, 450, 15, "内部收费站"]]))
    commit(manager, sheet(tmp_path, "内部结构", [STRUCTURE,
        ["S14", "S", 587000, 632982, "沥青", "路基", 12, 30, 8, 50, "AC", "半刚性", ""]]))
    commit(manager, sheet(tmp_path, "内部基础", [SECTION, ["S14", 587000, 632982, 2018, 4, "管养甲", "内部路段"]]))
    with pytest.raises(ValueError, match="版本"):
        adapter.execute("inspect_project_inventory", {}, {})
    for year in (2024, 2025):
        header, *data = inspections(year, count=12)
        # Same original file and sheet names, different column orders and physical row positions.
        header[7] = "标准PCI"
        path = sheet(tmp_path, "初始检测", [header[::-1], [], *[r[::-1] for r in data]], broken=True)
        commit(manager, path)
    meta = manager.get_project("test")
    assert meta.years == [2023, 2024, 2025] and meta.unit_count == 12
    assert meta.history_coverage["consecutive_pairs"] == 24
    manifest = json.loads((root / "supplemental/manifest.json").read_text())
    assert len(manifest["base_sources"]) == 3
    for entry in manifest["base_sources"][1:]:
        archived = root / "originals" / entry["source_file"]
        assert stat.S_IMODE(archived.stat().st_mode) == 0o444
        assert sha256(archived.read_bytes()).hexdigest() == entry["source_sha256"]
    assert set(panel(manager).service_age_years) == {5, 6, 7}
    assert panel(manager).original_asphalt_paving_thickness_cm.eq(12).all()
    assert panel(manager).heavy_vehicle_veh_per_day.eq(450).all()
    adapter = DomainAdapter("workspace", manager, "test")
    reg = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "test")
    inventory = reg.call("inspect_project_inventory", {})
    assert inventory.ok
    local = reg.store.read("test", inventory.artifact_id)
    assert len(local) == 6 and all("<untrusted_source " in r["file"] for r in local)
    assert "内部结构" in str(local)
    public = sanitize_receipt_for_egress(inventory)
    summary = public.metrics["supplemental_tables"]
    assert set(summary["roles_present"]) == {"traffic", "structure", "section"}
    assert summary["active_table_count"] == 3 and summary["appended_source_count"] == 2
    for role in ("traffic", "structure", "section"):
        assert summary[role + "_matched_rows"] == 36
    assert summary["has_heavy_traffic"] and summary["has_service_age"] and summary["has_asphalt_thickness"]
    wire = public.model_dump_json()
    assert not any(name in wire for name in ("内部", "初始检测", "originals/", ".xlsx", str(root)))
    message = {"role": "tool", "content": wire, "tool_call_id": "inv"}
    _check_egress([message])
    assert not _unsafe_message(message, ())
    inventory.metrics["supplemental_tables"]["roles_present"] = ["内部报价"]
    assert "内部报价" not in sanitize_receipt_for_egress(inventory).model_dump_json()
    measured = adapter.execute("query_measured_records", {}, {"segment_id": "A0"})
    trace = reg.call("trace_source_cells", {"fact_ids": [r["fact_id"] for r in measured.rows]})
    assert trace.ok and trace.metrics["verified_count"] == 3
    traced = reg.store.read("test", trace.artifact_id)
    assert [r["cell"] for r in traced] == ["H2", "E3", "E3"] and len({r["sha256"] for r in traced}) == 3
    assert [r["raw_value"] for r in traced] == [94, 92, 90]

    seen = []
    screen = Screening.screen
    def capture(self, tid, facts):
        seen.append(facts.get("original_asphalt_thickness_mm"))
        return screen(self, tid, facts)
    monkeypatch.setattr(Screening, "screen", capture)
    screened = reg.call("screen_treatments_and_voi", {"treatment_id": "TRT_HOT_IN_PLACE_RECYCLING"})
    assert screened.ok and seen and set(seen) == {120.}
    envelope = regional_forecast.forecast_envelope
    def fitted(history, current, **kwargs):
        assert current.service_age_years.eq(7).all() and current.heavy_vehicle_veh_per_day.eq(450).all()
        assert set(history.service_age_years) == {5, 6}
        return envelope(history, current, **kwargs)
    monkeypatch.setattr(regional_forecast, "forecast_envelope", fitted)
    forecast = reg.call("run_performance_forecast", {"horizon_years": 1})
    assert forecast.ok and forecast.metrics["valid_values"] == 11 and forecast.metrics["traffic_scenarios"] is True
    # The only PCI below 80 is at the forecast origin. No historical low-band pair supports it.
    unsupported = [r for r in reg.store.read("test", forecast.artifact_id) if r["reason"]]
    assert [(r["segment_id"], r["reason"]) for r in unsupported] == [("A11", "no_model_support")]
    assert len(_REGISTRY) == 19
    assert ContextManager().prefix_sha256 == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"


def test_append_withdrawal_removes_inactive_columns_and_restores_order(tmp_path):
    manager = project(tmp_path, inspections(2023))
    initial = panel(manager)
    header, row = inspections(2024)
    extra = commit(manager, sheet(tmp_path, "额外指标", [header + ["PQI"], row + [88]]))["item"]
    later = commit(manager, sheet(tmp_path, "次年", inspections(2025)))["item"]
    root = manager.project_dir("test")
    published = (root / "panel.parquet").read_bytes()
    tables.set_table_active(manager, manager.get_project("test"), extra["table_id"], False)
    assert "pqi_t" not in panel(manager) and "pqi_t" not in manager.get_project("test").columns
    tables.set_table_active(manager, manager.get_project("test"), extra["table_id"], True)
    assert (root / "panel.parquet").read_bytes() == published
    for item in (later, extra):
        tables.set_table_active(manager, manager.get_project("test"), item["table_id"], False)
    pd.testing.assert_frame_equal(panel(manager), initial)
    assert manager.get_project("test").history_coverage["observations"] == 1


@pytest.mark.parametrize("format", ["gb18030", "parquet"])
def test_append_csv_and_parquet_preserve_physical_coordinates_and_hash(tmp_path, format):
    manager = project(tmp_path)
    header, row = inspections(2025)
    if format == "gb18030":
        path = tmp_path / "年度.csv"
        path.write_bytes(("\n" + ",".join(header) + "\n\n" + ",".join("" if v is None else str(v) for v in row)).encode(format))
        expected = "H4"
    else:
        path = tmp_path / "年度.parquet"
        pd.DataFrame([[None] * len(header), row], columns=header).to_parquet(path, index=False)
        expected = "H2"
    added = commit(manager, path)
    assert added["role"] == "inspection_append" and added["row_count"] == 1
    adapter = DomainAdapter("workspace", manager, "test")
    measured, = adapter.execute("query_measured_records", {}, {"year": 2025}).rows
    source, = adapter.execute("trace_source_cells", {"fact_ids": [measured["fact_id"]]}, {}).rows
    assert source["verified"] and source["cell"] == expected
    assert source["sha256"] == sha256(path.read_bytes()).hexdigest()
    archive = manager.project_dir("test") / "originals" / added["item"]["source_file"]
    archive.unlink()
    archive.write_bytes(b"drifted")
    with pytest.raises(ValueError, match="摘要"):
        adapter.execute("trace_source_cells", {"fact_ids": [measured["fact_id"]]}, {})


def test_causal_inventory_ignores_later_sources_and_join_counts(tmp_path):
    manager = project(tmp_path)
    commit(manager, sheet(tmp_path, "远期检测", inspections(2025)))
    commit(manager, sheet(tmp_path, "远期交通", [TRAFFIC, ["S14", "S", 587000, 587100, 2025, 2000, 400, 20, "甲乙"]]))
    inventory = DomainAdapter("workspace", manager, "test").execute("inspect_project_inventory", {}, {"as_of_year": 2024})
    assert inventory.metrics["years"] == [2024] and "远期" not in str(inventory.rows)
    summary = inventory.metrics["supplemental_tables"]
    assert not summary["traffic_matched_rows"] and not summary["has_heavy_traffic"]
    assert not summary["appended_source_count"] and not summary["roles_present"]


def test_conflict_free_null_fields_and_measured_age_are_preserved(tmp_path):
    header, first, second = inspections(2024, count=2)
    first[9:11] = [None, None]
    second[2] = "下行"
    manager = project(tmp_path, [header + ["服役年限", "管养单位", "路线名称"], first + [3, "原管养", "原名称"],
                                 second + [None, None, None]])
    commit(manager, sheet(tmp_path, "结构", [STRUCTURE + ["生效年份"],
        ["S14", "顺向", 587000, 587200, "沥青", "路基", 10, 25, 10, 45.5, "AC", "半刚性", "", 2024],
        ["S14", "逆向", 587000, 587200, "沥青", "路基", 12, 25, 10, 47, "SMA", "半刚性", "", 2024]]))
    commit(manager, sheet(tmp_path, "路段", [SECTION, ["S14", 587000, 587200, 2020, 4, "补管养", "补名称"]]))
    joined = panel(manager)
    assert list(joined.service_age_years) == [3, 4]
    assert list(joined.management_unit) == ["原管养", "补管养"]
    assert list(joined.route_name) == ["原名称", "补名称"]
    assert list(joined.structure_category) == ["subgrade"] * 2 and list(joined.pavement_type) == ["asphalt"] * 2
    assert list(joined.original_asphalt_thickness_mm) == [100, 120] and not audit(manager)
    assert list(joined.structure_layers_summary) == ["上面层 AC", "上面层 SMA"]


def test_failed_replace_rolls_back_metadata_sources_and_active_panel(tmp_path, monkeypatch):
    manager = project(tmp_path)
    root = manager.project_dir("test")
    commit(manager, sheet(tmp_path, "路段", [SECTION, ["S14", 587000, 587100, 2018, 4, "甲", "东段"]]))
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    replace = tables.os.replace
    failed = False

    def reject_once(source, target, *args, **kwargs):
        nonlocal failed
        if target == root / "metadata.json" and not failed:
            failed = True
            raise OSError("disk error")
        return replace(source, target, *args, **kwargs)

    monkeypatch.setattr(tables.os, "replace", reject_once)
    with pytest.raises(OSError, match="disk error"):
        commit(manager, sheet(tmp_path, "下一年", inspections(2025)))
    assert failed and before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert manager.get_project("test").years == [2024]


def test_snapshot_or_normalized_drift_aborts_without_publication(tmp_path):
    manager = project(tmp_path)
    root = manager.project_dir("test")
    item = commit(manager, sheet(tmp_path, "路段", [SECTION, ["S14", 587000, 587100, 2018, 4, "甲", "东段"]]))["item"]
    meta = manager.get_project("test")
    for rel in ("base_panel.parquet", "base_units.parquet", f"normalized/{item['table_id']}.parquet"):
        path = root / "supplemental" / rel
        original = path.read_bytes()
        path.unlink()
        # A well-formed replacement is still a different registered snapshot.
        pd.read_parquet(BytesIO(original)).assign(unregistered=1).to_parquet(path)
        with pytest.raises(project_management.ProjectConflict, match="校验"):
            tables.rebuild_project_panel(manager, meta)
        assert manager.get_project("test").data_version == meta.data_version
        path.write_bytes(original)


def test_section_management_labels_stay_local_and_do_not_replace_measured_district(tmp_path):
    from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
    from pavement_knowledge.agent_v6.tools import ToolRegistry
    from pavement_knowledge.agent_v6.transport import sanitize_receipt_for_egress
    from pavement_knowledge.agent_v6.verifiers import _unsafe_message

    header, row = inspections(2024)
    manager = project(tmp_path, [header + ["政区名称"], row + ["东区"]])
    commit(manager, sheet(tmp_path, "资料", [SECTION, ["S14", 587000, 587100, 2018, 4, "内部管养单位", "内部道路"]]))
    adapter = DomainAdapter("workspace", manager, "test")
    assert len(adapter.execute("query_measured_records", {}, {"section": "东区"}).rows) == 1
    registry = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "test")
    public = sanitize_receipt_for_egress(registry.call("inspect_project_inventory", {}))
    assert "内部" not in public.model_dump_json()
    for injected in ({"roles_present": ["private_quote"]}, {"traffic_matched_rows": "secret"},
                     {"has_heavy_traffic": "secret"}, {"filename": "secret"}):
        receipt = public.model_copy(deep=True)
        receipt.metrics["supplemental_tables"].update(injected)
        assert _unsafe_message({"role": "tool", "content": receipt.model_dump_json()}, ())
        assert not any(s in sanitize_receipt_for_egress(receipt).model_dump_json() for s in ("secret", "private_quote"))


def test_three_appends_keep_actual_cells_and_interpolation_endpoints(tmp_path):
    manager = project(tmp_path, inspections(2022))
    root = manager.project_dir("test")
    first = manager.get_project("test")
    for year, expected_gaps in [(2024, 1), (2025, 1), (2023, 0)]:
        header, row = inspections(year)
        header[7] = "标准PCI"
        commit(manager, sheet(tmp_path, "年度", [header, row], broken=True))
        current = manager.get_project("test")
        assert current.history_coverage["interpolation"]["missing_rows"] == expected_gaps
        if expected_gaps:
            gap, = pd.read_parquet(root / "interpolations.parquet").to_dict("records")
            assert (gap["left_column"], gap["right_column"]) == ("PCI", "标准PCI")
            assert "初始检测" in gap["left_source"] and "年度.xlsx" in gap["right_source"]
    assert first.source_sha256 == current.source_sha256 and first.management_version == current.management_version
    assert current.years == [2022, 2023, 2024, 2025] and current.history_coverage["consecutive_pairs"] == 3
    adapter = DomainAdapter("workspace", manager, "test")
    ids = [r["fact_id"] for r in adapter.execute("query_measured_records", {}, {}).rows]
    traced = adapter.execute("trace_source_cells", {"fact_ids": ids}, {})
    assert traced.metrics["verified_count"] == 4 and len({r["sha256"] for r in traced.rows}) == 4
    assert adapter.execute("inspect_project_inventory", {}, {}).metrics["supplemental_tables"]["appended_source_count"] == 3


def test_undated_and_differently_dated_measurements_never_inherit_traffic_year(tmp_path):
    from pavement_knowledge.agent_v5.regional_forecast import observations

    header, *rows = inspections(2024, count=6)
    rows[1][-1], rows[2][-1], rows[4][-1] = 1000, 1500, 1000
    measured = [[120, None], [None, None], [None, 2022], [120, 2022], [None, 2023], [None, None]]
    manager = project(tmp_path, [header + ["重车交通量", "交通量年份"],
                                 *[r + t for r, t in zip(rows, measured, strict=True)]])
    commit(manager, sheet(tmp_path, "分年交通", [TRAFFIC,
        ["S14", "S", 587000, 587100, 2023, 1000, None, None, "甲"],
        ["S14", "S", 587100, 587600, 2023, 1000, 200, 20, "乙"]]))
    raw = panel(manager)
    assert raw.supplemental_traffic_year.eq(2023).all()
    assert raw.traffic_year.iloc[:2].isna().all()
    assert raw.traffic_year.iloc[2:].tolist() == [2022, 2022, 2023, 2023]
    assert raw.iloc[0].heavy_vehicle_veh_per_day == 120 and raw.iloc[1].natural_traffic_veh_per_day == 1000
    assert pd.isna(raw.iloc[2].heavy_vehicle_veh_per_day) and pd.isna(raw.iloc[3].natural_traffic_veh_per_day)
    assert raw.heavy_vehicle_veh_per_day.iloc[4:].tolist() == [200, 200]
    assert {e["segment_id"] for e in audit(manager) if e["code"] == "traffic_year_mismatch"} == {"A2", "A3"}
    usable = observations(manager, manager.get_project("test"), 2024).set_index("segment_id")
    assert usable.loc[["A0", "A1"], ["heavy_vehicle_veh_per_day", "natural_traffic_veh_per_day"]].isna().all().all()
    assert usable.loc["A3", "heavy_vehicle_veh_per_day"] == 120


@pytest.mark.parametrize("has_natural_column", [True, False])
def test_heavy_only_traffic_keeps_valid_counts_and_marks_missing_denominator(tmp_path, has_natural_column):
    from pavement_knowledge.agent_v5.regional_forecast import observations

    original = inspections(2024, count=2)
    manager = project(tmp_path, original if has_natural_column else [r[:-1] for r in original])
    header = [*TRAFFIC[:5], TRAFFIC[6]]
    commit(manager, sheet(tmp_path, "仅重车", [header, ["S14", "UP", 587000, 587100, 2023, 90],
                                               ["S14", "UP", 587100, 587200, 2024, 0]]))
    joined = panel(manager)
    assert joined.heavy_vehicle_veh_per_day.tolist() == [90, 0]
    assert joined.traffic_year.tolist() == joined.supplemental_traffic_year.tolist() == [2023, 2024]
    assert joined.traffic_heavy_ratio_check.eq("pending_natural_traffic").all()
    assert joined.natural_traffic_veh_per_day.isna().all() and not audit(manager)
    assert observations(manager, manager.get_project("test"), 2024).heavy_vehicle_veh_per_day.tolist() == [90, 0]


def test_unknown_structure_time_is_evidence_only_for_historical_pavement(tmp_path):
    header, *rows = inspections(2024, count=3)
    for row in rows[:2]:
        row[9:11] = [None, None]
    manager = project(tmp_path, [header, *rows])
    commit(manager, sheet(tmp_path, "未注明生效时间", [STRUCTURE,
        ["S14", "UP", 587000, 587100, "水泥", "桥梁", 12, 30, 8, 50, "A", "甲", ""],
        ["S14", "UP", 587100, 587300, "沥青", "路基", 12, 30, 8, 50, "B", "乙", ""]]))
    joined = panel(manager)
    assert joined.structure_effective_time_status.eq("unknown").all()
    assert joined.supplemental_pavement_type.tolist() == ["cement", "asphalt", "asphalt"]
    assert joined.supplemental_structure_category.tolist() == ["bridge", "subgrade", "subgrade"]
    assert joined.iloc[:2][["pavement_type", "structure_category", "original_asphalt_thickness_mm"]].isna().all().all()
    assert joined.iloc[2].original_asphalt_thickness_mm == 120
    result = DomainAdapter("workspace", manager, "test").execute("query_measured_records", {}, {})
    assert result.metrics["count"] == 3 and all(r["state"] == "observed" for r in result.rows)


@pytest.mark.parametrize("date_column", ["生效年份", "结构年份", "竣工年份", "改造年份", "年份", "effective_year"])
def test_known_structure_time_applies_only_to_eligible_observations(tmp_path, date_column):
    header, first = inspections(2023)
    _, second = inspections(2024)
    first[9:11] = second[9:11] = [None, None]
    manager = project(tmp_path, [header, first, second])
    source = sheet(tmp_path, "结构更新", [STRUCTURE + [date_column],
        ["S14", "UP", 587000, 587100, "沥青", "路基", 10, 30, 8, 48, "A", "甲", "", 2024],
        ["S14", "UP", 587000, 587100, "水泥", "桥梁", 20, 30, 8, 58, "B", "乙", "", 2025]])
    assert tables.propose_table_mapping(source)["mapping"][date_column] == "effective_year"
    commit(manager, source)
    earlier, later = panel(manager).to_dict("records")
    assert all(pd.isna(earlier[k]) for k in ("pavement_type", "structure_category", "structure_source_locator",
                                            "structure_effective_year", "original_asphalt_thickness_mm"))
    assert later["structure_effective_year"] == 2024 and later["structure_effective_time_status"] == "known"
    assert later["pavement_type"] == "asphalt" and later["structure_category"] == "subgrade"
    assert later["original_asphalt_thickness_mm"] == 100 and not audit(manager)


def test_fractional_effective_year_is_not_rounded_into_a_historical_survey(tmp_path):
    manager = project(tmp_path)
    source = sheet(tmp_path, "生效年", [STRUCTURE + ["生效年份"],
        ["S14", "UP", 587000, 587100, "沥青", "路基", 12, 30, 8, 50, "A", "甲", "", 2024.5]])
    with pytest.raises(ValueError, match="年份"):
        commit(manager, source)
    assert not (manager.project_dir("test") / "supplemental").exists()


@pytest.mark.parametrize("year", [None, 2024])
def test_bridge_thickness_never_supplies_measured_roadbed(tmp_path, year):
    manager = project(tmp_path)
    commit(manager, sheet(tmp_path, "桥面", [STRUCTURE + ["生效年份"],
        ["S14", "S", 587000, 587100, "沥青", "桥梁", 12, 30, 8, 50, "AC", "甲", "桥", year]]))
    row = panel(manager).iloc[0]
    assert row.structure_category == "subgrade" and row.surface_thickness_cm == 12
    assert pd.isna(row.get("original_asphalt_paving_thickness_cm"))
    assert pd.isna(row.get("original_asphalt_thickness_mm"))
    assert [e["code"] for e in audit(manager)] == ["structure_category_conflict"]


def test_joined_history_recomputes_interpolation_on_every_toggle(tmp_path):
    from pavement_knowledge.agent_v5.regional_forecast import observations

    header, first = inspections(2023)
    _, last = inspections(2025)
    first[9] = last[9] = None
    manager = project(tmp_path, [header, first, last])
    root = manager.project_dir("test")
    assert manager.get_project("test").history_coverage["interpolation"]["cells"] == 1
    item = commit(manager, sheet(tmp_path, "改造", [STRUCTURE + ["改造年份"],
        ["S14", "S", 587000, 587100, "沥青", "路基", 12, 30, 8, 50, "A", "甲", "", 2025]]))["item"]
    for enabled in (True, False, True):
        if item["active"] != enabled:
            item = tables.set_table_active(manager, manager.get_project("test"), item["table_id"], enabled)["item"]
        meta = manager.get_project("test")
        gaps = pd.read_parquet(root / "interpolations.parquet")
        history = observations(manager, meta, 2025, fill_gaps=True)
        assert meta.history_coverage["interpolation"]["cells"] == len(gaps) == int(not enabled)
        assert (2024 in set(history.as_of_year)) == (not enabled)


@pytest.mark.parametrize("format", ["csv", "xlsx"])
@pytest.mark.parametrize("label,mapped,trailing", [
    ("PCI", "PCI.1", False), (None, "Unnamed: 4", False), (None, "Unnamed: 4", True)])
def test_trace_distinguishes_duplicate_and_unnamed_physical_headers(tmp_path, format, label, mapped, trailing):
    manager = project(tmp_path)
    rows = [["路线编码", "单元编号", "年份", "PCI", label, "备注"], ["S14", "A0", 2025, 10, 89, "核验"]]
    if trailing:
        rows = [row[:-1] for row in rows]
    if format == "xlsx":
        path = sheet(tmp_path, "重名", rows, broken=not trailing)
    else:
        path = tmp_path / "重名.csv"
        path.write_text("\n".join(",".join("" if v is None else str(v) for v in r) for r in rows))
    proposal = tables.propose_table_mapping(path)
    assert mapped in proposal["profile"]["columns"]
    mapping = proposal["mapping"]
    mapping[mapped] = mapping.pop("PCI")
    commit(manager, path, mapping=mapping)
    adapter = DomainAdapter("workspace", manager, "test")
    row, = adapter.execute("query_measured_records", {}, {"year": 2025}).rows
    traced, = adapter.execute("trace_source_cells", {"fact_ids": [row["fact_id"]]}, {}).rows
    assert traced["verified"] and traced["column"] == "E" and traced["cell"] == "E2"
    assert mapped in traced["header"] and "89" in str(traced["raw_value"])


def test_auto_sheet_selection_skips_blank_and_ragged_covers_but_respects_explicit_sheet(tmp_path):
    sheets = {"封面": [], "说明": [["阅读说明"], ["一", "二", "三"]], "数据": inspections(2025),
              "另表": [SECTION, ["S14", 0, 100, 2000, 4, "甲", "乙"]]}
    source = excel(tmp_path / "含封面.xlsx", sheets, broken=True)
    raw = tables.read_table(source)
    assert raw.attrs["sheet_name"] == "数据" and raw.attrs["sheet_names"] == list(sheets)
    assert tables.propose_table_mapping(source)["role"] == "inspection_append"
    assert tables.propose_table_mapping(source, sheet_name="另表")["role"] == "section"
    for name in ["封面", "说明"]:
        with pytest.raises(ValueError):
            tables.read_table(source, name)
    with pytest.raises(ValueError):
        tables.read_table(excel(tmp_path / "只有封面.xlsx", {"封面": [], "说明": [["注意事项"]]}))
    assert commit(project(tmp_path), source)["item"]["sheet_name"] == "数据"


def test_parquet_cell_trace_serializes_numpy_integers_floats_and_nulls(tmp_path):
    from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
    from pavement_knowledge.agent_v6.tools import ToolRegistry

    manager = project(tmp_path)
    path = tmp_path / "数值检测.parquet"
    pd.DataFrame({"路线编码": ["S14", "S14"], "单元编号": ["A0", "A1"], "年份": [2025, 2025],
                  "PCI": pd.Series([91, 85], dtype="int64"), "PQI": [87.5, float("nan")]}).to_parquet(path)
    commit(manager, path)
    adapter = DomainAdapter("workspace", manager, "test")
    registry = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "test")
    for metric, values in (("PCI", [91, 85]), ("PQI", [87.5, None])):
        measured = registry.call("query_measured_records", {"scope": {"year": 2025, "metric": metric}})
        trace = registry.call("trace_source_cells", {"artifact_id": measured.artifact_id, "row_indices": [0, 1]})
        assert trace.ok and trace.metrics["verified_count"] == sum(v is not None for v in values)
        rows = registry.store.read("test", trace.artifact_id)
        assert [r["raw_value"] for r in rows] == values
        assert rows[-1]["verified"] == (metric == "PCI")
        json.dumps(rows, allow_nan=False)


def test_parquet_decimal_and_invalid_nonfinite_cells_are_safe_to_archive(tmp_path):
    from decimal import Decimal
    from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
    from pavement_knowledge.agent_v6.tools import ToolRegistry

    manager = project(tmp_path)
    path = tmp_path / "扩展数值.parquet"
    pd.DataFrame({"路线编码": ["S14"], "单元编号": ["A0"], "年份": [2025],
                  "PCI": [Decimal("91.25")], "PQI": [float("inf")]}).to_parquet(path)
    commit(manager, path)
    registry = ToolRegistry(DomainAdapter("workspace", manager, "test"), ArtifactStore(tmp_path / "state"), "test")
    for metric, raw, verified in (("PCI", "91.25", True), ("PQI", "inf", False)):
        measured = registry.call("query_measured_records", {"scope": {"year": 2025, "metric": metric}})
        trace = registry.call("trace_source_cells", {"artifact_id": measured.artifact_id, "row_indices": [0]})
        assert trace.ok
        cell, = registry.store.read("test", trace.artifact_id)
        assert cell["verified"] is verified and raw in str(cell["raw_value"])
        json.dumps(cell, allow_nan=False)


def test_metric_presence_comes_from_each_source_sheet_not_the_union(tmp_path):
    manager = project(tmp_path, inspections(2022))
    sheets = {}
    for year, value in [(2023, "未检测"), (2024, None), (2025, 0)]:
        header, row = inspections(year)
        sheets[str(year)] = [header + ["PQI"], row + [value]]
    sheets["2026"] = inspections(2026)
    source = excel(tmp_path / "初始检测.xlsx", sheets)
    specs = [SheetMapping(sheet_name=name, mapping=tables.propose_table_mapping(
        source, sheet_name=name)["mapping"]) for name in sheets]
    commit(manager, source, sheets=specs)
    adapter = DomainAdapter("workspace", manager, "test")
    expected = {2022: "not_provided", 2023: "missing_not_tested", 2024: "blank", 2025: "observed_zero",
                2026: "not_provided"}
    query = adapter.execute("query_measured_records", {}, {"metric": "PQI"})
    assert {r["year"]: r["state"] for r in query.rows} == expected
    inventory = adapter.execute("inspect_project_inventory", {}, {"metric": "PQI"})
    assert inventory.metrics["state_counts"]["not_provided"] == 2
    assert inventory.metrics["state_counts"]["blank"] == 1


def test_dated_metric_mapping_does_not_claim_unmapped_years(tmp_path):
    manager = project(tmp_path, inspections(2022))
    path = sheet(tmp_path, "多年度", [["路线编码", "单元编号", "2023PCI", "2024PCI", "2024PQI"],
                                      ["S14", "A0", 93, 92, 88]])
    commit(manager, path)
    adapter = DomainAdapter("workspace", manager, "test")
    query = adapter.execute("query_measured_records", {}, {"metric": "PQI"})
    assert [(r["year"], r["state"]) for r in query.rows] == [
        (2022, "not_provided"), (2023, "not_provided"), (2024, "observed")]


def test_inventory_counts_evidence_and_conflicts_only_for_selected_observation_keys(tmp_path):
    header, first, second, third = inspections(2024, count=3)
    second[0:4] = ["R02", "A1", "下行", "2"]
    third[0:4] = ["R03", "A2", "下行", "3"]
    manager = project(tmp_path, [header + ["政区名称"], first + ["北区"], second + ["南区"], third + ["西区"]])
    commit(manager, sheet(tmp_path, "后续实测", [header + ["政区名称"], first[:6] + [2025] + first[7:] + ["北区"]]))
    commit(manager, sheet(tmp_path, "交通", [TRAFFIC,
        ["S14", "S", 587000, 587100, 2025, 2000, 200, 10, "甲"],
        ["R02", "X", 587100, 587135, 2024, 1000, 200, 20, "乙"]]))
    commit(manager, sheet(tmp_path, "结构", [STRUCTURE,
        ["S14", "UP", 587000, 587100, "沥青", "路基", 10, 30, 8, 48, "A", "甲", ""],
        ["R02", "X", 587100, 587200, "沥青", "桥梁", 20, 30, 8, 58, "B", "乙", ""]]))
    commit(manager, sheet(tmp_path, "路段", [SECTION, ["S14", 587000, 587100, 2010, 4, "内部", "某段"]]))
    meta = manager.get_project("test")
    adapter = DomainAdapter("workspace", manager, "test")

    def view(scope):
        result = adapter.execute("inspect_project_inventory", {}, scope)
        summary = result.metrics["supplemental_tables"]
        sources, direct = tables.inventory(manager, meta, scope)
        assert direct == summary and len(sources) == len(result.rows)
        return summary, str(result.rows)

    for scope in ({"route": "R02"}, {"section": "南区"}, {"lane": "2"}, {"segment_id": "A1"},
                  {"start_m": 587100, "end_m": 587200}, {"direction": "下行", "lane": "2"}):
        summary, sources = view(scope)
        assert summary["traffic_matched_rows"] == summary["section_matched_rows"] == 0
        assert summary["structure_matched_rows"] == summary["conflict_count"] == summary["ambiguous_count"] == 1
        assert summary["roles_present"] == ["structure"] and not summary["appended_source_count"]
        assert not any(summary[k] for k in ("has_heavy_traffic", "has_service_age", "has_asphalt_thickness"))
        assert "后续实测" not in sources and "路段.xlsx" not in sources
    clean, _ = view({"direction": "上行"})
    assert clean["traffic_matched_rows"] == clean["appended_source_count"] == 1
    assert clean["structure_matched_rows"] == clean["section_matched_rows"] == 2
    assert clean["has_heavy_traffic"] and clean["has_service_age"] and clean["has_asphalt_thickness"]
    assert clean["ambiguous_count"] == clean["conflict_count"] == 0
    early, sources = view({"year": 2024, "segment_id": "A0"})
    assert early["roles_present"] == ["section", "structure"] and not early["traffic_matched_rows"]
    assert not early["has_heavy_traffic"] and "交通.xlsx" not in sources and "后续实测" not in sources
    late, sources = view({"year": 2025})
    assert late["traffic_matched_rows"] == late["structure_matched_rows"] == late["section_matched_rows"] == 1
    assert "初始检测" not in sources and "后续实测" in sources
    other, _ = view({"route": "R03"})
    assert other["roles_present"] == [] and not other["conflict_count"] and not other["ambiguous_count"]
    empty, _ = view({"segment_id": "absent"})
    assert not any(empty.values())


def test_future_tables_are_hidden_even_when_cutoff_is_latest_survey_year(tmp_path):
    manager = project(tmp_path)
    commit(manager, sheet(tmp_path, "未来断面", [TRAFFIC, ["S14", "UP", 587000, 587100, 2025, 900, 90, 10, "甲"]]))
    commit(manager, sheet(tmp_path, "未来改造", [STRUCTURE + ["生效年份"],
        ["S14", "S", 587000, 587100, "沥青", "路基", 10, 30, 8, 48, "A", "甲", "", 2025]]))
    adapter = DomainAdapter("workspace", manager, "test")
    for scope in ({}, {"as_of_year": 2024}, {"year": 2024}):
        result = adapter.execute("inspect_project_inventory", {}, scope)
        assert "未来" not in str(result.rows) and len(result.rows) == 1
        assert not any(result.metrics["supplemental_tables"].values())
    assert tables.list_tables(manager, manager.get_project("test"))["summary"]["active_table_count"] == 2


def test_inventory_scopes_individual_sheets_and_keeps_carried_forward_traffic(tmp_path):
    manager = project(tmp_path, inspections(2022))
    workbook = excel(tmp_path / "检测.xlsx", {"第一期": inspections(2023), "第二期": inspections(2024)})
    commit(manager, workbook, sheets=[SheetMapping(sheet_name=name, mapping=tables.propose_table_mapping(
        workbook, sheet_name=name)["mapping"]) for name in ("第一期", "第二期")])
    commit(manager, sheet(tmp_path, "早期交通", [TRAFFIC, ["S14", "S", 587000, 587100, 2023, 1000, 150, 15, "甲"]]))
    adapter = DomainAdapter("workspace", manager, "test")
    result = adapter.execute("inspect_project_inventory", {}, {"year": 2024})
    assert "第一期" not in str(result.rows) and "第二期" in str(result.rows) and "初始检测" not in str(result.rows)
    assert result.metrics["supplemental_tables"]["traffic_matched_rows"] == 1
    assert result.metrics["supplemental_tables"]["has_heavy_traffic"] and "早期交通" in str(result.rows)


def test_scoped_inventory_does_not_advertise_unselected_years_in_mixed_sources(tmp_path):
    manager = project(tmp_path, inspections(2022))
    commit(manager, sheet(tmp_path, "跨年检测", [*inspections(2023), *inspections(2024)[1:]]))
    commit(manager, sheet(tmp_path, "跨年交通", [TRAFFIC,
        ["S14", "UP", 587000, 587100, 2022, 800, 80, 10, "甲"],
        ["S14", "UP", 587000, 587100, 2023, 1000, 120, 12, "甲"],
        ["S14", "UP", 587000, 587100, 2025, 2000, 300, 15, "甲"]]))
    commit(manager, sheet(tmp_path, "基本", [SECTION, ["S14", 587000, 587100, 2010, 4, "甲", "乙"]]))
    meta = manager.get_project("test")
    selected, summary = tables.inventory(manager, meta, {"year": 2023})
    inspection, traffic, section = selected
    assert inspection["years"] == inspection["sheets"][0]["years"] == traffic["years"] == [2023]
    assert section["role"] == "section" and summary["traffic_matched_rows"] == 1
    assert tables.read_manifest(manager, meta)["tables"][0]["years"] == [2022, 2023, 2025]
    empty, summary = tables.inventory(manager, meta, {"as_of_year": 2021})
    assert not empty and not any(summary.values())


@pytest.mark.parametrize("rollback", [False, True])
def test_regional_reads_wait_for_complete_publication_or_rollback(tmp_path, monkeypatch, rollback):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    manager = project(tmp_path)
    adapter = DomainAdapter("workspace", manager, "test")
    root = manager.project_dir("test")
    source = sheet(tmp_path, "新检测", inspections(2025))
    replaced, release, attempted = Event(), Event(), Event()
    replace = tables.os.replace

    def pause_after_panel(src, dst, *args, **kwargs):
        result = replace(src, dst, *args, **kwargs)
        if dst == root / "panel.parquet" and not replaced.is_set():
            replaced.set()
            assert release.wait(10)
            if rollback:
                raise OSError("interrupted publication")
        return result

    def query():
        attempted.set()
        return adapter.execute("query_measured_records", {}, {})

    monkeypatch.setattr(tables.os, "replace", pause_after_panel)
    with ThreadPoolExecutor(max_workers=3) as pool:
        writer = pool.submit(commit, manager, source)
        try:
            assert replaced.wait(5)
            reader = pool.submit(query)
            assert attempted.wait(3)
            snapshot = pool.submit(DomainAdapter, "workspace", manager, "test")
            with pytest.raises(TimeoutError):
                reader.result(timeout=.25)
            assert not snapshot.done()
        finally:
            release.set()
        if rollback:
            with pytest.raises(OSError, match="interrupted"):
                writer.result(timeout=5)
            assert [r["year"] for r in reader.result(timeout=5).rows] == [2024]
        else:
            writer.result(timeout=5)
            with pytest.raises(ValueError, match="版本"):
                reader.result(timeout=5)
        latest = snapshot.result(timeout=5)
        assert latest.latest_year == (2024 if rollback else 2025)
        assert latest.execute("inspect_project_inventory", {}, {}).metrics["record_count"] == (1 if rollback else 2)


@pytest.mark.parametrize("method", ["_records", "_inventory", "_workspace_cell", "_workspace_curves"])
def test_regional_read_revalidates_binding_after_waiting_for_publisher(tmp_path, method):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    manager = project(tmp_path)
    adapter = DomainAdapter("workspace", manager, "test")
    rows = adapter._records({}, trace=True)
    args = {"_records": ({},), "_inventory": (rows, {"as_of_year": 2024}),
            "_workspace_cell": (rows[0],), "_workspace_curves": (2024, 1, {})}
    started = Event()

    def invoke():
        started.set()
        return getattr(adapter, method)(*args[method])

    with ThreadPoolExecutor(max_workers=1) as pool:
        with tables.publish_lock():
            task = pool.submit(invoke)
            assert started.wait(3)
            with pytest.raises(TimeoutError):
                task.result(timeout=.15)
            commit(manager, sheet(tmp_path, "追加", inspections(2025)))
        with pytest.raises(ValueError, match="版本"):
            task.result(timeout=5)


@pytest.mark.parametrize("role", ["traffic", "inspection_append"])
def test_noop_activation_rechecks_original_and_version_without_rebuilding(tmp_path, monkeypatch, role):
    manager = project(tmp_path)
    root = manager.project_dir("test")
    content = inspections(2025) if role == "inspection_append" else [
        TRAFFIC, ["S14", "S", 587000, 587100, 2024, 1000, 200, 20, "甲"]]
    item = commit(manager, sheet(tmp_path, "表", content))["item"]
    table_id = item["table_id"]
    archive = root / ("originals" if role == "inspection_append" else "supplemental/originals") / item["source_file"]
    active = manager.get_project("test")

    def noop(meta, enabled):
        before = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
        with monkeypatch.context() as patch:
            patch.setattr(tables, "_join", lambda *_: pytest.fail("no-op must not rebuild"))
            result = tables.set_table_active(manager, meta, table_id, enabled)
        assert result["unchanged"] and result["data_version"] == meta.data_version
        assert result["summary"] == tables.read_manifest(manager, meta)["summary"]
        assert result["project"] == meta.model_dump(mode="json") and result["item"]["active"] is enabled
        assert before == {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}

    noop(active, True)
    archive.unlink()
    with pytest.raises(KeyError):
        tables.set_table_active(manager, active, table_id, True)
    archive.write_bytes(b"wrong hash")
    with pytest.raises(project_management.ProjectConflict, match="校验"):
        tables.set_table_active(manager, active, table_id, True)
    tables.set_table_active(manager, active, table_id, False)
    withdrawn = manager.get_project("test")
    assert withdrawn.data_version != active.data_version
    noop(withdrawn, False)
    change = project_parameters.ParameterChange(expected_version=withdrawn.parameter_version,
                                                 parameters=withdrawn.parameters.model_copy(update={"budget_yuan": 1000.}))
    project_parameters.save_parameters(manager, withdrawn, change)
    with pytest.raises(project_management.ProjectConflict, match="变化"):
        tables.set_table_active(manager, withdrawn, table_id, False)
