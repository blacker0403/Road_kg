"""Unit and integration tests for P0 raw data audit, schema discovery, and source locators."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import docx
import openpyxl
import pytest

from pavement_knowledge.config import find_project_root
from pavement_knowledge.ingestion.audit_runner import _is_excluded
from pavement_knowledge.ingestion.docx_inspector import inspect_docx_file
from pavement_knowledge.ingestion.excel_inspector import inspect_excel_file
from pavement_knowledge.ingestion.locator import (
    fetch_docx_table_cell,
    fetch_excel_cell,
    format_docx_cell_locator,
    format_excel_cell_locator,
)


def test_temp_file_exclusion_globs() -> None:
    globs = ["~$*", "*.tmp", "*.bak", ".DS_Store", "Thumbs.db"]
    assert _is_excluded("~$路段信息.xlsx", globs) is True
    assert _is_excluded("cache.tmp", globs) is True
    assert _is_excluded(".DS_Store", globs) is True
    assert _is_excluded("路段信息.xlsx", globs) is False
    assert _is_excluded("广云路面技术状况(PQI)-评定明细表2020.xlsx", globs) is False


def test_dynamic_excel_inspector_handles_merged_headers_formulas_empty_and_total_rows(tmp_path: Path) -> None:
    """Verify inspector does not rely on fixed row numbers and detects formulas, empty rows, total rows, and unknown cols."""
    xlsx_path = tmp_path / "data" / "raw" / "synthetic_eval.xlsx"
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "公路技术状况（MQI）"

    # 2-row merged header + merged value/grade pair + unknown custom column
    ws["A1"] = "路段名称"
    ws.merge_cells("A1:A2")
    ws["B1"] = "评定年份"
    ws.merge_cells("B1:B2")
    ws["C1"] = "起点桩号"
    ws.merge_cells("C1:C2")
    ws["D1"] = "终点桩号"
    ws.merge_cells("D1:D2")
    ws["E1"] = "长度（m）"
    ws.merge_cells("E1:E2")
    ws["F1"] = "MQI"
    ws.merge_cells("F1:G2")  # F = score, G = unlabeled grade
    ws["H1"] = "SCI"
    ws.merge_cells("H1:H2")
    ws["I1"] = "未登记扩展指标(mm)"
    ws.merge_cells("I1:I2")

    # Write rows explicitly starting at row 3 (openpyxl ws.append after merge_cells starts at row 2)
    row3 = ["测试_G99", 2024, 1000, 2000, "=D3-C3", 95.2, "优", 100.0, 3.5]
    row4 = [None, None, None, None, None, None, None, None, None]
    row5 = ["测试_G99", 2024, 2000, 3000, 1000, 88.0, "良", -5.0, 4.1]
    row6 = ["合计", None, None, None, 2000, 91.6, None, 47.5, None]
    for r_idx, vals in enumerate([row3, row4, row5, row6], start=3):
        for c_idx, v in enumerate(vals, start=1):
            ws.cell(r_idx, c_idx, value=v)
    wb.save(xlsx_path)
    wb.close()

    res = inspect_excel_file(xlsx_path, tmp_path, field_mapping_cfg={"excel_tables": {"MQI": {"fields": {
        "路段名称": {"candidate_field": "raw_route_name", "mapping_status": "candidate_mapped"},
        "评定年份": {"candidate_field": "evaluation_year", "mapping_status": "candidate_mapped"},
        "起点桩号": {"candidate_field": "start_stake_m", "mapping_status": "candidate_mapped"},
        "终点桩号": {"candidate_field": "end_stake_m", "mapping_status": "candidate_mapped"},
        "长度（m）": {"candidate_field": "segment_length_m", "mapping_status": "candidate_mapped"},
        "MQI": {"candidate_field": "mqi", "mapping_status": "candidate_mapped"},
        "MQI__merged_col_G_grade": {"candidate_field": "mqi_grade", "mapping_status": "candidate_mapped"},
        "SCI": {"candidate_field": "sci", "mapping_status": "candidate_mapped"},
    }}}})

    assert res["read_status"] == "ok"
    sh = res["sheets"][0]
    assert sh["header_end_row"] == 2
    assert sh["data_start_row"] == 3
    assert sh["source_data_rows"] == 2  # excludes 1 empty row and 1 合计 row
    assert sh["empty_rows_count"] == 1
    assert sh["summary_rows_count"] == 1
    assert sh["formula_cells_count"] == 1
    assert sh["missing_formula_cache_count"] == 1  # openpyxl save doesn't evaluate '=D3-C3'
    assert "未登记扩展指标(mm)" in sh["unrecognized_fields"]
    # Verify F vs G disambiguation
    col_headers = [c["composite_header"] for c in sh["columns"]]
    assert "MQI" in col_headers
    assert "MQI__merged_col_G_grade" in col_headers
    # Verify negative indicator anomaly detected
    assert any(a["issue_type"] == "indicator_out_of_valid_range_0_100" for a in sh["all_row_anomalies"])

    # Verify locator fetch on formula cell
    loc = format_excel_cell_locator("data/raw/synthetic_eval.xlsx", "公路技术状况（MQI）", 3, "E")
    sample = fetch_excel_cell(tmp_path, loc)
    assert sample.formula == "=D3-C3"
    assert sample.value is None


def test_docx_inspector_and_locator_roundtrip(tmp_path: Path) -> None:
    docx_path = tmp_path / "data" / "raw" / "cost_test.docx"
    docx_path.parent.mkdir(parents=True, exist_ok=True)
    doc = docx.Document()
    doc.add_paragraph("表A.1-5 各预防性养护方案适用情况（中、轻交通）")
    tbl = doc.add_table(rows=2, cols=3)
    tbl.cell(0, 0).text = "交通等级"
    tbl.cell(0, 1).text = "重、特重"
    tbl.cell(0, 2).text = "重、特重"
    tbl.cell(1, 0).text = "UTAC"
    tbl.cell(1, 1).text = "2cm的55元/m1左右"
    tbl.cell(1, 2).text = "4.6%%"
    doc.save(str(docx_path))

    res = inspect_docx_file(docx_path, tmp_path, field_mapping_cfg={})
    assert res["read_status"] == "ok"
    issue_types = {a["issue_type"] for a in res["anomalies"]}
    assert "docx_suspicious_price_unit_m1" in issue_types
    assert "docx_caption_vs_header_traffic_conflict" in issue_types
    assert "docx_double_percent_typo" in issue_types

    loc = format_docx_cell_locator("data/raw/cost_test.docx", 0, 1, 1, table_label="A.1-5")
    cell_sample = fetch_docx_table_cell(tmp_path, loc)
    assert cell_sample.text == "2cm的55元/m1左右"


def test_dynamic_pci_weight_rows_and_phantom_columns_trimming(tmp_path: Path) -> None:
    """Verify multi-row PCI weight metadata extraction and trailing empty template column trimming."""
    xlsx_path = tmp_path / "data" / "raw" / "synthetic_pci.xlsx"
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "沥青-损坏状况PCI"
    # 5-row header structure + phantom empty formatting far to the right (col 50)
    ws["A1"] = "路段名称"
    ws.merge_cells("A1:A5")
    ws["B1"] = "起点桩号"
    ws.merge_cells("B1:B3")
    ws["C1"] = "终点桩号"
    ws.merge_cells("C1:C3")
    ws["B4"] = "规范PCI破损计算权重"
    ws.merge_cells("B4:C4")
    ws["B5"] = "修补后PCI破损计算权重"
    ws.merge_cells("B5:C5")
    ws["D1"] = "裂缝类"
    ws["D2"] = "龟裂(㎡)"
    ws["D3"] = "轻"
    ws["D4"] = "0.6"
    ws["D5"] = "0.1"
    # Touch far empty-string cell to inflate max_column (mirrors 路段信息.xlsx phantom columns)
    ws.cell(1, 50, value="")

    # Data row at row 6
    ws.cell(6, 1, value="测试_S99")
    ws.cell(6, 2, value=100.0)
    ws.cell(6, 3, value=200.0)
    ws.cell(6, 4, value=2.5)
    wb.save(xlsx_path)
    wb.close()

    res = inspect_excel_file(xlsx_path, tmp_path, field_mapping_cfg={})
    sh = res["sheets"][0]
    assert sh["table_type"] == "asphalt_PCI"
    assert sh["header_end_row"] == 5
    assert sh["data_start_row"] == 6
    assert sh["weight_metadata_rows"] == [4, 5]
    assert sh["raw_max_col"] >= 50
    assert sh["effective_col_count"] == 4
    assert sh["trimmed_trailing_empty_cols"] >= 46
    col_d = sh["columns"][3]
    assert col_d["composite_header"] == "裂缝类|龟裂(㎡)|轻"
    assert col_d["norm_pci_weight"] == pytest.approx(0.6)
    assert col_d["repaired_pci_weight"] == pytest.approx(0.1)


def test_source_locator_invalid_inputs_raise_value_error() -> None:
    from pavement_knowledge.ingestion.locator import parse_docx_cell_locator, parse_excel_cell_locator

    with pytest.raises(ValueError):
        parse_excel_cell_locator("data/raw/foo.xlsx!A1")
    with pytest.raises(ValueError):
        parse_excel_cell_locator("data/raw/foo.xlsx#sheet=Sheet1!INVALID")
    with pytest.raises(ValueError):
        parse_docx_cell_locator("data/raw/cost.docx#R0C0")


def test_p0_real_audit_artifacts_reconciliation_locators_and_hash_integrity() -> None:
    """Integration test verifying generated P0 artifacts, real data counts, sampled locators, and SHA-256 invariance."""
    root = find_project_root()
    audit_dir = root / "results" / "audit"
    manifest_path = audit_dir / "source_manifest.csv"
    schema_path = audit_dir / "raw_schema.json"
    issues_path = audit_dir / "data_issues.csv"
    report_path = audit_dir / "data_audit.md"
    mapping_path = root / "configs" / "field_mapping.yaml"

    for p in (manifest_path, schema_path, issues_path, report_path, mapping_path):
        assert p.exists(), f"Missing required P0 artifact: {p}"
        assert p.stat().st_size > 0, f"Empty P0 artifact: {p}"

    with manifest_path.open("r", encoding="utf-8-sig", newline="") as f:
        manifest_rows = list(csv.DictReader(f))
    raw_rows = [r for r in manifest_rows if r["file_category"] != "standard_document"]
    std_rows = [r for r in manifest_rows if r["file_category"] == "standard_document"]
    expected_std_files = (
        [p for p in (root / "data" / "standard").rglob("*") if p.is_file() and not _is_excluded(p.name, ["~$*", "*.tmp", "*.bak", ".DS_Store", "Thumbs.db"])]
        if (root / "data" / "standard").exists()
        else []
    )
    assert len(raw_rows) == 129  # 127 Excel + 1 DOCX + 1 summary MD
    assert len(std_rows) == len(expected_std_files)
    assert all(r["read_status"] == "ok" for r in manifest_rows)

    schema_data = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema_data["audit_metadata"]["raw_files_sha256_unchanged"] is True

    rec = schema_data["reconciliation_with_summary_md"]
    assert rec["road_directories"]["actual"] == 5
    assert rec["routes_count"]["actual"] == 7
    assert rec["total_route_length_km"]["actual"] == pytest.approx(448.382)
    assert rec["excel_files_total"]["actual"] == 127
    assert rec["annual_evaluation_excels"]["actual"] == 109
    assert rec["basic_info_excels"]["actual"] == 18
    assert rec["cost_docx_files"]["actual"] == 1
    assert rec["raw_data_rows_total"]["actual"] == 136370
    assert rec["maintenance_annotated_rows"]["actual"] == 25839
    assert rec["maintenance_merged_groups"]["actual"] == 52
    assert all(len(v) == 0 for v in schema_data["unrecognized_fields_by_table_type"].values())

    # Sample cell verification via source locators on real raw files
    s_tci = fetch_excel_cell(
        root,
        "data/raw/云罗/云罗公路技术状况(MQI)-评定明细表-2023.xlsx#sheet=公路技术状况（MQI）!AA38",
    )
    assert float(s_tci.value) == pytest.approx(-7.14)

    s_traf = fetch_excel_cell(
        root,
        "data/raw/云罗/路面交通流量.xlsx#sheet=路面交通流量!K33",
    )
    assert float(str(s_traf.value)) == pytest.approx(59201.0)

    s_bridge = fetch_excel_cell(
        root,
        "data/raw/河惠莞/路面结构信息.xlsx#sheet=路面结构信息!N2",
    )
    assert float(s_bridge.value) == pytest.approx(9.0)

    s_utac = fetch_docx_table_cell(
        root,
        "data/raw/养护措施费用.docx#table=0&label=A.1-1!R5C3",
    )
    assert "55元/m1" in s_utac.text

    s_a15 = fetch_docx_table_cell(
        root,
        "data/raw/养护措施费用.docx#table=4&label=A.1-5!R0C2",
    )
    assert s_a15.text == "重、特重"

    # Re-verify every raw file's SHA-256 on disk matches manifest SHA-256
    for row in manifest_rows:
        fpath = root / row["relative_path"]
        actual_sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
        assert actual_sha == row["sha256"], f"SHA-256 changed for {row['relative_path']}!"
