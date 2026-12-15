"""P4.3 Reference cost, service life, and DOCX matrix extraction from 养护措施费用.docx."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import docx

from .standards_parser import TRANSFORM_VERSION


# Map raw column/row measure labels in 养护措施费用.docx to canonical Treatment IDs in treatment_taxonomy.yaml
DOCX_MEASURE_TO_TREATMENT_IDS: dict[str, list[str]] = {
    "HET-Y（A）、HET-Y（B）": ["TRT_HET_Y_A", "TRT_HET_Y_B"],
    "HET-Y（A）": ["TRT_HET_Y_A"],
    "HET-Y（B）": ["TRT_HET_Y_B"],
    "HET-Y（A）\nHET-Y（B）": ["TRT_HET_Y_A", "TRT_HET_Y_B"],
    "HET-Y（A） / HET-Y（B）": ["TRT_HET_Y_A", "TRT_HET_Y_B"],
    "高韧超薄": ["TRT_HIGH_TOUGHNESS_ULTRA_THIN"],
    "高韧": ["TRT_HIGH_TOUGHNESS_ULTRA_THIN"],
    "UTAC": ["TRT_UTAC"],
    "就地热再生": ["TRT_HOT_IN_PLACE_RECYCLING"],
    "超级微表": ["TRT_SUPER_MICRO_SURFACING"],
    "超粘磨耗层": ["TRT_ULTRA_BOND_WEARING"],
    "含砂雾封层（CAP）": ["TRT_CAP_FOG_SEAL"],
    "EST抗滑封层": ["TRT_EST_SEAL"],
    "CAP/EST": ["TRT_CAP_FOG_SEAL", "TRT_EST_SEAL"],
    "HET-Y（C）": ["TRT_HET_Y_C"],
    "Novachip": ["TRT_NOVACHIP"],
    "UHPP高性能排水路面": ["TRT_UHPP"],
    "UHPP": ["TRT_UHPP"],
    "沥可贴（温拌）": ["TRT_LIKETIE_WARM_MIX"],
    "HET-P": ["TRT_HET_P"],
    "直接加铺": ["TRT_DIRECT_OVERLAY"],
    "面层铣刨加铺": ["TRT_SURFACE_COURSE_MILL_REPAVE"],
    "表面层铣刨加铺": ["TRT_WEARING_COURSE_MILL_REPAVE"],
    "基层或路基注浆补强后加铺罩面": ["TRT_GROUT_PLUS_OVERLAY"],
    "基层或路基注浆补强后铣刨罩面": ["TRT_GROUT_PLUS_MILL_REPAVE"],
    "铣刨面层，挖除基层，重铺面层及基层": ["TRT_FULL_DEPTH_RECONSTRUCTION"],
    "铣刨面层，原基层再生，重铺面层及基层": ["TRT_BASE_RECYCLING_RECONSTRUCTION"],
    "铣刨面层，基层局部处理，加铺基层补强，重铺沥青面层": ["TRT_LOCAL_BASE_REPAIR_STRENGTHEN"],
}


def _clean_cell(cell_text: str) -> str:
    return " / ".join(
        ln.strip().replace("\uf06c", "•")
        for ln in cell_text.splitlines()
        if ln.strip()
    )


def _parse_thickness_default(raw_thickness_text: str) -> tuple[float | None, float | None, float | None]:
    """Return (typical_cm, min_cm, max_cm) from DOCX thickness cell text."""
    # e.g. '2.0cm（1-3cm）', '1.0cm（1.0-2.0cm）', 'UTAC-8型（1.5~2cm）', '4.0cm左右', '0.5cm', '2.0~3.0cm'
    range_m = re.search(r"(\d+(?:\.\d+)?)\s*[~～\-]\s*(\d+(?:\.\d+)?)\s*cm", raw_thickness_text)
    lead_m = re.search(r"^(\d+(?:\.\d+)?)\s*cm", raw_thickness_text.strip())
    if lead_m and range_m:
        typ = float(lead_m.group(1))
        lo, hi = float(range_m.group(1)), float(range_m.group(2))
        return typ, lo, hi
    if range_m:
        lo, hi = float(range_m.group(1)), float(range_m.group(2))
        return round((lo + hi) / 2.0, 2), lo, hi
    if lead_m:
        val = float(lead_m.group(1))
        return val, val, val
    any_m = re.search(r"(\d+(?:\.\d+)?)\s*cm", raw_thickness_text)
    if any_m:
        val = float(any_m.group(1))
        return val, val, val
    return None, None, None


def _parse_price_segments(
    raw_price_cell: str,
    default_thickness_cm: float | None,
) -> list[dict[str, Any]]:
    """Split multi-variant price cells (e.g. HET-Y(A)/高韧超薄) into structured price items."""
    segments: list[dict[str, Any]] = []
    lines = [ln.strip() for ln in raw_price_cell.splitlines() if ln.strip()]
    for line in lines:
        prefix_variant = None
        body = line
        if "：" in line or ":" in line:
            parts = re.split(r"[：:]", line, maxsplit=1)
            prefix_variant = parts[0].strip()
            body = parts[1].strip()

        sub_items = [s.strip() for s in re.split(r"[，,]", body) if re.search(r"\d+\s*(?:[~～\-]\s*\d+)?\s*元", s)]
        if not sub_items and re.search(r"\d+\s*(?:[~～\-]\s*\d+)?\s*元", body):
            sub_items = [body]

        for idx, sub in enumerate(sub_items):
            # Restore trailing note if split on comma (e.g. "50~90元/m2左右，不同施工工艺价格差异性较大")
            full_raw = line if len(sub_items) == 1 else (f"{prefix_variant}：{sub}" if prefix_variant else sub)
            thk_m = re.search(r"(\d+(?:\.\d+)?)\s*cm", sub)
            thk_cm = float(thk_m.group(1)) if thk_m else default_thickness_cm

            pm = re.search(
                r"(\d+(?:\.\d+)?)(?:\s*[~～\-]\s*(\d+(?:\.\d+)?))?\s*(元\s*/\s*[A-Za-z0-9²㎡]+)",
                sub,
            )
            if not pm:
                raise ValueError(f"Cannot parse price expression from {sub!r} (cell={raw_price_cell!r})")
            p_min = float(pm.group(1))
            p_max = float(pm.group(2)) if pm.group(2) else p_min
            raw_unit = pm.group(3).replace(" ", "")

            # Determine pavement type & variant label
            pavement_type = "asphalt"
            if prefix_variant and "白加黑" in prefix_variant:
                pavement_type = "cement"
            variant_parts = []
            if prefix_variant:
                variant_parts.append(prefix_variant)
            if thk_cm is not None:
                variant_parts.append(f"{thk_cm:g}cm")
            if "不同施工工艺" in line:
                variant_parts.append("不同施工工艺")

            has_unit_issue = raw_unit not in ("元/m2", "元/m²", "元/㎡")
            segments.append(
                {
                    "raw_price_text": full_raw,
                    "price_min": p_min,
                    "price_max": p_max,
                    "raw_unit": raw_unit,
                    "normalized_unit_status": (
                        "pending_unit_verification" if has_unit_issue else "verified_yuan_per_m2"
                    ),
                    "reference_thickness_cm": thk_cm,
                    "pavement_type": pavement_type,
                    "condition_variant": " | ".join(variant_parts) if variant_parts else "常规",
                    "has_unit_issue": has_unit_issue,
                }
            )
    return segments


def _parse_life_cell(raw_life_text: str) -> dict[str, Any]:
    s = raw_life_text.strip()
    open_m = re.match(r"^(\d+(?:\.\d+)?)\s*年以上$", s)
    if open_m:
        return {
            "life_min_years": float(open_m.group(1)),
            "life_max_years": None,
            "is_open_upper_bound": True,
        }
    rng_m = re.match(r"^(\d+(?:\.\d+)?)\s*[~～\-]\s*(\d+(?:\.\d+)?)\s*年$", s)
    if rng_m:
        return {
            "life_min_years": float(rng_m.group(1)),
            "life_max_years": float(rng_m.group(2)),
            "is_open_upper_bound": False,
        }
    exact_m = re.match(r"^(\d+(?:\.\d+)?)\s*年$", s)
    if exact_m:
        val = float(exact_m.group(1))
        return {
            "life_min_years": val,
            "life_max_years": val,
            "is_open_upper_bound": False,
        }
    raise ValueError(f"Unrecognized service life text: {raw_life_text!r}")


def extract_cost_and_life_references(
    root: Path,
    docx_rel_path: str = "data/raw/养护措施费用.docx",
    source_id: str = "SRC_0022",
) -> dict[str, Any]:
    """Extract cost_references, life_references, and DOCX matrices with full provenance."""
    docx_path = root / docx_rel_path
    raw_bytes = docx_path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    doc = docx.Document(str(docx_path))

    cost_refs: list[dict[str, Any]] = []
    life_refs: list[dict[str, Any]] = []
    docx_profiles: dict[str, dict[str, Any]] = {}
    cost_seq = 0
    life_seq = 0

    # 1. Tables 0, 1, 2 (表A.1-1, 表A.1-2, 表A.1-3): Transposed preventive maintenance comparison tables
    transposed_tables = [
        (0, "表A.1-1", "CLS_GD_APPENDIX_A_A_1_1", "热拌密级配混合料"),
        (1, "表A.1-2", "CLS_GD_APPENDIX_A_A_1_2", "冷拌混合料"),
        (2, "表A.1-3", "CLS_GD_APPENDIX_A_A_1_3", "大孔隙排水混合料"),
    ]
    for t_idx, tbl_code, cls_id, group_desc in transposed_tables:
        tbl = doc.tables[t_idx]
        for col_idx in range(1, len(tbl.columns)):
            raw_header = _clean_cell(tbl.rows[0].cells[col_idx].text)
            raw_thickness = _clean_cell(tbl.rows[1].cells[col_idx].text)
            raw_features = _clean_cell(tbl.rows[2].cells[col_idx].text)
            raw_applicable = _clean_cell(tbl.rows[3].cells[col_idx].text)
            raw_life = _clean_cell(tbl.rows[4].cells[col_idx].text)
            raw_price_multiline = tbl.rows[5].cells[col_idx].text.strip()

            trt_ids = DOCX_MEASURE_TO_TREATMENT_IDS[raw_header]
            def_thk, thk_min, thk_max = _parse_thickness_default(raw_thickness)
            price_items = _parse_price_segments(raw_price_multiline, def_thk)
            life_parsed = _parse_life_cell(raw_life)

            # Check internal thickness note conflict (CAP / EST: row 1 says 0.5cm, row 2 says '仅1cm')
            has_thk_conflict = (
                def_thk is not None
                and abs(def_thk - 0.5) < 1e-6
                and "仅1cm" in raw_features
            )

            for trt_id in trt_ids:
                docx_profiles[trt_id] = {
                    "source_table_code": tbl_code,
                    "source_clause_id": cls_id,
                    "group_description": group_desc,
                    "raw_measure_header": raw_header,
                    "raw_thickness_text": raw_thickness,
                    "typical_thickness_min_cm": thk_min,
                    "typical_thickness_max_cm": thk_max,
                    "raw_features_text": raw_features,
                    "raw_applicable_text": raw_applicable,
                    "has_thickness_text_conflict": has_thk_conflict,
                }

                # ServiceLifeReference (1:1 per treatment from this table)
                life_seq += 1
                lref_id = f"LREF_{life_seq:03d}"
                life_review = (
                    "pending_review"
                    if (len(trt_ids) > 1 or has_thk_conflict or trt_id in {"TRT_UTAC", "TRT_CAP_FOG_SEAL", "TRT_EST_SEAL"})
                    else "approved"
                )
                life_note_parts = []
                if len(trt_ids) > 1:
                    life_note_parts.append(f"原表{tbl_code}列头为'{raw_header}'合记")
                if has_thk_conflict:
                    life_note_parts.append("原表厚度行0.5cm与特点文字'仅1cm'不一致")
                life_refs.append(
                    {
                        "life_ref_id": lref_id,
                        "id": lref_id,
                        "knowledge_kind": "reference_parameter",
                        "treatment_id": trt_id,
                        "raw_measure_header": raw_header,
                        "raw_life_text": raw_life,
                        "life_min_years": life_parsed["life_min_years"],
                        "life_max_years": life_parsed["life_max_years"],
                        "is_open_upper_bound": life_parsed["is_open_upper_bound"],
                        "reference_thickness_text": raw_thickness,
                        "pavement_type": "composite" if "水泥路面" in raw_applicable else "asphalt",
                        "is_reference_only": True,
                        "source_table_code": tbl_code,
                        "source_clause_id": cls_id,
                        "source_id": source_id,
                        "relative_path": docx_rel_path,
                        "source_locator": f"{docx_rel_path}#table={t_idx}({tbl_code})!R4C{col_idx}",
                        "file_sha256": file_sha256,
                        "review_status": life_review,
                        "audit_note": "；".join(life_note_parts) if life_note_parts else "资料参考使用年限，非实测服役寿命",
                        "transform_version": TRANSFORM_VERSION,
                    }
                )

                # CostReference items
                for p_idx, p_item in enumerate(price_items, start=1):
                    cost_seq += 1
                    cref_id = f"CREF_{cost_seq:03d}"
                    c_review = "approved"
                    note_parts = ["资料参考单价（价格时点未注明），非实际工程结算价"]
                    if p_item["has_unit_issue"]:
                        c_review = "pending_review"
                        note_parts.append("原表单位写为'元/m1'，疑似笔误但保持原样待核实，不自动改为元/m²")
                    if len(trt_ids) > 1:
                        if trt_id == "TRT_HET_Y_B":
                            c_review = "pending_review"
                        note_parts.append(f"原表{tbl_code}列头为'{raw_header}'合记")
                    if has_thk_conflict:
                        c_review = "pending_review"
                        note_parts.append("原表材料厚度0.5cm与文字'仅1cm'存在内部差异")

                    cost_refs.append(
                        {
                            "cost_ref_id": cref_id,
                            "id": cref_id,
                            "knowledge_kind": "reference_parameter",
                            "treatment_id": trt_id,
                            "raw_measure_header": raw_header,
                            "raw_price_text": p_item["raw_price_text"],
                            "price_min": p_item["price_min"],
                            "price_max": p_item["price_max"],
                            "raw_unit": p_item["raw_unit"],
                            "normalized_unit_status": p_item["normalized_unit_status"],
                            "reference_thickness_cm": p_item["reference_thickness_cm"],
                            "raw_thickness_text": raw_thickness,
                            "pavement_type": p_item["pavement_type"],
                            "condition_variant": p_item["condition_variant"],
                            "price_year": None,
                            "is_reference_only": True,
                            "source_table_code": tbl_code,
                            "source_clause_id": cls_id,
                            "source_id": source_id,
                            "relative_path": docx_rel_path,
                            "source_locator": f"{docx_rel_path}#table={t_idx}({tbl_code})!R5C{col_idx}[item={p_idx}]",
                            "file_sha256": file_sha256,
                            "review_status": c_review,
                            "audit_note": "；".join(note_parts),
                            "transform_version": TRANSFORM_VERSION,
                        }
                    )

    # 2. Table 7 (表A.2-3): 罩面层 GAC、SMA 类混合料特点比较 (4cm)
    tbl7 = doc.tables[7]
    tbl7_cls_id = "CLS_GD_APPENDIX_A_A_2_3"
    # Col 1 = GAC混合料 -> TRT_MILL_REPAVE_GAC; Col 2 = SMA混合料 -> TRT_DIRECT_OVERLAY
    tbl7_mappings = [
        (1, "TRT_MILL_REPAVE_GAC", "4cm罩面层GAC混合料(GAC-13/GAC-16)"),
        (2, "TRT_DIRECT_OVERLAY", "4cm罩面层SMA混合料(SMA-13)"),
    ]
    for col_idx, trt_id, variant_desc in tbl7_mappings:
        raw_header = _clean_cell(tbl7.rows[0].cells[col_idx].text)
        raw_grad = _clean_cell(tbl7.rows[1].cells[col_idx].text)
        raw_asph_pct = _clean_cell(tbl7.rows[5].cells[col_idx].text)
        raw_price = _clean_cell(tbl7.rows[10].cells[col_idx].text)
        raw_life = _clean_cell(tbl7.rows[11].cells[col_idx].text)
        p_item = _parse_price_segments(raw_price, 4.0)[0]
        life_parsed = _parse_life_cell(raw_life)

        cost_seq += 1
        cref_id = f"CREF_{cost_seq:03d}"
        extra_note = f"表A.2-3 4cm罩面层{raw_header}对比参考（常用级配：{raw_grad}）"
        if "%%" in raw_asph_pct:
            extra_note += f"；原表沥青用量栏含笔误'{raw_asph_pct}'"
        cost_refs.append(
            {
                "cost_ref_id": cref_id,
                "id": cref_id,
                "knowledge_kind": "reference_parameter",
                "treatment_id": trt_id,
                "raw_measure_header": raw_header,
                "raw_price_text": raw_price,
                "price_min": p_item["price_min"],
                "price_max": p_item["price_max"],
                "raw_unit": p_item["raw_unit"],
                "normalized_unit_status": p_item["normalized_unit_status"],
                "reference_thickness_cm": 4.0,
                "raw_thickness_text": "4cm",
                "pavement_type": "asphalt",
                "condition_variant": variant_desc,
                "price_year": None,
                "is_reference_only": True,
                "source_table_code": "表A.2-3",
                "source_clause_id": tbl7_cls_id,
                "source_id": source_id,
                "relative_path": docx_rel_path,
                "source_locator": f"{docx_rel_path}#table=7(表A.2-3)!R10C{col_idx}",
                "file_sha256": file_sha256,
                "review_status": "pending_review",
                "audit_note": extra_note,
                "transform_version": TRANSFORM_VERSION,
            }
        )

        life_seq += 1
        lref_id = f"LREF_{life_seq:03d}"
        life_refs.append(
            {
                "life_ref_id": lref_id,
                "id": lref_id,
                "knowledge_kind": "reference_parameter",
                "treatment_id": trt_id,
                "raw_measure_header": raw_header,
                "raw_life_text": raw_life,
                "life_min_years": life_parsed["life_min_years"],
                "life_max_years": life_parsed["life_max_years"],
                "is_open_upper_bound": life_parsed["is_open_upper_bound"],
                "reference_thickness_text": "4cm",
                "pavement_type": "asphalt",
                "is_reference_only": True,
                "source_table_code": "表A.2-3",
                "source_clause_id": tbl7_cls_id,
                "source_id": source_id,
                "relative_path": docx_rel_path,
                "source_locator": f"{docx_rel_path}#table=7(表A.2-3)!R11C{col_idx}",
                "file_sha256": file_sha256,
                "review_status": "pending_review",
                "audit_note": f"表A.2-3 4cm罩面层{raw_header}一般使用年限参考",
                "transform_version": TRANSFORM_VERSION,
            }
        )

    # 3. Tables 5 & 6 (表A.2-1 functional rehab, 表A.2-2 structural rehab)
    for t_idx, tbl_code, cls_id, group_desc in [
        (5, "表A.2-1", "CLS_GD_APPENDIX_A_A_2_1", "功能性修复工程常用结构组合形式"),
        (6, "表A.2-2", "CLS_GD_APPENDIX_A_A_2_2", "结构性修复工程常用结构组合形式"),
    ]:
        tbl = doc.tables[t_idx]
        seen_tcs: set[int] = set()
        for r_idx in range(1, len(tbl.rows)):
            row = tbl.rows[r_idx]
            if id(row.cells[0]._tc) in seen_tcs:
                continue
            seen_tcs.add(id(row.cells[0]._tc))
            m_name = _clean_cell(row.cells[0].text)
            feat = _clean_cell(row.cells[1].text)
            scope = _clean_cell(row.cells[2].text)
            for trt_id in DOCX_MEASURE_TO_TREATMENT_IDS[m_name]:
                docx_profiles[trt_id] = {
                    "source_table_code": tbl_code,
                    "source_clause_id": cls_id,
                    "group_description": group_desc,
                    "raw_measure_header": m_name,
                    "raw_thickness_text": None,
                    "typical_thickness_min_cm": None,
                    "typical_thickness_max_cm": None,
                    "raw_features_text": feat,
                    "raw_applicable_text": scope,
                    "has_thickness_text_conflict": False,
                    "source_locator": f"{docx_rel_path}#table={t_idx}({tbl_code})!R{r_idx}",
                }

    # 4. Tables 3 & 4 (表A.1-4 heavy/extra-heavy matrix & 表A.1-5 conflicting caption vs header matrix)
    matrices: dict[str, list[dict[str, Any]]] = {"表A.1-4": [], "表A.1-5": []}
    for t_idx, tbl_code, caption_traffic in [
        (3, "表A.1-4", "重、特重交通"),
        (4, "表A.1-5", "中、轻交通"),
    ]:
        tbl = doc.tables[t_idx]
        row0_traffic = [_clean_cell(c.text) for c in tbl.rows[0].cells]
        row1_pavement = [_clean_cell(c.text) for c in tbl.rows[1].cells]
        row2_scenario = [_clean_cell(c.text) for c in tbl.rows[2].cells]
        for r_idx in range(3, len(tbl.rows)):
            m_label = _clean_cell(tbl.rows[r_idx].cells[0].text)
            m_cat = _clean_cell(tbl.rows[r_idx].cells[1].text)
            trt_ids = DOCX_MEASURE_TO_TREATMENT_IDS[m_label]
            cells_dict: dict[str, str] = {}
            for c_idx in range(2, len(tbl.columns)):
                col_key = f"{row1_pavement[c_idx]}::{row2_scenario[c_idx]}"
                cells_dict[col_key] = _clean_cell(tbl.rows[r_idx].cells[c_idx].text)
            matrices[tbl_code].append(
                {
                    "table_index": t_idx,
                    "table_code": tbl_code,
                    "row_index": r_idx,
                    "caption_traffic_level": caption_traffic,
                    "header_row0_traffic_levels": sorted(set(row0_traffic[2:])),
                    "has_traffic_header_conflict": (
                        caption_traffic == "中、轻交通" and set(row0_traffic[2:]) == {"重、特重"}
                    ),
                    "raw_measure_label": m_label,
                    "raw_mix_group": m_cat,
                    "treatment_ids": trt_ids,
                    "scenario_decisions": cells_dict,
                    "source_locator": f"{docx_rel_path}#table={t_idx}({tbl_code})!R{r_idx}",
                }
            )

    return {
        "cost_references": cost_refs,
        "life_references": life_refs,
        "docx_profiles": docx_profiles,
        "docx_matrices": matrices,
        "file_sha256": file_sha256,
        "source_id": source_id,
    }
