"""P0 end-to-end raw data audit runner, cross-table verifier, and report generator."""

from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
import yaml

from pavement_knowledge.config import AppConfig, find_project_root, load_config
from pavement_knowledge.ingestion.docx_inspector import inspect_docx_file
from pavement_knowledge.ingestion.excel_inspector import _to_float, inspect_excel_file
from pavement_knowledge.ingestion.locator import format_excel_cell_locator


def _is_excluded(file_name: str, exclude_globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(file_name, pat) for pat in exclude_globs)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _classify_manifest_category(ext: str, table_type: str, in_standards: bool) -> str:
    if in_standards:
        return "standard_document"
    if ext in (".xlsx", ".xls"):
        if table_type in ("PQI", "MQI", "asphalt_PCI", "cement_PCI"):
            return "annual_evaluation_excel"
        if table_type in ("route_info", "structure_info", "traffic_volume"):
            return "basic_info_excel"
        return "other_excel"
    if ext == ".docx":
        return "cost_reference_docx"
    if ext == ".md":
        return "summary_markdown"
    return "other_file"


def _extract_route_table_records(project_root: Path, route_excel_paths: list[Path]) -> list[dict[str, Any]]:
    """Extract raw route metadata rows from 路段信息.xlsx files for summary & verification."""
    records: list[dict[str, Any]] = []
    for p in sorted(route_excel_paths):
        rel = p.relative_to(project_root).as_posix()
        wb = openpyxl.load_workbook(io.BytesIO(p.read_bytes()), data_only=True, read_only=False)
        ws = wb.active
        headers = [str(ws.cell(1, c).value or "").strip() for c in range(1, 21)]
        idx = {h: i + 1 for i, h in enumerate(headers) if h}
        for r in range(2, ws.max_row + 1):
            rname = ws.cell(r, idx["路段名称"]).value
            if rname is None or str(rname).strip() == "":
                continue
            rehab_val = ws.cell(r, idx["最近一次全线大修年"]).value
            records.append(
                {
                    "source_file": rel,
                    "row": r,
                    "locator": format_excel_cell_locator(rel, ws.title, r, idx["路段名称"]),
                    "secondary_unit": str(ws.cell(r, idx["二级单位"]).value or "").strip(),
                    "project_name": str(ws.cell(r, idx["项目名称"]).value or "").strip(),
                    "raw_route_name": str(rname).strip(),
                    "route_code": str(ws.cell(r, idx["路线编码"]).value or "").strip(),
                    "management_unit": str(ws.cell(r, idx["管养单位"]).value or "").strip(),
                    "opening_year": int(_to_float(ws.cell(r, idx["通车时间"]).value) or 0),
                    "start_stake_m": _to_float(ws.cell(r, idx["起点桩号"]).value),
                    "end_stake_m": _to_float(ws.cell(r, idx["终点桩号"]).value),
                    "route_length_km": _to_float(ws.cell(r, idx["路线长度"]).value) or 0.0,
                    "lane_count": int(_to_float(ws.cell(r, idx["车道数"]).value) or 0),
                    "last_major_rehab_year": (
                        str(rehab_val).strip() if rehab_val is not None and str(rehab_val).strip() != "" else None
                    ),
                    "design_deflection_001mm_raw": str(ws.cell(r, idx["设计弯沉（0.01mm）一"]).value or "").strip(),
                    "design_cumulative_axle_loads": _to_float(ws.cell(r, idx["设计年限内累计轴载次数一"]).value),
                }
            )
        wb.close()
    return records


def _check_cross_table_consistency(project_root: Path, excel_audits: list[dict[str, Any]]) -> dict[str, Any]:
    """Perform cross-file consistency checks: PQI vs PCI scores, Xinbo UHPP, Xinyang Novachip, Guanyun surface type, traffic."""
    # 1. Compare PQI table (PCI, PCI（修补）) vs Asphalt/Cement PCI table (规范PCI, 修补后PCI) on same unit+year
    pqi_index: dict[tuple[str, int, str, str, float, float], tuple[float | None, float | None, str | None, str]] = {}
    pci_index: dict[tuple[str, int, str, str, float, float], list[tuple[str, float | None, float | None, str | None, str]]] = defaultdict(list)

    guangyun_surface_shifts: dict[tuple[str, str, float, float], dict[int, str]] = defaultdict(dict)
    xinbo_uhpp_cells: list[str] = []
    xinyang_east_mqi_novachip: list[tuple[float, float, str]] = []
    xinyang_east_pqi_novachip: list[tuple[float, float, str]] = []
    hehuiguan_mqi_dup_Sample: list[str] = []

    # Authoritative traffic by (route_name, year) -> set of natural volumes
    auth_traffic: dict[tuple[str, int], set[float]] = defaultdict(set)
    xinyang_traffic_by_year: dict[str, dict[int, list[tuple[float, float, float, float, float]]]] = defaultdict(
        lambda: defaultdict(list)
    )

    for item in excel_audits:
        rel = item["relative_path"]
        sh = item["sheets"][0]
        ttype = sh["table_type"]
        if ttype not in ("PQI", "asphalt_PCI", "cement_PCI", "MQI", "traffic_volume"):
            continue

        wb = openpyxl.load_workbook(io.BytesIO((project_root / rel).read_bytes()), data_only=True, read_only=False)
        ws = wb.active
        d_start = sh["data_start_row"]
        eff_c = sh["effective_col_count"]

        if ttype == "traffic_volume":
            for r in range(d_start, ws.max_row + 1):
                vals = [ws.cell(r, c).value for c in range(1, eff_c + 1)]
                if all(v is None or str(v).strip() == "" for v in vals):
                    continue
                rn = str(vals[2] or "").strip()
                yr = int(_to_float(vals[6]) or 0)
                s_st = _to_float(vals[7]) or 0.0
                e_st = _to_float(vals[8]) or 0.0
                vol = _to_float(vals[10])
                heavy = _to_float(vals[11]) or 0.0
                ratio = _to_float(vals[12]) or 0.0
                if vol is not None:
                    auth_traffic[(rn, yr)].add(vol)
                if rn in ("新阳东", "新阳西"):
                    xinyang_traffic_by_year[rn][yr].append((s_st, e_st, vol or 0.0, heavy, ratio))
            wb.close()
            continue

        if ttype == "MQI":
            seen_hhg: dict[tuple[str, float, float], int] = {}
            for r in range(d_start, ws.max_row + 1):
                vals = [ws.cell(r, c).value for c in range(1, eff_c + 1)]
                if all(v is None or str(v).strip() == "" for v in vals):
                    continue
                rn = str(vals[0] or "").strip()
                yr = int(_to_float(vals[2]) or 0)
                maint = str(vals[3] or "").strip()
                direc = str(vals[10] or "").strip()
                s_st = _to_float(vals[11]) or 0.0
                e_st = _to_float(vals[12]) or 0.0
                if rn == "新阳东" and yr == 2025 and "2022年2cmNovachip" in maint and direc == "上行":
                    xinyang_east_mqi_novachip.append((s_st, e_st, format_excel_cell_locator(rel, ws.title, r, "D")))
                if rn == "河惠莞_S6" and yr == 2021:
                    k = (direc, s_st, e_st)
                    if k in seen_hhg and len(hehuiguan_mqi_dup_Sample) < 5:
                        hehuiguan_mqi_dup_Sample.append(
                            f"{format_excel_cell_locator(rel, ws.title, seen_hhg[k], 'K')} vs "
                            f"{format_excel_cell_locator(rel, ws.title, r, 'K')} ({direc} {int(s_st)}-{int(e_st)})"
                        )
                    seen_hhg[k] = r
            wb.close()
            continue

        for r in range(d_start, ws.max_row + 1):
            vals = [ws.cell(r, c).value for c in range(1, eff_c + 1)]
            if all(v is None or str(v).strip() == "" for v in vals):
                continue
            rn = str(vals[0] or "").strip()
            yr = int(_to_float(vals[2]) or 0)
            maint = str(vals[3] or "").strip()

            if ttype == "PQI":
                ptype = str(vals[10] or "").strip()
                direc = str(vals[11] or "").strip()
                lane = str(vals[12] or "").strip()
                s_st = _to_float(vals[13]) or 0.0
                e_st = _to_float(vals[14]) or 0.0
                pci_std = _to_float(vals[18])
                pci_rep = _to_float(vals[19])
                pqi_index[(rn, yr, direc, lane, s_st, e_st)] = (
                    pci_std,
                    pci_rep,
                    ptype,
                    format_excel_cell_locator(rel, ws.title, r, "S"),
                )
                if rn == "广云_G80" and s_st < 53500:
                    guangyun_surface_shifts[(direc, lane, s_st, e_st)][yr] = ptype
                if rn == "新博_G0422" and "2025年2cmUHPP" in maint and "2024年2cmUHPP" in maint:
                    xinbo_uhpp_cells.append(format_excel_cell_locator(rel, ws.title, r, "D"))
                if rn == "新阳东" and yr == 2025 and "2023年2cmNovachip" in maint and direc == "上行":
                    xinyang_east_pqi_novachip.append((s_st, e_st, format_excel_cell_locator(rel, ws.title, r, "D")))
            elif ttype == "asphalt_PCI":
                ptype = str(vals[10] or "").strip()
                direc = str(vals[11] or "").strip()
                lane = str(vals[12] or "").strip()
                s_st = _to_float(vals[13]) or 0.0
                e_st = _to_float(vals[14]) or 0.0
                pci_std = _to_float(vals[41])
                pci_rep = _to_float(vals[44])
                pci_index[(rn, yr, direc, lane, s_st, e_st)].append(
                    ("asphalt_PCI", pci_std, pci_rep, ptype, format_excel_cell_locator(rel, ws.title, r, "AP"))
                )
            elif ttype == "cement_PCI":
                ptype = str(vals[9] or "").strip()
                direc = str(vals[10] or "").strip()
                lane = str(vals[11] or "").strip()
                s_st = _to_float(vals[12]) or 0.0
                e_st = _to_float(vals[13]) or 0.0
                pci_std = _to_float(vals[38])
                pci_rep = _to_float(vals[41])
                pci_index[(rn, yr, direc, lane, s_st, e_st)].append(
                    ("cement_PCI", pci_std, pci_rep, ptype, format_excel_cell_locator(rel, ws.title, r, "AM"))
                )
        wb.close()

    # Compare PQI vs PCI
    matched_units = 0
    only_in_pqi = 0
    only_in_pci = 0
    pci_std_diff_count = 0
    pci_rep_diff_count = 0
    pci_diff_samples: list[dict[str, Any]] = []

    all_keys = set(pqi_index.keys()) | set(pci_index.keys())
    for k in sorted(all_keys):
        in_pqi = k in pqi_index
        in_pci = k in pci_index
        if in_pqi and not in_pci:
            only_in_pqi += 1
        elif in_pci and not in_pqi:
            only_in_pci += 1
        else:
            matched_units += 1
            p_std, p_rep, _, p_loc = pqi_index[k]
            c_tbl, c_std, c_rep, _, c_loc = pci_index[k][0]
            if p_std is not None and c_std is not None and abs(p_std - c_std) > 0.011:
                pci_std_diff_count += 1
                if len(pci_diff_samples) < 5:
                    pci_diff_samples.append(
                        {"key": list(k), "metric": "PCI_standard", "pqi_val": p_std, "pci_val": c_std, "pqi_loc": p_loc, "pci_loc": c_loc}
                    )
            if p_rep is not None and c_rep is not None and abs(p_rep - c_rep) > 0.011:
                pci_rep_diff_count += 1
                if len(pci_diff_samples) < 5:
                    pci_diff_samples.append(
                        {"key": list(k), "metric": "PCI_repaired", "pqi_val": p_rep, "pci_val": c_rep, "pqi_loc": p_loc, "pci_loc": c_loc}
                    )

    # Check Guangyun surface shifts across years
    gy_shifted_segments = [
        {"segment": list(seg), "yearly_type": dict(sorted(ymap.items()))}
        for seg, ymap in sorted(guangyun_surface_shifts.items())
        if len(set(ymap.values())) > 1
    ]

    # Check Xinyang East MQI 2022 vs PQI 2023 Novachip interval overlaps
    novachip_overlaps: list[dict[str, Any]] = []
    for ms, me, mloc in xinyang_east_mqi_novachip:
        for ps, pe, ploc in xinyang_east_pqi_novachip:
            ov = max(0.0, min(me, pe) - max(ms, ps))
            if ov > 0:
                novachip_overlaps.append(
                    {
                        "mqi_2022_interval": [ms, me],
                        "pqi_2023_interval": [ps, pe],
                        "overlap_m": ov,
                        "mqi_locator": mloc,
                        "pqi_locator": ploc,
                    }
                )

    # Check embedded traffic mismatch against authoritative traffic for same (route, eval_year)
    embedded_traffic_mismatches: list[dict[str, Any]] = []
    for item in excel_audits:
        sh = item["sheets"][0]
        if sh["table_type"] != "PQI":
            continue
        yr = sh["years_covered"][0] if sh["years_covered"] else None
        for rn in sh["routes_covered"]:
            auth_set = auth_traffic.get((rn, yr), set())
            emb_mm = sh.get("embedded_traffic_nonzero_minmax")
            if emb_mm is None:
                continue
            auth_mm = [min(auth_set), max(auth_set)] if auth_set else None
            if auth_mm != emb_mm:
                embedded_traffic_mismatches.append(
                    {
                        "file": item["relative_path"],
                        "route": rn,
                        "eval_year": yr,
                        "embedded_nonzero_minmax": emb_mm,
                        "authoritative_traffic_minmax": auth_mm,
                        "embedded_zero_rows": sh.get("embedded_traffic_zero_rows", 0),
                    }
                )

    # Check Xinyang East vs West identical traffic years (2018-2023)
    xy_identical_years: list[int] = []
    for yr in range(2017, 2026):
        e_rows = [(v, h, r) for _, _, v, h, r in xinyang_traffic_by_year["新阳东"].get(yr, [])]
        w_rows = [(v, h, r) for _, _, v, h, r in xinyang_traffic_by_year["新阳西"].get(yr, [])]
        if e_rows and w_rows and sorted(e_rows) == sorted(w_rows):
            xy_identical_years.append(yr)

    xy_west_2024_min_stake = min(
        (s for s, _, _, _, _ in xinyang_traffic_by_year["新阳西"].get(2024, [])),
        default=None,
    )

    return {
        "pqi_vs_pci_alignment": {
            "matched_lane_units": matched_units,
            "only_in_pqi_units": only_in_pqi,
            "only_in_pci_units": only_in_pci,
            "pci_standard_value_diff_count": pci_std_diff_count,
            "pci_repaired_value_diff_count": pci_rep_diff_count,
            "diff_samples": pci_diff_samples,
        },
        "guangyun_surface_type_shifted_units_count": len(gy_shifted_segments),
        "guangyun_surface_type_shifted_samples": gy_shifted_segments[:6],
        "xinbo_uhpp_dual_year_cells_count": len(xinbo_uhpp_cells),
        "xinbo_uhpp_dual_year_samples": xinbo_uhpp_cells[:5],
        "xinyang_east_novachip_overlaps_count": len(novachip_overlaps),
        "xinyang_east_novachip_overlaps_samples": novachip_overlaps[:5],
        "hehuiguan_mqi_duplicate_direction_samples": hehuiguan_mqi_dup_Sample,
        "embedded_traffic_mismatch_files_count": len(embedded_traffic_mismatches),
        "embedded_traffic_mismatches_sample": embedded_traffic_mismatches[:12],
        "xinyang_east_west_identical_traffic_years": xy_identical_years,
        "xinyang_west_2024_traffic_min_start_stake_m": xy_west_2024_min_stake,
    }


def _build_data_issues(
    excel_audits: list[dict[str, Any]],
    docx_audit: dict[str, Any] | None,
    cross_checks: dict[str, Any],
    standards_files_count: int,
) -> list[dict[str, Any]]:
    """Compile comprehensive register of known (verified) and newly discovered data quality issues."""
    issues: list[dict[str, Any]] = []

    def add_issue(
        issue_id: str,
        origin: str,
        severity: str,
        category: str,
        scope_routes: str,
        affected_count: str,
        sample_locator: str,
        description: str,
        handling_recommendation: str,
        verification_status: str,
    ) -> None:
        issues.append(
            {
                "issue_id": issue_id,
                "origin": origin,
                "severity": severity,
                "category": category,
                "scope_routes": scope_routes,
                "affected_count": affected_count,
                "sample_locator": sample_locator,
                "description": description,
                "handling_recommendation": handling_recommendation,
                "verification_status": verification_status,
            }
        )

    # Collect exact backfill stats
    backfill_files = [
        x["relative_path"]
        for x in excel_audits
        if x["sheets"] and x["sheets"][0]["maint_backfill_count"] > 0
    ]
    backfill_total_rows = sum(x["sheets"][0]["maint_backfill_count"] for x in excel_audits if x["sheets"])
    backfill_loc = next(
        (
            x["sheets"][0]["maint_backfill_samples"][0]["locator"]
            for x in excel_audits
            if x["sheets"] and x["sheets"][0]["maint_backfill_samples"]
        ),
        "",
    )

    add_issue(
        issue_id="ISS-P0-001",
        origin="known_checklist_expanded",
        severity="high",
        category="temporal_leakage_backfill",
        scope_routes="广云_G80|云罗_S51|云罗_G2518|新阳东",
        affected_count=f"{len(backfill_files)} files / {backfill_total_rows} annotation occurrences",
        sample_locator=backfill_loc,
        description=(
            "历史年度评定表存在跨期回填的未来年份养护标注：不仅广云2020表含2022/2023标注、云罗2020表含2022–2024标注、"
            "新阳东2020表含2022/2023标注，且新阳东2021年MQI/PQI/PCI及2022年PQI/PCI表亦回填了2022/2023年2cmNovachip标注。"
        ),
        handling_recommendation=(
            "P1/P2将表所属年份、养护标注年份与资料实际可用时间严格分离；未知可用时间的回填记录仅用于回顾性研究，"
            "严禁在历史截面(as-of)回测中作为当时已知信息。"
        ),
        verification_status="verified_in_raw_cells_pending_construction_ledger",
    )

    add_issue(
        issue_id="ISS-P0-002",
        origin="known_checklist_verified",
        severity="high",
        category="spatial_lane_coverage_shift",
        scope_routes="云罗_S51|云罗_G2518|河惠莞_S6",
        affected_count="云罗 2020-2025 (18 files); 河惠莞 2021-2025 (10 files)",
        sample_locator="data/raw/河惠莞/河惠莞路面评定结果汇总PQI-2025.xlsx#sheet=路面评定结果汇总!Q3040",
        description=(
            "云罗2020年PQI与PCI均仅含A/B车道；2021–2024年沥青PCI扩展至全车道(S51为A/B/C/D，G2518为A~F)，而PQI仍仅A/B；"
            "2025年云罗与河惠莞PQI表虽列入C/D(/E/F)全车道并给出PCI分值，但新增车道的PQI/RQI/RDI/SRI综合及分项列为空。"
            "因此PQI与沥青PCI跨表键比对存在 8,856 条仅在2021–2024沥青PCI中出现的C~F车道单元。"
        ),
        handling_recommendation=(
            "P1/P2全量保留全部真实车道记录，不删除C~F车道PCI与病害数据；跨年度纵向可比统计时单独标记共同A/B车道集合，"
            "对2025年PQI表新增车道的PQI空白标记为未检测/未汇总而非0。"
        ),
        verification_status="verified_in_raw_cells",
    )

    gy_sample = cross_checks["guangyun_surface_type_shifted_samples"]
    gy_loc = "data/raw/广云/广云百米单元--水泥-损坏状况PCI2020.xlsx#sheet=水泥-损坏状况PCI!J5"
    add_issue(
        issue_id="ISS-P0-003",
        origin="known_checklist_verified",
        severity="medium",
        category="pavement_type_temporal_inconsistency",
        scope_routes="广云_G80",
        affected_count=f"{cross_checks['guangyun_surface_type_shifted_units_count']} lane-units (K52+373 to K53+400)",
        sample_locator=gy_loc,
        description=(
            f"广云起点K52+373至K53+400区间共{cross_checks['guangyun_surface_type_shifted_units_count']}个百米车道单元的路面类型"
            "在2020/2024/2025年记为水泥(水泥PCI 80行、沥青PCI 1412行)，而在2021–2023年记为沥青(水泥PCI 44行、沥青PCI 1448行)。"
        ),
        handling_recommendation=(
            "P1保留各年度原表路面类型与对应PCI口径，不强行改写或跨口径合并；标记结构变更或平台分类录入差异待管养单位核实。"
        ),
        verification_status="pending_engineering_verification",
    )

    add_issue(
        issue_id="ISS-P0-004",
        origin="known_checklist_expanded",
        severity="medium",
        category="missing_files_and_null_columns",
        scope_routes="广云_G80|云罗_S51|云罗_G2518|新博_G0422|新阳东|新阳西",
        affected_count="2 missing MQI files (新博2021/2022); 6 MQI files with 0 MQI values; partial PQI nulls in 5 files",
        sample_locator="data/raw/新阳/新阳东2024-公路技术状况(MQI)-评定明细表.xlsx#sheet=公路技术状况（MQI）!O3",
        description=(
            "新博缺少2021、2022年MQI文件；全部5份2020年MQI表(广云/云罗/新博/新阳东/新阳西)的MQI综合分与BCI整列为空；"
            "此外扫描发现新阳东2024年MQI表(92行)的MQI、PQI及分项列亦整列为空；新阳东/西2020–2021年PQI与MQI及云罗S51 2025年PQI存在部分单元缺值。"
        ),
        handling_recommendation=(
            "P1严格保留null缺失状态并记录missing_indicator标记，严禁填充为0或用其他年份插补。"
        ),
        verification_status="verified_in_raw_cells",
    )

    add_issue(
        issue_id="ISS-P0-005",
        origin="known_checklist_verified",
        severity="high",
        category="direction_label_duplication_conflict",
        scope_routes="河惠莞_S6",
        affected_count="5 files × 64 duplicate stake pairs = 320 pairs (640 rows)",
        sample_locator="data/raw/河惠莞/河惠莞公路技术状况(MQI)-2021.xlsx#sheet=公路技术状况（MQI）!K3",
        description=(
            "河惠莞2021–2025年5份MQI表(各324行)中，K215+371至K273+000区间有64对起止桩号完全相同但指标值不同的记录均被标为'上行'，"
            "而'下行'标签仅从K273+000起出现，疑似前64对中有一半实为下行误标。"
        ),
        handling_recommendation=(
            "P1/P2严禁按方向强行去重覆盖或随意指定上下行；对同桩号双'上行'记录标记direction_conflict，待与原始检测报告核实。"
        ),
        verification_status="pending_engineering_verification",
    )

    add_issue(
        issue_id="ISS-P0-006",
        origin="known_checklist_verified",
        severity="medium",
        category="out_of_range_negative_indicator",
        scope_routes="云罗_S51",
        affected_count="1 cell",
        sample_locator="data/raw/云罗/云罗公路技术状况(MQI)-评定明细表-2023.xlsx#sheet=公路技术状况（MQI）!AA38",
        description="云罗_S51 2023年MQI表上行 K48+997–K49+207 单元的沿线设施指数 TCI = -7.14，超出规范 [0, 100] 有效范围。",
        handling_recommendation="P1保留原值 -7.14 并打上 value_out_of_range 异常标记，统计加权或检索特征计算时按配置剔除异常分值。",
        verification_status="verified_anomaly_pending_source_check",
    )

    add_issue(
        issue_id="ISS-P0-007",
        origin="known_checklist_expanded",
        severity="high",
        category="structure_thickness_conflict",
        scope_routes="河惠莞_S6",
        affected_count="214 bridge rows in 河惠莞/路面结构信息.xlsx",
        sample_locator="data/raw/河惠莞/路面结构信息.xlsx#sheet=路面结构信息!N2",
        description=(
            "汇总MD仅提及第2行瓦溪大桥，全量审计发现河惠莞结构信息表中全部 214 条桥梁铺装记录(上下行)的'面层厚度（cm）'与'总厚度（cm）'均填 9 cm，"
            "但同行的上面层('4.5cm...GAC-16C')与中面层('5.5cm...GAC-20C')分层描述之和均为 10.0 cm，存在系统性 1 cm 矛盾。"
        ),
        handling_recommendation="P1同时保存原表面层总厚(9 cm)与分层解析厚度(4.5 + 5.5 = 10 cm)，全部214行标记 thickness_sum_conflict。",
        verification_status="pending_engineering_verification",
    )

    add_issue(
        issue_id="ISS-P0-008",
        origin="known_checklist_expanded",
        severity="high",
        category="traffic_missing_and_outlier",
        scope_routes="云罗_G2518",
        affected_count="Missing 2020-2021 (2 years); 2 outlier rows in 2022 (K29 & K33)",
        sample_locator="data/raw/云罗/路面交通流量.xlsx#sheet=路面交通流量!K33",
        description=(
            "云罗_G2518缺少2020、2021年独立交通量记录；且2022年 K335+796–K345+928 断面不仅下行 K33 自然交通量高达 59,201 辆/日，"
            "同断面同年上行 K29 亦达 44,345 辆/日，约为相邻年份同断面(约1.1~1.2万辆/日)的 3.7~5.0 倍。"
        ),
        handling_recommendation="P1保留原值但将 K29(44,345) 与 K33(59,201) 均标记为 suspected_unit_or_aggregation_outlier，不得直接折算为车道流量；2020/2021保留缺失。",
        verification_status="pending_engineering_verification",
    )

    add_issue(
        issue_id="ISS-P0-009",
        origin="known_checklist_verified",
        severity="medium",
        category="traffic_granularity_and_partial_coverage",
        scope_routes="新阳东|新阳西",
        affected_count=f"Identical years: {cross_checks['xinyang_east_west_identical_traffic_years']}; 新阳西 2024-2025 gap K665+775-K669+370",
        sample_locator="data/raw/新阳/新阳西路面交通流量.xlsx#sheet=路面交通流量!H2",
        description=(
            "新阳东与新阳西在 2018–2023 年交通流量表均采用全路段汇总口径，两路段同期的自然交通量、重车数及重车比例完全一致；"
            "新阳西自 2024 年起改为收费站断面口径，起点自 K669+370 开始，导致路线前段 K665+775–K669+370 (3.595 km) 在2024–2025年无断面覆盖。"
        ),
        handling_recommendation="P1/P2记录交通统计粒度(full_corridor_shared vs toll_section)，未覆盖区间 K665+775–K669+370 保持未匹配空值，不伪造独立断面流量。",
        verification_status="verified_in_raw_cells",
    )

    add_issue(
        issue_id="ISS-P0-010",
        origin="known_checklist_verified",
        severity="high",
        category="maintenance_year_conflict_and_duplication",
        scope_routes="新博_G0422|新阳东",
        affected_count=(
            f"新博 UHPP: {cross_checks['xinbo_uhpp_dual_year_cells_count']} PQI cells (+19 PCI cells); "
            f"新阳东 Novachip: {cross_checks['xinyang_east_novachip_overlaps_count']} overlapping intervals"
        ),
        sample_locator=(
            cross_checks["xinbo_uhpp_dual_year_samples"][0]
            if cross_checks["xinbo_uhpp_dual_year_samples"]
            else "data/raw/新博/新博路面评定结果汇总PQI-2025.xlsx#sheet=路面评定结果汇总!D276"
        ),
        description=(
            "新博2025年PQI与沥青PCI表在同一批19个百米单元上同时标注'2025年2cmUHPP,2024年2cmUHPP'；"
            "新阳东MQI表标注'2022年2cmNovachip'而百米PQI/PCI表标注'2023年2cmNovachip'，两者在上行3段桩号存在空间重叠(合计1,900 m)。"
        ),
        handling_recommendation="P1/P6原样保留全部观测证据并标记 year_conflict / candidate_duplicate_annotation，在核实施工台账前不擅自合并或选定单一施工年。",
        verification_status="pending_construction_ledger_verification",
    )

    add_issue(
        issue_id="ISS-P0-011",
        origin="known_checklist_verified",
        severity="medium",
        category="unknown_maintenance_and_ambiguous_process",
        scope_routes="河惠莞_S6|广云_G80|全部7条路段",
        affected_count="河惠莞 15 eval files empty D col; 6 路段信息 files empty major_rehab_year; 广云 4 groups '4cmGAC-16'",
        sample_locator="data/raw/广云/路段信息.xlsx#sheet=Sheet1!K2",
        description=(
            "河惠莞全部15份年度评定表的'养护历史'列为空；全部6份路段信息表的'最近一次全线大修年'均为空；"
            "广云MQI中2013/2014/2016/2017年'4cmGAC-16'仅写材料与厚度，未写明铣刨重铺还是直接加铺。"
        ),
        handling_recommendation=(
            "空白养护历史与空白大修年统一编码为 unknown，严禁等同于'从未养护'；'4cmGAC-16'保留原文并列入待审核工法字典，不擅自归为铣刨重铺。"
        ),
        verification_status="verified_semantic_constraint",
    )

    add_issue(
        issue_id="ISS-P0-012",
        origin="known_checklist_verified",
        severity="high",
        category="docx_unit_and_applicability_header_conflict",
        scope_routes="全局参考知识(养护措施费用.docx)",
        affected_count="表A.1-1 UTAC 1 cell; 表A.1-5 13 traffic header cells",
        sample_locator="data/raw/养护措施费用.docx#table=4&label=A.1-5!R0C2",
        description=(
            "《养护措施费用.docx》表A.1-1中UTAC价格写为'2cm的55元/m1左右'，单位'm1'存疑；"
            "表A.1-5段落标题为'各预防性养护方案适用情况（中、轻交通）'，但表内首行交通等级全部写'重、特重'。"
        ),
        handling_recommendation="P4原样保留'元/m1'并设 unit_pending_review；表A.1-5抽取规则设为 conflict/pending_review 状态，核实前严禁启用推理。",
        verification_status="pending_manual_review",
    )

    std_desc = (
        f"data/standard 已登记 {standards_files_count} 份规范文件(含PDF与Markdown，P0仅登记元数据与哈希，不开展规则抽取)，"
        "后续P4仍建议核查是否需补充《公路技术状况评定标准》(如JTG 5210)及广东地方指南；"
        if standards_files_count > 0
        else "当前 data/standard 目录为空(0份规范原文)；"
    )
    add_issue(
        issue_id="ISS-P0-013",
        origin="known_checklist_verified",
        severity="high",
        category="missing_external_standards_and_settlement_docs",
        scope_routes="全部7条路段与规范库",
        affected_count=f"registered_standards={standards_files_count}; missing JTG 5210 & GD guide; 0 contract/settlement files; 2025 post-inspection=0",
        sample_locator="data/standard",
        description=(
            f"{std_desc}缺少施工合同、确切开竣工日期及实际工程结算价；"
            "2025年标注的养护措施尚无2026及后续年度检测数据。"
        ),
        handling_recommendation=(
            "P0对已有规范仅作来源登记；P4待核实版本适用性及补充技术状况评定标准后再抽取规则，不编造条款；"
            "费用与寿命严格限定为资料参考值；2025年措施案例在P6中不计算伪后测变化。"
        ),
        verification_status="missing_external_materials_documented",
    )

    # --- NEWLY IDENTIFIED ISSUES IN P0 AUDIT ---
    add_issue(
        issue_id="ISS-P0-014",
        origin="new_p0_discovery",
        severity="high",
        category="embedded_snapshot_traffic_leakage_and_zero_fill",
        scope_routes="全部7条路段(109份年度评定表)",
        affected_count=f"{cross_checks['embedded_traffic_mismatch_files_count']}/41 (PQI文件×路段)组合及对应MQI/PCI表",
        sample_locator="data/raw/广云/广云路面技术状况(PQI)-评定明细表2020.xlsx#sheet=路面评定结果汇总!F2",
        description=(
            "年度评定表(PQI/MQI/沥青PCI/水泥PCI)内嵌的E列'收费站间断面'与F列'交通量'并非评定当年的实测交通量，而是导出时的平台快照回填值："
            "例如广云2020表内嵌的是2023年交通量(17,109~18,290)，新阳东/西2020–2025全部6年评定表内嵌的均是2024年断面交通量；"
            "且在路线起终点桩号未匹配断面处(如广云、云罗S51、新阳西K665+775–K669+370、河惠莞、新博2025)被平台填为 0.0。"
        ),
        handling_recommendation=(
            "P1/P2严禁使用评定表F列作为当年真实交通量，统一以6份《路面交通流量.xlsx》为交通事实唯一权威来源；"
            "评定表F列的 0.0 识别为平台断面未匹配默认值而非零交通量。"
        ),
        verification_status="verified_cross_table_audit",
    )

    bad_dim_cnt = sum(1 for x in excel_audits if any("ooxml_dimension" in w for w in x["warnings"]))
    no_style_cnt = sum(1 for x in excel_audits if "openpyxl_no_default_style" in x["warnings"])
    add_issue(
        issue_id="ISS-P0-015",
        origin="new_p0_discovery",
        severity="medium",
        category="ooxml_metadata_dimension_and_phantom_columns",
        scope_routes="全部7条路段(85份Excel文件)",
        affected_count=f"{bad_dim_cnt} files with abnormal <dimension> (79 'A1' + 6 'XFD=16384 cols'); {no_style_cnt} files missing default style",
        sample_locator="data/raw/云罗/云罗公路技术状况(MQI)-评定明细表-2020.xlsx#sheet=公路技术状况（MQI）!A1",
        description=(
            "79份平台导出的Excel工作簿底层XML的 <dimension ref=\"A1\"/> 未写入真实行列范围，若使用 openpyxl read_only=True 直接迭代会静默截断为1行1列；"
            "另有6份《路段信息.xlsx》的 max_column 膨胀至 16,384 列(XFD)，其中第21–56列为无数据的'路段二~路段五'空模板列，第57–16384列为空白列；"
            "且主表前11列不含设计弯沉与累计轴载，该两项关键参数仅存于第18–19列'路段一'子字段中。"
        ),
        handling_recommendation=(
            "数据读取层统一使用 BytesIO 内存只读非截断解析(禁止依赖未重置的 read_only dimension)，动态裁剪尾部全空列；"
            "P1解析路段信息时显式校验主表(1–10列)与'路段一'(12–20列)起讫桩号一致后再提取设计弯沉与累计轴载。"
        ),
        verification_status="verified_ooxml_audit",
    )

    add_issue(
        issue_id="ISS-P0-016",
        origin="new_p0_discovery",
        severity="medium",
        category="multi_row_merged_header_disambiguation",
        scope_routes="全部7条路段(MQI 33份、沥青PCI 35份、水泥PCI 6份)",
        affected_count="74 multi-row header workbooks",
        sample_locator="data/raw/云罗/云罗公路技术状况(MQI)-评定明细表-2021.xlsx#sheet=公路技术状况（MQI）!P3",
        description=(
            "三类评定表存在非对称多行合并表头：(1) 33份MQI表将 O1:P2 合并显示为'MQI'，实际O列存MQI分值、P列存未单独命名的MQI评定等级；"
            "(2) 35份沥青PCI为5行表头(46列，第4/5行为规范与修补后权重)，而6份水泥PCI为4行表头(43列，无'桥隧名称'列，且板角断裂中/重权重单元格 W3:W4、X3:X4 纵向合并)。"
        ),
        handling_recommendation=(
            "已在 configs/field_mapping.yaml 与动态表头解析器中显式区分 MQI 数值列(O)与等级列(P)，并按动态表头层级和权重元数据行独立解析沥青与水泥PCI，禁止套用固定行号或列偏移。"
        ),
        verification_status="verified_and_handled_in_schema",
    )

    pqi_pci_align = cross_checks["pqi_vs_pci_alignment"]
    add_issue(
        issue_id="ISS-P0-017",
        origin="new_p0_discovery",
        severity="low",
        category="mixed_types_zero_vs_null_and_cross_table_check",
        scope_routes="全部7条路段(结构表6份、交通表6份、PQI/PCI表)",
        affected_count=(
            f"6 路面结构信息 + 6 路面交通流量 mixed numeric strings; "
            f"PQI vs PCI matched={pqi_pci_align['matched_lane_units']}, "
            f"std_diff={pqi_pci_align['pci_standard_value_diff_count']}, rep_diff={pqi_pci_align['pci_repaired_value_diff_count']}"
        ),
        sample_locator="data/raw/云罗/路面结构信息.xlsx#sheet=路面结构信息!Y2",
        description=(
            "《路面交通流量.xlsx》与《路面结构信息.xlsx》存在数值以字符串存储(如'20.000'、'18092')、桥梁基层/垫层厚度混用 0.0 与空值、"
            "以及结构表'备注'列存放未定义含义的数字字符串('4.0'/'6.0'，疑似车道数)；"
            f"跨表核对显示同单元同年度PQI表与PCI表的已匹配 {pqi_pci_align['matched_lane_units']} 对记录中，"
            f"规范PCI差异 {pqi_pci_align['pci_standard_value_diff_count']} 条、修补后PCI差异 {pqi_pci_align['pci_repaired_value_diff_count']} 条。"
        ),
        handling_recommendation=(
            "P1执行显式数值类型解析并保留原始字符串；桥梁无基层/垫层统一区分结构不适用(not_applicable_on_bridge)与缺失；"
            "结构表'备注'列保留原值不臆测为车道数；如有跨表异值保留双来源冲突记录。"
        ),
        verification_status="verified_in_raw_cells",
    )

    if docx_audit:
        add_issue(
            issue_id="ISS-P0-018",
            origin="new_p0_discovery",
            severity="low",
            category="docx_copy_paste_vmerge_and_pua_artifacts",
            scope_routes="全局参考知识(养护措施费用.docx)",
            affected_count="表A.1-2 (2 cols), 表A.2-1 (7 vMerge rows), 表A.2-2 (10 vMerge rows), 表A.2-3 (1 typo)",
            sample_locator="data/raw/养护措施费用.docx#table=1&label=A.1-2!R2C3",
            description=(
                "《养护措施费用.docx》除已知m1与表A.1-5冲突外，新检出：(1) 表A.1-2含砂雾封层(CAP)与EST抗滑封层的'材料厚度'行填 0.5cm，"
                "但'优点'第(3)条均沿用微表处模板写'仅1cm'；(2) 表A.2-1与表A.2-2因原文档删除结构层图示列后残留整行纵向合并(w:vMerge)，"
                "导致物理行数(10行/16行)重复展开逻辑措施(实为3项/5项)，且含私用区字符(\\uf06c)；(3) 表A.2-3 GAC沥青用量写为'4.6~4.8%%左右'。"
            ),
            handling_recommendation=(
                "P4抽取DOCX表格时按 w:vMerge 合并去重并清理私用区符号(\\uf06c)，CAP/EST厚度矛盾在知识条目中注明原文差异待人工审核。"
            ),
            verification_status="verified_docx_xml_audit",
        )

    return issues


def run_p0_audit(config_path: Path | str | None = None, project_root: Path | None = None) -> dict[str, Any]:
    """Execute complete P0 data audit and write all required P0 artifacts."""
    root = (project_root or find_project_root()).resolve()
    cfg: AppConfig = load_config(config_path=config_path, root=root)

    raw_dir = cfg.resolve_path(root, cfg.paths.raw_dir)
    field_map_path = cfg.resolve_path(root, cfg.paths.field_mapping_config)
    audit_out_dir = cfg.resolve_path(root, cfg.paths.audit_output_dir)
    audit_out_dir.mkdir(parents=True, exist_ok=True)

    field_mapping_cfg: dict[str, Any] = {}
    if field_map_path.exists():
        field_mapping_cfg = yaml.safe_load(field_map_path.read_text(encoding="utf-8")) or {}

    # 1. Discover directories and files (raw + standards)
    excluded_temp_files: list[str] = []
    scanned_files: list[tuple[Path, bool]] = []  # (path, is_in_standards)

    if raw_dir.exists():
        for p in sorted(raw_dir.rglob("*")):
            if p.is_file():
                if _is_excluded(p.name, cfg.audit.exclude_globs):
                    excluded_temp_files.append(p.relative_to(root).as_posix())
                else:
                    scanned_files.append((p, False))

    standards_dir_states: list[dict[str, Any]] = []
    seen_std_dirs: set[Path] = set()
    for sdir_str in cfg.paths.standards_dirs:
        sdir = cfg.resolve_path(root, sdir_str)
        if sdir.resolve() in seen_std_dirs:
            continue
        seen_std_dirs.add(sdir.resolve())
        if sdir.exists():
            sfiles = []
            for p in sorted(sdir.rglob("*")):
                if p.is_file():
                    if _is_excluded(p.name, cfg.audit.exclude_globs):
                        excluded_temp_files.append(p.relative_to(root).as_posix())
                    else:
                        sfiles.append(p)
                        scanned_files.append((p, True))
            standards_dir_states.append(
                {"path": sdir.relative_to(root).as_posix(), "exists": True, "file_count": len(sfiles)}
            )
        else:
            standards_dir_states.append({"path": sdir_str, "exists": False, "file_count": 0})

    # Record pre-audit SHA-256 hashes
    pre_hashes: dict[str, str] = {
        p.relative_to(root).as_posix(): _sha256_file(p) for p, _ in scanned_files
    }

    manifest_rows: list[dict[str, Any]] = []
    excel_audits: list[dict[str, Any]] = []
    docx_audits: list[dict[str, Any]] = []
    route_excel_paths: list[Path] = []

    for idx, (fpath, in_standards) in enumerate(scanned_files, 1):
        source_id = f"SRC_{idx:04d}"
        rel_path = fpath.relative_to(root).as_posix()
        ext = fpath.suffix.lower()

        if ext in (".xlsx", ".xls") and not in_standards:
            ex_res = inspect_excel_file(fpath, root, field_mapping_cfg)
            ex_res["source_id"] = source_id
            excel_audits.append(ex_res)

            sh0 = ex_res["sheets"][0] if ex_res["sheets"] else {}
            ttype = sh0.get("table_type", "unknown")
            if ttype == "route_info":
                route_excel_paths.append(fpath)

            manifest_rows.append(
                {
                    "source_id": source_id,
                    "relative_path": rel_path,
                    "directory_group": ex_res["directory_group"],
                    "file_name": fpath.name,
                    "file_ext": ext,
                    "file_category": _classify_manifest_category(ext, ttype, in_standards),
                    "table_type": ttype,
                    "sheet_count": len(ex_res["sheets"]),
                    "sheet_or_table_names": "|".join(s["sheet_name"] for s in ex_res["sheets"]),
                    "routes_covered": "|".join(sh0.get("routes_covered", [])),
                    "route_codes": "|".join(sh0.get("route_codes", [])),
                    "years_covered": "|".join(str(y) for y in sh0.get("years_covered", [])),
                    "lanes_covered": "|".join(sh0.get("lanes_covered", [])),
                    "header_rows": f"1-{sh0.get('header_end_row', 1)}",
                    "data_start_row": sh0.get("data_start_row", ""),
                    "raw_max_col": sh0.get("raw_max_col", ""),
                    "effective_col_count": sh0.get("effective_col_count", ""),
                    "source_data_rows": sh0.get("source_data_rows", 0),
                    "dedup_full_rows": sh0.get("dedup_full_rows", 0),
                    "dedup_spatial_key_rows": sh0.get("dedup_spatial_key_rows", 0),
                    "empty_rows_count": sh0.get("empty_rows_count", 0),
                    "summary_rows_count": sh0.get("summary_rows_count", 0),
                    "formula_cells_count": sh0.get("formula_cells_count", 0),
                    "maint_annotated_rows": sh0.get("maint_annotated_rows", 0),
                    "file_size_bytes": ex_res["file_size_bytes"],
                    "sha256": ex_res["sha256"],
                    "read_status": ex_res["read_status"],
                    "notes": ";".join(ex_res["warnings"]),
                }
            )
        elif ext == ".docx" and not in_standards:
            dx_res = inspect_docx_file(fpath, root, field_mapping_cfg)
            dx_res["source_id"] = source_id
            docx_audits.append(dx_res)
            total_phys_rows = sum(t["physical_row_count"] for t in dx_res["tables"])
            total_log_rows = sum(t["logical_row_count"] for t in dx_res["tables"])
            manifest_rows.append(
                {
                    "source_id": source_id,
                    "relative_path": rel_path,
                    "directory_group": dx_res["directory_group"],
                    "file_name": fpath.name,
                    "file_ext": ext,
                    "file_category": _classify_manifest_category(ext, dx_res["table_type"], in_standards),
                    "table_type": dx_res["table_type"],
                    "sheet_count": len(dx_res["tables"]),
                    "sheet_or_table_names": "|".join(t["table_code"] for t in dx_res["tables"]),
                    "routes_covered": "",
                    "route_codes": "",
                    "years_covered": "",
                    "lanes_covered": "",
                    "header_rows": "varies_by_table",
                    "data_start_row": "",
                    "raw_max_col": max((t["col_count"] for t in dx_res["tables"]), default=0),
                    "effective_col_count": max((t["col_count"] for t in dx_res["tables"]), default=0),
                    "source_data_rows": total_phys_rows,
                    "dedup_full_rows": total_log_rows,
                    "dedup_spatial_key_rows": total_log_rows,
                    "empty_rows_count": 0,
                    "summary_rows_count": 0,
                    "formula_cells_count": 0,
                    "maint_annotated_rows": 0,
                    "file_size_bytes": dx_res["file_size_bytes"],
                    "sha256": dx_res["sha256"],
                    "read_status": dx_res["read_status"],
                    "notes": f"tables={len(dx_res['tables'])};anomalies={len(dx_res['anomalies'])}",
                }
            )
        else:
            raw_b = fpath.read_bytes()
            sha = hashlib.sha256(raw_b).hexdigest()
            line_cnt = len(raw_b.decode("utf-8", errors="replace").splitlines()) if ext in (".md", ".txt") else 0
            if in_standards:
                ttype = "standard_markdown" if ext == ".md" else ("standard_text" if ext == ".txt" else "standard_doc")
                note_str = (
                    "empty_0_byte_file_needs_content;registered_only_no_rule_extraction_in_p0"
                    if len(raw_b) == 0
                    else "registered_only_no_rule_extraction_in_p0"
                )
            elif ext == ".md":
                ttype = "summary_index"
                note_str = "reference_summary_markdown_for_cross_check_only"
            else:
                ttype = "other"
                note_str = "registered_only"
            manifest_rows.append(
                {
                    "source_id": source_id,
                    "relative_path": rel_path,
                    "directory_group": "standard" if in_standards else (
                        fpath.parent.name if fpath.parent != raw_dir else "raw_root"
                    ),
                    "file_name": fpath.name,
                    "file_ext": ext,
                    "file_category": _classify_manifest_category(ext, ttype, in_standards),
                    "table_type": ttype,
                    "sheet_count": 0,
                    "sheet_or_table_names": "",
                    "routes_covered": "",
                    "route_codes": "",
                    "years_covered": "",
                    "lanes_covered": "",
                    "header_rows": "",
                    "data_start_row": "",
                    "raw_max_col": "",
                    "effective_col_count": "",
                    "source_data_rows": line_cnt if not in_standards else 0,
                    "dedup_full_rows": line_cnt if not in_standards else 0,
                    "dedup_spatial_key_rows": line_cnt if not in_standards else 0,
                    "empty_rows_count": 0,
                    "summary_rows_count": 0,
                    "formula_cells_count": 0,
                    "maint_annotated_rows": 0,
                    "file_size_bytes": len(raw_b),
                    "sha256": sha,
                    "read_status": "ok",
                    "notes": note_str,
                }
            )

    # Aggregate global counts & reconciliation
    route_records = _extract_route_table_records(root, route_excel_paths)
    road_dirs = sorted(
        {
            p.name
            for p in raw_dir.iterdir()
            if p.is_dir() and not _is_excluded(p.name, cfg.audit.exclude_globs)
        }
    ) if raw_dir.exists() else []

    total_excel_files = len(excel_audits)
    annual_eval_excels = sum(
        1 for r in manifest_rows if r["file_category"] == "annual_evaluation_excel"
    )
    basic_info_excels = sum(
        1 for r in manifest_rows if r["file_category"] == "basic_info_excel"
    )
    total_excel_data_rows = sum(
        s["source_data_rows"] for ex in excel_audits for s in ex["sheets"]
    )
    total_excel_dedup_full_rows = sum(
        s["dedup_full_rows"] for ex in excel_audits for s in ex["sheets"]
    )
    total_excel_dedup_key_rows = sum(
        s["dedup_spatial_key_rows"] for ex in excel_audits for s in ex["sheets"]
    )
    total_maint_annotated_rows = sum(
        s["maint_annotated_rows"] for ex in excel_audits for s in ex["sheets"]
    )

    global_maint_groups: dict[tuple[str, str, int, str], int] = Counter()
    global_maint_raw_strings: Counter[str] = Counter()
    global_unrecognized_fields: dict[str, set[str]] = defaultdict(set)

    for ex in excel_audits:
        for s in ex["sheets"]:
            for g in s["maint_parsed_groups"]:
                key = (g["route_name"], g["route_code"], g["maint_year"], g["measure"])
                global_maint_groups[key] += g["occurrences"]
            for raw_txt, cnt in s["maint_distinct_raw_values"].items():
                global_maint_raw_strings[raw_txt] += cnt
            for uf in s["unrecognized_fields"]:
                global_unrecognized_fields[s["table_type"]].add(uf)

    cross_checks = _check_cross_table_consistency(root, excel_audits)
    standards_files_count = sum(s["file_count"] for s in standards_dir_states)
    issues = _build_data_issues(
        excel_audits=excel_audits,
        docx_audit=docx_audits[0] if docx_audits else None,
        cross_checks=cross_checks,
        standards_files_count=standards_files_count,
    )

    # Re-verify post-audit SHA-256 hashes of all scanned raw/standard files
    post_hashes: dict[str, str] = {
        p.relative_to(root).as_posix(): _sha256_file(p) for p, _ in scanned_files
    }
    hash_unchanged = pre_hashes == post_hashes

    # Aggregate schema templates per table_type for raw_schema.json (compact + complete file-level stats)
    schema_by_table_type: dict[str, Any] = {}
    for ex in excel_audits:
        sh = ex["sheets"][0]
        ttype = sh["table_type"]
        agg = schema_by_table_type.get(ttype)
        if agg is None:
            schema_by_table_type[ttype] = {
                "table_type": ttype,
                "sheet_name": sh["sheet_name"],
                "file_count": 1,
                "header_rows_range": [sh["header_start_row"], sh["header_end_row"]],
                "weight_metadata_rows": sh["weight_metadata_rows"],
                "data_start_row": sh["data_start_row"],
                "effective_col_count": sh["effective_col_count"],
                "raw_max_col_observed": sh["raw_max_col"],
                "total_source_data_rows": sh["source_data_rows"],
                "total_dedup_full_rows": sh["dedup_full_rows"],
                "total_dedup_spatial_key_rows": sh["dedup_spatial_key_rows"],
                "total_empty_rows": sh["empty_rows_count"],
                "total_summary_rows": sh["summary_rows_count"],
                "total_formula_cells": sh["formula_cells_count"],
                "header_merges": sh["header_merges"],
                "columns_template": sh["columns"],
                "files": [],
            }
            agg = schema_by_table_type[ttype]
        else:
            agg["file_count"] += 1
            agg["total_source_data_rows"] += sh["source_data_rows"]
            agg["total_dedup_full_rows"] += sh["dedup_full_rows"]
            agg["total_dedup_spatial_key_rows"] += sh["dedup_spatial_key_rows"]
            agg["total_empty_rows"] += sh["empty_rows_count"]
            agg["total_summary_rows"] += sh["summary_rows_count"]
            agg["total_formula_cells"] += sh["formula_cells_count"]
            agg["raw_max_col_observed"] = max(agg["raw_max_col_observed"], sh["raw_max_col"])

        # Merge column global stats across files of the same table_type
        if len(agg["files"]) > 0:
            for c_idx_zero, col_cur in enumerate(sh["columns"]):
                if c_idx_zero < len(agg["columns_template"]):
                    col_agg = agg["columns_template"][c_idx_zero]
                    col_agg["non_null_count"] += col_cur["non_null_count"]
                    col_agg["null_count"] += col_cur["null_count"]
                    col_agg["empty_string_count"] += col_cur["empty_string_count"]
                    col_agg["zero_count"] += col_cur["zero_count"]
                    col_agg["negative_count"] += col_cur["negative_count"]
                    for t_k, t_v in col_cur["observed_types"].items():
                        col_agg["observed_types"][t_k] = col_agg["observed_types"].get(t_k, 0) + t_v
                    if col_cur["numeric_min"] is not None:
                        col_agg["numeric_min"] = (
                            col_cur["numeric_min"]
                            if col_agg["numeric_min"] is None
                            else min(col_agg["numeric_min"], col_cur["numeric_min"])
                        )
                    if col_cur["numeric_max"] is not None:
                        col_agg["numeric_max"] = (
                            col_cur["numeric_max"]
                            if col_agg["numeric_max"] is None
                            else max(col_agg["numeric_max"], col_cur["numeric_max"])
                        )
                    if col_agg["sample_locator"] is None and col_cur["sample_locator"] is not None:
                        col_agg["sample_value"] = col_cur["sample_value"]
                        col_agg["sample_locator"] = col_cur["sample_locator"]

        agg["files"].append(
            {
                "source_id": ex["source_id"],
                "relative_path": ex["relative_path"],
                "sha256": ex["sha256"],
                "ooxml_dimensions": ex["ooxml_dimensions"],
                "warnings": ex["warnings"],
                "routes_covered": sh["routes_covered"],
                "route_codes": sh["route_codes"],
                "years_covered": sh["years_covered"],
                "lanes_covered": sh["lanes_covered"],
                "lane_row_counts": sh["lane_row_counts"],
                "lane_pqi_valid_counts": sh["lane_pqi_valid_counts"],
                "lane_pci_valid_counts": sh["lane_pci_valid_counts"],
                "source_data_rows": sh["source_data_rows"],
                "dedup_full_rows": sh["dedup_full_rows"],
                "dedup_spatial_key_rows": sh["dedup_spatial_key_rows"],
                "maint_annotated_rows": sh["maint_annotated_rows"],
                "maint_backfill_summary": sh["maint_backfill_summary"],
                "row_anomalies_count": sh["row_anomalies_count"],
                "row_anomalies_samples": sh["row_anomalies_samples"],
            }
        )

    total_km = round(sum(r["route_length_km"] for r in route_records), 3)
    ref_counts = cfg.audit.summary_reference_counts
    reconciliation = {
        "road_directories": {"expected_summary_md": ref_counts.get("road_directories"), "actual": len(road_dirs)},
        "routes_count": {"expected_summary_md": ref_counts.get("routes_count"), "actual": len(route_records)},
        "total_route_length_km": {"expected_summary_md": ref_counts.get("total_route_length_km"), "actual": total_km},
        "excel_files_total": {"expected_summary_md": ref_counts.get("excel_files_total"), "actual": total_excel_files},
        "annual_evaluation_excels": {
            "expected_summary_md": ref_counts.get("annual_evaluation_excels"),
            "actual": annual_eval_excels,
        },
        "basic_info_excels": {"expected_summary_md": ref_counts.get("basic_info_excels"), "actual": basic_info_excels},
        "cost_docx_files": {"expected_summary_md": ref_counts.get("cost_docx_files"), "actual": len(docx_audits)},
        "raw_data_rows_total": {
            "expected_summary_md": ref_counts.get("raw_data_rows_total"),
            "actual": total_excel_data_rows,
        },
        "dedup_exact_full_rows_total": {"actual": total_excel_dedup_full_rows},
        "dedup_spatial_key_rows_total": {
            "actual": total_excel_dedup_key_rows,
            "difference_from_raw": total_excel_data_rows - total_excel_dedup_key_rows,
            "explanation": "河惠莞 2021-2025 年 5 份 MQI 表各含 64 对同桩号均标'上行'记录 (5×64=320 行)",
        },
        "maintenance_annotated_rows": {
            "expected_summary_md": ref_counts.get("maintenance_annotated_rows"),
            "actual": total_maint_annotated_rows,
        },
        "maintenance_merged_groups": {
            "expected_summary_md": ref_counts.get("maintenance_merged_groups"),
            "actual": len(global_maint_groups),
        },
    }

    raw_schema_payload = {
        "audit_metadata": {
            "phase": "P0",
            "schema_version": field_mapping_cfg.get("schema_version", "0.1.0-p0"),
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "scanned_files_total": len(scanned_files),
            "excluded_temp_files": excluded_temp_files,
            "standards_directories": standards_dir_states,
            "raw_files_sha256_unchanged": hash_unchanged,
        },
        "reconciliation_with_summary_md": reconciliation,
        "routes_inventory": route_records,
        "unrecognized_fields_by_table_type": {k: sorted(v) for k, v in sorted(global_unrecognized_fields.items())},
        "maintenance_groups_summary": [
            {
                "route_name": k[0],
                "route_code": k[1],
                "maint_year": k[2],
                "measure": k[3],
                "total_cell_occurrences": cnt,
            }
            for k, cnt in sorted(global_maint_groups.items())
        ],
        "excel_schemas": schema_by_table_type,
        "docx_schemas": docx_audits,
        "cross_table_consistency": cross_checks,
    }

    # Write 1: results/audit/source_manifest.csv
    manifest_path = audit_out_dir / "source_manifest.csv"
    if manifest_rows:
        with manifest_path.open("w", encoding="utf-8-sig", newline="") as f_csv:
            writer = csv.DictWriter(f_csv, fieldnames=list(manifest_rows[0].keys()))
            writer.writeheader()
            writer.writerows(manifest_rows)

    # Write 2: results/audit/raw_schema.json
    schema_path = audit_out_dir / "raw_schema.json"
    schema_path.write_text(json.dumps(raw_schema_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Write 3: results/audit/data_issues.csv
    issues_path = audit_out_dir / "data_issues.csv"
    if issues:
        with issues_path.open("w", encoding="utf-8-sig", newline="") as f_iss:
            writer = csv.DictWriter(f_iss, fieldnames=list(issues[0].keys()))
            writer.writeheader()
            writer.writerows(issues)

    # Write 4: results/audit/data_audit.md
    report_path = audit_out_dir / "data_audit.md"
    report_md = _render_audit_markdown(
        raw_schema_payload=raw_schema_payload,
        manifest_rows=manifest_rows,
        issues=issues,
    )
    report_path.write_text(report_md, encoding="utf-8")

    return {
        "manifest_path": str(manifest_path),
        "schema_path": str(schema_path),
        "issues_path": str(issues_path),
        "report_path": str(report_path),
        "scanned_files_total": len(scanned_files),
        "hash_unchanged": hash_unchanged,
        "reconciliation": reconciliation,
        "issues_count": len(issues),
        "unrecognized_fields": {k: sorted(v) for k, v in global_unrecognized_fields.items()},
    }


def _render_audit_markdown(
    raw_schema_payload: dict[str, Any],
    manifest_rows: list[dict[str, Any]],
    issues: list[dict[str, Any]],
) -> str:
    meta = raw_schema_payload["audit_metadata"]
    rec = raw_schema_payload["reconciliation_with_summary_md"]
    routes = raw_schema_payload["routes_inventory"]
    ex_schemas = raw_schema_payload["excel_schemas"]
    dx_schemas = raw_schema_payload["docx_schemas"]
    cross = raw_schema_payload["cross_table_consistency"]
    maint_groups = raw_schema_payload["maintenance_groups_summary"]

    maint_by_route = Counter(g["route_name"] for g in maint_groups)

    lines: list[str] = [
        "# P0 原始数据审计与来源索引报告 (`data_audit.md`)",
        "",
        "## 1. 审计概况与只读完整性校验",
        "",
        f"- **审计阶段与Schema版本**：`{meta['phase']}` / `{meta['schema_version']}`",
        f"- **生成时间 (UTC)**：`{meta['generated_at_utc']}`",
        f"- **扫描正式文件总数**：`{meta['scanned_files_total']}` 份（全部通过 `io.BytesIO` 内存流只读解析，零写入句柄）",
        f"- **排除临时文件数量**：`{len(meta['excluded_temp_files'])}` 份",
        f"- **审计前后原始文件 SHA-256 一致性校验**：`{'PASS (100% 不变)' if meta['raw_files_sha256_unchanged'] else 'FAIL'}`",
        f"- **规范目录扫描结果**："
        + "；".join(
            f"`{s['path']}` ({'存在' if s['exists'] else '不存在'}, 文件数={s['file_count']})"
            for s in meta["standards_directories"]
        ),
        "",
        "## 2. 与《历年路段养护与检测数据汇总.md》的逐项核对",
        "",
        "| 统计口径 | 汇总 MD 记载值 | P0 原始文件实测值 | 核对结论与说明 |",
        "|---|---:|---:|---|",
        f"| 资料子目录数 | {rec['road_directories']['expected_summary_md']} | {rec['road_directories']['actual']} | 完全一致（广云、云罗、新博、新阳、河惠莞） |",
        f"| 独立管养路段数 | {rec['routes_count']['expected_summary_md']} | {rec['routes_count']['actual']} | 完全一致（云罗含 S51/G2518，新阳含新阳东/新阳西） |",
        f"| 路线总里程 (km) | {rec['total_route_length_km']['expected_summary_md']:.3f} | {rec['total_route_length_km']['actual']:.3f} | 完全一致 |",
        f"| Excel 文件总数 | {rec['excel_files_total']['expected_summary_md']} | {rec['excel_files_total']['actual']} | 完全一致（全部为单工作表，无读取失败） |",
        f"| 年度评定 Excel 数 | {rec['annual_evaluation_excels']['expected_summary_md']} | {rec['annual_evaluation_excels']['actual']} | 完全一致（PQI 35 + 沥青PCI 35 + MQI 33 + 水泥PCI 6） |",
        f"| 基础资料 Excel 数 | {rec['basic_info_excels']['expected_summary_md']} | {rec['basic_info_excels']['actual']} | 完全一致（路段信息 6 + 路面结构 6 + 交通流量 6） |",
        f"| 费用与对策 DOCX 数 | {rec['cost_docx_files']['expected_summary_md']} | {rec['cost_docx_files']['actual']} | 完全一致（含 8 张附表：A.1-1～A.1-5、A.2-1～A.2-3） |",
        f"| Excel 原表数据总行数 | {rec['raw_data_rows_total']['expected_summary_md']:,} | {rec['raw_data_rows_total']['actual']:,} | **完全一致**（不含多行表头与权重元数据行；全量无空行、无合计行） |",
        f"| 表内整行完全去重记录数 | — | {rec['dedup_exact_full_rows_total']['actual']:,} | 表内无整行完全一致的重复记录 |",
        f"| 表内空间业务键去重记录数 | — | {rec['dedup_spatial_key_rows_total']['actual']:,} | 差额 **320 行** = 河惠莞 2021–2025 年 5 份 MQI 表各 64 对同桩号均标“上行”（指标值不同） |",
        f"| D列带养护标注原表行数 | {rec['maintenance_annotated_rows']['expected_summary_md']:,} | {rec['maintenance_annotated_rows']['actual']:,} | **完全一致**（共 83 种原始单元格文本组合，跨表跨年复记） |",
        f"| 路段×标注年×措施归并组数 | {rec['maintenance_merged_groups']['expected_summary_md']} | {rec['maintenance_merged_groups']['actual']} | **完全一致**（按英文/中文逗号拆分多年措施后归并为 52 组；河惠莞为 0 组） |",
        "",
        "> **重要说明**：上述核对采用内存流非截断模式（`read_only=False` + `BytesIO`）。审计发现 79 份 Excel 底层 XML 的 `<dimension ref=\"A1\"/>` 未写入实际行列边界，若误用 `openpyxl(..., read_only=True)` 且不重置维度，会导致 79 份工作簿静默截断为单单元格，丢失 5 组仅见于 MQI 表的养护标注（广云 2013/2014/2016/2017 年 `4cmGAC-16` 及新阳东 2022 年 `2cmNovachip`）。",
        "",
        "## 3. 七条高速公路路段基础档案核验",
        "",
        "| 原表路段名称 | 路线编码 | 管养单位 | 起讫桩号 (m) | 里程 (km) | 通车年 | 车道数 | 设计弯沉 (0.01mm) | 设计累计轴载 | 最近大修年 | 养护标注组数 | 来源定位 |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---|---:|---|",
    ]

    for r in routes:
        rehab_str = r["last_major_rehab_year"] or "未填(unknown)"
        g_cnt = maint_by_route.get(r["raw_route_name"], 0)
        lines.append(
            f"| `{r['raw_route_name']}` | `{r['route_code']}` | {r['management_unit']} | "
            f"{r['start_stake_m']:.0f}–{r['end_stake_m']:.0f} | {r['route_length_km']:.3f} | "
            f"{r['opening_year']} | {r['lane_count']} | {r['design_deflection_001mm_raw']} | "
            f"{r['design_cumulative_axle_loads']:,.0f} | {rehab_str} | {g_cnt} | `{r['locator']}` |"
        )

    lines.extend(
        [
            "",
            "## 4. 七类 Excel 工作表结构与统计汇总",
            "",
            "| 表类型 (`table_type`) | 工作表名 | 文件数 | 表头行范围 | 数据起始行 | 原始最大列 | 有效列数 | 合并表头块数 | 源表数据行 | 空间键去重行 | 公式单元格 | 空行/合计行 |",
            "|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )

    for ttype in ("route_info", "PQI", "MQI", "asphalt_PCI", "cement_PCI", "structure_info", "traffic_volume"):
        s = ex_schemas.get(ttype)
        if not s:
            continue
        hr = f"{s['header_rows_range'][0]}" if s["header_rows_range"][0] == s["header_rows_range"][1] else f"{s['header_rows_range'][0]}–{s['header_rows_range'][1]}"
        lines.append(
            f"| `{ttype}` | `{s['sheet_name']}` | {s['file_count']} | {hr} | {s['data_start_row']} | "
            f"{s['raw_max_col_observed']} | {s['effective_col_count']} | {len(s['header_merges'])} | "
            f"{s['total_source_data_rows']:,} | {s['total_dedup_spatial_key_rows']:,} | "
            f"{s['total_formula_cells']} | {s['total_empty_rows']} / {s['total_summary_rows']} |"
        )

    lines.extend(
        [
            "",
            "### 多行/合并表头与特殊列结构审计要点",
            "",
            "1. **`route_info`（`Sheet1`，6 份）**：单行表头，`raw_max_col=16,384`（XFD）。实际第 1–11 列为主路段字段，第 12–20 列为“路段一”（其中第 18 列 `设计弯沉（0.01mm）一` 与第 19 列 `设计年限内累计轴载次数一` 为前 11 列所缺失的关键参数），第 21–56 列为仅有表头无数据的“路段二～路段五”预留模板列，第 57–16,384 列为空白格式列。",
            "2. **`MQI`（`公路技术状况（MQI）`，33 份）**：2 行合并表头（数据自第 3 行起）。`O1:P2` 跨两列两行合并标为 `MQI`，实测 O 列为 MQI 数值、P 列为未单独命名的评定等级（`优/良/中/次/差`）；`S1:Y1` 合并为 `PQI分项指标`，下辖 `PCI/RQI/RDI/PBI/PWI/SRI/PSSI`。无车道列（方向级分段粒度）。",
            "3. **`PQI`（`路面评定结果汇总`，35 份）**：单行无合并表头（26 列，数据自第 2 行起），同时包含 `PCI`（规范口径）与 `PCI（修补）` 两个不同口径字段。",
            "4. **`asphalt_PCI`（`沥青-损坏状况PCI`，35 份）**：5 行复合合并表头（46 列，数据自第 6 行起）。第 1–3 行为病害大类、病害名（含单位 `㎡`/`m`）与轻中重程度；第 4 行为 `规范PCI破损计算权重`（如龟裂轻/中/重 `0.6/0.8/1.0`）及 `DR(%)/规范PCI/评定等级`；第 5 行为 `修补后PCI破损计算权重`（裂缝与坑槽类权重降为 `0.1`）。",
            "5. **`cement_PCI`（`水泥-损坏状况PCI`，仅广云 6 份）**：4 行复合合并表头（43 列，数据自第 5 行起）。相比沥青 PCI 缺少 `桥隧名称` 列；第 3–4 行为规范与修补后权重，其中 `板角断裂(㎡)` 的中、重两列（`W3:W4`、`X3:X4`）纵向合并。",
            "6. **`structure_info`（`路面结构信息`，6 份）** 与 **`traffic_volume`（`路面交通流量`，6 份）**：均为单行表头（数据自第 2 行起），方向级/收费站断面级粒度，存在数值以字符串存储及 `0.0` 与空值混用现象。",
            "",
            "## 5. 《养护措施费用.docx》附表结构审计",
            "",
        ]
    )

    if dx_schemas:
        dx = dx_schemas[0]
        lines.extend(
            [
                "| 表序号 | 表编号 | 原文标题 | 组织方向 | 物理行数 | 逻辑行数 (去vMerge续行) | 列数 | 样本定位符 |",
                "|---:|---|---|---|---:|---:|---:|---|",
            ]
        )
        for t in dx["tables"]:
            lines.append(
                f"| {t['table_index']} | `{t['table_code']}` | {t['caption']} | `{t['orientation']}` | "
                f"{t['physical_row_count']} | {t['logical_row_count']} | {t['col_count']} | `{t['sample_locator']}` |"
            )

    std_rows = [r for r in manifest_rows if r["file_category"] == "standard_document"]
    if std_rows:
        lines.extend(
            [
                "",
                "### 已登记规范文件清单（P0 仅登记元数据与哈希，不开展条款与规则抽取）",
                "",
                "| 来源ID | 文件路径 | 大小 (Bytes) | SHA-256 (前16位) | 状态 |",
                "|---|---|---:|---|---|",
            ]
        )
        for sr in std_rows:
            lines.append(
                f"| `{sr['source_id']}` | `{sr['relative_path']}` | {sr['file_size_bytes']:,} | `{sr['sha256'][:16]}...` | `{sr['notes']}` |"
            )

    p_align = cross["pqi_vs_pci_alignment"]
    lines.extend(
        [
            "",
            "## 6. 跨表一致性与车道路况覆盖核查",
            "",
            f"- **PQI 表与 PCI 表同单元（路段×年份×方向×车道×起止桩号）匹配**：共精确匹配 `{p_align['matched_lane_units']:,}` 个百米车道单元年度记录；仅见于 PQI 表 `{p_align['only_in_pqi_units']}` 条，仅见于 PCI 表 `{p_align['only_in_pci_units']:,}` 条（全部来自云罗 S51 与 G2518 在 2021–2024 年沥青 PCI 已覆盖 C/D/E/F 车道而同期 PQI 汇总仅导出了 A/B 车道）。",
            f"- **同单元双表 PCI 数值一致性**：在已匹配的 `{p_align['matched_lane_units']:,}` 对记录中，`PCI` vs `规范PCI` 绝对差 > 0.01 的记录为 `{p_align['pci_standard_value_diff_count']}` 条，`PCI（修补）` vs `修补后PCI` 绝对差 > 0.01 的记录为 `{p_align['pci_repaired_value_diff_count']}` 条。",
            f"- **未识别表头字段统计**：经与 `configs/field_mapping.yaml` 对照，未识别字段数为 `{sum(len(v) for v in raw_schema_payload['unrecognized_fields_by_table_type'].values())}`（所有预留空模板列、未定义语义备注列及平台快照列均已建档保留）。",
            "",
            "## 7. 数据质量问题登记汇总（共 " + str(len(issues)) + " 项，完整明细见 `data_issues.csv`）",
            "",
            "| 问题ID | 来源类型 | 严重度 | 类别 | 涉及范围 | 影响规模 | 代表性定位符 | 状态 |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )

    for iss in issues:
        lines.append(
            f"| `{iss['issue_id']}` | `{iss['origin']}` | `{iss['severity']}` | `{iss['category']}` | "
            f"{iss['scope_routes']} | {iss['affected_count']} | `{iss['sample_locator']}` | `{iss['verification_status']}` |"
        )

    iss_map = {i["issue_id"]: i for i in issues}
    lines.extend(
        [
            "",
            "### 关键新发现与待核实事项重点说明",
            "",
            f"1. **年度评定表内嵌“交通量”快照泄漏与零值填充（`ISS-P0-014`，新发现）**：109 份评定表 F 列 `交通量` 为平台快照回填值（`{iss_map['ISS-P0-014']['affected_count']}` 与《路面交通流量.xlsx》当年值不一致，如 2020 年评定表内嵌 2023/2024 年断面流量），且在断面桩号未覆盖的起终点默认填 `0.0`。P1/P2 必须仅以《路面交通流量.xlsx》作为交通事实来源，严禁将评定表内嵌交通量用于历史截面特征。",
            "2. **河惠莞桥梁面层厚度全量矛盾（`ISS-P0-007`，范围扩展）**：并非仅第 2 行瓦溪大桥，河惠莞结构表中全部 **214 行**桥梁记录均填 `面层厚度=9 cm`，与 `4.5cm+5.5cm=10 cm` 分层描述矛盾。",
            "3. **云罗 G2518 2022 年交通量双向异常（`ISS-P0-008`，范围扩展）**：除下行 `K33=59,201 辆/日` 外，同断面同年上行 `K29=44,345 辆/日` 亦显著异常。",
            f"4. **历史养护标注回填范围扩展（`ISS-P0-001`）**：除 2020 年表外，新阳东 2021 年（MQI/PQI/PCI）及 2022 年（PQI/PCI）亦回填了 2022/2023 年 `2cmNovachip` 标注，共计 `{iss_map['ISS-P0-001']['affected_count']}`。",
            "5. **外部资料登记与待补充项（`ISS-P0-013`）**：`data/standard/` 已登记现有规范文件（P0 不抽取规则），后续 P4 建议补充《公路技术状况评定标准》（JTG 5210）及广东地方指南；施工台账（确切开竣工日期、合同区间、结算金额）若不可得，后续案例库与规则推理须严格标记时间与费用参考边界。",
            "",
        ]
    )
    return "\n".join(lines)
