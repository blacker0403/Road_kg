"""Neo4j DDL (constraints & indexes), idempotent batch MERGE statements, and Q01-Q14 Cypher templates."""

from __future__ import annotations

from typing import Any


def generate_constraints_and_indexes_cypher(entity_labels: list[str]) -> list[str]:
    """Generate idempotent Neo4j 5.x/2026.x unique constraints and property indexes."""
    stmts: list[str] = [
        "// Base Entity unique constraint enabling O(1) endpoint lookup across all 23 node labels",
        "CREATE CONSTRAINT constraint_entity_id_unique IF NOT EXISTS FOR (e:Entity) REQUIRE e.id IS UNIQUE;",
    ]
    for label in sorted(entity_labels):
        cname = f"constraint_{label.lower()}_id_unique"
        stmts.append(
            f"CREATE CONSTRAINT {cname} IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE;"
        )

    stmts.extend(
        [
            "// Composite & domain lookup indexes for temporal and spatial graph queries",
            "CREATE INDEX idx_segment_spatial IF NOT EXISTS FOR (s:Segment) ON (s.route_id, s.direction_code, s.lane_code, s.start_stake_m, s.end_stake_m);",
            "CREATE INDEX idx_inspection_route_year IF NOT EXISTS FOR (i:Inspection) ON (i.route_id, i.evaluation_year, i.source_table_type);",
            "CREATE INDEX idx_mevt_route_year_status IF NOT EXISTS FOR (e:MaintenanceEvent) ON (e.route_id, e.reported_year, e.event_status);",
            "CREATE INDEX idx_clause_std_num IF NOT EXISTS FOR (c:Clause) ON (c.standard_id, c.clause_number);",
            "CREATE INDEX idx_rule_treatment_status IF NOT EXISTS FOR (r:ApplicabilityRule) ON (r.treatment_id, r.review_status);",
            "CREATE INDEX idx_source_path IF NOT EXISTS FOR (s:Source) ON (s.relative_path);",
        ]
    )
    return stmts


def build_node_batch_merge_cypher(label: str) -> str:
    """Parameterized idempotent batch MERGE statement for a given node label."""
    return (
        f"UNWIND $rows AS row\n"
        f"MERGE (n:Entity:{label} {{id: row.id}})\n"
        f"SET n += row.props, n.graph_build_version = $build_version"
    )


def build_edge_batch_merge_cypher(rel_type: str) -> str:
    """Parameterized idempotent batch MERGE statement for a given relationship type."""
    return (
        f"UNWIND $rows AS row\n"
        f"MATCH (h:Entity {{id: row.head}})\n"
        f"MATCH (t:Entity {{id: row.tail}})\n"
        f"MERGE (h)-[r:{rel_type} {{edge_key: row.edge_key}}]->(t)\n"
        f"SET r += row.props, r.graph_build_version = $build_version"
    )


# Parameterized Cypher Query Templates Q01 - Q14 (strictly bounded hops, zero unbounded full-graph scans)
CYPHER_QUERY_TEMPLATES: dict[str, dict[str, Any]] = {
    "Q01": {
        "query_id": "Q01",
        "title": "道路、车道与百米空间单元拓扑查询",
        "description": "查询指定路段、方向、车道及桩号区间内的基本空间单元及顺向相邻链。",
        "parameters": ["route_id", "direction_code", "lane_codes", "start_stake_m", "end_stake_m"],
        "cypher": """
MATCH (rt:Route {id: $route_id})-[:HAS_LANE]->(ln:Lane {direction_code: $direction_code})
WHERE ln.lane_code IN $lane_codes
MATCH (s:Segment)-[:BELONGS_TO_LANE]->(ln)
WHERE s.start_stake_m < $end_stake_m AND s.end_stake_m > $start_stake_m
OPTIONAL MATCH (s)-[adj:ADJACENT_TO]->(s_next:Segment)
RETURN rt.display_name AS route_name, ln.id AS lane_id, ln.lane_code AS lane_code,
       s.id AS segment_id, s.start_stake_m AS start_stake_m, s.end_stake_m AS end_stake_m,
       s.is_canonical_non_overlapping_grid AS is_canonical,
       s_next.id AS next_adjacent_segment_id, adj.shared_stake_m AS shared_stake_m
ORDER BY ln.lane_code, s.start_stake_m
LIMIT 200
""".strip(),
    },
    "Q02": {
        "query_id": "Q02",
        "title": "空间单元历年技术状况指标与时序检测链查询",
        "description": "查询单元关联的历年PQI/沥青PCI/水泥PCI/方向级MQI检测指标、评定等级与NEXT_INSPECTION演化链。",
        "parameters": ["segment_id"],
        "cypher": """
MATCH (s:Segment {id: $segment_id})-[hi:HAS_INSPECTION]->(i:Inspection)
OPTIONAL MATCH (i)-[ev:EVALUATED_AS]->(g:ConditionGrade)
OPTIONAL MATCH (i)-[nxt:NEXT_INSPECTION]->(i2:Inspection)
RETURN s.id AS segment_id, i.id AS inspection_id, i.evaluation_year AS evaluation_year,
       i.source_table_type AS source_table_type, i.spatial_granularity AS spatial_granularity,
       hi.confidence_status AS confidence_status, hi.coverage_ratio AS coverage_ratio,
       i.pavement_type AS pavement_type, i.pqi AS pqi, i.pci_standard AS pci_standard,
       i.pci_repaired AS pci_repaired, i.rqi AS rqi, i.rdi AS rdi, i.sri AS sri,
       i.pssi AS pssi, i.mqi AS mqi,
       collect(DISTINCT {indicator: ev.indicator_code, grade: g.label_cn}) AS grades,
       i2.id AS next_inspection_id, nxt.year_gap AS next_year_gap
ORDER BY i.evaluation_year, i.source_table_type
""".strip(),
    },
    "Q03": {
        "query_id": "Q03",
        "title": "空间单元路面病害与修补痕迹明细查询",
        "description": "查询单元在指定年度区间内的病害检测项，严格区分实测零值、正检测值、修补痕迹及沥青/水泥病害域。",
        "parameters": ["segment_id", "min_year", "max_year", "positive_only"],
        "cypher": """
MATCH (s:Segment {id: $segment_id})-[:HAS_INSPECTION]->(i:Inspection)
WHERE i.evaluation_year >= $min_year AND i.evaluation_year <= $max_year
  AND i.source_table_type IN ['PCI_ASPHALT', 'PCI_CEMENT']
OPTIONAL MATCH (i)-[hd:HAS_DISTRESS]->(d:DistressType)
WHERE ($positive_only = false OR hd.measured_value > 0)
RETURN i.id AS inspection_id, i.evaluation_year AS evaluation_year,
       i.pavement_type AS pavement_type, i.distress_observation_status AS observation_status,
       d.id AS distress_id, d.name_cn AS distress_name, hd.severity AS severity,
       hd.measured_value AS measured_value, hd.unit AS unit,
       hd.is_patch_trace AS is_patch_trace, hd.source_locator AS source_locator
ORDER BY i.evaluation_year, d.id, hd.severity
""".strip(),
    },
    "Q04": {
        "query_id": "Q04",
        "title": "空间单元路面结构层位与材料组合查询",
        "description": "查询单元交集关联的方向级路面/桥隧结构区间、各结构层厚度及标准材料，保留厚度冲突标记。",
        "parameters": ["segment_id"],
        "cypher": """
MATCH (s:Segment {id: $segment_id})-[hs:HAS_STRUCTURE]->(st:Structure)
OPTIONAL MATCH (st)-[hl:HAS_LAYER]->(ly:StructureLayer)-[cm:CONTAINS_MATERIAL]->(m:Material)
RETURN s.id AS segment_id, st.id AS structure_id, st.structure_category AS structure_category,
       st.pavement_type AS pavement_type, st.base_category AS base_category,
       hs.overlap_length_m AS overlap_length_m, hs.coverage_ratio AS coverage_ratio,
       st.surface_thickness_cm AS surface_thickness_cm, st.base_thickness_cm AS base_thickness_cm,
       st.has_thickness_conflict AS has_thickness_conflict, st.thickness_conflict_detail AS conflict_detail,
       hl.layer_order AS layer_order, ly.horizon_role AS horizon_role,
       ly.raw_layer_text AS raw_layer_text, ly.parsed_thickness_cm AS layer_thickness_cm,
       m.id AS material_id, m.standard_name AS material_name
ORDER BY st.start_stake_m, hl.layer_order
""".strip(),
    },
    "Q05": {
        "query_id": "Q05",
        "title": "空间单元历年交通统计断面与重车比例查询",
        "description": "查询覆盖目标百米单元的收费站间或全段交通断面及历年自然交通量、重车比例与粒度置信状态。",
        "parameters": ["segment_id"],
        "cypher": """
MATCH (s:Segment {id: $segment_id})-[cb:COVERED_BY]->(ts:TrafficSection)-[ht:HAS_TRAFFIC_RECORD]->(tr:TrafficRecord)
WHERE cb.traffic_record_id = tr.id
RETURN s.id AS segment_id, ts.id AS traffic_section_id, ts.toll_section_name AS toll_section_name,
       cb.source_granularity AS source_granularity, cb.confidence_status AS confidence_status,
       cb.coverage_ratio AS coverage_ratio, tr.id AS traffic_record_id,
       tr.traffic_year AS traffic_year, tr.direction_code AS traffic_direction,
       tr.natural_traffic_veh_per_day AS natural_traffic_veh_per_day,
       tr.heavy_vehicle_veh_per_day AS heavy_vehicle_veh_per_day,
       tr.heavy_vehicle_ratio_pct AS heavy_vehicle_ratio_pct,
       tr.has_quality_flag AS has_quality_flag, tr.quality_flags AS quality_flags
ORDER BY tr.traffic_year, ts.start_stake_m
""".strip(),
    },
    "Q06": {
        "query_id": "Q06",
        "title": "空间单元历史养护事件与原始标注证据查询",
        "description": "查询影响目标单元的候选养护事件、归并前原始标注及粒度/冲突状态（无记录代表无已标注事件而非确认未养护）。",
        "parameters": ["segment_id"],
        "cypher": """
MATCH (s:Segment {id: $segment_id})
OPTIONAL MATCH (s)-[ab:AFFECTED_BY]->(e:MaintenanceEvent)-[:USES_TREATMENT]->(t:Treatment)
OPTIONAL MATCH (e)-[:CONSOLIDATED_FROM]->(o:MaintenanceObservation)
RETURN s.id AS segment_id, e.id AS event_id, e.reported_year AS reported_year,
       e.spatial_granularity AS spatial_granularity, e.lane_code AS event_lane_code,
       e.start_stake_m AS event_start_m, e.end_stake_m AS event_end_m,
       e.raw_measure_name AS raw_measure_name, e.event_status AS event_status,
       ab.confidence_status AS mapping_confidence, ab.coverage_ratio AS segment_coverage_ratio,
       t.id AS treatment_id, t.standard_name AS treatment_name,
       collect(DISTINCT o.id) AS constituent_observation_ids
ORDER BY e.reported_year, e.id
""".strip(),
    },
    "Q07": {
        "query_id": "Q07",
        "title": "工法历史工程应用位置分布查询",
        "description": "按工法ID查询其在7条高速中的候选养护事件区间、道路、年份及覆盖百米单元数；参考库独有工法返回零历史应用。",
        "parameters": ["treatment_id"],
        "cypher": """
MATCH (t:Treatment {id: $treatment_id})
OPTIONAL MATCH (e:MaintenanceEvent)-[:USES_TREATMENT]->(t)
OPTIONAL MATCH (s:Segment)-[:AFFECTED_BY]->(e)
RETURN t.id AS treatment_id, t.standard_name AS treatment_name, t.review_status AS review_status,
       e.id AS event_id, e.route_id AS route_id, e.direction_code AS direction_code,
       e.lane_code AS lane_code, e.start_stake_m AS start_stake_m, e.end_stake_m AS end_stake_m,
       e.reported_year AS reported_year, e.event_status AS event_status,
       count(DISTINCT s.id) AS affected_segment_count
ORDER BY e.route_id, e.reported_year, e.start_stake_m
LIMIT 200
""".strip(),
    },
    "Q08": {
        "query_id": "Q08",
        "title": "养护事件前后期检测关联（明确顺序与同年顺序不明区分）",
        "description": "查询养护事件在指定单元上的明确前测(AFTER_INSPECTION)、明确后测(BEFORE_INSPECTION)及同年顺序不明检测。",
        "parameters": ["event_id", "segment_id"],
        "cypher": """
MATCH (s:Segment {id: $segment_id})-[:AFFECTED_BY]->(e:MaintenanceEvent {id: $event_id})
OPTIONAL MATCH (e)-[af:AFTER_INSPECTION {segment_id: $segment_id}]->(i_pre:Inspection)
OPTIONAL MATCH (e)-[bf:BEFORE_INSPECTION {segment_id: $segment_id}]->(i_post:Inspection)
OPTIONAL MATCH (s)-[:HAS_INSPECTION]->(i_same:Inspection)
WHERE i_same.evaluation_year = e.reported_year AND i_same.lane_code = s.lane_code
RETURN e.id AS event_id, e.reported_year AS event_year, e.event_status AS event_status,
       s.id AS segment_id,
       collect(DISTINCT {id: i_pre.id, year: i_pre.evaluation_year, type: i_pre.source_table_type, gap: af.year_gap, pqi: i_pre.pqi, pci: i_pre.pci_standard}) AS clear_before_inspections,
       collect(DISTINCT {id: i_post.id, year: i_post.evaluation_year, type: i_post.source_table_type, gap: bf.year_gap, pqi: i_post.pqi, pci: i_post.pci_standard}) AS clear_after_inspections,
       collect(DISTINCT {id: i_same.id, year: i_same.evaluation_year, type: i_same.source_table_type, order_status: 'same_year_order_unknown'}) AS same_year_ambiguous_inspections
""".strip(),
    },
    "Q09": {
        "query_id": "Q09",
        "title": "工法工艺分类、条件化适用病害与适用性规则查询",
        "description": "查询工法的技术分类、带证据的条件化病害关联(APPLICABLE_TO)及各审核状态下的适用性规则(HAS_RULE)。",
        "parameters": ["treatment_id"],
        "cypher": """
MATCH (t:Treatment {id: $treatment_id})-[:BELONGS_TO_CATEGORY]->(cat:TreatmentCategory)
OPTIONAL MATCH (t)-[ap:APPLICABLE_TO]->(d:DistressType)
OPTIONAL MATCH (t)-[:HAS_RULE]->(r:ApplicabilityRule)
RETURN t.id AS treatment_id, t.standard_name AS treatment_name, t.review_status AS treatment_review_status,
       cat.id AS category_id, cat.name_cn AS category_name,
       collect(DISTINCT {distress_id: d.id, distress_name: d.name_cn, severities: ap.target_severities, evidence_id: ap.evidence_source_id, unconditional: ap.is_unconditional_recommendation}) AS conditional_distresses,
       collect(DISTINCT {rule_id: r.id, modality: r.rule_modality, review_status: r.review_status, scope: r.applicable_scope}) AS rules
""".strip(),
    },
    "Q10": {
        "query_id": "Q10",
        "title": "工法资料参考造价与一般使用年限查询",
        "description": "查询工法关联的参考单价与参考使用年限（严格标记is_reference_only=true与待核单位，无参考资料时返回空列表）。",
        "parameters": ["treatment_id"],
        "cypher": """
MATCH (t:Treatment {id: $treatment_id})
OPTIONAL MATCH (t)-[:HAS_COST_REFERENCE]->(cr:CostReference)
OPTIONAL MATCH (t)-[:HAS_LIFE_REFERENCE]->(lr:ServiceLifeReference)
RETURN t.id AS treatment_id, t.standard_name AS treatment_name,
       collect(DISTINCT {
           cost_id: cr.id, raw_price: cr.raw_price_text, price_min: cr.price_min, price_max: cr.price_max,
           raw_unit: cr.raw_unit, thickness_cm: cr.reference_thickness_cm, variant: cr.condition_variant,
           is_reference_only: cr.is_reference_only, review_status: cr.review_status, table: cr.source_table_code
       }) AS cost_references,
       collect(DISTINCT {
           life_id: lr.id, raw_life: lr.raw_life_text, life_min: lr.life_min_years, life_max: lr.life_max_years,
           open_upper: lr.is_open_upper_bound, is_reference_only: lr.is_reference_only,
           review_status: lr.review_status, table: lr.source_table_code
       }) AS life_references
""".strip(),
    },
    "Q11": {
        "query_id": "Q11",
        "title": "适用性规则条件AST、支撑条款原文与规范版本追溯",
        "description": "查询规则节点的条件AST、模态、审核状态及其SUPPORTED_BY关联的规范条款原文与所属标准有效性。",
        "parameters": ["rule_id"],
        "cypher": """
MATCH (t:Treatment)-[:HAS_RULE]->(r:ApplicabilityRule {id: $rule_id})-[:SUPPORTED_BY]->(c:Clause)<-[:CONTAINS_CLAUSE]-(st:Standard)
OPTIONAL MATCH (r)-[:EVALUATES_INDICATOR]->(ind:PerformanceIndicator)
RETURN r.id AS rule_id, t.id AS treatment_id, t.standard_name AS treatment_name,
       r.rule_modality AS rule_modality, r.review_status AS review_status, r.synthetic AS synthetic,
       r.applicable_scope AS applicable_scope, r.conditions_ast AS conditions_ast,
       r.raw_source_excerpt AS raw_source_excerpt, r.conflict_note AS conflict_note,
       c.id AS clause_id, c.clause_number AS clause_number, c.page_or_location AS page_or_location,
       c.raw_text AS clause_raw_text,
       st.id AS standard_id, st.standard_code AS standard_code, st.title AS standard_title,
       st.validity_status AS standard_validity_status, st.effective_year AS effective_year,
       collect(DISTINCT ind.indicator_code) AS evaluated_indicators
""".strip(),
    },
    "Q12": {
        "query_id": "Q12",
        "title": "实体到原始文件行列/规范文档的双向证据溯源查询",
        "description": "支持从任意业务实体(或事件经由观测)正向追溯至Source节点，以及从Source节点反向查出所有派生图谱实体。",
        "parameters": ["entity_id", "source_id"],
        "cypher": """
OPTIONAL MATCH (n:Entity {id: $entity_id})
OPTIONAL MATCH (n)-[:CONSOLIDATED_FROM*0..1]->(m)-[df:DERIVED_FROM]->(src:Source)
OPTIONAL MATCH (rev:Entity)-[rdf:DERIVED_FROM]->(target_src:Source {id: $source_id})
RETURN $entity_id AS queried_entity_id,
       collect(DISTINCT {
           via_entity: m.id, source_id: src.id, source_type: src.source_type,
           relative_path: src.relative_path, locator: coalesce(df.source_locator, src.source_locator),
           file_sha256: src.file_sha256
       }) AS forward_sources,
       $source_id AS queried_source_id,
       collect(DISTINCT {derived_entity_id: rev.id, labels: labels(rev), locator: rdf.source_locator})[0..50] AS reverse_derived_entities
""".strip(),
    },
    "Q13": {
        "query_id": "Q13",
        "title": "指定截止年份(as-of)历史截面状态与当时已生效规范过滤查询",
        "description": "仅返回在截止年份及以前发生的历史检测、交通、养护标注（显式标识回填与可用时间未知）及当时已实施的规范。",
        "parameters": ["segment_id", "as_of_year"],
        "cypher": """
MATCH (s:Segment {id: $segment_id})
OPTIONAL MATCH (s)-[:HAS_INSPECTION]->(i:Inspection)
WHERE i.evaluation_year <= $as_of_year AND i.lane_code = s.lane_code
OPTIONAL MATCH (s)-[:AFFECTED_BY]->(e:MaintenanceEvent)-[:CONSOLIDATED_FROM]->(o:MaintenanceObservation)
WHERE e.reported_year <= $as_of_year
OPTIONAL MATCH (st:Standard)
WHERE st.effective_year IS NOT NULL AND st.effective_year <= $as_of_year AND st.review_status = 'approved'
RETURN s.id AS segment_id, $as_of_year AS as_of_year,
       collect(DISTINCT {
           inspection_id: i.id, year: i.evaluation_year, type: i.source_table_type,
           pqi: i.pqi, pci_std: i.pci_standard, available_time_status: i.available_time_status
       }) AS inspections_up_to_as_of,
       collect(DISTINCT {
           event_id: e.id, reported_year: e.reported_year, measure: e.raw_measure_name,
           first_seen_eval_year: o.first_seen_eval_year,
           was_recorded_by_as_of_eval: (o.first_seen_eval_year <= $as_of_year),
           available_time_status: e.available_time_status
       }) AS events_up_to_as_of,
       collect(DISTINCT {standard_id: st.id, code: st.standard_code, effective_year: st.effective_year}) AS effective_standards_at_as_of
""".strip(),
    },
    "Q14": {
        "query_id": "Q14",
        "title": "全图谱工程数据冲突与规范规则冲突汇总查询",
        "description": "检索图谱中显式保留的冲突养护事件、结构厚度冲突及规范/规则冲突，确保冲突透明可见且不被静默抹平。",
        "parameters": ["limit"],
        "cypher": """
CALL {
    MATCH (e:MaintenanceEvent {event_status: 'conflict'})
    RETURN 'MaintenanceEvent' AS entity_type, e.id AS id, e.route_id AS scope, e.conflict_reason AS detail
    LIMIT $limit
    UNION ALL
    MATCH (st:Structure {has_thickness_conflict: true})
    RETURN 'Structure' AS entity_type, st.id AS id, st.route_id AS scope, st.thickness_conflict_detail AS detail
    LIMIT $limit
    UNION ALL
    MATCH (sd:Standard {review_status: 'conflict'})
    RETURN 'Standard' AS entity_type, sd.id AS id, sd.standard_code AS scope, sd.applicable_scope AS detail
    LIMIT $limit
    UNION ALL
    MATCH (r:ApplicabilityRule {review_status: 'conflict'})
    RETURN 'ApplicabilityRule' AS entity_type, r.id AS id, r.treatment_id AS scope, r.conflict_note AS detail
    LIMIT $limit
}
RETURN entity_type, id, scope, detail
""".strip(),
    },
}
