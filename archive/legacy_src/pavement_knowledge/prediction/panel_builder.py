"""Build causal, lane-level asphalt transitions from the frozen fact store."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pyarrow as pa

from .case_priors import add_case_priors, prior_columns
from .normative import SUBINDICES, synthesize_pqi
from .schemas import PredictionMode

KEY = ["segment_id", "evaluation_year"]
INDEX_COLUMNS = [f"{name}_t" for name in SUBINDICES]
SHORT_NAMES = dict(zip(SUBINDICES, ("pci", "rqi", "rdi", "pbi", "sri")))
HISTORY_SUFFIXES = ("t_minus_1", "t_minus_2", "delta_prev_1y", "slope_prev_2y", "rolling_min_le_t", "rolling_std_le_t")
BASE_CONTEXT = (
    "lane_code", "is_main_driving_lane", "direction_code", "segment_length_m",
    "is_standard_100m", "history_years_count_le_t",
)
K1_COLUMNS = (
    "distress_item_count_t", "weighted_damage_norm_m2_t", "damage_density_pct_t",
    "distress_alligator_structural_count_t", "distress_alligator_flag_t",
    "distress_long_trans_count_t", "distress_deformation_count_t", "distress_surface_defect_count_t",
    "patch_gap_t", "patch_trace_item_count_t", "dr_standard_pct_t", "pssi_t", "mask_pssi_t",
    "surface_thickness_cm", "base_thickness_cm", "cushion_thickness_cm", "total_thickness_cm",
    "structure_category", "base_category", "has_modified_binder", "wearing_material_family",
    "has_thickness_conflict", "natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day",
    "heavy_vehicle_ratio_pct", "traffic_lag_years", "traffic_source_granularity",
    "traffic_has_quality_flag", "traffic_is_suspected_outlier", "traffic_confidence_status",
    "service_age_years", "design_deflection_001mm", "prior_maint_count_lt_t",
    "years_since_prior_maint_lt_t", "has_same_year_t_maint",
    "prior_direction_candidate_maint_count_lt_t", "has_same_year_t_direction_candidate_maint",
    "has_maint_conflict_le_t",
)
K2_CONTEXT = ("is_structure_boundary_t", "gated_neighbor_count_t", "adjacent_lane_count_t")
CATEGORICAL_FEATURES = frozenset((
    "lane_code", "direction_code", "structure_category", "base_category",
    "wearing_material_family", "traffic_source_granularity", "traffic_confidence_status",
))
ADJACENT_INDICES = ("pci_standard", "rdi", "rqi")
MAINT_REGIME_FLAGS = {
    kind: f"eval_only_has_t_or_t1_{kind}_maint" for kind in ("lane", "direction_candidate", "conflict")
}


def _base_columns(indices: tuple[str, ...]) -> tuple[str, ...]:
    return (
        *BASE_CONTEXT, *(f"{name}_t" for name in indices),
        *(f"mask_{SHORT_NAMES[name]}_t" for name in indices),
        *(f"{name}_{suffix}" for name in indices for suffix in HISTORY_SUFFIXES),
    )


def _k2_columns(indices: tuple[str, ...], mode: str) -> tuple[str, ...]:
    return (
        *K2_CONTEXT,
        *(f"{name}_{stat}_t" for name in indices for stat in ("gated_neighbor_mean", "spatial_residual")),
        *(f"{name}_{stat}_t" for name in ADJACENT_INDICES if name in indices
          for stat in ("adjacent_lane_mean", "lateral_difference")),
        *prior_columns(mode),
    )


FEATURE_GROUPS = {
    "base": {"full_5": _base_columns(SUBINDICES), "pci_fallback": _base_columns(("pci_standard",))},
    "k1": {"full_5": K1_COLUMNS, "pci_fallback": K1_COLUMNS},
    "k2": {"full_5": _k2_columns(SUBINDICES, "full_5"),
           "pci_fallback": _k2_columns(("pci_standard",), "pci_fallback")},
}


def feature_columns(mode: PredictionMode, groups: tuple[str, ...] = ("base",)) -> list[str]:
    columns = [column for group in groups for column in FEATURE_GROUPS[group][mode]]
    if len(set(columns)) != len(columns) or any(
        name.startswith(("eval_only_", "target_", "delta_")) or name == "eval_target_full_5"
        for name in columns
    ):
        raise ValueError("Feature groups must be disjoint, with labels excluded")
    return columns


def split_content_sha256(table: pa.Table) -> str:
    """Hash ordered Arrow data and types, independent of Parquet encoding and pandas metadata."""
    table = table.combine_chunks().replace_schema_metadata(None)
    buffer = pa.BufferOutputStream()
    with pa.ipc.new_stream(buffer, table.schema) as writer:
        writer.write_table(table)
    return sha256(buffer.getvalue()).hexdigest()


INSPECTION_MATCHES_SQL = """
SELECT s.segment_id, s.route_id, s.direction_code, s.lane_code,
       s.start_stake_m, s.end_stake_m, s.segment_length_m, s.is_standard_100m,
       s.is_canonical_non_overlapping_grid, i.evaluation_year,
       i.inspection_id, i.source_record_id, i.source_table_type, m.seg_insp_map_id,
       m.coverage_ratio AS inspection_coverage_ratio, m.source_coverage_ratio,
       m.match_method AS inspection_match_method,
       i.pci_standard AS pci_standard_t, i.pci_repaired AS pci_repaired_t,
       i.rqi AS rqi_t, i.rdi AS rdi_t, i.pbi AS pbi_t, i.sri AS sri_t,
       i.pssi AS pssi_t, i.pqi AS eval_only_pqi_t
FROM segment_inspection_mapping m JOIN inspections i USING (inspection_id)
JOIN segment_master s USING (segment_id)
WHERE i.pavement_type = 'asphalt' AND i.source_table_type IN ('PQI', 'asphalt_PCI')
  AND m.lane_compatibility = 'exact_lane' AND i.evaluation_year BETWEEN ? AND ?
"""


def _select_annual_inspections(matches: pd.DataFrame, minimum: float):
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
    audit = {
        "min_inspection_coverage_ratio": minimum,
        "input_mapping_rows": len(matches),
        "dropped_noncanonical_mapping_rows": int((~canonical).sum()),
        "dropped_noncanonical_segment_ids": sorted(set(matches.loc[~canonical, "segment_id"])),
        "dropped_low_coverage_canonical_mapping_rows": int((canonical & ~covered).sum()),
        "dropped_competing_source_mapping_rows": len(ranked) - len(source_winners),
        "dropped_alternate_segment_year_mapping_rows": len(source_winners) - len(annual),
        "dropped_segment_years": len(matches.drop_duplicates(KEY)) - len(annual),
    }
    return annual, source_winners[["seg_insp_map_id"]], audit


def _transition_keys(annual: pd.DataFrame) -> pd.DataFrame:
    keys = annual[KEY].drop_duplicates()
    return keys.merge(keys.assign(evaluation_year=keys["evaluation_year"] - 1), on=KEY)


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
         END AS as_of_kind,
         CASE WHEN m.is_conflict THEN 'conflict'
              WHEN m.is_lane THEN 'lane' ELSE 'direction_candidate' END AS eval_kind
  FROM prediction_bases b LEFT JOIN maintenance_links m USING (segment_id)
), maintenance AS (
  SELECT segment_id, evaluation_year,
         count(DISTINCT event_id) FILTER (WHERE reported_year < evaluation_year AND as_of_kind = 'lane')
           AS prior_maint_count_lt_t,
         evaluation_year - max(reported_year) FILTER (WHERE reported_year < evaluation_year AND as_of_kind = 'lane')
           AS years_since_prior_maint_lt_t,
         count(*) FILTER (WHERE reported_year = evaluation_year AND as_of_kind = 'lane') > 0 AS has_same_year_t_maint,
         count(DISTINCT event_id) FILTER (WHERE reported_year < evaluation_year AND as_of_kind = 'direction_candidate')
           AS prior_direction_candidate_maint_count_lt_t,
         count(*) FILTER (WHERE reported_year = evaluation_year AND as_of_kind = 'direction_candidate') > 0
           AS has_same_year_t_direction_candidate_maint,
         count(*) FILTER (WHERE as_of_kind = 'conflict') > 0 AS has_maint_conflict_le_t,
         max(first_conflict_year) FILTER (WHERE as_of_kind = 'conflict') AS maint_max_conflict_year_t,
         max(first_evidence_year) FILTER (WHERE as_of_kind IS NOT NULL) AS maint_max_source_year_t,
         list(DISTINCT source_record_id ORDER BY source_record_id) FILTER (WHERE as_of_kind IS NOT NULL)
           AS maint_source_record_ids,
         count(*) FILTER (WHERE reported_year = evaluation_year + 1) > 0 AS eval_only_has_t1_maint,
         count(*) FILTER (WHERE reported_year IN (evaluation_year, evaluation_year + 1)) > 0
           AS eval_only_has_t_or_t1_maint,
         count(*) FILTER (WHERE reported_year IN (evaluation_year, evaluation_year + 1) AND eval_kind = 'lane') > 0
           AS eval_only_has_t_or_t1_lane_maint,
         count(*) FILTER (WHERE reported_year IN (evaluation_year, evaluation_year + 1)
                           AND eval_kind = 'direction_candidate') > 0 AS eval_only_has_t_or_t1_direction_candidate_maint,
         count(*) FILTER (WHERE reported_year IN (evaluation_year, evaluation_year + 1) AND eval_kind = 'conflict') > 0
           AS eval_only_has_t_or_t1_conflict_maint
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


def _add_history(annual: pd.DataFrame) -> pd.DataFrame:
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


def _record_ids(*values) -> list[str]:
    ids: list[str] = []
    for value in values:
        if isinstance(value, str):
            ids.append(value)
        elif isinstance(value, (list, tuple, np.ndarray)):
            ids.extend(item for item in value if isinstance(item, str))
    return list(dict.fromkeys(ids))


def _two_neighbor_mean(first: pd.Series, second: pd.Series) -> pd.Series:
    return pd.concat([first, second], axis=1).mean(axis=1)


def add_spatial_features(annual: pd.DataFrame) -> pd.DataFrame:
    """Join neighboring observations at the focal year and apply the longitudinal structure gate."""
    keys = ["route_id", "direction_code", "evaluation_year", "lane_code", "start_stake_m"]
    measures = [
        "end_stake_m", "structure_id", "structure_category", "source_record_id", *INDEX_COLUMNS,
    ]
    ordered = annual.sort_values(
        ["is_canonical_non_overlapping_grid", "inspection_coverage_ratio", "segment_id"],
        ascending=[False, False, True],
    )
    lookup = ordered.drop_duplicates(keys).set_index(keys)[measures]
    longitudinal = ordered[ordered["is_standard_100m"]].drop_duplicates(keys).set_index(keys)[measures]

    def adjacent(table: pd.DataFrame, **changes) -> pd.DataFrame:
        focal = annual[keys].assign(**changes)
        matched = table.reindex(pd.MultiIndex.from_frame(focal)).set_axis(annual.index)
        return matched

    left = adjacent(longitudinal, start_stake_m=annual["start_stake_m"] - 100)
    right = adjacent(longitudinal, start_stake_m=annual["end_stake_m"])
    contiguous = (
        annual["is_standard_100m"] & left["end_stake_m"].eq(annual["start_stake_m"]),
        annual["is_standard_100m"] & right["source_record_id"].notna(),
    )
    gates, boundaries = [], []
    for neighbor, touches in zip((left, right), contiguous):
        known = touches & annual["structure_id"].notna() & neighbor["structure_id"].notna()
        known &= annual["structure_category"].notna() & neighbor["structure_category"].notna()
        same = neighbor["structure_id"].eq(annual["structure_id"])
        same &= neighbor["structure_category"].eq(annual["structure_category"])
        gates.append((known & same).fillna(False))
        boundaries.append((known & ~same).fillna(False))

    lane_order = {lane: i for i, lane in enumerate("ABCDEF")}
    lanes = annual["lane_code"].map(lane_order)
    lane_by_position = dict(enumerate(lane_order))
    across_left = adjacent(lookup, lane_code=(lanes - 1).map(lane_by_position))
    across_right = adjacent(lookup, lane_code=(lanes + 1).map(lane_by_position))
    spatial = {
        "is_structure_boundary_t": boundaries[0] | boundaries[1],
        "gated_neighbor_count_t": gates[0].astype(int) + gates[1].astype(int),
        "adjacent_lane_count_t": across_left["source_record_id"].notna().astype(int)
                                 + across_right["source_record_id"].notna().astype(int),
    }
    for name in SUBINDICES:
        base = f"{name}_t"
        mean = _two_neighbor_mean(left[base].where(gates[0]), right[base].where(gates[1]))
        spatial[f"{name}_gated_neighbor_mean_t"] = mean
        spatial[f"{name}_spatial_residual_t"] = annual[base] - mean
    for name in ADJACENT_INDICES:
        base = f"{name}_t"
        mean = _two_neighbor_mean(across_left[base], across_right[base])
        spatial[f"{name}_adjacent_lane_mean_t"] = mean
        spatial[f"{name}_lateral_difference_t"] = annual[base] - mean
    spatial["neighbor_source_record_ids_t"] = [
        _record_ids(*ids) for ids in zip(
            left["source_record_id"].where(gates[0]), right["source_record_id"].where(gates[1]),
            across_left["source_record_id"], across_right["source_record_id"],
        )
    ]
    return pd.concat([annual, pd.DataFrame(spatial, index=annual.index)], axis=1)


def build_panel(
    database: Path, base_years: dict[str, list[int]], top_k: int = 25, min_inspection_coverage_ratio: float = 0.80,
) -> tuple[pd.DataFrame, int, dict]:
    split_for_year = {year: split for split, years in base_years.items() for year in years}
    if set(base_years) != {"train", "val", "test"} or len(split_for_year) != sum(map(len, base_years.values())):
        raise ValueError("Train, validation and test must have unique base years")
    if not 0 < min_inspection_coverage_ratio <= 1:
        raise ValueError("Minimum inspection coverage must be in (0, 1]")
    with duckdb.connect(str(database), read_only=True) as connection:
        matches = connection.execute(INSPECTION_MATCHES_SQL, [min(split_for_year), max(split_for_year) + 1]).df()
        annual, source_winners, selection = _select_annual_inspections(matches, min_inspection_coverage_ratio)
        old_transitions = _transition_keys(matches)
        annual = annual.drop(columns=["seg_insp_map_id", "source_coverage_ratio"])
        if annual.duplicated(KEY).any():
            raise ValueError("Duplicate segment/year records")
        bases = annual[annual["evaluation_year"].le(max(split_for_year))].copy()
        connection.register("prediction_bases", bases)
        connection.register("prediction_inspection_winners", source_winners)
        context = connection.execute(CONTEXT_SQL).df()

    bases = _add_history(bases.drop(columns="pci_repaired_t")).merge(
        context, on=KEY, how="left", validate="one_to_one",
    )
    bases["patch_gap_t"] = bases["pci_repaired_t"] - bases["pci_standard_t"]
    bases["mask_pssi_t"] = bases["pssi_t"].notna()
    bases["is_main_driving_lane"] = bases["lane_code"].isin(("A", "B"))
    bases["input_mode"] = np.where(bases[INDEX_COLUMNS].notna().all(axis=1), "full_5", "pci_fallback")
    bases["as_of_year"] = bases["evaluation_year"]
    bases["spatial_block_id"] = [
        f"{route}_KM{int(stake // 1000):04d}" for route, stake in zip(bases["route_id"], bases["start_stake_m"])
    ]
    bases = add_spatial_features(bases)
    ids = [
        "source_record_id", "distress_source_record_id", "route_source_record_id", "traffic_source_record_id",
        "structure_source_record_ids", "maint_source_record_ids",
        "history_source_record_ids_le_t", "neighbor_source_record_ids_t",
    ]
    bases["source_record_ids"] = [_record_ids(*values) for values in bases[ids].itertuples(index=False, name=None)]
    targets = annual[KEY + INDEX_COLUMNS + ["eval_only_pqi_t", "source_record_id", "inspection_coverage_ratio"]]
    targets = targets.rename(columns={
        **{f"{name}_t": f"target_{name}_t1" for name in SUBINDICES},
        "eval_only_pqi_t": "target_pqi_t1", "source_record_id": "target_source_record_id",
        "inspection_coverage_ratio": "target_inspection_coverage_ratio",
    })
    targets["after_eval_year"] = targets["evaluation_year"]
    targets["evaluation_year"] -= 1
    panel = bases[bases["evaluation_year"].isin(split_for_year)].merge(
        targets, on=KEY, how="inner", validate="one_to_one",
    ).sort_values(KEY[::-1]).reset_index(drop=True)
    panel["panel_row_id"] = np.arange(len(panel), dtype=np.int32)
    panel["split"] = panel["evaluation_year"].map(split_for_year)
    panel["is_frozen_test"] = panel["split"].eq("test")
    panel["eval_target_full_5"] = panel["input_mode"].eq("full_5") & panel[
        [f"target_{name}_t1" for name in SUBINDICES]
    ].notna().all(axis=1)
    panel["eval_only_is_natural_regime"] = ~panel["eval_only_has_t_or_t1_maint"]
    for name in SUBINDICES:
        panel[f"target_delta_{name}"] = panel[f"target_{name}_t1"] - panel[f"{name}_t"]
    panel["target_delta_pqi"] = panel["target_pqi_t1"] - panel["eval_only_pqi_t"]
    old_counts = old_transitions["evaluation_year"].value_counts()
    new_counts = panel["evaluation_year"].value_counts()
    selection["dropped_transitions_by_base_year"] = {
        year: int(old_counts.get(year, 0) - new_counts.get(year, 0)) for year in sorted(split_for_year)
    }
    return add_case_priors(panel, top_k), len(annual), selection


def validate_panel(
    panel: pd.DataFrame, base_years: dict[str, list[int]], top_k: int, min_inspection_coverage_ratio: float = 0.80,
) -> dict[str, int]:
    """Fail on any temporal, provenance, mode, split, or feature integrity violation."""
    t = panel["as_of_year"].to_numpy()
    expected_split = {year: split for split, years in base_years.items() for year in years}
    target_columns = [f"target_{name}_t1" for name in SUBINDICES]
    full_inputs = panel[INDEX_COLUMNS].notna().all(axis=1)
    traffic_known = panel["traffic_year"].notna()
    source_cells = pd.concat([
        panel[["segment_id", "source_record_id"]],
        panel[["segment_id", "target_source_record_id"]].rename(columns={"target_source_record_id": "source_record_id"}),
    ]).drop_duplicates()
    checks = {
        "duplicate_segment_years": int(panel.duplicated(KEY).sum()),
        "duplicate_source_transition_pairs": int(panel.duplicated(["source_record_id", "target_source_record_id"]).sum()),
        "source_records_mapped_to_multiple_segments": int(source_cells["source_record_id"].duplicated().sum()),
        "noncanonical_or_low_coverage_rows": int((
            ~panel["is_canonical_non_overlapping_grid"] | ~panel["inspection_coverage_ratio"].ge(min_inspection_coverage_ratio)
            | ~panel["target_inspection_coverage_ratio"].ge(min_inspection_coverage_ratio)
        ).sum()),
        "as_of_or_horizon_errors": int(((panel["evaluation_year"] != t) | (panel["after_eval_year"] != t + 1)).sum()),
        "split_or_frozen_flag_errors": int((
            (panel["split"] != panel["evaluation_year"].map(expected_split))
            | (panel["is_frozen_test"] != panel["split"].eq("test"))
        ).sum()),
        "mode_or_target_mask_errors": int((
            (panel["input_mode"].eq("full_5") != full_inputs)
            | (panel["eval_target_full_5"] != (full_inputs & panel[target_columns].notna().all(axis=1)))
        ).sum()),
        "missing_pci_or_provenance": int(panel[[
            "pci_standard_t", "target_pci_standard_t1", "source_record_id", "target_source_record_id",
        ]].isna().any(axis=1).sum()),
        "traffic_future_year_rows": int((panel["traffic_year"] > t).sum()),
        "traffic_lag_errors": int((panel.loc[traffic_known, "traffic_lag_years"]
            != (panel["as_of_year"] - panel["traffic_year"])[traffic_known]).sum()),
        "maintenance_future_source_rows": int((panel["maint_max_source_year_t"] > t).sum()),
        "maintenance_future_conflict_rows": int((panel["maint_max_conflict_year_t"] > t).sum()),
        "rolling_history_provenance_errors": sum(
            len(history) != count or history[-1] != current or not set(history).issubset(source_ids)
            for history, count, current, source_ids in panel[[
                "history_source_record_ids_le_t", "history_years_count_le_t", "source_record_id", "source_record_ids",
            ]].itertuples(index=False, name=None)
        ),
        "regime_flag_errors": int((
            (panel["eval_only_is_natural_regime"] == panel["eval_only_has_t_or_t1_maint"])
            | (panel["eval_only_has_t_or_t1_maint"] != panel[list(MAINT_REGIME_FLAGS.values())].any(axis=1))
            | (panel["eval_only_has_t1_maint"] & ~panel["eval_only_has_t_or_t1_maint"])
        ).sum()),
        "patch_gap_errors": int((~np.isclose(
            panel["patch_gap_t"], panel["pci_repaired_t"] - panel["pci_standard_t"], equal_nan=True,
        )).sum()),
    }
    for lag in (1, 2):
        lag_year = panel[f"lag{lag}_evaluation_year"]
        checks[f"lag{lag}_year_errors"] = int((lag_year.notna() & lag_year.ne(t - lag)).sum())
    for mode in ("full_5", "pci_fallback"):
        cols = feature_columns(mode, tuple(FEATURE_GROUPS))
        checks[f"{mode}_missing_model_columns"] = len(set(cols) - set(panel.columns))
    route = panel["route_id"].to_numpy()
    block = panel["spatial_block_id"].to_numpy()
    after = panel["after_eval_year"].to_numpy()
    if not np.array_equal(panel["panel_row_id"], np.arange(len(panel))):
        raise ValueError("Panel row IDs must be consecutive for reference validation")
    for prefix in ("hist_prior", "hist_pci_prior"):
        ref_lists = panel[f"{prefix}_ref_row_ids_t"]
        sizes = ref_lists.map(len).to_numpy()
        query = np.repeat(np.arange(len(panel)), sizes)
        refs = np.concatenate(ref_lists.to_list()).astype(int)
        checks[f"{prefix}_size_errors"] = int((
            (sizes > top_k) | ((sizes > 0) != panel[f"has_{prefix}_t"])
        ).sum())
        checks[f"{prefix}_ineligible_references"] = int((
            (after[refs] > t[query]) | (route[refs] == route[query]) | (block[refs] == block[query])
        ).sum())
    if any(checks.values()):
        raise ValueError(f"Panel integrity violations: {checks}")
    return checks


def pqi_parity(database: Path, through_year: int = 2024) -> dict[str, dict[str, float | int | str | None]]:
    """Compare the deterministic formula to measured PQI on pre-test inspections."""
    with duckdb.connect(str(database), read_only=True) as connection:
        frame = connection.execute("""
            SELECT route_id, pqi, pci_standard, rqi, rdi, pbi, sri FROM inspections
            WHERE pavement_type = 'asphalt' AND source_table_type IN ('PQI', 'asphalt_PCI')
              AND evaluation_year <= ?
        """, [through_year]).df()
    frame["absolute_error"] = abs(frame["pqi"] - synthesize_pqi(*(frame[name] for name in SUBINDICES)))
    return {
        route: {"n": int(rows.count()), "mae": float(rows.mean()), "status": "checked"}
        if rows.notna().any() else {"n": 0, "mae": None, "status": "not_applicable_pci_only"}
        for route, rows in frame.groupby("route_id")["absolute_error"]
    }
