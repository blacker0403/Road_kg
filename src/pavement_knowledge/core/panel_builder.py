"""Origin-year observations and as-of features for the mounted forecast panel."""

import pandas as pd

SUBINDICES = ("pci_standard", "rqi", "rdi", "pbi", "sri")
KEY = ["segment_id", "evaluation_year"]
INDEX_COLUMNS = [f"{name}_t" for name in SUBINDICES]
SHORT_NAMES = dict(zip(SUBINDICES, ("pci", "rqi", "rdi", "pbi", "sri")))

INSPECTION_MATCHES_SQL = """
SELECT s.segment_id, s.route_id, s.direction_code, s.lane_code,
       s.start_stake_m, s.end_stake_m, s.segment_length_m, s.is_standard_100m,
       s.is_canonical_non_overlapping_grid, i.evaluation_year,
       i.inspection_id, i.source_record_id, i.source_table_type, m.seg_insp_map_id,
       m.coverage_ratio AS inspection_coverage_ratio, m.source_coverage_ratio,
       m.match_method AS inspection_match_method,
       i.pci_standard AS pci_standard_t, i.pci_repaired AS pci_repaired_t,
       i.rqi AS rqi_t, i.rdi AS rdi_t, i.pbi AS pbi_t, i.sri AS sri_t,
       i.pssi AS pssi_t
FROM segment_inspection_mapping m JOIN inspections i USING (inspection_id)
JOIN segment_master s USING (segment_id)
WHERE i.pavement_type = 'asphalt' AND i.source_table_type IN ('PQI', 'asphalt_PCI')
  AND m.lane_compatibility = 'exact_lane' AND i.evaluation_year BETWEEN ? AND ?
"""


def select_annual_inspections(matches: pd.DataFrame, minimum: float):
    canonical = matches["is_canonical_non_overlapping_grid"]
    covered = matches["inspection_coverage_ratio"].ge(minimum)
    eligible = matches.loc[canonical & covered]
    ranked = eligible.assign(
        exact=eligible["inspection_match_method"].eq("exact_lane_interval"),
        pqi=eligible["source_table_type"].eq("PQI"),
    ).sort_values(
        ["inspection_coverage_ratio", "exact", "pqi", "source_coverage_ratio",
         "segment_id", "inspection_id", "seg_insp_map_id"], ascending=[False] * 4 + [True] * 3,
    ).drop(columns=["exact", "pqi"])
    source_winners = ranked.drop_duplicates(["source_record_id", "evaluation_year"])
    annual = source_winners.drop_duplicates(KEY)
    return annual, source_winners[["seg_insp_map_id"]]


CONTEXT_SQL = """
WITH detail AS (
  SELECT m.segment_id, i.evaluation_year, i.inspection_id, i.pci_standard, i.pci_repaired,
         i.distress_item_count, i.patch_trace_item_count, i.dr_standard_pct,
         i.inspected_area_m2, i.source_record_id
  FROM segment_inspection_mapping m JOIN inspections i USING (inspection_id)
  JOIN prediction_inspection_winners w USING (seg_insp_map_id)
  JOIN prediction_bases b ON b.segment_id = m.segment_id AND b.evaluation_year = i.evaluation_year
  WHERE i.source_table_type = 'asphalt_PCI' AND i.pavement_type = 'asphalt'
    AND m.lane_compatibility = 'exact_lane'
  QUALIFY row_number() OVER (
    PARTITION BY m.segment_id, i.evaluation_year
    ORDER BY m.coverage_ratio DESC NULLS LAST, (m.match_method = 'exact_lane_interval') DESC,
             (i.paired_pqi_inspection_id = b.inspection_id) DESC NULLS LAST,
             m.source_coverage_ratio DESC NULLS LAST, i.inspection_id, m.seg_insp_map_id
  ) = 1
), damage AS (
  SELECT inspection_id, sum(weighted_damage_norm_m2) AS weighted_damage,
         count(*) FILTER (WHERE distress_code IN ('ASPHALT_ALLIGATOR_CRACK', 'ASPHALT_BLOCK_CRACK')) AS structural,
         count(*) FILTER (WHERE distress_code = 'ASPHALT_ALLIGATOR_CRACK') AS alligator,
         count(*) FILTER (WHERE distress_code IN ('ASPHALT_LONG_CRACK', 'ASPHALT_TRANS_CRACK')) AS long_trans,
         count(*) FILTER (WHERE distress_category = '变形类' OR distress_code = 'ASPHALT_RUTTING') AS deformation,
         count(*) FILTER (WHERE distress_category IN ('松散类', '表面类')
                          OR distress_code IN ('ASPHALT_POTHOLE', 'ASPHALT_RAVELING', 'ASPHALT_BLEEDING')) AS surface_defect
  FROM distress_records
  WHERE pavement_domain = 'asphalt' AND value_state = 'measured_positive'
  GROUP BY inspection_id
), materials AS (
  SELECT structure_id, bool_or(is_modified_binder) AS modified_binder,
         first(material_family ORDER BY layer_order, layer_id)
           FILTER (WHERE horizon_role = 'upper_surface') AS wearing_material
  FROM structure_layers GROUP BY structure_id
), structure AS (
  SELECT m.segment_id,
         sum(p.surface_thickness_cm * m.coverage_ratio)
           / nullif(sum(m.coverage_ratio) FILTER (WHERE p.surface_thickness_cm IS NOT NULL), 0) AS surface_thickness_cm,
         sum(p.base_thickness_cm * m.coverage_ratio)
           / nullif(sum(m.coverage_ratio) FILTER (WHERE p.base_thickness_cm IS NOT NULL), 0) AS base_thickness_cm,
         sum(p.cushion_thickness_cm * m.coverage_ratio)
           / nullif(sum(m.coverage_ratio) FILTER (WHERE p.cushion_thickness_cm IS NOT NULL), 0) AS cushion_thickness_cm,
         sum(p.total_thickness_cm * m.coverage_ratio)
           / nullif(sum(m.coverage_ratio) FILTER (WHERE p.total_thickness_cm IS NOT NULL), 0) AS total_thickness_cm,
         first(p.structure_id ORDER BY m.coverage_ratio DESC, p.structure_id) AS structure_id,
         first(p.structure_category ORDER BY m.coverage_ratio DESC, p.structure_id) AS structure_category,
         first(p.base_category ORDER BY m.coverage_ratio DESC, p.structure_id) AS base_category,
         first(p.effective_time_status ORDER BY m.coverage_ratio DESC, p.structure_id) AS structure_effective_time_status,
         first(k.wearing_material ORDER BY m.coverage_ratio DESC, p.structure_id) AS wearing_material_family,
         first(k.modified_binder ORDER BY m.coverage_ratio DESC, p.structure_id) AS has_modified_binder,
         bool_or(p.has_thickness_conflict) AS has_thickness_conflict,
         list(DISTINCT p.source_record_id ORDER BY p.source_record_id) AS structure_source_record_ids
  FROM segment_structure_mapping m JOIN pavement_structures p USING (structure_id)
  LEFT JOIN materials k USING (structure_id)
  WHERE m.coverage_ratio > 0 AND p.pavement_type = 'asphalt'
  GROUP BY m.segment_id
), traffic AS (
  SELECT b.segment_id, b.evaluation_year, t.traffic_year, t.natural_traffic_veh_per_day,
         t.heavy_vehicle_veh_per_day, t.heavy_vehicle_ratio_pct,
         b.evaluation_year - t.traffic_year AS traffic_lag_years,
         m.source_granularity AS traffic_source_granularity, t.source_record_id AS traffic_source_record_id,
         t.has_quality_flag AS traffic_has_quality_flag, m.confidence_status AS traffic_confidence_status,
         coalesce(contains(t.quality_flags, 'suspected_outlier_extreme_volume'), false)
           OR coalesce(m.confidence_status = 'outlier_flagged_traffic', false) AS traffic_is_suspected_outlier
  FROM prediction_bases b JOIN segment_traffic_mapping m ON m.segment_id = b.segment_id
  JOIN traffic_records t USING (traffic_record_id)
  WHERE t.traffic_year <= b.evaluation_year AND m.traffic_year = t.traffic_year
  QUALIFY row_number() OVER (
    PARTITION BY b.segment_id, b.evaluation_year
    ORDER BY t.traffic_year DESC, (m.source_granularity = 'toll_section_direction') DESC,
             m.coverage_ratio DESC NULLS LAST, t.traffic_record_id, m.seg_traffic_map_id
  ) = 1
), maintenance_source AS (
  SELECT m.segment_id, m.event_id,
         min(src.source_eval_year) AS first_evidence_year,
         first(src.source_record_id ORDER BY src.source_eval_year, src.source_record_id) AS source_record_id
  FROM segment_maintenance_mapping m JOIN segment_master s USING (segment_id)
  JOIN maintenance_event_observations eo USING (event_id)
  JOIN maintenance_observations o USING (observation_id)
  JOIN maintenance_observation_sources src USING (observation_id)
  WHERE o.route_id = s.route_id AND o.direction_code = s.direction_code
    AND (o.lane_code = s.lane_code OR o.lane_code IS NULL)
    AND o.start_stake_m < s.end_stake_m AND o.end_stake_m > s.start_stake_m
    AND NOT src.is_backfilled_into_earlier_table AND src.source_eval_year >= o.reported_year
  GROUP BY m.segment_id, m.event_id
), year_conflict_pairs AS (
  SELECT a.event_id AS first_event, b.event_id AS second_event,
         greatest(a.reported_year, b.reported_year,
                  a.earliest_non_backfill_eval_year, b.earliest_non_backfill_eval_year) AS first_conflict_year
  FROM data_conflicts c
  JOIN maintenance_events a ON a.event_id = split_part(c.record_id, '|', 1)
  JOIN maintenance_events b ON b.event_id = split_part(c.record_id, '|', 2)
  WHERE c.category = 'maintenance_event_year_conflict'
    AND a.earliest_non_backfill_eval_year IS NOT NULL AND b.earliest_non_backfill_eval_year IS NOT NULL
), maintenance_conflicts AS (
  SELECT event_id, min(first_conflict_year) AS first_conflict_year
  FROM (SELECT first_event AS event_id, first_conflict_year FROM year_conflict_pairs
        UNION ALL SELECT second_event, first_conflict_year FROM year_conflict_pairs)
  GROUP BY event_id
), maintenance_links AS (
  SELECT m.segment_id, m.event_id, m.reported_year, src.first_evidence_year, src.source_record_id,
         (e.treatment_review_status = 'approved'
          AND e.process_type NOT IN ('base_or_subgrade_grouting', 'unknown_mill_or_overlay')) AS is_surface,
         (e.lane_code = s.lane_code AND m.source_granularity = 'lane_segment'
           AND m.match_method IN ('exact_or_contained_lane_event', 'partial_lane_event_overlap')) AS is_lane,
         (e.event_status = 'conflict' OR m.confidence_status = 'conflict'
           OR nullif(e.conflict_reason, '') IS NOT NULL) AS is_conflict,
         c.first_conflict_year
  FROM segment_maintenance_mapping m JOIN segment_master s USING (segment_id)
  JOIN maintenance_events e USING (event_id)
  LEFT JOIN maintenance_source src ON src.segment_id = m.segment_id AND src.event_id = m.event_id
  LEFT JOIN maintenance_conflicts c ON c.event_id = m.event_id
), maintenance_by_year AS (
  SELECT b.segment_id, b.evaluation_year, m.* EXCLUDE (segment_id),
         CASE WHEN m.reported_year <= b.evaluation_year AND m.first_evidence_year <= b.evaluation_year THEN
           CASE WHEN m.is_conflict AND m.first_conflict_year IS NULL THEN NULL
                WHEN m.is_conflict AND m.first_conflict_year <= b.evaluation_year THEN 'conflict'
                WHEN m.is_lane THEN 'lane' ELSE 'direction_candidate' END
         END AS as_of_kind
  FROM prediction_bases b LEFT JOIN maintenance_links m USING (segment_id)
), maintenance AS (
  SELECT segment_id, evaluation_year,
         count(DISTINCT event_id) FILTER (WHERE reported_year < evaluation_year AND as_of_kind = 'lane')
           AS prior_maint_count_lt_t,
         evaluation_year - max(reported_year) FILTER (WHERE reported_year < evaluation_year AND as_of_kind = 'lane')
           AS years_since_prior_maint_lt_t,
         evaluation_year - max(reported_year) FILTER (WHERE reported_year < evaluation_year
           AND as_of_kind = 'lane' AND is_surface) AS years_since_last_surface_maint,
         count(*) FILTER (WHERE reported_year = evaluation_year AND as_of_kind = 'lane') > 0 AS has_same_year_t_maint,
         count(DISTINCT event_id) FILTER (WHERE reported_year < evaluation_year AND as_of_kind = 'direction_candidate')
           AS prior_direction_candidate_maint_count_lt_t,
         count(*) FILTER (WHERE reported_year = evaluation_year AND as_of_kind = 'direction_candidate') > 0
           AS has_same_year_t_direction_candidate_maint,
         count(*) FILTER (WHERE as_of_kind = 'conflict') > 0 AS has_maint_conflict_le_t,
         max(first_conflict_year) FILTER (WHERE as_of_kind = 'conflict') AS maint_max_conflict_year_t,
         max(first_evidence_year) FILTER (WHERE as_of_kind IS NOT NULL) AS maint_max_source_year_t,
         list(DISTINCT source_record_id ORDER BY source_record_id) FILTER (WHERE as_of_kind IS NOT NULL)
           AS maint_source_record_ids
  FROM maintenance_by_year
  GROUP BY segment_id, evaluation_year
)
SELECT b.segment_id, b.evaluation_year,
       CASE WHEN b.pci_standard_t = d.pci_standard THEN coalesce(b.pci_repaired_t, d.pci_repaired)
            ELSE b.pci_repaired_t END AS pci_repaired_t,
       d.source_record_id AS distress_source_record_id,
       d.distress_item_count AS distress_item_count_t, d.patch_trace_item_count AS patch_trace_item_count_t,
       d.dr_standard_pct AS dr_standard_pct_t,
       CASE WHEN d.inspection_id IS NOT NULL THEN coalesce(a.weighted_damage, 0) END AS weighted_damage_norm_m2_t,
       100 * weighted_damage_norm_m2_t / nullif(d.inspected_area_m2, 0) AS damage_density_pct_t,
       CASE WHEN d.inspection_id IS NOT NULL THEN coalesce(a.structural, 0) END AS distress_alligator_structural_count_t,
       CASE WHEN d.inspection_id IS NOT NULL THEN coalesce(a.alligator, 0) > 0 END AS distress_alligator_flag_t,
       CASE WHEN d.inspection_id IS NOT NULL THEN coalesce(a.long_trans, 0) END AS distress_long_trans_count_t,
       CASE WHEN d.inspection_id IS NOT NULL THEN coalesce(a.deformation, 0) END AS distress_deformation_count_t,
       CASE WHEN d.inspection_id IS NOT NULL THEN coalesce(a.surface_defect, 0) END AS distress_surface_defect_count_t,
       b.evaluation_year - r.opening_year AS service_age_years,
       r.design_deflection_001mm, r.source_record_id AS route_source_record_id,
       p.* EXCLUDE (segment_id), t.* EXCLUDE (segment_id, evaluation_year),
       m.* EXCLUDE (segment_id, evaluation_year)
FROM prediction_bases b JOIN routes r USING (route_id)
LEFT JOIN detail d USING (segment_id, evaluation_year) LEFT JOIN damage a ON a.inspection_id = d.inspection_id
LEFT JOIN structure p USING (segment_id) LEFT JOIN traffic t USING (segment_id, evaluation_year)
JOIN maintenance m USING (segment_id, evaluation_year)
"""


def add_history(annual: pd.DataFrame) -> pd.DataFrame:
    annual = annual.sort_values(["evaluation_year", "segment_id"]).reset_index(drop=True)
    grouped = annual.groupby("segment_id", sort=False)
    annual["history_years_count_le_t"] = grouped.cumcount() + 1
    sources = annual["source_record_id"].to_numpy()
    history_ids: list[list[str]] = [[] for _ in sources]
    for positions in grouped.indices.values():
        ids = sources[positions].tolist()
        for i, position in enumerate(positions, start=1):
            history_ids[position] = ids[:i]
    annual["history_source_record_ids_le_t"] = history_ids
    for name in SUBINDICES:
        base = f"{name}_t"
        annual[f"mask_{SHORT_NAMES[name]}_t"] = annual[base].notna()
        rolling = grouped[base].expanding(min_periods=1)
        annual[f"{name}_rolling_min_le_t"] = rolling.min().droplevel(0)
        annual[f"{name}_rolling_std_le_t"] = rolling.std(ddof=0).droplevel(0)
    for lag in (1, 2):
        previous = annual[KEY + INDEX_COLUMNS + ["source_record_id"]].rename(columns={
            **{f"{name}_t": f"{name}_t_minus_{lag}" for name in SUBINDICES},
            "source_record_id": f"lag{lag}_source_record_id",
        })
        previous[f"lag{lag}_evaluation_year"] = previous["evaluation_year"]
        previous["evaluation_year"] += lag
        annual = annual.merge(previous, on=KEY, how="left", validate="one_to_one", sort=False)
    for name in SUBINDICES:
        annual[f"{name}_delta_prev_1y"] = annual[f"{name}_t"] - annual[f"{name}_t_minus_1"]
        annual[f"{name}_slope_prev_2y"] = (annual[f"{name}_t"] - annual[f"{name}_t_minus_2"]) / 2
    return annual
