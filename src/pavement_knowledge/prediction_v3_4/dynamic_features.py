"""Build a causal annual panel from project observations, never from supplied outcomes."""
from dataclasses import asdict, dataclass
from typing import Literal

import numpy as np
import pandas as pd

from ..core.forecast_primitives import BASE, CATEGORICAL_FEATURES, INDICES, K1, K2A, K2B, SUBINDICES
from ..prediction_v3_1.panel_adapter import WEIGHTS, PanelForecastAdapter, feature_columns
from . import CFG


@dataclass(frozen=True)
class FeatureProfile:
    feature_tier: Literal["tier_0_minimal", "tier_1_base", "tier_2_engineering", "tier_3_rich_knowledge"]
    feature_columns: tuple[str, ...]
    active_families: tuple[str, ...]
    has_age: bool
    has_traffic: bool
    has_structure: bool
    has_distress: bool
    has_maintenance: bool
    has_environment: bool
    excluded_cement_rows: int
    excluded_quality_blocked_rows: int


# The order is the DomainAdapter._SERIES_KEY contract. Keep project locations
# separate from any spatially coarser attributes provided by a supplemental table.
_IDENTITY = ("segment_id", "route", "section", "direction", "lane", "start_m", "end_m", "score_version")
_SCORES = [i + "_t" for i in SUBINDICES]
_LENGTHS = [i + "_history_length_years" for i in SUBINDICES]
_THICKNESS = ("surface_thickness_cm", "base_thickness_cm", "cushion_thickness_cm", "total_thickness_cm",
              "original_asphalt_thickness_mm", "original_asphalt_paving_thickness_cm")
_TRAFFIC = ("natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day", "heavy_vehicle_ratio_pct",
            "measured_cumulative_esal", "traffic_lag_years", "traffic_source_granularity",
            "traffic_has_quality_flag", "traffic_is_suspected_outlier", "traffic_confidence_status",
            "traffic_outlier_mask")
_STRUCTURE = (*_THICKNESS, "structure_id", "structure_category", "base_category", "has_modified_binder",
              "wearing_material_family", "dominant_structure_coverage_t", "structure_effective_time_unknown")
_DISTRESS = (*[k for k in K1 if k.startswith(("distress_", "patch_", "weighted_damage", "damage_density"))],
             "pci_repaired_t", "dr_standard_pct_t", "has_alligator_crack", "has_patch_trace",
             "has_non_patch_distress", "requires_pretreatment", "requires_dual_point_coring")
_MAINTENANCE = (*[k for k in K1 if "maint" in k], "maintenance_history_count", "maintenance_count",
                "maintenance_year", "maintenance_reported_year", "years_since_maintenance")
_ENVIRONMENT = ("annual_rainfall_mm", "annual_freeze_thaw_cycles", "min_temp_c", "max_temp_c", "elevation_m",
                "environment_risk_count")
_SECTION = ("geometry_grade_pct", "pavement_width_m", "route_lane_count", "design_cumulative_axle_loads")
_EXTRA = (*_SECTION, *_ENVIRONMENT, "measured_cumulative_esal", "maintenance_history_count", "maintenance_count",
          "years_since_maintenance", "has_alligator_crack", "has_non_patch_distress", "has_patch_trace",
          "requires_pretreatment", "requires_dual_point_coring")
# The adapter's thickness flag is a mask over four fixed fields. Apply it
# here against the columns actually supplied, before selecting predictors.
_FEATURES = tuple(c for c in (*BASE, *_LENGTHS, *K1, *_EXTRA, *K2A, *K2B) if c != "has_thickness_conflict")


def _mask_evidence(frame):
    """Date a whole evidence family before deriving any features from it."""
    fields = (
        (("traffic_year", "supplemental_traffic_year"), _TRAFFIC, ("traffic_", "vehicle_type_", "supplemental_traffic_",
                                                                  "supplemental_natural_", "supplemental_heavy_")),
        (("structure_effective_year",), (*_STRUCTURE, "has_thickness_conflict", "supplemental_structure_category",
                                         "supplemental_pavement_type", "bridge_tunnel_name"),
         ("structure_",)),
        (("distress_year", "distress_evaluation_year", "distress_detail_year", "evaluation_year"),
         _DISTRESS, ("distress_",)),
        (("environment_year", "observation_year"), (*_ENVIRONMENT, "climate_zone", "freeze_thaw_zone",
                                                     "hydrology_risk", "geology_type"), ("environment_",)),
        (("maintenance_year", "maintenance_reported_year", "maint_max_source_year_t", "maint_max_conflict_year_t"),
         _MAINTENANCE, ("maintenance_", "maint_")),
    )
    for dates, columns, prefixes in fields:
        future = pd.Series(False, index=frame.index)
        for key in frame.columns.intersection(dates):
            frame[key] = pd.to_numeric(frame[key], errors="raise")
            future |= frame[key].gt(frame.as_of_year).fillna(False)
        if future.any():
            for key in frame:
                if key in columns or key in dates or key.startswith(prefixes):
                    frame[key] = frame[key].mask(future)
    for key in ("has_thickness_conflict", "structure_thickness_conflict"):
        if key in frame:
            conflict = frame[key].eq(True).fillna(False)
            for col in frame.columns.intersection(_THICKNESS):
                frame[col] = frame[col].mask(conflict)


def _enrich(frame):
    for dest, src in (("pssi_t", "pssi"), ("distress_item_count_t", "distress_detail_count"),
                      ("traffic_source_granularity", "traffic_spatial_granularity"),
                      ("surface_thickness_cm", "original_asphalt_paving_thickness_cm")):
        if src in frame and dest not in frame:
            frame[dest] = frame[src]
    if "surface_thickness_cm" not in frame and "original_asphalt_thickness_mm" in frame:
        frame["surface_thickness_cm"] = pd.to_numeric(frame.original_asphalt_thickness_mm) / 10
    if "structure_thickness_conflict" in frame:
        frame["has_thickness_conflict"] = frame.structure_thickness_conflict.eq(True) | (
            frame.has_thickness_conflict.eq(True) if "has_thickness_conflict" in frame else False)
    if "traffic_year" in frame:
        frame["traffic_lag_years"] = frame.as_of_year - frame.traffic_year
    if "distress_diagnosis" in frame:
        for key in ("has_alligator_crack", "has_patch_trace", "requires_pretreatment", "requires_dual_point_coring"):
            if key not in frame:
                frame[key] = frame.distress_diagnosis.map(lambda v: v.get(key) if isinstance(v, dict) else None)
    if "environment_risk_tags" in frame:
        frame["environment_risk_count"] = frame.environment_risk_tags.map(
            lambda v: len(v) if isinstance(v, (list, tuple, np.ndarray)) else np.nan)
    for field in ("maintenance_reported_year", "maintenance_year"):
        if field in frame:
            frame["years_since_maintenance"] = frame.as_of_year - frame[field]
            break
    if "service_age_years" not in frame:
        frame["service_age_years"] = np.nan
    if "opening_year" in frame:
        age = frame.as_of_year - pd.to_numeric(frame.opening_year)
        frame["service_age_years"] = frame.service_age_years.fillna(age)
    for key in frame.columns.intersection([*K1, *_EXTRA]):
        if key not in CATEGORICAL_FEATURES:
            frame[key] = pd.to_numeric(frame[key], errors="coerce").astype(float)
            frame[key] = frame[key].where(np.isfinite(frame[key]))
    frame["service_age_years"] = frame.service_age_years.where(frame.service_age_years.ge(0))


def _annual_rows(frame, standalone):
    """Resolve normalized long-format indicator rows without inventing a PCI observation."""
    if "identity" in frame and frame.identity.notna().any():
        supplied = frame.identity.dropna()
        if not supplied.map(lambda x: isinstance(x, (tuple, list, np.ndarray)) and len(x) == len(_IDENTITY)).all():
            raise ValueError("Invalid series identity")
        locations = pd.DataFrame(supplied.tolist(), columns=_IDENTITY, index=supplied.index)
        for key, column in zip(_IDENTITY, ("segment_id", "route_id", "section", "direction_code", "lane_code",
                                          "start_m", "end_m", "score_version")):
            if column not in frame:
                frame[column] = locations[key]
            else:
                given = frame.loc[supplied.index, column]
                if (given.notna() & locations[key].notna() & given.ne(locations[key])).any():
                    raise ValueError("Conflicting series identity")
                frame[column] = frame[column].fillna(locations[key])
    for name, alias in (("direction_code", "direction"), ("lane_code", "lane"), ("route_id", "route"),
                        ("start_m", "start_stake_m"), ("end_m", "end_stake_m")):
        if name not in frame and alias in frame:
            frame[name] = frame[alias]
    if not {"segment_id", "route_id"} <= set(frame) or frame[["segment_id", "route_id"]].isna().any().any():
        raise ValueError("Missing regional unit key")
    frame["route_id"] = frame.route_id.astype(str)
    frame["segment_id"] = frame.segment_id.astype(str)
    if frame.segment_id.str.strip().eq("").any():
        raise ValueError("Empty segment_id")
    for name in frame.columns.intersection(["start_m", "end_m"]):
        frame[name] = pd.to_numeric(frame[name])
    if "start_m" in frame and (frame.start_m.notna().any() or "spatial_block_id" not in frame):
        frame["start_stake_m"] = frame.start_m
    if "section" not in frame:
        section = frame.get("management_unit", pd.Series(None, index=frame.index, dtype=object))
        if "management_unit_from_section" in frame:
            section = section.mask(frame.management_unit_from_section.eq(True).fillna(False))
        frame["section"] = section.fillna(frame.get("region_name", np.nan))
    identity = frame.assign(route=frame.route_id, direction=frame.get("direction_code"),
                            lane=frame.get("lane_code")).reindex(columns=_IDENTITY)
    identity = identity.astype(object).where(identity.notna(), None)
    frame["identity"] = list(identity.itertuples(index=False, name=None))
    # Unlocated historical rows can have a stable ID. Never merge contradictory
    # locations, different score versions, or two surveys at the same grain.
    keys = ["route_id", "segment_id"]
    if "value" in frame or "score_version" in frame or frame.groupby(keys)[
            frame.columns.intersection(["section", "direction_code", "lane_code", "start_m", "end_m"])
    ].nunique().gt(1).any().any():
        frame["_unit"] = pd.factorize(frame.identity, sort=False)[0]
    else:
        frame["_unit"] = frame.groupby(keys, sort=False).ngroup()
    key = ["_unit", "as_of_year"]
    if standalone:
        field = standalone+"_t"
        frame[field] = pd.to_numeric(frame.value)
        if not frame[field].dropna().between(0, 100).all():
            raise ValueError("Invalid regional score")
        if "input_mode" in frame:
            frame = frame.loc[~frame.input_mode.eq("pci_fallback")].copy()
    elif "value" in frame and "pci_standard_t" not in frame:
        frame["_metric"] = frame.metric.str.upper() if "metric" in frame else "PCI"
        unique = frame.loc[~frame.duplicated([*key, "_metric"], keep=False)]
        frame = unique.loc[unique._metric.eq("PCI")].drop(columns="_metric").copy()
        frame["pci_standard_t"] = frame.value
        other = unique.loc[unique._metric.isin([i.upper() for i in INDICES[1:]])]
        if not other.empty:
            values = other.pivot(index=key, columns="_metric", values="value")
            frame = frame.join(values.rename(columns=lambda i: i.lower()+"_t"), on=key)
    field = (standalone or "pci_standard") + "_t"
    if field not in frame:
        raise ValueError("Need observed PCI for a regional panel")
    valid = ~frame.duplicated(key, keep=False) & frame[field].notna()
    if "conflict" in frame:
        valid &= ~frame.conflict.eq(True).fillna(False)
    return frame.loc[valid].sort_values(key).reset_index(drop=True)


def _history(panel):
    """All historical windows end before t, including the last complete annual change."""
    unit, year = panel._unit, panel.as_of_year
    values = panel.set_index(["_unit", "as_of_year"])[_SCORES]
    lag = [values.reindex(pd.MultiIndex.from_arrays([unit, year-k])).set_axis(panel.index) for k in (1, 2, 3)]
    shifted = panel.groupby("_unit", sort=False)[_SCORES].shift(1)
    lengths = shifted.notna().groupby(unit, sort=False).cumsum()
    rolling = shifted.groupby(unit, sort=False).expanding(min_periods=1)
    minima, std = rolling.min().droplevel(0), rolling.std(ddof=0).droplevel(0)
    history = {"history_length_years": panel.groupby("_unit", sort=False).cumcount()}
    for i, col in zip(SUBINDICES, _SCORES):
        history.update({i+"_history_length_years": lengths[col],
                        i+"_t_minus_1": lag[0][col], i+"_t_minus_2": lag[1][col],
                        i+"_delta_prev_1y": lag[0][col] - lag[1][col],
                        i+"_slope_prev_2y": (lag[0][col] - lag[2][col]) / 2,
                        i+"_rolling_min_le_t": minima[col], i+"_rolling_std_le_t": std[col]})
    return pd.concat([panel, pd.DataFrame(history, index=panel.index)], axis=1)


def _spatial(panel):
    """Exact touching intervals or adjacent lanes. Never cross the spatial calibration split."""
    if not {"direction_code", "lane_code", "start_m", "end_m"} <= set(panel):
        return panel
    common = ["route_id", "direction_code", "as_of_year", "pavement_type"]
    common += [k for k in ("section", "score_version") if k in panel]
    # Rank observed alphabetic lane codes inside a route-direction-year. Preserve
    # gaps in numbered lanes, so lane 1 never borrows directly from lane 3.
    lane = panel.lane_code.astype("string")
    order = lane.groupby([panel[c] for c in common], dropna=False).rank(method="dense")
    ordinal = pd.to_numeric(lane.str.extract(r"^(?:L|lane)?(\d+)$", expand=False), errors="coerce").fillna(order)
    valid = panel.direction_code.notna() & lane.notna() & panel.end_m.gt(panel.start_m)
    coords = panel[common + ["start_m", "end_m"]].assign(lane=lane, ordinal=ordinal)
    structure = panel.get("structure_category", pd.Series(None, index=panel.index))
    if "structure_id" in panel:
        structure = panel.structure_id.astype("string").radd("id:").fillna(structure.astype("string"))
    known = structure.notna() & ~structure.isin(["unknown", ""])
    if "dominant_structure_coverage_t" in panel:
        known &= panel.dominant_structure_coverage_t.eq(1)
    scores = [i + "_t" for i in INDICES]
    gates, matches, observations, boundaries = [], [], [], []
    for axes, offset in [(("lane", "end_m"), {"end_m": panel.start_m}),
                         (("lane", "start_m"), {"start_m": panel.end_m}),
                         (("start_m", "end_m", "ordinal"), {"ordinal": ordinal - 1}),
                         (("start_m", "end_m", "ordinal"), {"ordinal": ordinal + 1})]:
        keys = common + list(axes)
        index = pd.MultiIndex.from_frame(coords[keys])
        query = pd.MultiIndex.from_frame(coords[keys].assign(**offset))
        # An ambiguous candidate does not supply a measurement.
        unique = valid & ~index.duplicated(keep=False)
        pos = pd.Series(panel.index[unique], index=index[unique]).reindex(query).set_axis(panel.index)
        other = panel[["partition", *scores]].reindex(pos).set_axis(panel.index)
        match = valid & pos.notna()
        comparable = match & known & known.reindex(pos, fill_value=False).set_axis(panel.index)
        same = structure.eq(structure.reindex(pos).set_axis(panel.index))
        gate = (comparable & same & panel.partition.eq(other.partition)).fillna(False).astype(bool)
        boundaries.append((comparable & ~same).fillna(False).astype(bool))
        gates.append(gate)
        matches.append(match.fillna(False).astype(bool))
        observations.append(other[scores].where(gate, axis=0))
    left, right, inner, outer = gates
    features = dict(left_same_struct_t=left, right_same_struct_t=right,
                    gated_neighbor_count_t=left.astype(int)+right, is_structure_boundary_t=boundaries[0] | boundaries[1],
                    lateral_same_struct_t=inner | outer, adjacent_lane_count_t=matches[2].astype(int)+matches[3],
                    lateral_gated_count_t=inner.astype(int)+outer)
    for offset, mean, diff in [(0, "gated_neighbor_mean", "spatial_residual"),
                               (2, "adjacent_lane_mean", "lateral_difference")]:
        a, b = observations[offset:offset+2]
        avg = a.add(b, fill_value=0) / (a.notna().astype(int) + b.notna()).replace(0, np.nan)
        for i, col in zip(INDICES, scores):
            features[f"{i}_{mean}_t"] = avg[col]
            features[f"{i}_{diff}_t"] = panel[col] - avg[col]
    return pd.concat([panel, pd.DataFrame(features, index=panel.index)], axis=1)


def _profile(panel, pairs, cement, blocked):
    def has(cols):
        return bool(panel[panel.columns.intersection(cols)].notna().any().any())

    age, traffic, structure = has(["service_age_years"]), has(_TRAFFIC), has(_STRUCTURE)
    distress, maintenance = has(_DISTRESS), has(_MAINTENANCE)
    environment = has((*_ENVIRONMENT, "climate_zone", "freeze_thaw_zone", "geology_type", "hydrology_risk"))
    if distress or maintenance or environment:
        tier = "tier_3_rich_knowledge"
    elif age or traffic or structure or has((*_SECTION, "pssi_t", "design_deflection_001mm")):
        tier = "tier_2_engineering"
    else:
        tier = "tier_1_base" if not pairs.empty or has(_SCORES[1:]) else "tier_0_minimal"
    candidates = [c for c in _FEATURES if c in pairs and pairs[c].nunique() > 1
                  and not (c in _LENGTHS and pairs[c].equals(pairs.history_length_years))]
    if feature_columns(candidates) != candidates:
        raise ValueError("Outcome in regional predictors")
    families = tuple(k for k, names in (("BASE", BASE+_LENGTHS), ("K1", [*K1, *_EXTRA]), ("K2A", K2A), ("K2B", K2B))
                     if set(candidates).intersection(names))
    return FeatureProfile(tier, tuple(candidates), families, age, traffic, structure, distress, maintenance,
                          environment, cement, blocked)


def build_causal_regional_panel(source: pd.DataFrame | list[dict], *, origin: int, cfg=CFG
                                ) -> tuple[pd.DataFrame, pd.DataFrame, FeatureProfile]:
    frame = pd.DataFrame(source).reset_index(drop=True)
    if frame.empty:
        frame = frame.reindex(columns=["route_id", "segment_id", "as_of_year", "pci_standard_t"])
    if "as_of_year" not in frame and "year" in frame:
        frame["as_of_year"] = frame.year
    if "as_of_year" not in frame:
        raise ValueError("Missing regional observation year")
    frame["as_of_year"] = pd.to_numeric(frame.as_of_year)
    frame = frame.loc[frame.as_of_year.le(origin), feature_columns(frame)].copy()
    if "available_year" not in frame:
        frame["available_year"] = np.nan
    available = pd.to_numeric(frame.available_year)
    frame = frame.loc[available.isna() | available.le(frame.as_of_year)].copy()
    cement = frame.get("pavement_type", pd.Series(index=frame.index, dtype=str)).eq("cement").fillna(False)
    blocked = frame.get("quality_blocked", pd.Series(False, index=frame.index)).eq(True).fillna(False)
    conflict = frame.get("conflict", pd.Series(False, index=frame.index)).eq(True).fillna(False)
    frame = frame.loc[~(cement | blocked | conflict)].copy()
    # Never accept precalculated history, topology or forecasts from an overlay.
    generated = set(BASE + _LENGTHS + K2A + K2B).difference(_SCORES)
    optional = ("partition", "spatial_block_id", "input_mode", "highway_grade", "pavement_type", "score_version",
                "structure_id", "traffic_year", "maintenance_reported_year", "dominant_structure_coverage_t")
    absent = [c for c in optional if c in frame and frame[c].isna().all()]
    frame = frame.drop(columns=[*generated, *absent, "retained", "panel_row_id", "lag1_evaluation_year", "lag2_evaluation_year"],
                       errors="ignore")
    # DomainAdapter can supply a single measured RQI/RDI/SRI/PBI/PQI series.
    # It supports natural paths only. Never recode its values as PCI or infer other scores.
    standalone = None
    if {"metric", "value"} <= set(frame) and "pci_standard_t" not in frame:
        metrics = set(frame.metric.dropna().str.lower())
        if len(metrics) == 1 and metrics <= set(INDICES[1:]):
            standalone = metrics.pop()
    frame = _annual_rows(frame, standalone)
    _mask_evidence(frame)
    _enrich(frame)
    if frame.empty:
        panel = frame.reindex(columns=list(dict.fromkeys([*frame, *BASE, "input_mode", "pqi_t", "spatial_block_id",
                                                       "panel_row_id", "partition", "tau_crit", *WEIGHTS])))
    elif standalone:
        panel = frame.assign(panel_row_id=np.arange(len(frame)), input_mode="profile",
                             spatial_block_id=frame.route_id, partition=None)
        if "pavement_type" not in panel:
            panel["pavement_type"] = "asphalt"
    else:
        # Temporary distinct series IDs keep repeated external IDs compatible with the adapter.
        panel = PanelForecastAdapter(cfg).adapt(frame.assign(segment_id=frame._unit))
        # The frozen adapter reconstructs PQI with profile weights. The reported
        # survey may be rounded differently. Keep both, without adding a predictor.
        panel["pqi_ceiling_t"] = panel.pqi_t
        if "pqi_t" in frame:
            measured = pd.to_numeric(frame.pqi_t, errors="coerce")
            known = measured.between(0, 100) & panel.pqi_t.notna()
            panel.loc[known, "pqi_ceiling_t"] = np.minimum(panel.loc[known, "pqi_t"], measured[known])
        panel["segment_id"] = panel.identity.str[0]
        panel = _spatial(_history(panel))
    attrs = dict(years_available=int(panel.as_of_year.nunique()), standalone_indicator=standalone,
                 roster_by_year={int(y): int(n) for y, n in panel.groupby("as_of_year").size().items()},
                 unknown_available_year_rows=int(panel.available_year.isna().sum()))
    if panel.empty:
        transitions = panel.copy()
        transitions["after_eval_year"] = pd.Series(dtype=int)
        for i in INDICES:
            transitions["target_"+i+"_t1"] = pd.Series(dtype=float)
    else:
        fields = [standalone+"_t"] if standalone else _SCORES
        following = panel.groupby("_unit", sort=False)[["as_of_year", "pavement_type", "input_mode", *fields]].shift(-1)
        usable = following.as_of_year.eq(panel.as_of_year+1) & following.pavement_type.eq(panel.pavement_type)
        transitions = panel.loc[usable].copy()
        transitions["after_eval_year"] = transitions.as_of_year + 1
        y = following.loc[usable, fields].to_numpy(float)
        transitions[["target_"+field+"1" for field in fields]] = y
    if not panel.empty and not standalone:
        w = transitions[WEIGHTS].to_numpy(float)
        ok = (transitions.input_mode.ne("pci_fallback") & following.loc[usable, "input_mode"].ne("pci_fallback")
              & ((w == 0) | np.isfinite(y)).all(axis=1))
        transitions["target_pqi_t1"] = np.where(ok, (w*np.nan_to_num(y)).sum(axis=1), np.nan)
    current = panel.loc[panel.as_of_year.eq(origin), feature_columns(panel)].copy()
    for output in (transitions, current):
        del output["_unit"]
        output.attrs.update(attrs)
    profile = _profile(panel, transitions, int(cement.sum()), int(blocked.sum()))
    current.attrs["feature_profile"] = asdict(profile)
    return transitions, current, profile
