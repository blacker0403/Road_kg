"""Chinese labels and exact header synonyms shared by preview and manual matching."""
import re
import unicodedata

from pavement_knowledge.knowledge_v4_1 import load_config

# Source-only values have no role in scoring, screening or inferred maintenance history.
REFERENCE_FIELDS = {
    **{f"{code.lower()}_grade": f"{code} 分级" for code in ("MQI", "PQI", "PCI", "RQI", "PBI", "RDI", "SRI", "PWI")},
    "toll_status": "是否收费", "toll_type": "收费性质",
    "patch_area_m2": "块修面积（平方米）", "strip_patch_m": "条修长度（米）", "strip_patch_cells": "条修（格）",
    "cracking_or_broken_slab_m2": "龟裂或破碎板面积（平方米）",
    "raveling_or_exposure_m2": "松散或露骨面积（平方米）", "pothole_area_m2": "坑槽面积（平方米）",
    "transverse_crack_m": "横缝长度（米）", "longitudinal_crack_m": "纵缝长度（米）",
    "crack_rate": "裂缝率", "patch_rate": "修补率", "traffic_class": "交通量等级",
    "pb": "原表 PB", "pb_l": "原表 PB_L", "pb_m": "原表 PB_M", "pb_h": "原表 PB_H",
    # These headers lack units or a coordinate reference system. Preserve the
    # source value without assigning it an area, length or engineering meaning.
    "raw_wr": "原表 WR", "raw_crack": "裂缝（原表）", "raw_patch": "块修（原表）",
    "raw_cracking_slab": "龟裂或破碎板（原表）", "raw_raveling": "松散或露骨（原表）",
    "raw_pothole": "坑槽（原表）", "raw_transverse": "横缝（原表）", "raw_longitudinal": "纵缝（原表）",
    **{f"raw_{axis}{point}": f"原表 {axis.upper()}{point}" for point in ("qd", "zd") for axis in "xyz"},
    "raw_iri_count": "IRI 有效数据个数", "raw_area": "区域（原表）", "raw_deduction": "扣分类型",
    "raw_section": "分段（原表）", "raw_landform": "地貌", "raw_province": "省份",
    "raw_project": "原表项目名称", "raw_project_id": "原表项目名称 ID", "raw_batch": "检测批次",
    "raw_entry_id": "录入 ID", "reported_toll_type": "年报收费路段性质",
}

# Only the labels are presented to the user. Project files keep the stable keys.
GROUPS = {
    "路段与检测": {
        "route_id": "路线编码", "route_name": "路线名称", "segment_id": "单元编号",
        "direction_code": "行车方向", "lane_code": "检测车道", "start_m": "起点桩号",
        "end_m": "终点桩号", "segment_length_m": "路段长度", "as_of_year": "检测年份",
        "highway_grade": "公路技术等级", "pavement_type": "路面类型", "structure_category": "结构类别",
        "area_m2": "检测面积（平方米）", "width_m": "路面宽度（米）", "region_name": "政区名称",
        "management_unit": "管养单位", "maintenance_unit": "养护单位", "source_record_id": "来源记录编号",
    },
    "技术状况指标": {
        "mqi_t": "公路技术状况指数（MQI）",
        "pci_standard_t": "路面损坏状况指数（标准 PCI）", "pqi_t": "路面技术状况指数（PQI）",
        "rqi_t": "路面行驶质量指数（RQI）", "rdi_t": "路面车辙深度指数（RDI）",
        "pbi_t": "路面跳车指数（PBI）", "sri_t": "路面抗滑性能指数（SRI）",
        "pwi_t": "路面磨耗指数（PWI）", "pssi": "路面结构强度指数（PSSI）",
        "rut_depth_mm": "车辙深度（RD，毫米）", "dr_pct": "路面破损率（DR，%）",
        "iri_m_per_km": "国际平整度指数（IRI，米/千米）",
    },
    "交通与养护": {
        "traffic_load_class": "交通荷载等级",
        "natural_traffic_veh_per_day": "日均交通量（辆/日）", "heavy_vehicle_veh_per_day": "重车交通量（辆/日）",
        "traffic_year": "交通量年份", "service_age_years": "服役年限（年）", "maintenance_stage": "养护阶段",
        "maintenance_records": "养护记录", "distress_items": "病害明细", "safety_recheck": "安全复核",
        "tau_crit": "预警阈值", "treatment_application_mode": "处治方式",
    },
    "原表资料（仅查阅）": REFERENCE_FIELDS,
    "项目核验": {
        "composite_system": "复合处治体系", "structural_strength_adequate": "结构强度是否足够",
        "base_intact": "基层是否完好", "untreated_severe_crack_or_pothole": "存在未处治的重度裂缝或坑槽",
        "untreated_heavy_deformation": "存在未处治的重度变形", "elevation_constrained": "标高受限",
        "pothole_maximum_depth_cm": "坑槽最大深度（厘米）",
        "original_asphalt_paving_thickness_cm": "原沥青铺装厚度（厘米）",
        "original_asphalt_thickness_mm": "原沥青层厚度（毫米）", "aggregate_type": "集料类型",
        "distress_within_recycling_depth": "病害位于再生深度内", "recycling_depth_mm": "再生深度（毫米）",
        "concrete_only_light_cracks": "水泥路面仅有轻微裂缝", "poor_skid_resistance": "抗滑性能不足",
    },
    "施工设计": {
        "bridge_load_check_passed": "桥梁荷载验算通过", "treatment_thickness_cm": "处治厚度（厘米）",
        "proposed_overlay_thickness_cm": "拟加铺厚度（厘米）", "aged_asphalt_penetration_01mm": "老化沥青针入度（0.1 毫米）",
        "aged_asphalt_content_pct": "老化沥青含量（%）", "ambient_temperature_c": "环境温度（℃）",
        "surface_dry": "路表干燥", "dedicated_hot_patch_equipment": "配备专用热修补设备",
        "rut_filled_before_sealing": "封层前已填补车辙", "rut_repaired": "车辙已修复",
        "layer_count": "层数", "structural_design_verified": "结构设计已核验",
        "rap_max_particle_size_ok": "回收料最大粒径合格", "rap_max_particle_size_mm": "回收料最大粒径（毫米）",
        "design_max_particle_size_mm": "设计最大粒径（毫米）",
    },
}
LABELS = {key: label for group in GROUPS.values() for key, label in group.items()}
INDICATORS = {"pci_standard_t", "pqi_t", "mqi_t", "rqi_t", "rdi_t", "sri_t", "pbi_t", "pwi_t", "pssi"}
DISTANCES = {"start_m", "end_m", "segment_length_m"}
ALIASES = {
    "route_id": "路线 路线编号 路线编码 路线ID 道路编号 路线代码 实际编码 实际路线 公路编号 route road_id",
    "route_name": "道路名称 公路名称 路段名称", "region_name": "行政区名称 修正政区", "management_unit": "养管单位",
    "segment_id": "单元 单元ID 路段ID 路段编号 单元编号 区间ID 检测单元编号 segment unit_id",
    "direction_code": "方向 行车方向 路线方向 检测方向 路幅 direction",
    "lane_code": "车道 车道号 车道编码 车道编号 lane",
    "start_m": "起点 起点桩号 起始桩号 起点里程 起桩 起点米 路段起点 路段起点桩号 起桩号 start start_stake from",
    "end_m": "终点 终点桩号 结束桩号 终点里程 止桩 终点米 路段终点 路段终点桩号 止桩号 end end_stake to",
    "segment_length_m": "路段里程 检测长度 区间长度",
    "as_of_year": "年份 年度 基准年 检测年份 评定年份 检测年 检测年度 评定年度 year evaluation_year",
    "highway_grade": "公路等级 道路等级 技术等级 grade",
    "pavement_type": "路面类型 路面材质 路面种类 surface",
    "pci_standard_t": "PCI 标准PCI PCI标准 PCI标准值 PCI_standard 路面损坏状况指数 路面损坏状况指数PCI 路面破损状况指数",
    "rqi_t": "RQI 行驶质量指数 路面行驶质量指数", "rdi_t": "RDI 车辙深度指数 路面车辙深度指数",
    "sri_t": "SRI 抗滑性能指数 路面抗滑性能指数", "pwi_t": "PWI 路面磨耗指数",
    "pbi_t": "PBI 路面跳车指数", "pqi_t": "PQI 路面技术状况指数", "pssi": "PSSI_t 结构强度指数 路面结构强度指数",
    "mqi_t": "MQI 公路技术状况指数 公路技术状况指数MQI 公路技术状况综合指数",
    "structure_category": "构造物 结构类别 构造物类型 结构类型 structure",
    "area_m2": "面积 检测面积 路面面积 inspected_area_m2 area",
    "width_m": "宽度 车道宽度 车道宽 路面宽度 width",
    "natural_traffic_veh_per_day": "交通量 日均交通量 AADT traffic",
    "service_age_years": "服役年限 路龄 使用年限 age",
    "traffic_year": "交通年份", "heavy_vehicle_veh_per_day": "重车交通量",
    "traffic_load_class": "交通荷载级别 交通荷载分级",
    "safety_recheck": "安全复核", "distress_items": "病害 病害明细 distress",
    "maintenance_records": "养护记录 养护历史 maintenance", "rut_depth_mm": "车辙深度 RD 路面车辙深度",
    "dr_pct": "DR 路面破损率 破损率", "iri_m_per_km": "IRI 国际平整度指数",
    "patch_area_m2": "块修(m2) 块修(平方米)", "strip_patch_m": "条修(m) 条修(米)",
    "cracking_or_broken_slab_m2": "龟裂/破碎板(m2) 龟裂/破碎板(平方米)",
    "raveling_or_exposure_m2": "松散/露骨(m2) 松散/露骨(平方米)",
    "pothole_area_m2": "坑槽(m2) 坑槽(平方米)", "transverse_crack_m": "横缝(m) 横缝(米)",
    "longitudinal_crack_m": "纵缝(m) 纵缝(米)",
    "raw_wr": "WR", "raw_crack": "裂缝", "raw_patch": "块修", "raw_cracking_slab": "龟裂破碎板",
    "raw_raveling": "松散露骨", "raw_pothole": "坑槽", "raw_transverse": "横缝", "raw_longitudinal": "纵缝",
    "raw_area": "区域", "raw_section": "分段", "raw_project": "项目名称", "raw_project_id": "项目名称ID",
    **{f"raw_{axis}{point}": f"{axis.upper()}{point}" for point in ("qd", "zd") for axis in "xyz"},
    "source_record_id": "来源记录ID", "tau_crit": "预警阈值",
}
YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d)")


def field_options():
    """Expose the current schema, including configured engineering fields."""
    cfg = load_config()
    keys = (set().union(*cfg["layers"].values()) - set(cfg["index_fields"])) | LABELS.keys()
    return [dict(key=key, label=LABELS.get(key, key), group=group, aliases=ALIASES.get(key, "").split(),
                 dated=key in INDICATORS, reference=key in REFERENCE_FIELDS)
            for group, fields in [*GROUPS.items(), ("其他", sorted(keys - LABELS.keys()))]
            for key in fields if key in keys]


def normalized(value):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", value).lower())


def label(field):
    name, _, year = field.partition("@")
    return LABELS.get(name, name) + (f"（{year} 年）" if year else "")
