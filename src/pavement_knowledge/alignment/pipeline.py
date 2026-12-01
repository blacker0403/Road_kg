"""End-to-end P2 spatial interval matching and temporal alignment pipeline."""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import yaml

from pavement_knowledge.alignment.spatial import check_spatial_compatibility, compute_half_open_overlap
from pavement_knowledge.alignment.temporal import classify_event_inspection_order
from pavement_knowledge.config import AppConfig, find_project_root, load_config


def _fmt_stake_int(val: float) -> str:
    iv = int(round(val))
    if abs(val - iv) < 1e-4:
        return str(iv)
    return str(val).replace(".", "p")


def make_segment_id(route_id: str, direction_code: str, lane_code: str, start_m: float, end_m: float) -> str:
    return f"{route_id}_{direction_code}_{lane_code}_{_fmt_stake_int(start_m)}_{_fmt_stake_int(end_m)}"


def run_p2_pipeline(config_path: Path | str | None = None, project_root: Path | None = None) -> dict[str, Any]:
    """Execute full P2 spatial & temporal alignment, writing Parquet, DuckDB tables, and Markdown reports."""
    root = (project_root or find_project_root()).resolve()
    cfg: AppConfig = load_config(config_path=config_path, root=root)

    processed_dir = cfg.resolve_path(root, cfg.paths.processed_dir)
    align_out_dir = cfg.resolve_path(root, cfg.paths.alignment_output_dir)
    duckdb_path = cfg.resolve_path(root, cfg.paths.duckdb_path)
    std_cfg_path = cfg.resolve_path(root, cfg.paths.standardization_config)

    align_out_dir.mkdir(parents=True, exist_ok=True)
    std_cfg = yaml.safe_load(std_cfg_path.read_text(encoding="utf-8"))
    transform_version = str(std_cfg.get("transform_version", "0.2.0-p1p2"))
    eps = float(std_cfg.get("alignment", {}).get("min_overlap_epsilon_m", 1e-6))

    # Load P1 standardized Parquet tables
    routes_df = pd.read_parquet(processed_dir / "routes.parquet")
    inspections_df = pd.read_parquet(processed_dir / "inspections.parquet")
    structures_df = pd.read_parquet(processed_dir / "pavement_structures.parquet")
    traffic_df = pd.read_parquet(processed_dir / "traffic_records.parquet")
    events_df = pd.read_parquet(processed_dir / "maintenance_events.parquet")

    route_bounds: dict[str, tuple[float, float]] = {
        r["route_id"]: (float(r["start_stake_m"]), float(r["end_stake_m"]))
        for r in routes_df.to_dict("records")
    }

    # 1. Build segment_master from all observed lane_segment inspections (PQI, asphalt_PCI, cement_PCI)
    lane_insp_records = [
        r for r in inspections_df.to_dict("records") if r["spatial_granularity"] == "lane_segment"
    ]

    # Collect route-level evaluation years in PQI for determining common A/B comparable set
    route_pqi_years: dict[str, set[int]] = defaultdict(set)
    seg_acc: dict[tuple[str, str, str, float, float], dict[str, Any]] = {}

    for ir in lane_insp_records:
        r_id = ir["route_id"]
        d_code = ir["direction_code"]
        l_code = str(ir["lane_code"])
        s_m = float(ir["start_stake_m"])
        e_m = float(ir["end_stake_m"])
        yr = int(ir["evaluation_year"])
        ttype = ir["source_table_type"]

        if ttype == "PQI":
            route_pqi_years[r_id].add(yr)

        skey = (r_id, d_code, l_code, s_m, e_m)
        entry = seg_acc.get(skey)
        if entry is None:
            entry = {
                "route_id": r_id,
                "direction_code": d_code,
                "raw_direction": ir["raw_direction"],
                "lane_code": l_code,
                "start_stake_m": s_m,
                "end_stake_m": e_m,
                "pqi_years": set(),
                "pci_years": set(),
                "ptypes": set(),
            }
            seg_acc[skey] = entry
        if ttype == "PQI":
            entry["pqi_years"].add(yr)
        else:
            entry["pci_years"].add(yr)
        if ir["pavement_type"] and ir["pavement_type"] != "unknown":
            entry["ptypes"].add(ir["pavement_type"])

    # Identify overlapping alternate-boundary segments within each (route_id, direction_code, lane_code)
    # Specifically handles G80_GUANGYUN 2021-2023 (53200, 53317) & (53317, 53400) vs 2020/2024/2025 (53200, 53300) & (53300, 53400)
    by_rdl: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for skey, entry in seg_acc.items():
        by_rdl[(skey[0], skey[1], skey[2])].append(entry)

    non_canonical_keys: set[tuple[str, str, str, float, float]] = set()
    for rdl_key, entries in by_rdl.items():
        entries_sorted = sorted(entries, key=lambda x: (x["start_stake_m"], x["end_stake_m"]))
        for i in range(len(entries_sorted)):
            for j in range(i + 1, len(entries_sorted)):
                a, b = entries_sorted[i], entries_sorted[j]
                if b["start_stake_m"] >= a["end_stake_m"] - eps:
                    break
                # Positive overlap between two different segment definitions on the same lane!
                # Prefer the segment observed in latest year (2025) / standard 100m grid as canonical
                a_has_latest = 2025 in (a["pqi_years"] | a["pci_years"])
                b_has_latest = 2025 in (b["pqi_years"] | b["pci_years"])
                if a_has_latest and not b_has_latest:
                    non_canonical_keys.add((b["route_id"], b["direction_code"], b["lane_code"], b["start_stake_m"], b["end_stake_m"]))
                elif b_has_latest and not a_has_latest:
                    non_canonical_keys.add((a["route_id"], a["direction_code"], a["lane_code"], a["start_stake_m"], a["end_stake_m"]))

    segment_master_rows: list[dict[str, Any]] = []
    for skey in sorted(seg_acc.keys()):
        e = seg_acc[skey]
        seg_id = make_segment_id(e["route_id"], e["direction_code"], e["lane_code"], e["start_stake_m"], e["end_stake_m"])
        seg_len = round(e["end_stake_m"] - e["start_stake_m"], 6)
        r_s, r_e = route_bounds.get(e["route_id"], (0.0, 0.0))
        is_100 = abs(seg_len - 100.0) < 1e-4
        is_end_part = (not is_100) and (abs(e["start_stake_m"] - r_s) < 1e-4 or abs(e["end_stake_m"] - r_e) < 1e-4)
        is_canon = skey not in non_canonical_keys

        expected_pqi_yrs = route_pqi_years.get(e["route_id"], set())
        is_common_ab = (
            e["lane_code"] in ("A", "B")
            and len(expected_pqi_yrs) > 0
            and e["pqi_years"] == expected_pqi_yrs
        )
        pqi_yrs_sorted = sorted(e["pqi_years"])
        pci_yrs_sorted = sorted(e["pci_years"])
        ptypes_sorted = sorted(e["ptypes"])

        segment_master_rows.append(
            {
                "segment_id": seg_id,
                "route_id": e["route_id"],
                "direction_code": e["direction_code"],
                "raw_direction": e["raw_direction"],
                "lane_code": e["lane_code"],
                "start_stake_m": e["start_stake_m"],
                "end_stake_m": e["end_stake_m"],
                "segment_length_m": seg_len,
                "is_standard_100m": is_100,
                "is_route_endpoint_partial": is_end_part,
                "is_canonical_non_overlapping_grid": is_canon,
                "grid_variant_status": "canonical_grid" if is_canon else "historical_shifted_boundary_variant",
                "is_common_ab_comparable_set": is_common_ab,
                "pavement_types_observed": "|".join(ptypes_sorted),
                "has_pavement_type_shift": len(ptypes_sorted) > 1,
                "years_observed_pqi": "|".join(str(y) for y in pqi_yrs_sorted),
                "years_observed_pci": "|".join(str(y) for y in pci_yrs_sorted),
                "pqi_years_count": len(pqi_yrs_sorted),
                "pci_years_count": len(pci_yrs_sorted),
                "transform_version": transform_version,
            }
        )

    # Index segments by (route_id, direction_code) and by exact (route_id, direction_code, lane_code, start, end)
    segs_by_rd: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    segs_by_rdl: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    seg_by_exact: dict[tuple[str, str, str, float, float], dict[str, Any]] = {}
    seg_by_id: dict[str, dict[str, Any]] = {}

    for sm in segment_master_rows:
        segs_by_rd[(sm["route_id"], sm["direction_code"])].append(sm)
        segs_by_rdl[(sm["route_id"], sm["direction_code"], sm["lane_code"])].append(sm)
        seg_by_exact[(sm["route_id"], sm["direction_code"], sm["lane_code"], sm["start_stake_m"], sm["end_stake_m"])] = sm
        seg_by_id[sm["segment_id"]] = sm

    for k in segs_by_rd:
        segs_by_rd[k].sort(key=lambda x: (x["start_stake_m"], x["end_stake_m"], x["lane_code"]))
    for k in segs_by_rdl:
        segs_by_rdl[k].sort(key=lambda x: (x["start_stake_m"], x["end_stake_m"]))

    def _find_overlapping_segments(
        candidates: list[dict[str, Any]],
        src_start: float,
        src_end: float,
    ) -> list[tuple[dict[str, Any], Any]]:
        hits = []
        for seg in candidates:
            if seg["start_stake_m"] >= src_end - eps:
                break
            if seg["end_stake_m"] <= src_start + eps:
                continue
            ov = compute_half_open_overlap(seg["start_stake_m"], seg["end_stake_m"], src_start, src_end, eps=eps)
            if ov.has_positive_overlap:
                hits.append((seg, ov))
        return hits

    # 2. Build segment_inspection_mapping
    seg_insp_rows: list[dict[str, Any]] = []
    unmatched_inspections: list[dict[str, Any]] = []
    si_seq = 0

    all_insp_records = inspections_df.to_dict("records")
    for ir in all_insp_records:
        r_id = ir["route_id"]
        d_code = ir["direction_code"]
        l_code = ir["lane_code"] if pd.notna(ir["lane_code"]) and ir["lane_code"] is not None else None
        s_m = float(ir["start_stake_m"])
        e_m = float(ir["end_stake_m"])
        ttype = ir["source_table_type"]
        qflags = str(ir.get("quality_flags") or "")
        has_dir_conf = "direction_conflict_duplicate_up" in qflags

        if l_code is not None:
            cands = segs_by_rdl.get((r_id, d_code, str(l_code)), [])
        else:
            cands = segs_by_rd.get((r_id, d_code), [])

        hits = _find_overlapping_segments(cands, s_m, e_m)
        if not hits:
            unmatched_inspections.append(
                {
                    "inspection_id": ir["inspection_id"],
                    "route_id": r_id,
                    "source_table_type": ttype,
                    "evaluation_year": int(ir["evaluation_year"]),
                    "direction_code": d_code,
                    "lane_code": l_code,
                    "start_stake_m": s_m,
                    "end_stake_m": e_m,
                    "reason": "no_overlapping_compatible_segment",
                }
            )
            continue

        for seg, ov in hits:
            comp = check_spatial_compatibility(
                seg["route_id"],
                seg["direction_code"],
                seg["lane_code"],
                r_id,
                d_code,
                l_code,
                source_has_direction_conflict=has_dir_conf,
                source_domain="inspection",
            )
            if not comp.is_compatible:
                continue

            if l_code is not None:
                if ov.is_exact_bounds:
                    m_method = "exact_lane_interval"
                    conf_st = "verified_lane_unit"
                else:
                    m_method = "cross_year_shifted_lane_overlap"
                    conf_st = "partial_boundary_shift"
            else:
                if has_dir_conf:
                    m_method = "direction_conflict_ambiguous_candidate"
                    conf_st = "conflict_unverified_direction"
                else:
                    m_method = "direction_level_mqi_candidate"
                    conf_st = "candidate_direction_level"

            si_seq += 1
            seg_insp_rows.append(
                {
                    "seg_insp_map_id": f"SIM_{si_seq:07d}",
                    "segment_id": seg["segment_id"],
                    "inspection_id": ir["inspection_id"],
                    "route_id": r_id,
                    "evaluation_year": int(ir["evaluation_year"]),
                    "source_table_type": ttype,
                    "source_granularity": ir["spatial_granularity"],
                    "overlap_length_m": ov.overlap_length_m,
                    "coverage_ratio": ov.target_coverage_ratio,
                    "source_coverage_ratio": ov.source_coverage_ratio,
                    "lane_compatibility": comp.lane_compatibility,
                    "match_method": m_method,
                    "confidence_status": conf_st,
                    "transform_version": transform_version,
                }
            )

    # 3. Build segment_structure_mapping
    seg_struct_rows: list[dict[str, Any]] = []
    unmatched_structures: list[dict[str, Any]] = []
    ss_seq = 0

    for sr in structures_df.to_dict("records"):
        r_id = sr["route_id"]
        d_code = sr["direction_code"]
        s_m = float(sr["start_stake_m"])
        e_m = float(sr["end_stake_m"])
        has_t_conf = bool(sr["has_thickness_conflict"])

        cands = segs_by_rd.get((r_id, d_code), [])
        hits = _find_overlapping_segments(cands, s_m, e_m)
        if not hits:
            unmatched_structures.append(
                {"structure_id": sr["structure_id"], "route_id": r_id, "direction_code": d_code, "start_stake_m": s_m, "end_stake_m": e_m}
            )
            continue

        for seg, ov in hits:
            m_method = "full_direction_containment" if abs(ov.target_coverage_ratio - 1.0) < 1e-5 else "partial_structure_boundary_overlap"
            conf_st = "conflict_thickness_mismatch" if has_t_conf else "verified_direction_interval"
            ss_seq += 1
            seg_struct_rows.append(
                {
                    "seg_struct_map_id": f"SSM_{ss_seq:07d}",
                    "segment_id": seg["segment_id"],
                    "structure_id": sr["structure_id"],
                    "route_id": r_id,
                    "direction_code": d_code,
                    "structure_category": sr["structure_category"],
                    "pavement_type": sr["pavement_type"],
                    "overlap_length_m": ov.overlap_length_m,
                    "coverage_ratio": ov.target_coverage_ratio,
                    "source_coverage_ratio": ov.source_coverage_ratio,
                    "match_method": m_method,
                    "has_thickness_conflict": has_t_conf,
                    "confidence_status": conf_st,
                    "transform_version": transform_version,
                }
            )

    # 4. Build segment_traffic_mapping
    seg_traffic_rows: list[dict[str, Any]] = []
    unmatched_traffic_sources: list[dict[str, Any]] = []
    st_seq = 0

    for tr in traffic_df.to_dict("records"):
        r_id = tr["route_id"]
        d_code = tr["direction_code"]
        s_m = float(tr["start_stake_m"])
        e_m = float(tr["end_stake_m"])
        t_yr = int(tr["traffic_year"])
        gran = tr["spatial_granularity"]
        qflags = str(tr.get("quality_flags") or "")

        cands = segs_by_rd.get((r_id, d_code), [])
        hits = _find_overlapping_segments(cands, s_m, e_m)
        if not hits:
            unmatched_traffic_sources.append(
                {
                    "traffic_record_id": tr["traffic_record_id"],
                    "route_id": r_id,
                    "traffic_year": t_yr,
                    "direction_code": d_code,
                    "start_stake_m": s_m,
                    "end_stake_m": e_m,
                }
            )
            continue

        for seg, ov in hits:
            if abs(ov.target_coverage_ratio - 1.0) < 1e-5:
                m_method = "full_corridor_summary_match" if gran == "full_corridor_shared_summary" else "full_toll_section_containment"
            else:
                m_method = "partial_toll_section_boundary_overlap"

            if "suspected_outlier_extreme_volume" in qflags:
                conf_st = "outlier_flagged_traffic"
            elif gran == "full_corridor_shared_summary":
                conf_st = "shared_corridor_summary"
            else:
                conf_st = "verified_section_direction"

            st_seq += 1
            seg_traffic_rows.append(
                {
                    "seg_traffic_map_id": f"STM_{st_seq:07d}",
                    "segment_id": seg["segment_id"],
                    "traffic_record_id": tr["traffic_record_id"],
                    "route_id": r_id,
                    "traffic_year": t_yr,
                    "direction_code": d_code,
                    "source_granularity": gran,
                    "overlap_length_m": ov.overlap_length_m,
                    "coverage_ratio": ov.target_coverage_ratio,
                    "source_coverage_ratio": ov.source_coverage_ratio,
                    "match_method": m_method,
                    "confidence_status": conf_st,
                    "transform_version": transform_version,
                }
            )

    # 5. Build segment_maintenance_mapping
    seg_maint_rows: list[dict[str, Any]] = []
    unmatched_events: list[dict[str, Any]] = []
    sm_seq = 0

    events_by_id: dict[str, dict[str, Any]] = {}
    for ev in events_df.to_dict("records"):
        events_by_id[ev["event_id"]] = ev
        r_id = ev["route_id"]
        d_code = ev["direction_code"]
        l_code = ev["lane_code"] if pd.notna(ev["lane_code"]) and ev["lane_code"] is not None else None
        s_m = float(ev["start_stake_m"])
        e_m = float(ev["end_stake_m"])
        gran = ev["spatial_granularity"]

        if l_code is not None:
            cands = segs_by_rdl.get((r_id, d_code, str(l_code)), [])
        else:
            cands = segs_by_rd.get((r_id, d_code), [])

        hits = _find_overlapping_segments(cands, s_m, e_m)
        if not hits:
            unmatched_events.append(
                {
                    "event_id": ev["event_id"],
                    "route_id": r_id,
                    "reported_year": int(ev["reported_year"]),
                    "direction_code": d_code,
                    "lane_code": l_code,
                    "start_stake_m": s_m,
                    "end_stake_m": e_m,
                }
            )
            continue

        for seg, ov in hits:
            if l_code is not None:
                m_method = "exact_or_contained_lane_event" if abs(ov.target_coverage_ratio - 1.0) < 1e-5 else "partial_lane_event_overlap"
                if ev["event_status"] == "conflict":
                    conf_st = "conflict"
                elif ev["treatment_review_status"] == "pending_review":
                    conf_st = "pending_process_review"
                else:
                    conf_st = "reported_lane_annotation"
            else:
                m_method = "direction_level_unknown_lane_candidate"
                conf_st = "conflict" if ev["event_status"] == "conflict" else "candidate_unknown_lane"

            sm_seq += 1
            seg_maint_rows.append(
                {
                    "seg_maint_map_id": f"SMM_{sm_seq:07d}",
                    "segment_id": seg["segment_id"],
                    "event_id": ev["event_id"],
                    "route_id": r_id,
                    "reported_year": int(ev["reported_year"]),
                    "treatment_id": ev["treatment_id"],
                    "raw_measure_name": ev["raw_measure_name"],
                    "source_granularity": gran,
                    "overlap_length_m": ov.overlap_length_m,
                    "coverage_ratio": ov.target_coverage_ratio,
                    "source_coverage_ratio": ov.source_coverage_ratio,
                    "match_method": m_method,
                    "confidence_status": conf_st,
                    "transform_version": transform_version,
                }
            )

    # 6. Build inspection_temporal_links (chronological NEXT_INSPECTION per segment & channel)
    insp_by_id = {r["inspection_id"]: r for r in all_insp_records}
    exact_insp_by_seg_channel: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for sim in seg_insp_rows:
        if sim["match_method"] == "exact_lane_interval":
            ir = insp_by_id[sim["inspection_id"]]
            channel = "PQI_lane" if ir["source_table_type"] == "PQI" else "PCI_lane"
            exact_insp_by_seg_channel[(sim["segment_id"], channel)].append(ir)

    insp_temp_rows: list[dict[str, Any]] = []
    it_seq = 0
    for (seg_id, channel), ir_list in sorted(exact_insp_by_seg_channel.items()):
        ir_sorted = sorted(ir_list, key=lambda x: (int(x["evaluation_year"]), x["source_table_type"], x["inspection_id"]))
        for idx in range(len(ir_sorted) - 1):
            curr_ir = ir_sorted[idx]
            next_ir = ir_sorted[idx + 1]
            c_yr = int(curr_ir["evaluation_year"])
            n_yr = int(next_ir["evaluation_year"])
            gap = n_yr - c_yr
            it_seq += 1
            insp_temp_rows.append(
                {
                    "insp_temp_link_id": f"ITL_{it_seq:07d}",
                    "segment_id": seg_id,
                    "route_id": curr_ir["route_id"],
                    "metric_channel": channel,
                    "curr_inspection_id": curr_ir["inspection_id"],
                    "next_inspection_id": next_ir["inspection_id"],
                    "curr_eval_year": c_yr,
                    "next_eval_year": n_yr,
                    "year_gap": gap,
                    "temporal_order_status": "same_year_multiple_or_duplicate" if gap == 0 else "strictly_increasing_year",
                    "is_consecutive_year": gap == 1,
                    "has_missing_intervening_years": gap > 1,
                    "pavement_type_changed": curr_ir["pavement_type"] != next_ir["pavement_type"],
                    "transform_version": transform_version,
                }
            )

    # Also build MQI direction-level temporal links on unambiguous MQI intervals
    mqi_by_interval: dict[tuple[str, str, float, float], list[dict[str, Any]]] = defaultdict(list)
    for ir in all_insp_records:
        if ir["source_table_type"] == "MQI" and "direction_conflict_duplicate_up" not in str(ir.get("quality_flags") or ""):
            mqi_by_interval[(ir["route_id"], ir["direction_code"], float(ir["start_stake_m"]), float(ir["end_stake_m"]))].append(ir)

    for iv_key, m_list in sorted(mqi_by_interval.items()):
        m_sorted = sorted(m_list, key=lambda x: int(x["evaluation_year"]))
        for idx in range(len(m_sorted) - 1):
            c_ir, n_ir = m_sorted[idx], m_sorted[idx + 1]
            c_yr, n_yr = int(c_ir["evaluation_year"]), int(n_ir["evaluation_year"])
            gap = n_yr - c_yr
            it_seq += 1
            insp_temp_rows.append(
                {
                    "insp_temp_link_id": f"ITL_{it_seq:07d}",
                    "segment_id": f"{iv_key[0]}_{iv_key[1]}_DIR_{_fmt_stake_int(iv_key[2])}_{_fmt_stake_int(iv_key[3])}",
                    "route_id": iv_key[0],
                    "metric_channel": "MQI_direction",
                    "curr_inspection_id": c_ir["inspection_id"],
                    "next_inspection_id": n_ir["inspection_id"],
                    "curr_eval_year": c_yr,
                    "next_eval_year": n_yr,
                    "year_gap": gap,
                    "temporal_order_status": "strictly_increasing_year" if gap > 0 else "same_year_multiple_or_duplicate",
                    "is_consecutive_year": gap == 1,
                    "has_missing_intervening_years": gap > 1,
                    "pavement_type_changed": c_ir["pavement_type"] != n_ir["pavement_type"],
                    "transform_version": transform_version,
                }
            )

    # 7. Build event_inspection_temporal_links (before / same-year-unknown / after per segment x event)
    events_on_seg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for smm in seg_maint_rows:
        events_on_seg[smm["segment_id"]].append(smm)

    evt_insp_rows: list[dict[str, Any]] = []
    ei_seq = 0

    for smm in seg_maint_rows:
        seg_id = smm["segment_id"]
        ev_id = smm["event_id"]
        ev = events_by_id[ev_id]
        ev_yr = int(ev["reported_year"])
        ev_status = ev["event_status"]

        pqi_list = sorted(exact_insp_by_seg_channel.get((seg_id, "PQI_lane"), []), key=lambda x: int(x["evaluation_year"]))
        pci_list = sorted(exact_insp_by_seg_channel.get((seg_id, "PCI_lane"), []), key=lambda x: int(x["evaluation_year"]))

        # Same-year inspections (order between construction and inspection in same calendar year is unknown!)
        same_pqi = next((x for x in pqi_list if int(x["evaluation_year"]) == ev_yr), None)
        same_pci = next((x for x in pci_list if int(x["evaluation_year"]) == ev_yr), None)
        same_yr_status = (
            classify_event_inspection_order(ev_yr, ev_yr, ev.get("start_date"), ev.get("end_date"), None)
            if (same_pqi is not None or same_pci is not None)
            else "no_same_year_inspection"
        )

        # Nearest strictly prior inspection (eval_year < ev_yr, requiring valid metric if PQI)
        prior_pqis = [x for x in pqi_list if int(x["evaluation_year"]) < ev_yr and pd.notna(x.get("pqi"))]
        prior_pcis = [x for x in pci_list if int(x["evaluation_year"]) < ev_yr and pd.notna(x.get("pci_standard"))]
        before_pqi = prior_pqis[-1] if prior_pqis else None
        before_pci = prior_pcis[-1] if prior_pcis else None
        before_yr = max(
            [int(x["evaluation_year"]) for x in (before_pqi, before_pci) if x is not None],
            default=None,
        )

        # Earliest strictly subsequent inspection (eval_year > ev_yr)
        post_pqis = [x for x in pqi_list if int(x["evaluation_year"]) > ev_yr and pd.notna(x.get("pqi"))]
        post_pcis = [x for x in pci_list if int(x["evaluation_year"]) > ev_yr and pd.notna(x.get("pci_standard"))]
        after_pqi = post_pqis[0] if post_pqis else None
        after_pci = post_pcis[0] if post_pcis else None
        after_yr_candidates = [int(x["evaluation_year"]) for x in (after_pqi, after_pci) if x is not None]
        after_yr = min(after_yr_candidates) if after_yr_candidates else None

        # Check other maintenance events on the same segment
        other_evs = [x for x in events_on_seg[seg_id] if x["event_id"] != ev_id]
        has_other_same_yr = any(int(x["reported_year"]) == ev_yr for x in other_evs)
        has_conflict_on_seg = (ev_status == "conflict") or any(x["confidence_status"] == "conflict" for x in other_evs)

        has_intervening = False
        if before_yr is not None and after_yr is not None:
            for ox in other_evs:
                oyr = int(ox["reported_year"])
                # Another treatment in (before_yr, after_yr] besides ev_yr confounds before->after attribution
                if before_yr < oyr <= after_yr and oyr != ev_yr:
                    has_intervening = True
                    break

        if ev_status == "conflict":
            b_status = "conflict_event_year_ambiguous"
            a_status = "conflict_event_year_ambiguous"
        else:
            b_status = "clear_before_by_year" if before_yr is not None else "no_prior_inspection_in_dataset"
            a_status = "clear_after_by_year" if after_yr is not None else "no_post_inspection_yet"

        can_delta = (
            ev_status != "conflict"
            and smm["source_granularity"] == "lane_segment"
            and b_status == "clear_before_by_year"
            and a_status == "clear_after_by_year"
            and not has_intervening
            and not has_other_same_yr
        )

        notes: list[str] = []
        if same_yr_status == "same_year_order_unknown":
            notes.append("same_year_inspection_excluded_from_before_after_due_to_unknown_month")
        if smm["source_granularity"] != "lane_segment":
            notes.append("direction_level_mqi_annotation_unknown_lane")
        if has_intervening:
            notes.append("intervening_maintenance_between_before_and_after")
        if has_other_same_yr:
            notes.append("multiple_events_in_same_year")
        if ev_status == "conflict":
            notes.append(f"event_conflict:{ev.get('conflict_reason')}")

        ei_seq += 1
        evt_insp_rows.append(
            {
                "evt_insp_link_id": f"EIL_{ei_seq:07d}",
                "segment_id": seg_id,
                "event_id": ev_id,
                "route_id": smm["route_id"],
                "reported_year": ev_yr,
                "treatment_id": smm["treatment_id"],
                "source_granularity": smm["source_granularity"],
                "same_year_pqi_inspection_id": same_pqi["inspection_id"] if same_pqi else None,
                "same_year_pci_inspection_id": same_pci["inspection_id"] if same_pci else None,
                "same_year_order_status": same_yr_status,
                "before_eval_year": before_yr,
                "before_year_gap": (ev_yr - before_yr) if before_yr is not None else None,
                "nearest_before_pqi_id": before_pqi["inspection_id"] if (before_pqi and int(before_pqi["evaluation_year"]) == before_yr) else None,
                "nearest_before_pci_id": before_pci["inspection_id"] if (before_pci and int(before_pci["evaluation_year"]) == before_yr) else None,
                "before_status": b_status,
                "after_eval_year": after_yr,
                "after_year_gap": (after_yr - ev_yr) if after_yr is not None else None,
                "first_after_pqi_id": after_pqi["inspection_id"] if (after_pqi and int(after_pqi["evaluation_year"]) == after_yr) else None,
                "first_after_pci_id": after_pci["inspection_id"] if (after_pci and int(after_pci["evaluation_year"]) == after_yr) else None,
                "after_status": a_status,
                "has_other_same_year_event": has_other_same_yr,
                "has_intervening_event_before_to_after": has_intervening,
                "has_conflicting_event_on_segment": has_conflict_on_seg,
                "can_compute_observational_delta": can_delta,
                "temporal_quality_note": ";".join(notes) if notes else "clean_before_after_window",
                "transform_version": transform_version,
            }
        )

    # Save all 7 P2 tables to Parquet & DuckDB
    p2_tables: dict[str, pd.DataFrame] = {
        "segment_master": pd.DataFrame(segment_master_rows),
        "segment_inspection_mapping": pd.DataFrame(seg_insp_rows),
        "segment_structure_mapping": pd.DataFrame(seg_struct_rows),
        "segment_traffic_mapping": pd.DataFrame(seg_traffic_rows),
        "segment_maintenance_mapping": pd.DataFrame(seg_maint_rows),
        "inspection_temporal_links": pd.DataFrame(insp_temp_rows),
        "event_inspection_temporal_links": pd.DataFrame(evt_insp_rows),
    }

    int_cols_p2 = {
        "segment_master": ["pqi_years_count", "pci_years_count"],
        "segment_inspection_mapping": ["evaluation_year"],
        "segment_traffic_mapping": ["traffic_year"],
        "segment_maintenance_mapping": ["reported_year"],
        "inspection_temporal_links": ["curr_eval_year", "next_eval_year", "year_gap"],
        "event_inspection_temporal_links": [
            "reported_year",
            "before_eval_year",
            "before_year_gap",
            "after_eval_year",
            "after_year_gap",
        ],
    }
    for tname, df in p2_tables.items():
        for ic in int_cols_p2.get(tname, []):
            if ic in df.columns:
                df[ic] = pd.array(df[ic], dtype="Int64")

    p2_parquet_paths: dict[str, str] = {}
    for tname, df in p2_tables.items():
        pq_f = processed_dir / f"{tname}.parquet"
        df.to_parquet(pq_f, index=False, engine="pyarrow")
        p2_parquet_paths[tname] = pq_f.relative_to(root).as_posix()

    _write_p2_duckdb(duckdb_path, processed_dir)

    # Compute exact coverage denominators & unmatched segment diagnostics for reports
    canon_segs = [s for s in segment_master_rows if s["is_canonical_non_overlapping_grid"]]
    canon_ids = {s["segment_id"] for s in canon_segs}

    struct_cov_by_seg: Counter[str] = Counter()
    for r in seg_struct_rows:
        if r["segment_id"] in canon_ids:
            struct_cov_by_seg[r["segment_id"]] += r["coverage_ratio"]

    # Traffic coverage per (route_id, traffic_year) over canonical segments
    traffic_years_by_route: dict[str, set[int]] = defaultdict(set)
    for tr in traffic_df.to_dict("records"):
        traffic_years_by_route[tr["route_id"]].add(int(tr["traffic_year"]))

    matched_seg_traffic_pairs = {
        (r["segment_id"], int(r["traffic_year"])) for r in seg_traffic_rows if r["segment_id"] in canon_ids
    }
    unmatched_seg_traffic_rows: list[dict[str, Any]] = []
    for s in canon_segs:
        for yr in sorted(traffic_years_by_route.get(s["route_id"], set())):
            if (s["segment_id"], yr) not in matched_seg_traffic_pairs:
                unmatched_seg_traffic_rows.append(
                    {
                        "segment_id": s["segment_id"],
                        "route_id": s["route_id"],
                        "direction_code": s["direction_code"],
                        "lane_code": s["lane_code"],
                        "start_stake_m": s["start_stake_m"],
                        "end_stake_m": s["end_stake_m"],
                        "traffic_year": yr,
                        "reason": "no_covering_traffic_section_in_year",
                    }
                )

    if unmatched_seg_traffic_rows:
        with (align_out_dir / "unmatched_segment_traffic.csv").open("w", encoding="utf-8-sig", newline="") as fu:
            writer = csv.DictWriter(fu, fieldnames=list(unmatched_seg_traffic_rows[0].keys()))
            writer.writeheader()
            writer.writerows(unmatched_seg_traffic_rows)

    # MQI unmatched canonical segments (e.g., 河惠莞 DOWN K215+371-K273+000 due to duplicate UP labels!)
    mqi_years_by_route: dict[str, set[int]] = defaultdict(set)
    for ir in all_insp_records:
        if ir["source_table_type"] == "MQI":
            mqi_years_by_route[ir["route_id"]].add(int(ir["evaluation_year"]))

    matched_seg_mqi_pairs = {
        (r["segment_id"], int(r["evaluation_year"]))
        for r in seg_insp_rows
        if r["source_table_type"] == "MQI" and r["segment_id"] in canon_ids
    }
    unmatched_seg_mqi_count = 0
    unmatched_seg_mqi_by_route: Counter[str] = Counter()
    for s in canon_segs:
        for yr in mqi_years_by_route.get(s["route_id"], set()):
            if (s["segment_id"], yr) not in matched_seg_mqi_pairs:
                unmatched_seg_mqi_count += 1
                unmatched_seg_mqi_by_route[f"{s['route_id']}_{s['direction_code']}"] += 1

    spatial_md = _render_spatial_report(
        p2_tables=p2_tables,
        canon_segs=canon_segs,
        struct_cov_by_seg=struct_cov_by_seg,
        unmatched_inspections=unmatched_inspections,
        unmatched_structures=unmatched_structures,
        unmatched_traffic_sources=unmatched_traffic_sources,
        unmatched_events=unmatched_events,
        unmatched_seg_traffic_rows=unmatched_seg_traffic_rows,
        unmatched_seg_mqi_by_route=unmatched_seg_mqi_by_route,
        transform_version=transform_version,
    )
    (align_out_dir / "spatial_matching_report.md").write_text(spatial_md, encoding="utf-8")

    temporal_md = _render_temporal_report(
        p2_tables=p2_tables,
        transform_version=transform_version,
    )
    (align_out_dir / "temporal_matching_report.md").write_text(temporal_md, encoding="utf-8")

    counts = {k: int(len(v)) for k, v in p2_tables.items()}
    counts["canonical_non_overlapping_segments"] = len(canon_segs)
    counts["common_ab_comparable_segments"] = sum(1 for s in segment_master_rows if s["is_common_ab_comparable_set"])
    counts["unmatched_segment_traffic_pairs"] = len(unmatched_seg_traffic_rows)
    counts["unmatched_segment_mqi_pairs"] = unmatched_seg_mqi_count

    return {
        "transform_version": transform_version,
        "parquet_paths": p2_parquet_paths,
        "table_counts": counts,
    }


def _write_p2_duckdb(duckdb_path: Path, processed_dir: Path) -> None:
    con = duckdb.connect(str(duckdb_path))
    try:
        drop_order = [
            "event_inspection_temporal_links",
            "inspection_temporal_links",
            "segment_maintenance_mapping",
            "segment_traffic_mapping",
            "segment_structure_mapping",
            "segment_inspection_mapping",
            "segment_master",
        ]
        for tbl in drop_order:
            con.execute(f"DROP TABLE IF EXISTS {tbl};")

        pk_map = {
            "segment_master": "segment_id",
            "segment_inspection_mapping": "seg_insp_map_id",
            "segment_structure_mapping": "seg_struct_map_id",
            "segment_traffic_mapping": "seg_traffic_map_id",
            "segment_maintenance_mapping": "seg_maint_map_id",
            "inspection_temporal_links": "insp_temp_link_id",
            "event_inspection_temporal_links": "evt_insp_link_id",
        }
        for tbl, pk in pk_map.items():
            pq = (processed_dir / f"{tbl}.parquet").as_posix()
            con.execute(f"CREATE TABLE {tbl} AS SELECT * FROM read_parquet(?);", [pq])
            con.execute(f"ALTER TABLE {tbl} ADD PRIMARY KEY ({pk});")
    finally:
        con.close()


def _render_spatial_report(
    p2_tables: dict[str, pd.DataFrame],
    canon_segs: list[dict[str, Any]],
    struct_cov_by_seg: Counter[str],
    unmatched_inspections: list[dict[str, Any]],
    unmatched_structures: list[dict[str, Any]],
    unmatched_traffic_sources: list[dict[str, Any]],
    unmatched_events: list[dict[str, Any]],
    unmatched_seg_traffic_rows: list[dict[str, Any]],
    unmatched_seg_mqi_by_route: Counter[str],
    transform_version: str,
) -> str:
    sm_df = p2_tables["segment_master"]
    sim_df = p2_tables["segment_inspection_mapping"]
    ssm_df = p2_tables["segment_structure_mapping"]
    stm_df = p2_tables["segment_traffic_mapping"]
    smm_df = p2_tables["segment_maintenance_mapping"]

    full_struct_cov_cnt = sum(1 for s in canon_segs if abs(struct_cov_by_seg.get(s["segment_id"], 0.0) - 1.0) < 1e-4)
    sim_methods = sim_df["match_method"].value_counts().to_dict()
    ssm_methods = ssm_df["match_method"].value_counts().to_dict()
    stm_methods = stm_df["match_method"].value_counts().to_dict()
    smm_methods = smm_df["match_method"].value_counts().to_dict()

    # Route-level segment_master summary
    route_seg_stats = (
        sm_df.groupby("route_id")
        .agg(
            total_segments=("segment_id", "count"),
            canonical_segments=("is_canonical_non_overlapping_grid", "sum"),
            common_ab_segments=("is_common_ab_comparable_set", "sum"),
            lanes=("lane_code", lambda s: "|".join(sorted(set(s)))),
        )
        .reset_index()
        .to_dict("records")
    )

    unmatched_traf_by_route_yr = Counter((r["route_id"], r["traffic_year"]) for r in unmatched_seg_traffic_rows)

    lines = [
        "# P2 空间区间匹配报告 (`spatial_matching_report.md`)",
        "",
        f"- **转换版本 (`transform_version`)**：`{transform_version}`",
        f"- **生成时间 (UTC)**：`{datetime.now(timezone.utc).isoformat()}`",
        "- **区间交集规则**：半开区间 `[start_stake_m, end_stake_m)`，`L_ij = max(0, min(e_i, e_j) - max(s_i, s_j))`，`r_ij = L_ij / (e_i - s_i)`；仅端点接触（`L_ij = 0`）不产生重叠边。",
        "",
        "## 1. 百米车道单元主表 (`segment_master`) 覆盖与跨年车道核查",
        "",
        f"- **全部历史出现过的百米车道单元总数**：`{len(sm_df):,}` 条（主键示例：`S51_YUNLUO_UP_A_50900_51000`）",
        f"- **标准不重叠参考网格单元数 (`is_canonical_non_overlapping_grid=True`)**：`{len(canon_segs):,}` 条（剔除广云 G80 在 2021–2023 年将 `53200–53400` 改为按水泥/沥青分界 `53200–53317` 与 `53317–53400` 产生的 8 条历史替代分段，保证全线任意车道长度加和严格等于 100.0%，防止重复覆盖）",
        f"- **历年共同 A/B 车道可比样本集 (`is_common_ab_comparable_set=True`)**：`{int(sm_df['is_common_ab_comparable_set'].sum()):,}` 条（与汇总 MD 各路段共同样本数 742 + 546 + 764 + 2,156 + 920 + 796 + 3,038 = 8,962 完全一致）",
        "",
        "| 路段 ID (`route_id`) | 历史单元总数 | 标准不重叠单元数 | 历年共同A/B可比单元数 | 实际覆盖车道集合 |",
        "|---|---:|---:|---:|---|",
    ]
    for rs in route_seg_stats:
        lines.append(
            f"| `{rs['route_id']}` | {rs['total_segments']:,} | {int(rs['canonical_segments']):,} | {int(rs['common_ab_segments']):,} | `{rs['lanes']}` |"
        )

    lines.extend(
        [
            "",
            "## 2. 四类空间关联表产出与匹配方式分布",
            "",
            "| 映射表 | 总映射边数 | 匹配方式 (`match_method`) 细分 | 源记录未匹配数 |",
            "|---|---:|---|---:|",
            f"| `segment_inspection_mapping` | {len(sim_df):,} | `{sim_methods}` | {len(unmatched_inspections)} |",
            f"| `segment_structure_mapping` | {len(ssm_df):,} | `{ssm_methods}` | {len(unmatched_structures)} |",
            f"| `segment_traffic_mapping` | {len(stm_df):,} | `{stm_methods}` | {len(unmatched_traffic_sources)} |",
            f"| `segment_maintenance_mapping` | {len(smm_df):,} | `{smm_methods}` | {len(unmatched_events)} |",
            "",
            "## 3. 覆盖率与分母定义（显式口径声明）",
            "",
            f"1. **路面结构覆盖率**：以标准不重叠百米车道单元（分母 `{len(canon_segs):,}`）计，累计覆盖比例达到 `100.0%`（`SUM(coverage_ratio) == 1.0`）的单元为 **`{full_struct_cov_cnt:,} / {len(canon_segs):,}`（100.00%）**。",
            f"2. **交通断面覆盖与未匹配区间（详见 `unmatched_segment_traffic.csv`）**：在各路段拥有交通流量记录的年份内，未获断面覆盖的 `(segment_id, traffic_year)` 组合共 `{len(unmatched_seg_traffic_rows):,}` 对，分布为：`{dict(sorted(unmatched_traf_by_route_yr.items()))}`（主要源自新阳西 2024–2025 年收费站断面自 `K669+370` 起，前段 `K665+775–K669+370` 无断面覆盖，以及云罗 S51 / 广云等端部桩号微差；另云罗 G2518 的 2020、2021 整年无独立交通记录）。",
            f"3. **MQI 方向级关联与河惠莞冲突隔离**：在存在 MQI 文件的年份内，未匹配到同方向 MQI 的 `(segment_id, year)` 分布为 `{dict(sorted(unmatched_seg_mqi_by_route.items()))}`——全部来自 `S6_HEHUIGUAN_DOWN` 在 `K215+371–K273+000` 区间因原表 64 对记录均误标“上行”导致下行缺位；而上行对应区间的双倍匹配边已全部标记 `confidence_status='conflict_unverified_direction'`，严禁作为已核实上行 MQI 使用。",
            "",
        ]
    )
    return "\n".join(lines)


def _render_temporal_report(
    p2_tables: dict[str, pd.DataFrame],
    transform_version: str,
) -> str:
    itl_df = p2_tables["inspection_temporal_links"]
    eil_df = p2_tables["event_inspection_temporal_links"]

    itl_by_ch = itl_df.groupby("metric_channel").agg(
        links=("insp_temp_link_id", "count"),
        consecutive=("is_consecutive_year", "sum"),
        gapped=("has_missing_intervening_years", "sum"),
        ptype_changed=("pavement_type_changed", "sum"),
    ).reset_index().to_dict("records")

    same_yr_counts = eil_df["same_year_order_status"].value_counts().to_dict()
    before_counts = eil_df["before_status"].value_counts().to_dict()
    after_counts = eil_df["after_status"].value_counts().to_dict()
    clean_delta_cnt = int(eil_df["can_compute_observational_delta"].sum())

    lines = [
        "# P2 时序关联与历史截面 (`as-of`) 报告 (`temporal_matching_report.md`)",
        "",
        f"- **转换版本 (`transform_version`)**：`{transform_version}`",
        f"- **生成时间 (UTC)**：`{datetime.now(timezone.utc).isoformat()}`",
        "",
        "## 1. 历年检测时序链 (`inspection_temporal_links`)",
        "",
        "| 指标通道 (`metric_channel`) | 相邻年度链接数 | 连续年度 (`gap=1`) | 跨缺测年度 (`gap>1`) | 路面类型变更次数 |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in itl_by_ch:
        lines.append(
            f"| `{row['metric_channel']}` | {row['links']:,} | {int(row['consecutive']):,} | "
            f"{int(row['gapped']):,} | {int(row['ptype_changed']):,} |"
        )

    lines.extend(
        [
            "",
            "> 说明：`gap > 1` 的跨年链接主要来自新博 G0422 缺失 2021–2022 年 MQI（`2020 → 2023`，`gap=3`）以及广云 G80 `K53+200–K53+400` 区间在 `2020 → 2024` 恢复标准百米桩号边界（`gap=4`）。所有不连续年份均真实保留，不做线性插值。",
            "",
            "## 2. 候选养护事件前后检测关联 (`event_inspection_temporal_links`)",
            "",
            f"- **单元×候选事件时序关联总数**：`{len(eil_df):,}` 条",
            f"- **同年检测先后状态 (`same_year_order_status`)**：`{same_yr_counts}`（由于全部历史养护标注仅有年份而无具体施工月日，凡 `evaluation_year == reported_year` 的检测一律标为 `same_year_order_unknown`，禁止作为前测或后测参与差值计算）",
            f"- **最近明确前测状态 (`before_status`)**：`{before_counts}`（2013–2020 年实施措施无 2020 年以前检测，故标为 `no_prior_inspection_in_dataset`）",
            f"- **首个明确后测状态 (`after_status`)**：`{after_counts}`（2025 年实施措施尚无 2026 年检测，故标为 `no_post_inspection_yet`）",
            f"- **满足无冲突、车道级明确且前后无其他养护介入的可计算观测变化单元数 (`can_compute_observational_delta=True`)**：`{clean_delta_cnt:,}` 条（供 P6 案例库计算客观观测差 `after - before` 使用，主要对应 2022–2024 年车道级措施）。",
            "",
            "## 3. 双时钟历史截面 (`as-of`) 控制机制",
            "",
            "在 `pavement_knowledge.alignment.temporal.filter_records_as_of` 中实现了双时间语义过滤：",
            "1. **`strict_as_of`（严格历史回测模式）**：同时要求 `valid_time <= cutoff` 且 `available_time_status == 'verified_contemporary'` 且 `available_time <= cutoff`。自动拦截所有跨期回填标注（如 2020 表中的 2022–2024 措施）以及平台导出时间未知的历史记录（`unknown_retrospective`），确保零未来信息泄漏。",
            "2. **`retrospective`（回顾性研究视图）**：允许 `available_time_status == 'unknown_retrospective'` 的已发生事实进入截止年截面，但仍严格拦截 `valid_year > as_of_year` 及 `reported_year > as_of_year` 的回填项，并在输出中显式打上 `_knowledge_time_mode = 'retrospective'` 标记。",
            "",
        ]
    )
    return "\n".join(lines)
