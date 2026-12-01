"""P6 Two-level Historical Engineering Case Library builder with strict anti-leakage separation."""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from pavement_knowledge.alignment.temporal import filter_records_as_of
from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.ingestion.locator import fetch_excel_cell
from pavement_knowledge.ontology.schema import fields, load_schema, require, validate_values


CASE_TRANSFORM_VERSION = "0.6.1-p6"


@dataclass
class CaseBuildSummary:
    transform_version: str
    raw_summary_groups_count: int
    candidate_corridor_groups_count: int
    spatial_eval_blocks_count: int
    parent_cases_count: int
    unit_subcases_count: int
    total_cases_count: int
    case_segment_mappings_count: int
    grade_counts_total: dict[str, int]
    grade_counts_unit_subcases: dict[str, int]
    grade_b_full_pqi_pci_subcases: int
    grade_b_pci_only_subcases: int
    cases_with_observational_delta: int


def _stream_rows(con: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _safe_delta(after_val: float | None, before_val: float | None, allowed: bool) -> float | None:
    if not allowed or after_val is None or before_val is None:
        return None
    return round(float(after_val) - float(before_val), 4)


def _mean_or_none(vals: list[float | None]) -> float | None:
    clean = [float(v) for v in vals if v is not None]
    if not clean:
        return None
    return round(sum(clean) / len(clean), 4)


def _sync_parquet_and_duckdb_table(
    con: duckdb.DuckDBPyConnection,
    processed_dir: Path,
    table_name: str,
    pk_col: str,
    rows: list[dict[str, Any]],
    arrow_schema: pa.Schema,
) -> None:
    pq_path = processed_dir / f"{table_name}.parquet"
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    tbl = pa.Table.from_pylist(rows, schema=arrow_schema)
    pq.write_table(tbl, pq_path)

    col_defs: list[str] = []
    for col_name, col_type, *_ in con.execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(pq_path)]).fetchall():
        pk = " PRIMARY KEY" if col_name == pk_col else ""
        col_defs.append(f'"{col_name}" {col_type}{pk}')
    con.execute(f'DROP TABLE IF EXISTS "{table_name}"')
    con.execute(f'CREATE TABLE "{table_name}" ({", ".join(col_defs)})')
    con.execute(f'INSERT INTO "{table_name}" SELECT * FROM read_parquet(?)', [str(pq_path)])

    chk_db = con.execute(f'SELECT count(*), bit_xor(hash(t)) FROM "{table_name}" t').fetchone()
    chk_pq = con.execute("SELECT count(*), bit_xor(hash(t)) FROM read_parquet(?) t", [str(pq_path)]).fetchone()
    require(chk_db == chk_pq, f"Parquet/DuckDB parity mismatch on {table_name}: {chk_db} != {chk_pq}")


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _build_pre_decision_query_text(rec: dict[str, Any]) -> str:
    """Build strictly leak-free pre-maintenance engineering state description (NO applied treatment or post-test!)."""
    parts = [
        f"路段：{rec['route_display_name']}({rec['route_id']})",
        f"方向：{rec['direction_code']}",
        f"车道：{rec['lane_code'] or '方向级未知车道'}",
        f"桩号：K{int(rec['start_stake_m']//1000)}+{rec['start_stake_m']%1000:05.1f}—K{int(rec['end_stake_m']//1000)}+{rec['end_stake_m']%1000:05.1f}({rec['length_m']:g}m)",
        f"决策参考路龄：{rec['pre_service_age_years'] if rec['pre_service_age_years'] is not None else '未知'}年",
        f"结构资料（有效期未核实）：{rec['pre_pavement_type']} / {rec['pre_structure_category']} / 基层:{rec['pre_base_category'] or '未注明'} / 面层厚:{rec['pre_surface_thickness_cm'] if rec['pre_surface_thickness_cm'] is not None else '未知'}cm / 上面层材料:{rec['pre_wearing_material_name'] or '未知'}",
    ]
    if rec["pre_natural_traffic_veh_per_day"] is not None:
        parts.append(
            f"养护前交通({rec['pre_traffic_year']}年,{rec['pre_traffic_granularity']})：日均自然交通量{rec['pre_natural_traffic_veh_per_day']:g}辆/日，重车比例{rec['pre_heavy_vehicle_ratio_pct'] if rec['pre_heavy_vehicle_ratio_pct'] is not None else '未知'}%"
        )
    else:
        parts.append("养护前交通：无对应截止年份内的断面记录")

    if rec["pre_prior_treatment_count"] > 0:
        parts.append(
            f"回顾可见的前期养护标注：{rec['pre_prior_treatment_count']}次（最近一次{rec['pre_latest_prior_year']}年 {rec['pre_latest_prior_treatment_id']}）"
        )
    else:
        parts.append("回顾可见的前期养护标注：无更早标注记录（不代表确认未养护）")

    if rec["before_eval_year"] is not None:
        metrics = []
        for k, lbl in [
            ("pre_pqi", "PQI"),
            ("pre_pci_standard", "规范PCI"),
            ("pre_rqi", "RQI"),
            ("pre_rdi", "RDI"),
            ("pre_sri", "SRI"),
            ("pre_pssi", "PSSI"),
        ]:
            metrics.append(f"{lbl}={rec[k]:.2f}" if rec[k] is not None else f"{lbl}=缺值")
        parts.append(f"养护前明确检测({rec['before_eval_year']}年)：" + "，".join(metrics))
        parts.append(f"养护前病害摘要：{rec['pre_distress_summary_text']}")
    else:
        parts.append(f"养护前明确检测：缺失（状态={rec['before_status']}，同年检测顺序状态={rec['same_year_order_status']}）")

    return "；".join(parts) + "。"


def _build_full_case_audit_summary(rec: dict[str, Any], pre_text: str) -> str:
    """Build complete factual audit summary including candidate group, measure, post-test, and non-causal delta."""
    act_part = (
        f"历史标注措施（{rec['group_nature']}={rec['case_group_id']}，非确认施工合同）："
        f"{rec['reported_year']}年 {rec['raw_measure_name']}（标准工法={rec['treatment_standard_name']}，"
        f"时间精度={rec['date_precision']}，事件状态={rec['event_status']}）"
    )
    if rec["after_eval_year"] is not None:
        post_metrics = []
        for k, lbl in [
            ("post_pqi", "PQI"),
            ("post_pci_standard", "规范PCI"),
            ("post_rqi", "RQI"),
            ("post_rdi", "RDI"),
            ("post_sri", "SRI"),
        ]:
            post_metrics.append(f"{lbl}={rec[k]:.2f}" if rec[k] is not None else f"{lbl}=缺值")
        post_part = f"首个明确后测({rec['after_eval_year']}年)：" + "，".join(post_metrics)
    else:
        post_part = f"首个明确后测：缺失（状态={rec['after_status']}）"

    if rec["can_compute_observational_delta"]:
        deltas = []
        for k, lbl in [
            ("observed_pqi_delta", "ΔPQI"),
            ("observed_pci_delta", "Δ规范PCI"),
            ("observed_rqi_delta", "ΔRQI"),
            ("observed_rdi_delta", "ΔRDI"),
            ("observed_sri_delta", "ΔSRI"),
        ]:
            if rec[k] is not None:
                deltas.append(f"{lbl}={rec[k]:+.2f}")
        delta_part = (
            "客观观测前后差值（仅作描述性统计，严禁解释为因果净效应）："
            + ("，".join(deltas) if deltas else "无可比同名指标对")
        )
    else:
        delta_part = "客观观测前后差值：不计算（缺明确前/后测、存在区间内其他养护或事件冲突）"

    trunc_part = (
        f"后续轨迹与截断：{rec['truncation_status']}"
        + (f"（再次养护年份={rec['re_maintenance_year']}）" if rec["re_maintenance_year"] else "")
        + f"；案例质量等级={rec['case_quality_grade']}({rec['quality_subtier']})"
    )
    return f"{pre_text} {act_part}；{post_part}；{delta_part}；{trunc_part}。"


def run_p6_pipeline(root: Path | None = None) -> CaseBuildSummary:
    project_root = (root or find_project_root()).resolve()
    cfg = load_config(root=project_root)
    schema = load_schema(project_root / "ontology")
    processed_dir = project_root / cfg.paths.processed_dir
    duckdb_path = project_root / cfg.paths.duckdb_path

    trt_name_map = {t["id"]: t["standard_name"] for t in schema["treatments"]}
    trt_cat_map = {t["id"]: t["category_id"] for t in schema["treatments"]}

    with duckdb.connect(str(duckdb_path), read_only=True) as con:
        reference_groups = cfg.audit.summary_reference_counts["maintenance_merged_groups"]
        raw_groups = con.execute("select count(distinct (route_id, reported_year, raw_measure_name)) from maintenance_observations").fetchone()[0]
        routes = {r["route_id"]: r for r in _stream_rows(con, "SELECT * FROM routes")}
        events = _stream_rows(
            con,
            """
            SELECT * FROM maintenance_events
            ORDER BY route_id, direction_code, reported_year, treatment_id, start_stake_m, end_stake_m, event_id
            """,
        )

        # ------------------------------------------------------------------
        # 1. Sweep-line Candidate Corridor Grouping (case_group_id: CGRP_...)
        #    Merges overlapping/contiguous events sharing (route_id, direction_code, reported_year, treatment_id)
        # ------------------------------------------------------------------
        event_to_group_id: dict[str, str] = {}
        group_meta: dict[str, dict[str, Any]] = {}
        g_seq = 0
        cur_key: tuple[Any, ...] | None = None
        cur_end = -1.0
        cur_gid = ""

        for ev in events:
            key = (ev["route_id"], ev["direction_code"], ev["reported_year"], ev["treatment_id"])
            s_m, e_m = float(ev["start_stake_m"]), float(ev["end_stake_m"])
            if key != cur_key or s_m > cur_end:
                g_seq += 1
                cur_gid = f"CGRP_{g_seq:04d}"
                cur_key = key
                cur_end = e_m
                group_meta[cur_gid] = {
                    "case_group_id": cur_gid,
                    "group_nature": "candidate_group",
                    "route_id": ev["route_id"],
                    "direction_code": ev["direction_code"],
                    "reported_year": int(ev["reported_year"]),
                    "treatment_id": ev["treatment_id"],
                    "start_stake_m": s_m,
                    "end_stake_m": e_m,
                    "event_ids": [ev["event_id"]],
                    "lanes": set([ev["lane_code"]] if ev["lane_code"] else []),
                    "has_direction_mqi_annotation": ev["spatial_granularity"] == "direction_segment",
                }
            else:
                cur_end = max(cur_end, e_m)
                group_meta[cur_gid]["end_stake_m"] = cur_end
                group_meta[cur_gid]["event_ids"].append(ev["event_id"])
                if ev["lane_code"]:
                    group_meta[cur_gid]["lanes"].add(ev["lane_code"])
                if ev["spatial_granularity"] == "direction_segment":
                    group_meta[cur_gid]["has_direction_mqi_annotation"] = True
            event_to_group_id[ev["event_id"]] = cur_gid

        # Also build cross-year spatial evaluation block IDs (EBLK_...) per (route_id, direction_code)
        # merging overlapping event intervals across ALL years so train/dev/test splits never share physical road!
        ev_by_corridor = sorted(events, key=lambda x: (x["route_id"], x["direction_code"], x["start_stake_m"], x["end_stake_m"]))
        event_to_eval_block: dict[str, str] = {}
        b_seq = 0
        b_key: tuple[str, str] | None = None
        b_end = -1.0
        b_id = ""
        for ev in ev_by_corridor:
            ck = (ev["route_id"], ev["direction_code"])
            s_m, e_m = float(ev["start_stake_m"]), float(ev["end_stake_m"])
            if ck != b_key or s_m > b_end:
                b_seq += 1
                b_id = f"EBLK_{b_seq:04d}"
                b_key = ck
                b_end = e_m
            else:
                b_end = max(b_end, e_m)
            event_to_eval_block[ev["event_id"]] = b_id

        # ------------------------------------------------------------------
        # 2. Preload Segment Context: Dominant Structure + Materials, Traffic, Inspections, Distresses, Provenance
        # ------------------------------------------------------------------
        # Dominant structure per segment (highest coverage_ratio, tie-broken by structure_id)
        seg_structures: dict[str, dict[str, Any]] = {}
        struct_rows = _stream_rows(
            con,
            """
            SELECT sm.segment_id, sm.coverage_ratio, ps.structure_id, ps.pavement_type,
                   ps.structure_category, ps.base_category, ps.surface_thickness_cm,
                   ps.base_thickness_cm, ps.has_thickness_conflict,
                   w_lyr.material_code AS wearing_material_code,
                   w_lyr.standard_material_name AS wearing_material_name,
                   b_lyr.material_code AS base_material_code,
                   b_lyr.standard_material_name AS base_material_name
            FROM segment_structure_mapping sm
            JOIN pavement_structures ps USING(structure_id)
            LEFT JOIN structure_layers w_lyr
              ON w_lyr.structure_id = ps.structure_id AND w_lyr.horizon_group = 'surface' AND w_lyr.layer_order = 1
            LEFT JOIN structure_layers b_lyr
              ON b_lyr.structure_id = ps.structure_id AND b_lyr.horizon_group = 'base' AND b_lyr.layer_order = (
                  SELECT min(layer_order) FROM structure_layers x WHERE x.structure_id = ps.structure_id AND x.horizon_group = 'base'
              )
            ORDER BY sm.segment_id, sm.coverage_ratio DESC, ps.structure_id
            """,
        )
        for sr in struct_rows:
            seg_structures.setdefault(sr["segment_id"], sr)

        # Traffic by segment sorted by traffic_year
        seg_traffic: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tr in _stream_rows(
            con,
            """
            SELECT tm.segment_id, tm.source_granularity, tm.coverage_ratio, tm.confidence_status,
                   t.traffic_record_id, t.traffic_year, t.natural_traffic_veh_per_day,
                   t.heavy_vehicle_veh_per_day, t.heavy_vehicle_ratio_pct, t.has_quality_flag
            FROM segment_traffic_mapping tm
            JOIN traffic_records t USING(traffic_record_id)
            WHERE tm.segment_id IN (SELECT DISTINCT segment_id FROM segment_maintenance_mapping)
            ORDER BY tm.segment_id, t.traffic_year DESC, tm.coverage_ratio DESC, t.traffic_record_id
            """,
        ):
            seg_traffic[tr["segment_id"]].append(tr)

        # Lane-level inspections on maintenance-affected segments (for pre, post, and multi-year trajectory!)
        insp_by_id: dict[str, dict[str, Any]] = {}
        seg_lane_inspections: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ins in _stream_rows(
            con,
            """
            SELECT sm.segment_id, i.inspection_id, i.evaluation_year, i.source_table_type,
                   i.pavement_type, i.pqi, i.pci_standard, i.pci_repaired, i.dr_standard_pct,
                   i.rqi, i.rdi, i.pbi, i.pwi, i.sri, i.pssi,
                   i.distress_observation_status, i.distress_item_count, i.patch_trace_item_count,
                   i.source_record_id, i.source_locator, i.inspection_date, i.available_time_status,
                   to_json(i)->>'available_from_year' as available_from_year,
                   to_json(i)->>'available_date' as available_date
            FROM segment_inspection_mapping sm
            JOIN inspections i USING(inspection_id)
            JOIN segment_master u ON u.segment_id = sm.segment_id
            WHERE sm.segment_id IN (SELECT DISTINCT segment_id FROM segment_maintenance_mapping)
              AND i.lane_code = u.lane_code
            ORDER BY sm.segment_id, i.evaluation_year, i.source_table_type
            """,
        ):
            insp_by_id[ins["inspection_id"]] = ins
            seg_lane_inspections[ins["segment_id"]].append(ins)

        # Positive distress records indexed by inspection_id
        distress_by_insp: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for dr in _stream_rows(
            con,
            """
            SELECT d.inspection_id, d.distress_code, d.distress_name_cn, d.severity,
                   d.measured_value, d.unit, d.is_patch_trace
            FROM distress_records d
            WHERE d.inspection_id IN (
                  SELECT DISTINCT nearest_before_pci_id FROM event_inspection_temporal_links WHERE nearest_before_pci_id IS NOT NULL
                  UNION
                  SELECT DISTINCT first_after_pci_id FROM event_inspection_temporal_links WHERE first_after_pci_id IS NOT NULL
              )
            ORDER BY d.inspection_id, d.is_patch_trace, d.measured_value DESC, d.distress_code
            """,
        ):
            distress_by_insp[dr["inspection_id"]].append(dr)

        # Provenance: primary source_record_id + locator per event_id and per (event_id, segment_id)
        event_sources: dict[str, list[tuple[str, str]]] = defaultdict(list)
        event_seg_sources: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
        for p_row in _stream_rows(
            con,
            """
            SELECT j.event_id, m.segment_id, x.source_record_id, x.source_locator
            FROM maintenance_event_observations j
            JOIN maintenance_observations o USING(observation_id)
            JOIN maintenance_observation_sources x USING(observation_id)
            LEFT JOIN segment_maintenance_mapping m
              ON m.event_id = j.event_id
             AND o.start_stake_m < (SELECT end_stake_m FROM segment_master u WHERE u.segment_id = m.segment_id)
             AND o.end_stake_m > (SELECT start_stake_m FROM segment_master u WHERE u.segment_id = m.segment_id)
            ORDER BY j.event_id, x.source_record_id
            """,
        ):
            pair = (p_row["source_record_id"], p_row["source_locator"])
            if pair not in event_sources[p_row["event_id"]]:
                event_sources[p_row["event_id"]].append(pair)
            if p_row["segment_id"]:
                k_es = (p_row["event_id"], p_row["segment_id"])
                if pair not in event_seg_sources[k_es]:
                    event_seg_sources[k_es].append(pair)

        # All lane-level non-conflicting events per segment (for prior maintenance history & post re-maintenance truncation!)
        seg_lane_events: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for se in _stream_rows(
            con,
            """
            SELECT m.segment_id, e.event_id, e.reported_year, e.treatment_id, e.raw_measure_name, e.event_status
            FROM segment_maintenance_mapping m
            JOIN maintenance_events e USING(event_id)
            WHERE m.source_granularity = 'lane_segment'
            ORDER BY m.segment_id, e.reported_year, e.event_id
            """,
        ):
            seg_lane_events[se["segment_id"]].append(se)

        # Temporal links & spatial mappings
        seg_master_map = {
            s["segment_id"]: s
            for s in _stream_rows(
                con,
                "SELECT * FROM segment_master WHERE segment_id IN (SELECT DISTINCT segment_id FROM segment_maintenance_mapping)",
            )
        }
        maint_mappings = _stream_rows(
            con,
            "SELECT * FROM segment_maintenance_mapping ORDER BY event_id, segment_id",
        )
        tlinks_by_evt_seg = {
            (tl["event_id"], tl["segment_id"]): tl
            for tl in _stream_rows(con, "SELECT * FROM event_inspection_temporal_links")
        }

    mappings_by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for mm in maint_mappings:
        mappings_by_event[mm["event_id"]].append(mm)

    # ----------------------------------------------------------------------
    # 3. Build 100m Unit-Level Subcases (for lane_segment events) & Parent Corridor Cases
    # ----------------------------------------------------------------------
    parent_cases: list[dict[str, Any]] = []
    unit_subcases: list[dict[str, Any]] = []
    case_segment_mappings: list[dict[str, Any]] = []
    case_summaries: list[dict[str, Any]] = []

    map_seq = 0

    def format_distress_summary(pci_insp_id: str | None) -> tuple[list[dict[str, Any]], str]:
        if not pci_insp_id:
            return [], "未检测PCI病害明细"
        items = distress_by_insp.get(pci_insp_id, [])
        if not items:
            return [], "原表无已登记病害量明细"
        non_patch = [
            f"{d['distress_name_cn']}({d['severity']}):{d['measured_value']:g}{d['unit']}"
            for d in items
            if not d["is_patch_trace"]
        ]
        patches = [
            f"{d['distress_name_cn']}:{d['measured_value']:g}{d['unit']}"
            for d in items
            if d["is_patch_trace"]
        ]
        segs_txt = []
        if non_patch:
            segs_txt.append("病害=" + "、".join(non_patch[:5]))
        if patches:
            segs_txt.append("修补痕迹=" + "、".join(patches[:3]))
        return items, "；".join(segs_txt)

    for ev in events:
        ev_id = ev["event_id"]
        parent_case_id = f"CASE_PAR_{ev_id}"
        cgrp_id = event_to_group_id[ev_id]
        eblk_id = event_to_eval_block[ev_id]
        rt = routes[ev["route_id"]]
        ev_maps = mappings_by_event.get(ev_id, [])

        child_subcases_for_parent: list[dict[str, Any]] = []

        if ev["spatial_granularity"] == "lane_segment":
            for mm in ev_maps:
                seg_id = mm["segment_id"]
                sub_case_id = f"CASE_SUB_{ev_id}_{seg_id}"
                seg_obj = seg_master_map[seg_id]
                tl = tlinks_by_evt_seg[(ev_id, seg_id)]
                st_info = seg_structures.get(seg_id, {})

                before_pqi = insp_by_id.get(tl["nearest_before_pqi_id"]) if tl["nearest_before_pqi_id"] else None
                before_pci = insp_by_id.get(tl["nearest_before_pci_id"]) if tl["nearest_before_pci_id"] else None
                after_pqi = insp_by_id.get(tl["first_after_pqi_id"]) if tl["first_after_pqi_id"] else None
                after_pci = insp_by_id.get(tl["first_after_pci_id"]) if tl["first_after_pci_id"] else None

                if tl["before_status"] != "clear_before_by_year":
                    before_pqi = before_pci = None
                if tl["after_status"] != "clear_after_by_year":
                    after_pqi = after_pci = None
                before_year = max((x["evaluation_year"] for x in (before_pqi, before_pci) if x), default=None)
                after_year = min((x["evaluation_year"] for x in (after_pqi, after_pci) if x), default=None)

                # Decision cutoff year for strictly leak-free pre-features!
                decision_cutoff_year = (
                    before_year
                    if before_year is not None
                    else int(ev["reported_year"]) - 1
                )
                service_age = max(0, decision_cutoff_year - int(rt["opening_year"]))

                # Pre-maintenance pavement_type: prefer pre-inspection pavement_type (prevents 白加黑 cement->asphalt leak!)
                pre_pavement_type = (
                    (before_pci or before_pqi or {}).get("pavement_type")
                    or st_info.get("pavement_type")
                    or "unknown"
                )

                # Pre-decision traffic (strictly traffic_year <= decision_cutoff_year)
                pre_trf = next(
                    (t for t in seg_traffic.get(seg_id, []) if int(t["traffic_year"]) <= decision_cutoff_year),
                    None,
                )

                # Prior maintenance events on this segment (strictly reported_year < ev['reported_year'] and non-conflict)
                all_seg_evts = seg_lane_events.get(seg_id, [])
                prior_evts = [
                    x
                    for x in all_seg_evts
                    if int(x["reported_year"]) <= decision_cutoff_year and x["event_status"] != "conflict"
                ]
                later_evts = [
                    x
                    for x in all_seg_evts
                    if int(x["reported_year"]) > int(ev["reported_year"]) and x["event_status"] != "conflict"
                ]

                pre_dist_items, pre_dist_txt = format_distress_summary(before_pci["inspection_id"] if before_pci else None)
                post_dist_items, post_dist_txt = format_distress_summary(after_pci["inspection_id"] if after_pci else None)

                # Build subsequent multi-year trajectory & truncation status
                re_maint_year = int(later_evts[0]["reported_year"]) if later_evts else None
                re_maint_trt = later_evts[0]["treatment_id"] if later_evts else None
                traj_by_year: dict[int, dict[str, Any]] = {}
                for ins_row in seg_lane_inspections.get(seg_id, []):
                    if ev["event_status"] == "conflict":
                        break
                    iy = int(ins_row["evaluation_year"])
                    if iy > int(ev["reported_year"]):
                        slot = traj_by_year.setdefault(
                            iy,
                            {
                                "year": iy,
                                "years_after_event": iy - int(ev["reported_year"]),
                                "pqi": None,
                                "pci_standard": None,
                                "rqi": None,
                                "rdi": None,
                                "sri": None,
                                "is_at_or_after_re_maintenance": (
                                    re_maint_year is not None and iy >= re_maint_year
                                ),
                            },
                        )
                        if ins_row["source_table_type"] == "PQI":
                            slot["pqi"] = ins_row["pqi"]
                            slot["rqi"] = ins_row["rqi"]
                            slot["rdi"] = ins_row["rdi"]
                            slot["sri"] = ins_row["sri"]
                        else:
                            slot["pci_standard"] = ins_row["pci_standard"]
                trajectory = [traj_by_year[y] for y in sorted(traj_by_year) if re_maint_year is None or y < re_maint_year]

                if ev["event_status"] == "conflict" or tl["has_conflicting_event_on_segment"]:
                    trunc_status = "conflict_blocked"
                elif re_maint_year is not None:
                    trunc_status = "truncated_by_subsequent_maintenance"
                elif not trajectory:
                    trunc_status = "no_post_observation_in_dataset"
                else:
                    trunc_status = "right_censored_at_last_survey"

                # Direct observational deltas (strictly gated by can_compute_observational_delta!)
                allow_delta = (bool(tl["can_compute_observational_delta"])
                               and not tl["has_conflicting_event_on_segment"]
                               and not any(x["reported_year"] == before_year for x in prior_evts)
                               and ev["treatment_review_status"] == "approved"
                               and not any(re_maint_year is not None and x["evaluation_year"] >= re_maint_year
                                           for x in (after_pci, after_pqi) if x)
                               and not (before_pci and after_pci and before_pci["pavement_type"] != after_pci["pavement_type"]))
                pre_pqi_v = before_pqi["pqi"] if before_pqi else None
                pre_pci_v = (before_pci["pci_standard"] if before_pci else (before_pqi["pci_standard"] if before_pqi else None))
                pre_pci_rep_v = (before_pci["pci_repaired"] if before_pci else (before_pqi["pci_repaired"] if before_pqi else None))
                pre_rqi_v = before_pqi["rqi"] if before_pqi else None
                pre_rdi_v = before_pqi["rdi"] if before_pqi else None
                pre_sri_v = before_pqi["sri"] if before_pqi else None
                pre_pssi_v = before_pqi["pssi"] if before_pqi else None

                post_pqi_v = after_pqi["pqi"] if after_pqi else None
                post_pci_v = (after_pci["pci_standard"] if after_pci else (after_pqi["pci_standard"] if after_pqi else None))
                post_rqi_v = after_pqi["rqi"] if after_pqi else None
                post_rdi_v = after_pqi["rdi"] if after_pqi else None
                post_sri_v = after_pqi["sri"] if after_pqi else None
                post_pssi_v = after_pqi["pssi"] if after_pqi else None

                d_pqi = _safe_delta(post_pqi_v, pre_pqi_v, allow_delta)
                d_pci = _safe_delta(post_pci_v, pre_pci_v, allow_delta)
                d_rqi = _safe_delta(post_rqi_v, pre_rqi_v, allow_delta)
                d_rdi = _safe_delta(post_rdi_v, pre_rdi_v, allow_delta)
                d_sri = _safe_delta(post_sri_v, pre_sri_v, allow_delta)

                # Quality Grade A / B / C / D assignment
                has_exact_verified_dates = (
                    ev["event_status"] == "verified"
                    and ev.get("start_date") is not None
                    and ev.get("end_date") is not None
                    and all(x and x["inspection_date"] and str(x["inspection_date"]) < str(ev["start_date"])
                            for x in (before_pci, before_pqi))
                    and all(x and x["inspection_date"] and str(x["inspection_date"]) > str(ev["end_date"])
                            for x in (after_pci, after_pqi))
                )
                has_full_4_deltas = all(x is not None for x in (d_pci, d_rqi, d_rdi, d_sri))

                if ev["event_status"] == "conflict" or tl["has_conflicting_event_on_segment"]:
                    q_grade = "D"
                    q_subtier = "D_conflict_event"
                elif ev["treatment_review_status"] != "approved":
                    q_grade = "C"
                    q_subtier = "C_unverified_treatment_process"
                elif allow_delta and d_pci is not None:
                    if has_exact_verified_dates and has_full_4_deltas and pre_trf is not None:
                        q_grade = "A"
                        q_subtier = "A_verified_exact_date_complete"
                    elif has_full_4_deltas:
                        q_grade = "B"
                        q_subtier = "B1_year_clear_full_pqi_pci"
                    else:
                        q_grade = "B"
                        q_subtier = "B2_year_clear_pci_complete_partial_pqi"
                else:
                    q_grade = "C"
                    if tl["before_status"] == "clear_before_by_year" and tl["after_status"] == "no_post_inspection_yet":
                        q_subtier = "C1_pre_clear_post_pending_2025"
                    elif tl["before_status"] == "no_prior_inspection_in_dataset":
                        q_subtier = "C2_post_only_no_prior_survey"
                    elif any(x["reported_year"] == before_year for x in prior_evts):
                        q_subtier = "C_prior_maintenance_in_baseline_year"
                    elif tl["has_intervening_event_before_to_after"]:
                        q_subtier = "C3_intervening_maintenance_between_surveys"
                    else:
                        q_subtier = "C4_order_or_metrics_incomplete"

                src_pairs = event_seg_sources.get((ev_id, seg_id)) or event_sources.get(ev_id, [])
                primary_src_id = src_pairs[0][0] if src_pairs else None
                primary_src_loc = src_pairs[0][1] if src_pairs else ev["sample_source_locator"]

                sub_rec: dict[str, Any] = {
                    "id": sub_case_id,
                    "case_id": sub_case_id,
                    "knowledge_kind": "descriptive_case",
                    "case_level": "unit_subcase",
                    "parent_case_id": parent_case_id,
                    "case_group_id": cgrp_id,
                    "spatial_eval_block_id": eblk_id,
                    "group_nature": "candidate_group",
                    "is_confirmed_contract": False,
                    "is_causal_effect_claimed": False,
                    "event_id": ev_id,
                    "route_id": ev["route_id"],
                    "route_display_name": rt["display_name"],
                    "spatial_granularity": "lane_segment",
                    "direction_code": ev["direction_code"],
                    "lane_code": seg_obj["lane_code"],
                    "segment_id": seg_id,
                    "start_stake_m": float(seg_obj["start_stake_m"]),
                    "end_stake_m": float(seg_obj["end_stake_m"]),
                    "length_m": float(seg_obj["segment_length_m"]),
                    "coverage_ratio": float(mm["coverage_ratio"]),
                    # --- Compartment 1: Pre-Decision Knowable Features (pre_*) ---
                    "decision_cutoff_year": decision_cutoff_year,
                    "pre_service_age_years": service_age,
                    "pre_pavement_type": pre_pavement_type,
                    "pre_structure_id": st_info.get("structure_id"),
                    "pre_structure_category": st_info.get("structure_category") or "unknown",
                    "pre_base_category": st_info.get("base_category"),
                    "pre_surface_thickness_cm": st_info.get("surface_thickness_cm"),
                    "pre_base_thickness_cm": st_info.get("base_thickness_cm"),
                    "pre_wearing_material_code": st_info.get("wearing_material_code"),
                    "pre_wearing_material_name": st_info.get("wearing_material_name"),
                    "pre_base_material_code": st_info.get("base_material_code"),
                    "pre_has_structure_thickness_conflict": bool(st_info.get("has_thickness_conflict", False)),
                    "pre_traffic_record_id": pre_trf["traffic_record_id"] if pre_trf else None,
                    "pre_traffic_year": int(pre_trf["traffic_year"]) if pre_trf else None,
                    "pre_traffic_granularity": pre_trf["source_granularity"] if pre_trf else None,
                    "pre_natural_traffic_veh_per_day": pre_trf["natural_traffic_veh_per_day"] if pre_trf else None,
                    "pre_heavy_vehicle_veh_per_day": pre_trf["heavy_vehicle_veh_per_day"] if pre_trf else None,
                    "pre_heavy_vehicle_ratio_pct": pre_trf["heavy_vehicle_ratio_pct"] if pre_trf else None,
                    "pre_prior_treatment_count": len(prior_evts),
                    "pre_latest_prior_year": int(prior_evts[-1]["reported_year"]) if prior_evts else None,
                    "pre_latest_prior_treatment_id": prior_evts[-1]["treatment_id"] if prior_evts else None,
                    "before_status": tl["before_status"],
                    "before_eval_year": before_year,
                    "before_year_gap": abs(ev["reported_year"] - before_year) if before_year is not None else None,
                    "before_pqi_inspection_id": before_pqi["inspection_id"] if before_pqi else None,
                    "before_pci_inspection_id": before_pci["inspection_id"] if before_pci else None,
                    "pre_pqi": pre_pqi_v,
                    "pre_pci_standard": pre_pci_v,
                    "pre_pci_repaired": pre_pci_rep_v,
                    "pre_rqi": pre_rqi_v,
                    "pre_rdi": pre_rdi_v,
                    "pre_sri": pre_sri_v,
                    "pre_pssi": pre_pssi_v,
                    "pre_distress_observation_status": (
                        before_pci["distress_observation_status"] if before_pci else "not_surveyed_before"
                    ),
                    "pre_distress_items_json": json.dumps(pre_dist_items, ensure_ascii=False),
                    "pre_distress_summary_text": pre_dist_txt,
                    # --- Compartment 2: Applied Historical Measure (act_*) ---
                    "reported_year": int(ev["reported_year"]),
                    "date_precision": ev["date_precision"],
                    "available_time_status": ev["available_time_status"],
                    "treatment_id": ev["treatment_id"],
                    "treatment_standard_name": trt_name_map[ev["treatment_id"]],
                    "treatment_category_id": trt_cat_map[ev["treatment_id"]],
                    "raw_measure_name": ev["raw_measure_name"],
                    "reported_thickness_cm": ev["thickness_cm"],
                    "gradation_code": ev["gradation_code"],
                    "event_status": ev["event_status"],
                    "conflict_reason": ev["conflict_reason"],
                    # --- Compartment 3: Post-Maintenance Observations & Trajectory (post_* / obs_delta_*) ---
                    "same_year_order_status": tl["same_year_order_status"],
                    "temporal_candidates_json": json.dumps({
                        key: tl[key] for key in ("same_year_pqi_inspection_id", "same_year_pci_inspection_id",
                                                 "nearest_before_pqi_id", "nearest_before_pci_id",
                                                 "first_after_pqi_id", "first_after_pci_id")
                        if tl[key] is not None
                    }),
                    "after_status": tl["after_status"],
                    "after_eval_year": after_year,
                    "after_year_gap": abs(ev["reported_year"] - after_year) if after_year is not None else None,
                    "after_pqi_inspection_id": after_pqi["inspection_id"] if after_pqi else None,
                    "after_pci_inspection_id": after_pci["inspection_id"] if after_pci else None,
                    "post_pqi": post_pqi_v,
                    "post_pci_standard": post_pci_v,
                    "post_rqi": post_rqi_v,
                    "post_rdi": post_rdi_v,
                    "post_sri": post_sri_v,
                    "post_pssi": post_pssi_v,
                    "post_distress_items_json": json.dumps(post_dist_items, ensure_ascii=False),
                    "post_distress_summary_text": post_dist_txt,
                    "can_compute_observational_delta": allow_delta,
                    "observed_pqi_delta": d_pqi,
                    "observed_pci_delta": d_pci,
                    "observed_rqi_delta": d_rqi,
                    "observed_rdi_delta": d_rdi,
                    "observed_sri_delta": d_sri,
                    "re_maintenance_year": re_maint_year,
                    "re_maintenance_treatment_id": re_maint_trt,
                    "truncation_status": trunc_status,
                    "subsequent_trajectory_json": json.dumps(trajectory, ensure_ascii=False),
                    # --- Quality & Provenance ---
                    "case_quality_grade": q_grade,
                    "quality_subtier": q_subtier,
                    "eligible_for_formal_recommendation_retrieval": q_grade in {"A", "B"},
                    "eligible_for_pre_state_similarity_pool": (
                        q_grade in {"A", "B"}
                    ),
                    "primary_source_record_id": primary_src_id,
                    "primary_source_locator": primary_src_loc,
                    "source_record_ids_json": json.dumps([p[0] for p in src_pairs], ensure_ascii=False),
                    "transform_version": CASE_TRANSFORM_VERSION,
                }
                # Only timestamped, contemporaneously available observations can enter a historical query.
                strict_features = {}
                for observation, keys in ((before_pci, ("pci_standard", "pci_repaired")),
                                          (before_pqi, ("pqi", "rqi", "rdi", "sri", "pssi"))):
                    if observation:
                        available, _ = filter_records_as_of(
                            [observation], decision_cutoff_year, as_of_date=f"{decision_cutoff_year}-12-31",
                            valid_date_field="inspection_date", available_date_field="available_date", mode="strict_as_of"
                        )
                        if available:
                            strict_features.update({k: observation[k] for k in keys if observation[k] is not None})
                sub_rec["strict_features_json"] = json.dumps(strict_features)
                pre_txt = _build_pre_decision_query_text(sub_rec)
                full_txt = _build_full_case_audit_summary(sub_rec, pre_txt)
                sub_rec["summary_text"] = full_txt

                unit_subcases.append(sub_rec)
                child_subcases_for_parent.append(sub_rec)
                case_summaries.append(
                    {
                        "case_id": sub_case_id,
                        "case_level": "unit_subcase",
                        "case_group_id": cgrp_id,
                        "spatial_eval_block_id": eblk_id,
                        "route_id": ev["route_id"],
                        "segment_id": seg_id,
                        "reported_year": int(ev["reported_year"]),
                        "case_quality_grade": q_grade,
                        "quality_subtier": q_subtier,
                        "pre_decision_query_text": json.dumps(strict_features, ensure_ascii=False) if strict_features else None,
                        "retrospective_pre_state_text": pre_txt,
                        "full_case_audit_summary": full_txt,
                        "primary_source_locator": primary_src_loc,
                    }
                )

                map_seq += 1
                case_segment_mappings.append(
                    {
                        "case_seg_map_id": f"CSMAP_{map_seq:06d}",
                        "case_id": sub_case_id,
                        "parent_case_id": parent_case_id,
                        "case_level": "unit_subcase",
                        "case_group_id": cgrp_id,
                        "event_id": ev_id,
                        "segment_id": seg_id,
                        "route_id": ev["route_id"],
                        "mapping_role": "exact_lane_unit_subcase",
                        "overlap_length_m": float(mm["overlap_length_m"]),
                        "coverage_ratio": float(mm["coverage_ratio"]),
                        "confidence_status": mm["confidence_status"],
                        "case_quality_grade": q_grade,
                        "transform_version": CASE_TRANSFORM_VERSION,
                    }
                )

        # Also map parent corridor case to all affected segments in case_segment_mapping
        for mm in ev_maps:
            map_seq += 1
            case_segment_mappings.append(
                {
                    "case_seg_map_id": f"CSMAP_{map_seq:06d}",
                    "case_id": parent_case_id,
                    "parent_case_id": parent_case_id,
                    "case_level": "parent_corridor_case",
                    "case_group_id": cgrp_id,
                    "event_id": ev_id,
                    "segment_id": mm["segment_id"],
                    "route_id": ev["route_id"],
                    "mapping_role": (
                        "parent_lane_corridor_extent"
                        if ev["spatial_granularity"] == "lane_segment"
                        else "parent_direction_mqi_candidate_extent"
                    ),
                    "overlap_length_m": float(mm["overlap_length_m"]),
                    "coverage_ratio": float(mm["coverage_ratio"]),
                    "confidence_status": mm["confidence_status"],
                    "case_quality_grade": "D" if ev["event_status"] == "conflict" else "C",  # updated below
                    "transform_version": CASE_TRANSFORM_VERSION,
                }
            )

        # Aggregate parent corridor case from its constituent unit subcases (or direction-level metadata)
        p_src_pairs = event_sources.get(ev_id, [])
        p_src_id = p_src_pairs[0][0] if p_src_pairs else None
        p_src_loc = p_src_pairs[0][1] if p_src_pairs else ev["sample_source_locator"]

        first_seg_id = ev_maps[0]["segment_id"] if ev_maps else None
        rep_st = seg_structures.get(first_seg_id, {}) if first_seg_id else {}

        if child_subcases_for_parent:
            child_grades = {c["case_quality_grade"] for c in child_subcases_for_parent}
            if "D" in child_grades or ev["event_status"] == "conflict":
                p_grade = "D"
                p_subtier = "D_conflict_corridor"
            elif child_grades == {"A"}:
                p_grade = "A"
                p_subtier = "A_verified_corridor"
            elif child_grades <= {"A", "B"}:
                p_grade = "B"
                p_subtier = (
                    "B1_corridor_with_full_pqi_pci"
                    if any(c["quality_subtier"] == "B1_year_clear_full_pqi_pci" for c in child_subcases_for_parent)
                    else "B2_corridor_pci_complete_partial_pqi"
                )
            else:
                p_grade = "C"
                p_subtier = "C_mixed_corridor" if len(child_grades) > 1 else child_subcases_for_parent[0]["quality_subtier"]

            valid_delta_children = [c for c in child_subcases_for_parent if c["can_compute_observational_delta"]]
            p_allow_delta = len(valid_delta_children) > 0 and p_grade in {"A", "B"}
            b_years = [c["before_eval_year"] for c in child_subcases_for_parent if c["before_eval_year"] is not None]
            a_years = [c["after_eval_year"] for c in child_subcases_for_parent if c["after_eval_year"] is not None]
            p_before_year = max(b_years) if b_years else None
            p_after_year = min(a_years) if a_years else None

            p_pre_pqi = _mean_or_none([c["pre_pqi"] for c in child_subcases_for_parent])
            p_pre_pci = _mean_or_none([c["pre_pci_standard"] for c in child_subcases_for_parent])
            p_pre_pci_rep = _mean_or_none([c["pre_pci_repaired"] for c in child_subcases_for_parent])
            p_pre_rqi = _mean_or_none([c["pre_rqi"] for c in child_subcases_for_parent])
            p_pre_rdi = _mean_or_none([c["pre_rdi"] for c in child_subcases_for_parent])
            p_pre_sri = _mean_or_none([c["pre_sri"] for c in child_subcases_for_parent])
            p_pre_pssi = _mean_or_none([c["pre_pssi"] for c in child_subcases_for_parent])

            p_post_pqi = _mean_or_none([c["post_pqi"] for c in child_subcases_for_parent])
            p_post_pci = _mean_or_none([c["post_pci_standard"] for c in child_subcases_for_parent])
            p_post_rqi = _mean_or_none([c["post_rqi"] for c in child_subcases_for_parent])
            p_post_rdi = _mean_or_none([c["post_rdi"] for c in child_subcases_for_parent])
            p_post_sri = _mean_or_none([c["post_sri"] for c in child_subcases_for_parent])
            p_post_pssi = _mean_or_none([c["post_pssi"] for c in child_subcases_for_parent])

            p_dpqi = _mean_or_none([c["observed_pqi_delta"] for c in valid_delta_children]) if p_allow_delta else None
            p_dpci = _mean_or_none([c["observed_pci_delta"] for c in valid_delta_children]) if p_allow_delta else None
            p_drqi = _mean_or_none([c["observed_rqi_delta"] for c in valid_delta_children]) if p_allow_delta else None
            p_drdi = _mean_or_none([c["observed_rdi_delta"] for c in valid_delta_children]) if p_allow_delta else None
            p_dsri = _mean_or_none([c["observed_sri_delta"] for c in valid_delta_children]) if p_allow_delta else None

            c0 = child_subcases_for_parent[0]
            p_cutoff = c0["decision_cutoff_year"]
            p_age = c0["pre_service_age_years"]
            surface_types = {c["pre_pavement_type"] for c in child_subcases_for_parent}
            p_ptype = next(iter(surface_types)) if len(surface_types) == 1 else "mixed"
            # A section count can be shared by many units. Only publish a corridor value
            # when every unit points at the same annual record; otherwise consult its children.
            traffic_ids = {c["pre_traffic_record_id"] for c in child_subcases_for_parent}
            shared = c0 if len(traffic_ids) == 1 and None not in traffic_ids else {}
            p_trf_yr = shared.get("pre_traffic_year")
            p_trf_gran = shared.get("pre_traffic_granularity")
            p_trf_flow = shared.get("pre_natural_traffic_veh_per_day")
            p_trf_heavy = shared.get("pre_heavy_vehicle_veh_per_day")
            p_trf_ratio = shared.get("pre_heavy_vehicle_ratio_pct")
            if len({c["pre_structure_id"] for c in child_subcases_for_parent}) > 1:
                rep_st = {}
            prior_by_id = {e["event_id"]: e for c in child_subcases_for_parent
                           for e in seg_lane_events[c["segment_id"]]
                           if e["reported_year"] <= p_cutoff and e["event_status"] != "conflict"}
            latest = max(prior_by_id.values(), key=lambda e: (e["reported_year"], e["event_id"]), default={})
            p_prior_cnt = len(prior_by_id)
            p_prior_yr = latest.get("reported_year")
            p_prior_trt = latest.get("treatment_id")
            p_before_status = c0["before_status"] if len({c["before_status"] for c in child_subcases_for_parent}) == 1 else "mixed_unit_status"
            p_after_status = c0["after_status"] if len({c["after_status"] for c in child_subcases_for_parent}) == 1 else "mixed_unit_status"
            p_same_status = c0["same_year_order_status"] if len({c["same_year_order_status"] for c in child_subcases_for_parent}) == 1 else "mixed_unit_status"
            p_trunc = c0["truncation_status"] if len({c["truncation_status"] for c in child_subcases_for_parent}) == 1 else "mixed_unit_censoring"
            p_remaint_yr = min(
                [c["re_maintenance_year"] for c in child_subcases_for_parent if c["re_maintenance_year"] is not None],
                default=None,
            )
            p_dist_txt = f"涵盖{len(child_subcases_for_parent)}个百米子案例均值汇总"
        else:
            # Direction-level MQI candidate parent case (unknown lane)
            p_grade = "D" if ev["event_status"] == "conflict" else "C"
            p_subtier = "D_conflict_direction_mqi" if p_grade == "D" else "C5_direction_mqi_unknown_lane"
            p_allow_delta = False
            p_before_year = None
            p_after_year = None
            p_pre_pqi = p_pre_pci = p_pre_pci_rep = p_pre_rqi = p_pre_rdi = p_pre_sri = p_pre_pssi = None
            p_post_pqi = p_post_pci = p_post_rqi = p_post_rdi = p_post_sri = p_post_pssi = None
            p_dpqi = p_dpci = p_drqi = p_drdi = p_dsri = None
            p_cutoff = int(ev["reported_year"]) - 1
            p_age = max(0, p_cutoff - int(rt["opening_year"]))
            structure_ids = {seg_structures.get(m["segment_id"], {}).get("structure_id") for m in ev_maps}
            if len(structure_ids) != 1:
                rep_st = {}
            p_ptype = rep_st.get("pavement_type") or "unknown"
            candidate_traffic = [
                next((t for t in seg_traffic.get(m["segment_id"], []) if t["traffic_year"] <= p_cutoff), {})
                for m in ev_maps
            ]
            traffic_ids = {t.get("traffic_record_id") for t in candidate_traffic}
            pre_trf = candidate_traffic[0] if len(traffic_ids) == 1 and None not in traffic_ids else None
            p_trf_yr = int(pre_trf["traffic_year"]) if pre_trf else None
            p_trf_gran = pre_trf["source_granularity"] if pre_trf else None
            p_trf_flow = pre_trf["natural_traffic_veh_per_day"] if pre_trf else None
            p_trf_heavy = pre_trf["heavy_vehicle_veh_per_day"] if pre_trf else None
            p_trf_ratio = pre_trf["heavy_vehicle_ratio_pct"] if pre_trf else None
            p_prior_cnt = 0
            p_prior_yr = None
            p_prior_trt = None
            p_before_status = "direction_level_no_lane_pre_test"
            p_after_status = "direction_level_no_lane_post_test"
            p_same_status = "direction_level_unknown_lane"
            p_trunc = "direction_level_no_lane_trajectory"
            p_remaint_yr = None
            p_dist_txt = "MQI方向级标注（未知具体施工车道，不伪造百米车道前测病害）"

        # Update parent grade in case_segment_mappings
        for idx_m in range(len(case_segment_mappings) - len(ev_maps), len(case_segment_mappings)):
            case_segment_mappings[idx_m]["case_quality_grade"] = p_grade

        par_rec: dict[str, Any] = {
            "id": parent_case_id,
            "case_id": parent_case_id,
            "knowledge_kind": "descriptive_case",
            "case_level": "parent_corridor_case",
            "parent_case_id": None,
            "case_group_id": cgrp_id,
            "spatial_eval_block_id": eblk_id,
            "group_nature": "candidate_group",
            "is_confirmed_contract": False,
            "is_causal_effect_claimed": False,
            "event_id": ev_id,
            "route_id": ev["route_id"],
            "route_display_name": rt["display_name"],
            "spatial_granularity": ev["spatial_granularity"],
            "direction_code": ev["direction_code"],
            "lane_code": ev["lane_code"],
            "segment_id": None,
            "start_stake_m": float(ev["start_stake_m"]),
            "end_stake_m": float(ev["end_stake_m"]),
            "length_m": float(ev["interval_length_m"]),
            "coverage_ratio": 1.0,
            "decision_cutoff_year": p_cutoff,
            "pre_service_age_years": p_age,
            "pre_pavement_type": p_ptype,
            "pre_structure_id": rep_st.get("structure_id"),
            "pre_structure_category": rep_st.get("structure_category") or "unknown",
            "pre_base_category": rep_st.get("base_category"),
            "pre_surface_thickness_cm": rep_st.get("surface_thickness_cm"),
            "pre_base_thickness_cm": rep_st.get("base_thickness_cm"),
            "pre_wearing_material_code": rep_st.get("wearing_material_code"),
            "pre_wearing_material_name": rep_st.get("wearing_material_name"),
            "pre_base_material_code": rep_st.get("base_material_code"),
            "pre_has_structure_thickness_conflict": bool(rep_st.get("has_thickness_conflict", False)),
            "pre_traffic_record_id": shared.get("pre_traffic_record_id") if child_subcases_for_parent else (pre_trf or {}).get("traffic_record_id"),
            "pre_traffic_year": p_trf_yr,
            "pre_traffic_granularity": p_trf_gran,
            "pre_natural_traffic_veh_per_day": p_trf_flow,
            "pre_heavy_vehicle_veh_per_day": p_trf_heavy,
            "pre_heavy_vehicle_ratio_pct": p_trf_ratio,
            "pre_prior_treatment_count": p_prior_cnt,
            "pre_latest_prior_year": p_prior_yr,
            "pre_latest_prior_treatment_id": p_prior_trt,
            "before_status": p_before_status,
            "before_eval_year": p_before_year,
            "before_year_gap": (int(ev["reported_year"]) - p_before_year) if p_before_year is not None else None,
            "before_pqi_inspection_id": None,
            "before_pci_inspection_id": None,
            "pre_pqi": p_pre_pqi,
            "pre_pci_standard": p_pre_pci,
            "pre_pci_repaired": p_pre_pci_rep,
            "pre_rqi": p_pre_rqi,
            "pre_rdi": p_pre_rdi,
            "pre_sri": p_pre_sri,
            "pre_pssi": p_pre_pssi,
            "pre_distress_observation_status": "corridor_aggregated" if child_subcases_for_parent else "not_applicable_direction_mqi",
            "pre_distress_items_json": "[]",
            "pre_distress_summary_text": p_dist_txt,
            "reported_year": int(ev["reported_year"]),
            "date_precision": ev["date_precision"],
            "available_time_status": ev["available_time_status"],
            "treatment_id": ev["treatment_id"],
            "treatment_standard_name": trt_name_map[ev["treatment_id"]],
            "treatment_category_id": trt_cat_map[ev["treatment_id"]],
            "raw_measure_name": ev["raw_measure_name"],
            "reported_thickness_cm": ev["thickness_cm"],
            "gradation_code": ev["gradation_code"],
            "event_status": ev["event_status"],
            "conflict_reason": ev["conflict_reason"],
            "same_year_order_status": p_same_status,
            "temporal_candidates_json": "{}",
            "after_status": p_after_status,
            "after_eval_year": p_after_year,
            "after_year_gap": (p_after_year - int(ev["reported_year"])) if p_after_year is not None else None,
            "after_pqi_inspection_id": None,
            "after_pci_inspection_id": None,
            "post_pqi": p_post_pqi,
            "post_pci_standard": p_post_pci,
            "post_rqi": p_post_rqi,
            "post_rdi": p_post_rdi,
            "post_sri": p_post_sri,
            "post_pssi": p_post_pssi,
            "post_distress_items_json": "[]",
            "post_distress_summary_text": "工程区间级汇总",
            "can_compute_observational_delta": p_allow_delta,
            "observed_pqi_delta": p_dpqi,
            "observed_pci_delta": p_dpci,
            "observed_rqi_delta": p_drqi,
            "observed_rdi_delta": p_drdi,
            "observed_sri_delta": p_dsri,
            "re_maintenance_year": p_remaint_yr,
            "re_maintenance_treatment_id": None,
            "truncation_status": p_trunc,
            "subsequent_trajectory_json": "[]",
            "case_quality_grade": p_grade,
            "quality_subtier": p_subtier,
            "eligible_for_formal_recommendation_retrieval": p_grade in {"A", "B"},
            "eligible_for_pre_state_similarity_pool": (
                p_grade in {"A", "B"}
            ),
            "primary_source_record_id": p_src_id,
            "primary_source_locator": p_src_loc,
            "source_record_ids_json": json.dumps([p[0] for p in p_src_pairs], ensure_ascii=False),
            "transform_version": CASE_TRANSFORM_VERSION,
        }
        par_rec["strict_features_json"] = "{}"  # 父区间未提供独立的同时期可用性证据。
        par_pre_txt = _build_pre_decision_query_text(par_rec)
        par_full_txt = _build_full_case_audit_summary(par_rec, par_pre_txt)
        par_rec["summary_text"] = par_full_txt

        parent_cases.append(par_rec)
        case_summaries.append(
            {
                "case_id": parent_case_id,
                "case_level": "parent_corridor_case",
                "case_group_id": cgrp_id,
                "spatial_eval_block_id": eblk_id,
                "route_id": ev["route_id"],
                "segment_id": None,
                "reported_year": int(ev["reported_year"]),
                "case_quality_grade": p_grade,
                "quality_subtier": p_subtier,
                "pre_decision_query_text": None,
                "retrospective_pre_state_text": par_pre_txt,
                "full_case_audit_summary": par_full_txt,
                "primary_source_locator": p_src_loc,
            }
        )

    all_cases = parent_cases + unit_subcases

    # ----------------------------------------------------------------------
    # 4. Validate 100% of MaintenanceCase nodes against P3 Ontology Schema!
    # ----------------------------------------------------------------------
    mc_spec = schema["entities"]["MaintenanceCase"]
    mc_allowed = fields(schema, mc_spec, True)
    for c_rec in all_cases:
        proj = {k: v for k, v in c_rec.items() if k in mc_allowed and v is not None}
        proj["knowledge_kind"] = mc_spec["default_knowledge_kind"]
        validate_values(schema, mc_spec, proj, node=True)

    # ----------------------------------------------------------------------
    # 5. Build Structured JSONL (explicitly partitioned to prevent leakage!) + Parquet + DuckDB
    # ----------------------------------------------------------------------
    structured_jsonl_cases: list[dict[str, Any]] = []
    for c_rec in all_cases:
        structured_jsonl_cases.append(
            {
                "case_id": c_rec["case_id"],
                "case_level": c_rec["case_level"],
                "parent_case_id": c_rec["parent_case_id"],
                "case_group_id": c_rec["case_group_id"],
                "spatial_eval_block_id": c_rec["spatial_eval_block_id"],
                "group_nature": c_rec["group_nature"],
                "is_confirmed_contract": False,
                "case_quality_grade": c_rec["case_quality_grade"],
                "quality_subtier": c_rec["quality_subtier"],
                "eligible_for_formal_recommendation_retrieval": c_rec["eligible_for_formal_recommendation_retrieval"],
                "decision_time_retrieval_features": json.loads(c_rec["strict_features_json"]),
                "retrospective_pre_state_features": {
                    "route_id": c_rec["route_id"],
                    "route_display_name": c_rec["route_display_name"],
                    "spatial_granularity": c_rec["spatial_granularity"],
                    "direction_code": c_rec["direction_code"],
                    "lane_code": c_rec["lane_code"],
                    "segment_id": c_rec["segment_id"],
                    "start_stake_m": c_rec["start_stake_m"],
                    "end_stake_m": c_rec["end_stake_m"],
                    "length_m": c_rec["length_m"],
                    "decision_cutoff_year": c_rec["decision_cutoff_year"],
                    "pre_service_age_years": c_rec["pre_service_age_years"],
                    "pre_pavement_type": c_rec["pre_pavement_type"],
                    "pre_structure_category": c_rec["pre_structure_category"],
                    "pre_base_category": c_rec["pre_base_category"],
                    "pre_surface_thickness_cm": c_rec["pre_surface_thickness_cm"],
                    "pre_base_thickness_cm": c_rec["pre_base_thickness_cm"],
                    "pre_wearing_material_code": c_rec["pre_wearing_material_code"],
                    "pre_base_material_code": c_rec["pre_base_material_code"],
                    "pre_traffic_year": c_rec["pre_traffic_year"],
                    "pre_natural_traffic_veh_per_day": c_rec["pre_natural_traffic_veh_per_day"],
                    "pre_heavy_vehicle_ratio_pct": c_rec["pre_heavy_vehicle_ratio_pct"],
                    "pre_prior_treatment_count": c_rec["pre_prior_treatment_count"],
                    "pre_latest_prior_year": c_rec["pre_latest_prior_year"],
                    "pre_latest_prior_treatment_id": c_rec["pre_latest_prior_treatment_id"],
                    "before_status": c_rec["before_status"],
                    "before_eval_year": c_rec["before_eval_year"],
                    "pre_pqi": c_rec["pre_pqi"],
                    "pre_pci_standard": c_rec["pre_pci_standard"],
                    "pre_rqi": c_rec["pre_rqi"],
                    "pre_rdi": c_rec["pre_rdi"],
                    "pre_sri": c_rec["pre_sri"],
                    "pre_pssi": c_rec["pre_pssi"],
                    "pre_distress_observation_status": c_rec["pre_distress_observation_status"],
                    "pre_distress_items": json.loads(c_rec["pre_distress_items_json"]),
                },
                "historical_action_and_post_observations": {
                    "event_id": c_rec["event_id"],
                    "reported_year": c_rec["reported_year"],
                    "date_precision": c_rec["date_precision"],
                    "available_time_status": c_rec["available_time_status"],
                    "treatment_id": c_rec["treatment_id"],
                    "treatment_standard_name": c_rec["treatment_standard_name"],
                    "raw_measure_name": c_rec["raw_measure_name"],
                    "reported_thickness_cm": c_rec["reported_thickness_cm"],
                    "event_status": c_rec["event_status"],
                    "conflict_reason": c_rec["conflict_reason"],
                    "temporal_candidate_ids": json.loads(c_rec["temporal_candidates_json"]),
                    "same_year_order_status": c_rec["same_year_order_status"],
                    "after_status": c_rec["after_status"],
                    "after_eval_year": c_rec["after_eval_year"],
                    "post_pqi": c_rec["post_pqi"],
                    "post_pci_standard": c_rec["post_pci_standard"],
                    "post_rqi": c_rec["post_rqi"],
                    "post_rdi": c_rec["post_rdi"],
                    "post_sri": c_rec["post_sri"],
                    "is_causal_effect_claimed": False,
                    "can_compute_observational_delta": c_rec["can_compute_observational_delta"],
                    "observed_pqi_delta": c_rec["observed_pqi_delta"],
                    "observed_pci_delta": c_rec["observed_pci_delta"],
                    "observed_rqi_delta": c_rec["observed_rqi_delta"],
                    "observed_rdi_delta": c_rec["observed_rdi_delta"],
                    "observed_sri_delta": c_rec["observed_sri_delta"],
                    "re_maintenance_year": c_rec["re_maintenance_year"],
                    "truncation_status": c_rec["truncation_status"],
                    "subsequent_trajectory": json.loads(c_rec["subsequent_trajectory_json"]),
                },
                "provenance": {
                    "primary_source_record_id": c_rec["primary_source_record_id"],
                    "primary_source_locator": c_rec["primary_source_locator"],
                    "source_record_ids": json.loads(c_rec["source_record_ids_json"]),
                    "transform_version": CASE_TRANSFORM_VERSION,
                },
            }
        )


    cases_arrow_schema = pa.schema(
        [
            ("id", pa.string()),
            ("case_id", pa.string()),
            ("knowledge_kind", pa.string()),
            ("case_level", pa.string()),
            ("parent_case_id", pa.string()),
            ("case_group_id", pa.string()),
            ("spatial_eval_block_id", pa.string()),
            ("group_nature", pa.string()),
            ("is_confirmed_contract", pa.bool_()),
            ("is_causal_effect_claimed", pa.bool_()),
            ("event_id", pa.string()),
            ("route_id", pa.string()),
            ("route_display_name", pa.string()),
            ("spatial_granularity", pa.string()),
            ("direction_code", pa.string()),
            ("lane_code", pa.string()),
            ("segment_id", pa.string()),
            ("start_stake_m", pa.float64()),
            ("end_stake_m", pa.float64()),
            ("length_m", pa.float64()),
            ("coverage_ratio", pa.float64()),
            ("strict_features_json", pa.string()),
            ("decision_cutoff_year", pa.int64()),
            ("pre_service_age_years", pa.int64()),
            ("pre_pavement_type", pa.string()),
            ("pre_structure_id", pa.string()),
            ("pre_structure_category", pa.string()),
            ("pre_base_category", pa.string()),
            ("pre_surface_thickness_cm", pa.float64()),
            ("pre_base_thickness_cm", pa.float64()),
            ("pre_wearing_material_code", pa.string()),
            ("pre_wearing_material_name", pa.string()),
            ("pre_base_material_code", pa.string()),
            ("pre_has_structure_thickness_conflict", pa.bool_()),
            ("pre_traffic_record_id", pa.string()),
            ("pre_traffic_year", pa.int64()),
            ("pre_traffic_granularity", pa.string()),
            ("pre_natural_traffic_veh_per_day", pa.float64()),
            ("pre_heavy_vehicle_veh_per_day", pa.float64()),
            ("pre_heavy_vehicle_ratio_pct", pa.float64()),
            ("pre_prior_treatment_count", pa.int64()),
            ("pre_latest_prior_year", pa.int64()),
            ("pre_latest_prior_treatment_id", pa.string()),
            ("before_status", pa.string()),
            ("before_eval_year", pa.int64()),
            ("before_year_gap", pa.int64()),
            ("before_pqi_inspection_id", pa.string()),
            ("before_pci_inspection_id", pa.string()),
            ("pre_pqi", pa.float64()),
            ("pre_pci_standard", pa.float64()),
            ("pre_pci_repaired", pa.float64()),
            ("pre_rqi", pa.float64()),
            ("pre_rdi", pa.float64()),
            ("pre_sri", pa.float64()),
            ("pre_pssi", pa.float64()),
            ("pre_distress_observation_status", pa.string()),
            ("pre_distress_items_json", pa.string()),
            ("pre_distress_summary_text", pa.string()),
            ("reported_year", pa.int64()),
            ("date_precision", pa.string()),
            ("available_time_status", pa.string()),
            ("treatment_id", pa.string()),
            ("treatment_standard_name", pa.string()),
            ("treatment_category_id", pa.string()),
            ("raw_measure_name", pa.string()),
            ("reported_thickness_cm", pa.float64()),
            ("gradation_code", pa.string()),
            ("event_status", pa.string()),
            ("conflict_reason", pa.string()),
            ("same_year_order_status", pa.string()),
            ("temporal_candidates_json", pa.string()),
            ("after_status", pa.string()),
            ("after_eval_year", pa.int64()),
            ("after_year_gap", pa.int64()),
            ("after_pqi_inspection_id", pa.string()),
            ("after_pci_inspection_id", pa.string()),
            ("post_pqi", pa.float64()),
            ("post_pci_standard", pa.float64()),
            ("post_rqi", pa.float64()),
            ("post_rdi", pa.float64()),
            ("post_sri", pa.float64()),
            ("post_pssi", pa.float64()),
            ("post_distress_items_json", pa.string()),
            ("post_distress_summary_text", pa.string()),
            ("can_compute_observational_delta", pa.bool_()),
            ("observed_pqi_delta", pa.float64()),
            ("observed_pci_delta", pa.float64()),
            ("observed_rqi_delta", pa.float64()),
            ("observed_rdi_delta", pa.float64()),
            ("observed_sri_delta", pa.float64()),
            ("re_maintenance_year", pa.int64()),
            ("re_maintenance_treatment_id", pa.string()),
            ("truncation_status", pa.string()),
            ("subsequent_trajectory_json", pa.string()),
            ("case_quality_grade", pa.string()),
            ("quality_subtier", pa.string()),
            ("eligible_for_formal_recommendation_retrieval", pa.bool_()),
            ("eligible_for_pre_state_similarity_pool", pa.bool_()),
            ("primary_source_record_id", pa.string()),
            ("primary_source_locator", pa.string()),
            ("source_record_ids_json", pa.string()),
            ("summary_text", pa.string()),
            ("transform_version", pa.string()),
        ]
    )
    csmap_arrow_schema = pa.schema(
        [
            ("case_seg_map_id", pa.string()),
            ("case_id", pa.string()),
            ("parent_case_id", pa.string()),
            ("case_level", pa.string()),
            ("case_group_id", pa.string()),
            ("event_id", pa.string()),
            ("segment_id", pa.string()),
            ("route_id", pa.string()),
            ("mapping_role", pa.string()),
            ("overlap_length_m", pa.float64()),
            ("coverage_ratio", pa.float64()),
            ("confidence_status", pa.string()),
            ("case_quality_grade", pa.string()),
            ("transform_version", pa.string()),
        ]
    )

    # ----------------------------------------------------------------------
    # 6. Spot-check real original Excel locators & Write Case Quality Report
    # ----------------------------------------------------------------------
    spot_checks: list[dict[str, Any]] = []
    rng = random.Random(20261130)
    sample_targets = [rng.choice(pool) for pool in (
        [c for c in unit_subcases if c["case_quality_grade"] == "B"],
        [c for c in unit_subcases if c["case_quality_grade"] == "C"],
        [c for c in unit_subcases if c["case_quality_grade"] == "D"],
        [c for c in parent_cases if c["lane_code"] is None],
    ) if pool]
    if unit_subcases:
        paired_child = rng.choice(unit_subcases)
        sample_targets.extend([paired_child, next(c for c in parent_cases if c["case_id"] == paired_child["parent_case_id"])])
    for st in [x for x in sample_targets if x is not None]:
        cell = fetch_excel_cell(project_root, st["primary_source_locator"])
        require(
            st["raw_measure_name"] in str(cell.value) and str(st["reported_year"]) in str(cell.value),
            f"Case spot check mismatch: {st['raw_measure_name']} not in {cell.value!r}",
        )
        spot_checks.append(
            {
                "case_id": st["case_id"],
                "case_level": st["case_level"],
                "grade": f"{st['case_quality_grade']} ({st['quality_subtier']})",
                "route_id": st["route_id"],
                "year": st["reported_year"],
                "measure": st["raw_measure_name"],
                "before_pci": st["pre_pci_standard"],
                "after_pci": st["post_pci_standard"],
                "delta_pci": st["observed_pci_delta"],
                "locator": st["primary_source_locator"],
                "verified_cell_text": str(cell.value).strip(),
            }
        )

    cases_res_dir = project_root / "results" / "cases"
    cases_res_dir.mkdir(parents=True, exist_ok=True)
    # Stage a complete revision. Restore the previous files if publication or DB commit fails.
    with TemporaryDirectory(dir=processed_dir, prefix=".case-build-") as folder:
        stage = Path(folder)
        _write_jsonl(stage / "maintenance_cases.jsonl", structured_jsonl_cases)
        _write_jsonl(stage / "case_summaries.jsonl", case_summaries)
        _write_case_quality_report(
            report_path=stage / "case_quality_report.md",
            parent_cases=parent_cases,
            unit_subcases=unit_subcases,
            group_meta=group_meta,
            eval_blocks_count=b_seq,
            mappings_count=len(case_segment_mappings),
            spot_checks=spot_checks,
            route_ids_all=sorted(routes),
            raw_groups=raw_groups,
            reference_groups=int(reference_groups),
        )

        with duckdb.connect(str(duckdb_path)) as rw_con, ExitStack() as restore:
            rw_con.begin()
            _sync_parquet_and_duckdb_table(rw_con, stage, "maintenance_cases", "case_id", all_cases, cases_arrow_schema)
            _sync_parquet_and_duckdb_table(rw_con, stage, "case_segment_mapping", "case_seg_map_id", case_segment_mappings, csmap_arrow_schema)
            for src in sorted(stage.iterdir()):
                dest = (cases_res_dir if src.suffix == ".md" else processed_dir) / src.name
                if dest.exists():
                    backup = stage / (src.name + ".previous")
                    dest.replace(backup)
                    restore.callback(backup.replace, dest)
                else:
                    restore.callback(dest.unlink, missing_ok=True)
                src.replace(dest)
            rw_con.commit()
            restore.pop_all()

    tot_grades = Counter(c["case_quality_grade"] for c in all_cases)
    sub_grades = Counter(c["case_quality_grade"] for c in unit_subcases)

    return CaseBuildSummary(
        transform_version=CASE_TRANSFORM_VERSION,
        raw_summary_groups_count=raw_groups,
        candidate_corridor_groups_count=len(group_meta),
        spatial_eval_blocks_count=b_seq,
        parent_cases_count=len(parent_cases),
        unit_subcases_count=len(unit_subcases),
        total_cases_count=len(all_cases),
        case_segment_mappings_count=len(case_segment_mappings),
        grade_counts_total={g: tot_grades.get(g, 0) for g in ("A", "B", "C", "D")},
        grade_counts_unit_subcases={g: sub_grades.get(g, 0) for g in ("A", "B", "C", "D")},
        grade_b_full_pqi_pci_subcases=sum(1 for c in unit_subcases if c["quality_subtier"] == "B1_year_clear_full_pqi_pci"),
        grade_b_pci_only_subcases=sum(1 for c in unit_subcases if c["quality_subtier"] == "B2_year_clear_pci_complete_partial_pqi"),
        cases_with_observational_delta=sum(1 for c in all_cases if c["can_compute_observational_delta"]),
    )


def _write_case_quality_report(
    report_path: Path,
    parent_cases: list[dict[str, Any]],
    unit_subcases: list[dict[str, Any]],
    group_meta: dict[str, dict[str, Any]],
    eval_blocks_count: int,
    mappings_count: int,
    spot_checks: list[dict[str, Any]],
    route_ids_all: list[str],
    raw_groups: int,
    reference_groups: int,
) -> None:
    all_cases = parent_cases + unit_subcases
    par_grades = Counter(c["case_quality_grade"] for c in parent_cases)
    sub_grades = Counter(c["case_quality_grade"] for c in unit_subcases)
    sub_tiers = Counter(c["quality_subtier"] for c in unit_subcases)

    lines: list[str] = [
        "# P6 工程区间级与百米单元级历史案例库质量报告",
        "",
        f"- 构建版本：`{CASE_TRANSFORM_VERSION}`",
        f"- **标注组合、候选工程组与案例规模**：",
        f"  - 按路段、标注年、原始措施名重算 {raw_groups} 组，汇总 MD 参考数为 {reference_groups} 组。",
        f"  - 跨兼容车道连续/重叠空间归并候选工程组（`case_group_id`，显式标识 `candidate_group`，不声称独立施工合同）：**{len(group_meta)}** 组；",
        f"  - 跨年度防空间泄漏评估分区块（`spatial_eval_block_id`）：**{eval_blocks_count}** 块；",
        f"  - 工程区间级父案例（`parent_corridor_case`）：**{len(parent_cases)}** 个（车道级 {sum(c['lane_code'] is not None for c in parent_cases)} 个，方向级 {sum(c['lane_code'] is None for c in parent_cases)} 个）；",
        f"  - 百米车道单元级子案例（`unit_subcase`，仅对车道明确事件实例化，绝不将方向级 MQI 伪装为百米车道案例）：**{len(unit_subcases):,}** 个；",
        f"  - 案例总记录数：**{len(all_cases):,}** 条；空间映射明细（`case_segment_mapping.parquet`）：**{mappings_count:,}** 条。",
        "",
        "## 1. 质量等级（A / B / C / D）与精细完整度分层统计",
        "",
        "| 质量等级 | 定义与认识论边界 | 区间级父案例数 | 百米单元子案例数 | 合计 | 正式案例推荐可用性 |",
        "|---|---|---:|---:|---:|---|",
        f"| **A** | 施工与检测精确日期已核实且前后测四项指标完整无干扰 | {par_grades.get('A', 0)} | {sub_grades.get('A', 0)} | {par_grades.get('A', 0) + sub_grades.get('A', 0)} | 可用（当前原始表均为仅年份标注，缺竣工台账精确日期，故如实为 `0`） |",
        f"| **B** | 年度前后测顺序严格明确（`event_year` 前后异年且区间内无其他养护干扰、无冲突） | {par_grades.get('B', 0)} | {sub_grades.get('B', 0):,} | {par_grades.get('B', 0) + sub_grades.get('B', 0):,} | 可用于回顾性检索（子案例中四指标全齐 `B1={sub_tiers['B1_year_clear_full_pqi_pci']}` + C~F车道PCI完整 `B2={sub_tiers['B2_year_clear_pci_complete_partial_pqi']}`） |",
        f"| **C** | 缺明确前测(≤2020)、缺后测(2025)、区间内再养护、工艺待核或方向级未知车道 | {par_grades.get('C', 0)} | {sub_grades.get('C', 0):,} | {par_grades.get('C', 0) + sub_grades.get('C', 0):,} | 限制使用（仅用于应用历史查询；其中 `C1={sub_tiers['C1_pre_clear_post_pending_2025']}` 有前测但无明确后测） |",
        f"| **D** | 存在同位置跨年份重复标注冲突（如新博2024/2025 UHPP、新阳东2022/2023 Novachip） | {par_grades.get('D', 0)} | {sub_grades.get('D', 0)} | {par_grades.get('D', 0) + sub_grades.get('D', 0)} | **严禁用于推荐检索**（不计算任何前后观测差） |",
        "",
        "### 百米子案例细分亚类与后续截断状态",
        "",
    ]
    for st_key, cnt in sorted(sub_tiers.items()):
        lines.append(f"- `{st_key}`：**{cnt:,}** 条")
    trunc_counts = Counter(c["truncation_status"] for c in unit_subcases)
    lines.append("")
    for tr_key, cnt in sorted(trunc_counts.items()):
        lines.append(f"- 轨迹截断状态 `{tr_key}`：**{cnt:,}** 条")

    lines.extend(
        [
            "",
            "## 2. 各路段案例与候选工程组分布",
            "",
            "| 路段ID | 候选工程组(`case_group_id`) | 区间级父案例 | 百米子案例 | B级子案例 | C级子案例 | D级子案例 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for rid in route_ids_all:
        g_cnt = sum(1 for g in group_meta.values() if g["route_id"] == rid)
        p_cnt = sum(1 for c in parent_cases if c["route_id"] == rid)
        s_list = [c for c in unit_subcases if c["route_id"] == rid]
        b_c = sum(1 for c in s_list if c["case_quality_grade"] == "B")
        c_c = sum(1 for c in s_list if c["case_quality_grade"] == "C")
        d_c = sum(1 for c in s_list if c["case_quality_grade"] == "D")
        lines.append(f"| `{rid}` | {g_cnt} | {p_cnt} | {len(s_list):,} | {b_c:,} | {c_c:,} | {d_c} |")

    lines.extend(
        [
            "",
            "## 3. 各工法案例规模与客观观测前后差均值（仅限 B 级无干扰样本，非因果效应）",
            "",
            "| 工法ID | 工法名称 | 候选组数 | 父案例数 | 子案例数 | B级可算差值子案例数 | 平均观测 Δ规范PCI | 平均观测 ΔRQI | 平均观测 ΔRDI | 平均观测 ΔSRI |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    trt_ids_used = sorted({c["treatment_id"] for c in all_cases})
    for tid in trt_ids_used:
        tname = next(c["treatment_standard_name"] for c in all_cases if c["treatment_id"] == tid)
        g_cnt = sum(1 for g in group_meta.values() if g["treatment_id"] == tid)
        p_cnt = sum(1 for c in parent_cases if c["treatment_id"] == tid)
        s_list = [c for c in unit_subcases if c["treatment_id"] == tid]
        b_valid = [c for c in s_list if c["case_quality_grade"] == "B" and c["can_compute_observational_delta"]]

        def fmt_m(field: str) -> str:
            m = _mean_or_none([c[field] for c in b_valid])
            return f"{m:+.2f}" if m is not None else "—"

        lines.append(
            f"| `{tid}` | {tname} | {g_cnt} | {p_cnt} | {len(s_list):,} | {len(b_valid):,} | "
            f"{fmt_m('observed_pci_delta')} | {fmt_m('observed_rqi_delta')} | "
            f"{fmt_m('observed_rdi_delta')} | {fmt_m('observed_sri_delta')} |"
        )

    lines.extend(
        [
            "",
            "## 4. 防答案泄漏与原表单元格抽样核验",
            "",
            "- 决策时检索仅接受同时期可用且在截止年内的观测。可用时间未知的前态、结构及交通背景保存在 retrospective_pre_state_features。实际工法、后测和轨迹仅用于结果回查。父区间均值是子单元描述统计。",
            "- **原表单元格实时回读抽查**：",
            "",
            "| 案例ID | 层级 | 等级 | 路段与年份 | 措施 | 前测PCI | 后测PCI | 观测ΔPCI | 原表定位符与实读文本 |",
            "|---|---|---|---|---|---:|---:|---:|---|",
        ]
    )
    for sc in spot_checks:
        bp = f"{sc['before_pci']:.2f}" if sc["before_pci"] is not None else "缺失"
        ap = f"{sc['after_pci']:.2f}" if sc["after_pci"] is not None else "缺失"
        dp = f"{sc['delta_pci']:+.2f}" if sc["delta_pci"] is not None else "不计算"
        lines.append(
            f"| `{sc['case_id']}` | `{sc['case_level']}` | `{sc['grade']}` | `{sc['route_id']}` {sc['year']} | "
            f"{sc['measure']} | {bp} | {ap} | {dp} | `{sc['locator']}` -> `{sc['verified_cell_text']}` |"
        )

    lines.extend(["", "## 5. 按标注年份的案例与完整度", "", "| 标注年 | 候选组 | 父案例 | 子案例 | 有前测子案例 | 有后测子案例 | 可算差子案例 |", "|---|---:|---:|---:|---:|---:|---:|"])
    for year in sorted({c["reported_year"] for c in all_cases}):
        parents = [c for c in parent_cases if c["reported_year"] == year]
        units = [c for c in unit_subcases if c["reported_year"] == year]
        lines.append(f"| {year} | {len({c['case_group_id'] for c in parents})} | {len(parents)} | {len(units)} | "
                     f"{sum(c['before_eval_year'] is not None for c in units)} | "
                     f"{sum(c['after_eval_year'] is not None for c in units)} | "
                     f"{sum(c['can_compute_observational_delta'] for c in units)} |")
    lines.extend(["", f"原表抽查固定随机种子 20261130。具备严格历史检索特征的案例 {sum(c['strict_features_json'] != '{}' for c in all_cases)}/{len(all_cases)}。"])
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
