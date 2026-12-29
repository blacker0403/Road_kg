"""Local-only, version-bound engineering review extracts. Never sent to a model."""
from __future__ import annotations

import csv
import io
import json

import duckdb
import pandas as pd

from ..agent_v5 import mounted_database
from ..agent_v5.library_store import csv_cell
from ..agent_v5.workspace_manager import records
from . import supplemental_tables as tables

_LOCATION = ("路线编码", "管养区段", "年份", "方向", "车道", "起点（米）", "终点（米）")
_CONFLICT = ("核查事项", "优先级", "原值或记录 A", "原表定位 A", "对照值或依据 B", "原表定位 B", "核查建议")
_CEMENT = ("检测来源", "病害与修补量", "病害原表定位", "复核用途")
_REVIEW = "水泥路面独立核查，不参与沥青计价"
_SEVERITY = {"high": "高", "medium": "中", "low": "低"}
_DIRECTION = {"UP": "上行", "DOWN": "下行"}
_LABELS = {
    "direction_label_conflict": ("同桩方向重复", "核对原始检测方向，保留两条记录，不强制改向"),
    "structure_thickness_conflict": ("结构厚度冲突", "复核面层、各分层与总厚度，必要时钻芯"),
    "maintenance_event_year_conflict": ("养护年份冲突", "核查施工记录与检测先后，暂不判定施工年"),
    "traffic_volume_extreme_outlier": ("交通量极值", "核验收费断面、年份和统计单位，不折算为车道实测"),
    "indicator_out_of_range": ("指标越界", "回查检测原格和计量单位，保留原值"),
    "structure_category_conflict": ("构造物类别不符", "核对桥隧起终点与桩号覆盖范围"),
    "structure_pavement_type_conflict": ("路面类型不符", "核对路面类型与调查范围"),
    "distress_pavement_type_conflict": ("病害与路面类型不符", "分别复核水泥与沥青调查范围"),
    "traffic_heavy_exceeds_measured_natural": ("重车数超过自然交通量", "核对断面、方向和计量单位"),
    "traffic_value_conflict": ("交通量不一致", "核对收费断面与调查年度"),
    "traffic_year_mismatch": ("交通量年度不一致", "核对两侧统计期"),
    "traffic_esal_conflict": ("累计标准轴载次数不符", "核对折算依据和统计期"),
    "maintenance_date_conflict": ("养护日期冲突", "核实施工记录及检测日期"),
}
_FIELDS = {
    "structure_thickness_conflict": ("original_asphalt_thickness_mm", "original_asphalt_paving_thickness_cm",
                                     "surface_thickness_cm", "base_thickness_cm", "cushion_thickness_cm", "total_thickness_cm"),
    "structure_category_conflict": ("structure_category",), "structure_pavement_type_conflict": ("pavement_type",),
    "distress_pavement_type_conflict": ("pavement_type",), "traffic_year_mismatch": ("traffic_year",),
    "traffic_esal_conflict": ("measured_cumulative_esal",),
}
_NAMES = {key: name for spec in tables._FIELDS.values() for key, name in spec.items()} | {
    "original_asphalt_thickness_mm": "原面层厚度（毫米）", "original_asphalt_paving_thickness_cm": "原面层厚度（厘米）",
    "natural_traffic_veh_per_day": "自然交通量（辆/日）", "heavy_vehicle_veh_per_day": "重车（辆/日）",
}
_VALUES = {"asphalt": "沥青", "cement": "水泥", "bridge": "桥梁", "tunnel": "隧道", "subgrade": "路基"}


def _text(row, fields):
    return "、".join(f"{_NAMES.get(k, '记录')}={_VALUES.get(row[k], row[k])}"
                    for k in fields if row.get(k) is not None) or "该项未提供"


def _location(row):
    direction = row.get("direction_code")
    return (row.get("route_id"), row.get("route_name") or tables.measured_section(row), row.get("as_of_year"),
            _DIRECTION.get(direction, direction), row.get("lane_code"), row.get("start_m"), row.get("end_m"))


def _seed_conflicts(db):
    # The ledger has one entry per conflicting record. Join its peer without merging records or years.
    rows = db.sql("""
        WITH peer AS (
          SELECT a.inspection_id, b.raw_direction, b.source_locator,
                 row_number() over (partition by a.inspection_id order by b.inspection_id) AS pos
          FROM data_conflicts c JOIN inspections a ON c.record_id=a.inspection_id
          JOIN inspections b ON b.route_id=a.route_id AND b.source_table_type=a.source_table_type
            AND b.evaluation_year=a.evaluation_year AND b.start_stake_m=a.start_stake_m
            AND b.end_stake_m=a.end_stake_m AND b.direction_code=a.direction_code
            AND b.lane_code IS NOT DISTINCT FROM a.lane_code AND b.inspection_id<>a.inspection_id
          WHERE c.category='direction_label_conflict'
        )
        SELECT r.route_code,r.project_name,coalesce(i.evaluation_year,t.traffic_year,m.reported_year),
               coalesce(i.raw_direction,p.raw_direction,t.raw_direction,m.raw_direction),
               coalesce(i.lane_code,m.lane_code),coalesce(i.start_stake_m,t.start_stake_m,p.start_stake_m,m.start_stake_m),
               coalesce(i.end_stake_m,t.end_stake_m,p.end_stake_m,m.end_stake_m),
               c.category,c.severity,c.raw_value,c.source_locator,peer.raw_direction,peer.source_locator,
               p.parsed_surface_layers_sum_cm,p.source_locator,c.detail,
               m.reported_year,m.raw_measure_name,m.sample_source_locator,
               n.reported_year,n.raw_measure_name,n.sample_source_locator
        FROM data_conflicts c LEFT JOIN routes r USING(route_id)
        LEFT JOIN inspections i ON c.record_id=i.inspection_id
        LEFT JOIN peer ON peer.inspection_id=i.inspection_id AND peer.pos=1
        LEFT JOIN pavement_structures p ON c.record_id=p.structure_id
        LEFT JOIN traffic_records t ON c.record_id=t.traffic_record_id
        LEFT JOIN maintenance_events m ON split_part(c.record_id,'|',1)=m.event_id
        LEFT JOIN maintenance_events n ON split_part(c.record_id,'|',2)=n.event_id
        ORDER BY r.route_code,3,6,c.conflict_id
    """).fetchall()
    for row in rows:
        code, level, left, loc, right, other, layers, structure, detail, ya, ma, la, yb, mb, lb = row[7:]
        if code == "structure_thickness_conflict":
            left, right, other = f"面层记录 {left} 厘米", f"分层合计 {layers} 厘米", structure
        elif code == "maintenance_event_year_conflict":
            left, loc, right, other = f"{ya} 年 {ma}", la, f"{yb} 年 {mb}", lb
        elif code == "traffic_volume_extreme_outlier":
            left, right, other = f"{left} 辆/日", "原库极值标记，核对同断面历年交通量", loc
        elif code == "indicator_out_of_range":
            right, other = "原库指标范围核查项", loc
        label, advice = _LABELS.get(code, ("其他异常", "请回查原始记录"))
        yield (*row[:7], label, _SEVERITY.get(level, "待核"), left, loc, right, other, advice)


def _cement_row(location, source, evidence):
    units = {"m2": "平方米", "m": "米"}
    levels = {"heavy": "重", "medium": "中", "light": "轻"}
    values, positions = [], []
    for item in evidence:
        unit = item.get("unit")
        name = item.get("distress_name_cn") or "未命名病害"
        values.append(f"{name}{levels.get(item.get('severity'), '')} {item['measured_value']:g} {units.get(unit, unit or '单位待核')}")
        positions.append(item["source_locator"])
    return (*location, source, "；".join(values) or "未关联非空病害量，不能判无病害", "；".join(positions), _REVIEW)


def _seed_cement(db):
    for row in db.sql("""
        SELECT r.route_code,r.project_name,i.evaluation_year,i.raw_direction,i.lane_code,i.start_stake_m,
               i.end_stake_m,i.source_locator,
               list(struct_pack(distress_name_cn:=d.distress_name_cn,severity:=d.severity,
                   unit:=d.unit,measured_value:=d.measured_value,source_locator:=d.source_locator)
                   ORDER BY d.source_locator) FILTER (d.measured_value IS NOT NULL)
        FROM inspections i JOIN routes r USING(route_id)
        LEFT JOIN distress_records d ON i.inspection_id=d.inspection_id
        WHERE i.source_table_type='cement_PCI' AND i.pavement_type='cement'
        GROUP BY ALL ORDER BY 1,3,4,5,6
    """).fetchall():
        yield _cement_row(row[:7], row[7], row[8] or [])


def _local_conflicts(root, manifest, panel):
    path = root / "supplemental/join_audit.jsonl"
    if "base_panel_sha256" not in manifest:
        return
    events = [json.loads(line) for line in tables._bytes(path).splitlines()]
    keys = {(e["segment_id"], e["as_of_year"]) for e in events}
    if not keys:
        return
    sources = {}
    for item in manifest["tables"]:
        if item["active"] and item["role"] not in ("environment",):
            for record in records(tables._normalized(root, item)):
                sources[record["source_locator"]] = record
    # The merged panel can already contain one side of the disputed value.
    # Recover the observation before the supplementary join and verify its digest.
    original = tables._verified_snapshot(root / "supplemental/base_panel.parquet", manifest["base_panel_sha256"])
    base = pd.read_parquet(io.BytesIO(original))
    if "route_name" not in base and "route_name" in panel:
        base = base.merge(panel[["segment_id", "as_of_year", "route_name"]].drop_duplicates(),
                          on=["segment_id", "as_of_year"], how="left", validate="many_to_one")
    panel = base[base.segment_id.isin({s for s, _ in keys})]
    fields = {"source_locator", "segment_id", "as_of_year", "route_id", "route_name", "management_unit",
              "direction_code", "lane_code", "start_m", "end_m", "natural_traffic_veh_per_day",
              "heavy_vehicle_veh_per_day", "traffic_year", *[k for group in _FIELDS.values() for k in group]}
    by_key = {(r["segment_id"], r["as_of_year"]): r for r in records(panel[panel.columns.intersection(fields)])}
    for e in events:
        code, position = e["code"], e["source_locator"]
        row = by_key.get((e["segment_id"], e["as_of_year"]), {})
        item = sources.get(position, {})
        if code.endswith("_ambiguous_boundary"):
            label, advice = "边界或多源歧义", "核对起终点及交叠区间，不向整段摊派"
            checks = ("start_m", "end_m")
        else:
            label, advice = _LABELS.get(code, ("附表字段冲突", "核对检测表及附表原值"))
            checks = _FIELDS.get(code, ("natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day")
                                 if code.startswith("traffic_") else (code.removeprefix("section_").removesuffix("_conflict"),))
        locators = e.get("source_locators") or [position]
        yield (*_location(row), label, "待核", e.get("value_a") or _text(row, checks),
               row.get("source_locator") or e["segment_id"],
               "；".join(_text(sources.get(key, item), checks) for key in locators),
               "；".join(locators), advice)


def export_review(manager, meta, kind):
    """Take a single project snapshot. Avoid materializing a seed overlay on read."""
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(("数据版本", *_LOCATION, *(_CEMENT if kind == "cement" else _CONFLICT)))

    def write(rows):
        for row in rows:
            writer.writerow([csv_cell(meta.data_version), *(csv_cell(x) for x in row)])

    if manager.seed_backed(meta.project_id):
        with duckdb.connect(str(mounted_database()), read_only=True) as db:
            write(_seed_cement(db) if kind == "cement" else _seed_conflicts(db))
    if meta.data_source != "read_only_mount":
        root = tables._root(manager, meta)
        manifest = tables.read_manifest(manager, meta)
        panel = manager.units(meta.project_id, history=True)
        if kind == "cement":
            if "pavement_type" in panel:
                frame = panel[panel.pavement_type.eq("cement")]
                if manager.seed_backed(meta.project_id) and "inspection_id" in frame:
                    keep = frame.inspection_id.isna()
                    if "cement_distress_review" in frame:
                        keep |= frame.cement_distress_review.notna()
                    frame = frame[keep]
                for row in records(frame):
                    write([_cement_row(_location(row), row.get("source_locator"),
                                       json.loads(row.get("cement_distress_review") or "[]"))])
        else:
            write(_local_conflicts(root, manifest, panel))
    return stream.getvalue().encode("utf-8-sig")
