"""Synthetic regional sheets exercise the same upload and confirmation as the workbench."""
import json
import re

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v5.import_fields import field_options
from pavement_knowledge.agent_v5.planning_inputs import project_scope
from pavement_knowledge.agent_v5.server_v5 import API, create_agent_v5_app
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.knowledge_v4_1 import load_config

PROJECTS = API + "/projects"


def regional_rows():
    return pd.DataFrame({
        "路线编码": ["S001", "S001"], "路线名称": ["试验线", "试验线"], "方向": ["上行", "下行"],
        "路段起点": [10.125, 10.125], "路段终点": [11, 11], "路段长度": [.875, .875],
        "技术等级": ["一级公路", "二级公路"], "路面类型": ["沥青路面", "水泥路面"],
        "PCI": [83, 71], "PCI分级": ["良", "中"], "修补后PCI": [86, 75],
        "PQI": [85, 74], "PBI": ["-", 0], "RDI": [0, "—"], "RD": [5.5, 6.7],
        "IRI": [1.8, 2.3], "DR": [3.5, 7.3], "交通量": ["轻交通", "轻交通"],
    })


def test_field_picker_covers_config_and_round_trips_labels(tmp_path):
    cfg = load_config()
    options = field_options()
    fields = {o["key"]: o["label"] for o in options}
    assert len(options) == len(fields) == len(set(fields.values()))
    assert all(re.search("[一-龥]", name) for name in fields.values())
    assert set().union(*cfg["layers"].values()) - set(cfg["index_fields"]) <= fields.keys()
    path = tmp_path/"labels.csv"
    pd.DataFrame([{v: 1 for v in fields.values()}]).to_csv(path, index=False)
    assert propose_schema_mapping(path).mapping == {v: k for k, v in fields.items()}


def test_chinese_xlsx_preview_switch_confirm_and_read_back(tmp_path):
    path = tmp_path/"地区表.xlsx"
    latest = regional_rows()
    earlier = latest.iloc[:1].rename(columns={"路线编码": "实际编码", "路段长度": "路段长度（km）"})
    with pd.ExcelWriter(path) as book:
        latest.to_excel(book, sheet_name="2025年自动化", index=False)
        earlier.assign(PCI=66).to_excel(book, sheet_name="2024年自动化", index=False)
    with TestClient(create_agent_v5_app(db_dir=tmp_path, mode="offline", enable_tracing=False)) as client:
        data = client.post(PROJECTS+"/upload", files={"file": (path.name, path.read_bytes())}).raise_for_status().json()
        token = {"staging_token": data["staging_token"]}
        assert sorted(o["key"] for o in data["field_options"]) == data["canonical_fields"]
        p = data["proposal"]
        assert p["file_path"] == path.name and p["profile"]["sheet_names"] == ["2025年自动化", "2024年自动化"]
        assert p["profile"]["suggested_year"] == 2025 and p["profile"]["samples"]["PBI"] == "0"
        assert p["profile"]["missingness"]["PBI"] == 1 and p["profile"]["missingness"]["RDI"] == 1
        assert p["missing_fields"] == [] and p["unit_hints"] == dict.fromkeys(["路段起点", "路段终点", "路段长度"], "km")
        assert p["mapping"]["路线名称"] == "route_name" and p["mapping"]["RD"] == "rut_depth_mm"
        assert p["mapping"]["RDI"] == "rdi_t" and p["mapping"]["PCI"] == "pci_standard_t"
        assert p["unmapped_columns"] == ["修补后PCI"]
        assert p["mapping"]["PCI分级"] == "pci_grade" and p["mapping"]["交通量"] == "traffic_class"
        assert any("千米" in warning for warning in p["ambiguities"])
        assert all("confirm" not in warning for warning in p["ambiguities"])
        assert client.post(PROJECTS+"/preview_sheet", json=token | {"sheet_name":"不存在"}).status_code == 422
        sheet = "2024年自动化"
        chosen = client.post(PROJECTS+"/preview_sheet", json=token | {"sheet_name":sheet}).raise_for_status().json()
        assert chosen["mapping"]["实际编码"] == "route_id" and chosen["profile"]["suggested_year"] == 2024
        assert chosen["profile"]["samples"]["PCI"] == "66" and chosen["file_path"] == path.name
        assert not (tmp_path/"projects/地区项目").exists()
        body = token | {"mapping":chosen["mapping"], "metadata_overrides":{"sheet_name":sheet}}
        url = PROJECTS+"/地区项目/confirm_mapping"
        failed = client.post(url, json=body | {"mapping":p["mapping"]})
        assert failed.status_code == 422 and "原始列" in failed.json()["detail"]
        body["mapping"]["实际编码"] = "路线编码"
        meta = client.post(url, json=body).raise_for_status().json()
        assert meta["years"] == [2024] and meta["unit_count"] == 1 and meta["mapping"]["实际编码"] == "route_id"
        assert meta["input_coverage"] == {"l1": 1, "ranking": 0, "pricing": 0}
        assert "lane_code" not in meta["columns"] and "lane_code" in meta["missing_fields"]
        assert client.post(PROJECTS+"/preview_sheet", json=token | {"sheet_name":sheet}).status_code == 404
        unit = client.get(PROJECTS+"/地区项目/strip_map").raise_for_status().json()["units"][0]
        listing = client.get(PROJECTS+"/地区项目/plans").raise_for_status().json()
        assert listing["route_names"]["S001"] == "试验线 · S001"
        assert listing["import_labels"]["pci_grade"] == "PCI 分级"
        assert unit["lane"] is None and unit["pci_standard_t"] == 66
        assert unit["source_record_id"] == f"{path.name}#sheet={sheet}!R2"
        assert (unit["start_m"], unit["end_m"]) == (10125, 11000)


def test_missing_lanes_markers_zero_and_location_identity(tmp_path):
    path = tmp_path/"observations.csv"
    rows = regional_rows()
    rows["检测车道"] = [None, "第二车道"]
    rows["检测年"] = 2025
    rows.to_csv(path, index=False)
    root = tmp_path/"projects"
    meta = confirm_and_ingest("region", path, propose_schema_mapping(path), projects_root=root)
    manager = WorkspaceManager(root)
    units = manager.units("region")
    assert units.highway_grade.tolist() == ["class_1", "class_2"]
    assert units.pavement_type.tolist() == ["asphalt", "cement"]
    assert units.lane_code.isna().tolist() == [True, False] and meta.input_coverage["ranking"] == 1
    assert units.rdi_t[0] == 0 and pd.isna(units.rdi_t[1]) and units.pbi_t[1] == 0 and pd.isna(units.pbi_t[0])
    assert units.segment_length_m.tolist() == [875, 875] and units.segment_id.nunique() == 2
    assert meta.import_issues == {"count": 0, "excluded_observations": 0, "missing_markers": 2}
    issues = [json.loads(line) for line in (root/"region/import_issues.jsonl").read_text().splitlines()]
    assert {(i["original_value"], i["source_row"]) for i in issues} == {("-", 2), ("—", 3)}
    sid = units.segment_id[0]
    assert project_scope(f"查询单元 {sid} 的工程事实", meta, manager)["segment_ids"] == [sid]
    rows.iloc[::-1].to_csv(path, index=False)
    confirm_and_ingest("again", path, propose_schema_mapping(path), projects_root=root)
    assert manager.units("again").segment_id.tolist() == units.segment_id.tolist()[::-1]


@pytest.mark.parametrize("header", ["实际路线", "路线", "路线 编码", "路线编号"])
def test_location_without_lane_still_rejects_duplicate_year_keys(tmp_path, header):
    path = tmp_path/"conflict.csv"
    rows = regional_rows().rename(columns={"路线编码": header})
    rows["方向"] = "全幅"
    rows.to_csv(path, index=False)
    p = propose_schema_mapping(path)
    assert p.mapping[header] == "route_id" and p.missing_fields == ["as_of_year"]
    with pytest.raises(ValueError, match="检测年份"):
        confirm_and_ingest("noYear", path, p, projects_root=tmp_path)
    with pytest.raises(ValueError, match="单元编号与年份重复"):
        confirm_and_ingest("conflict", path, p, {"as_of_year":2024}, tmp_path)
    assert not (tmp_path/"conflict").exists()


def test_manual_chinese_mapping_and_explicit_year_units(tmp_path):
    path = tmp_path/"manual.csv"
    path.write_text("编码,区段,从,至,指数,第二列\n001,区间甲,10,110,84,82\n")
    mapping = {"编码":"路线编码","区段":"单元编号","从":"起点桩号","至":"终点桩号","指数":"路面损坏状况指数（标准 PCI）"}
    with pytest.raises(ValueError, match="同一标准字段"):
        confirm_and_ingest("double", path, mapping | {"第二列":"PCI"}, projects_root=tmp_path)
    with pytest.raises(ValueError, match="年份无效"):
        confirm_and_ingest("bad", path, mapping | {"指数":"PCI@20"}, projects_root=tmp_path)
    meta = confirm_and_ingest("manual", path, mapping, {"as_of_year":2022, "unit_hints":{"从":"m", "至":"m"}}, tmp_path)
    assert meta.years == [2022] and meta.route_ids == ["001"]
    unit = WorkspaceManager(tmp_path).units("manual").iloc[0]
    assert unit.start_m == 10 and unit.end_m == 110 and unit.pci_standard_t == 84


def test_wide_indicators_and_year_column_take_priority_over_sheet_name(tmp_path):
    path = tmp_path/"annual.xlsx"
    with pd.ExcelWriter(path) as book:
        pd.DataFrame({"路线编号":["R01"], "单元编号":["A1"], "路面损坏状况指数（PCI）":[77],
                      "检测年度":[2021]}).to_excel(book, sheet_name="2025年汇编", index=False)
        pd.DataFrame({"路线编号":["R01"], "单元编号":["A1"], "2022年PCI":[78],
                      "PCI（2023年）":[79]}).to_excel(book, sheet_name="2024年整理", index=False)
        regional_rows().to_excel(book, sheet_name="2022年与2023年", index=False)
    assert confirm_and_ingest("years", path, propose_schema_mapping(path), projects_root=tmp_path).years == [2021]
    wide = propose_schema_mapping(path, "2024年整理")
    assert wide.mapping["2022年PCI"] == "pci_standard_t@2022"
    assert confirm_and_ingest("wide", path, wide, projects_root=tmp_path).years == [2022, 2023]
    assert propose_schema_mapping(path, "2022年与2023年").profile["suggested_year"] is None


def test_reference_columns_are_separate_from_scores_and_maintenance(tmp_path):
    path = tmp_path/"reference.csv"
    frame = regional_rows().assign(年份=2025, PB_L=[1, 0], PB_H=[0, 1])
    frame["坑槽（m²）"] = [3.5, 0]
    frame["块修(m2)"] = [0, 15]
    frame["条修（格）"] = [6, 7]
    frame["路面宽度(km)"] = [4, 5]
    frame["车辙深度（米）"] = [1, 2]
    frame.to_csv(path, index=False)
    p = propose_schema_mapping(path)
    assert {"路面宽度(km)", "车辙深度（米）"} <= set(p.unmapped_columns)
    assert p.mapping["条修（格）"] == "strip_patch_cells" and p.mapping["坑槽（m²）"] == "pothole_area_m2"
    meta = confirm_and_ingest("reference", path, p, projects_root=tmp_path)
    assert not {"maintenance_records", "natural_traffic_veh_per_day", "distress_items"} & set(meta.columns)
    units = WorkspaceManager(tmp_path).units("reference")
    assert units.pci_grade.tolist() == ["良", "中"] and units.pci_standard_t.tolist() == [83, 71]
    assert units.pb_l.tolist() == ["1", "0"] and units.pb_h.tolist() == ["0", "1"]
    assert units.patch_area_m2.tolist() == ["0", "15"] and units.traffic_class.tolist() == ["轻交通", "轻交通"]


def test_pci_marker_blocks_import_while_zero_remains_measured(tmp_path):
    path = tmp_path/"missing.csv"
    frame = regional_rows().assign(年份=2025, PCI=["-", 0])
    frame.to_csv(path, index=False)
    proposal = propose_schema_mapping(path)
    assert proposal.profile["required_checks"]["PCI"] == {"field": "pci_standard_t", "count": 1, "rows": [2], "gaps": 1}
    with pytest.raises(ValueError, match="标准 PCI.*missing.csv!R2.*补全"):
        confirm_and_ingest("missing", path, proposal, projects_root=tmp_path)
    assert not (tmp_path/"missing").exists()
    frame.assign(PCI=[83, 0]).to_csv(path, index=False)
    meta = confirm_and_ingest("missing", path, propose_schema_mapping(path), projects_root=tmp_path)
    assert meta.import_issues["excluded_observations"] == 0 and meta.unit_count == 2
    assert WorkspaceManager(tmp_path).units("missing").pci_standard_t.tolist() == [83, 0]
