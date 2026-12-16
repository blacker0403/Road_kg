"""Project-scoped inputs to the Phase C adapter, with topology before candidate selection."""
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
import json

import duckdb
import numpy as np
import pandas as pd

from pavement_knowledge.decision_v3 import load_catalog, load_config
from pavement_knowledge.decision_v3.network_decision_adapter import DecisionNetworkAdapter, DecisionPool
from pavement_knowledge.decision_v3.smaa_full_archive import FACTORS, run_smaa

from . import MOUNT, ROAD, mounted_database
from .data_onboarding import GEOMETRY, RANK_FIELDS, field_presence
from .project_parameters import pricing_geometry
from .regional_ranking import batched_ranks
from .tools_knowledge import complete_network, decision_row, screening_engine
from .tools_prediction import forecast_frame
from .workspace_manager import select_rows

# Installed only for the current solver task. The public tool contract cannot supply cache data.
solver_cache = ContextVar("solver_cache", default=None)


def stage_frames(stage, build):
    cache = solver_cache.get()
    return cache.frames(stage, build) if cache is not None else build()


class MissingInputs(ValueError):
    def __init__(self, fields, coverage):
        self.fields = fields
        self.coverage = coverage
        super().__init__("Missing project fields: " + ", ".join(fields))


class NoCurrentObservations(ValueError):
    fields = ["current_year_observations"]
    coverage = {}


@dataclass
class ProjectPool(DecisionPool):
    coverage: dict


def _coverage(gaps):
    if gaps.empty:
        return {}
    return dict(scope_unit_count=len(gaps), located_unit_count=int((~gaps[RANK_FIELDS].any(axis=1)).sum()),
                input_gaps={k: gaps.index[gaps[k]].tolist() for k in GEOMETRY if gaps[k].any()})


def settings(meta, *, weight_regime="W_ordinal", custom_weight_order=None, weight_intervals=None):
    cfg, catalog = load_config(), load_catalog()
    if weight_regime not in cfg["weight_regimes"]:
        raise ValueError("Unknown weight regime")
    if custom_weight_order is not None:
        if sorted(custom_weight_order) != sorted(FACTORS) or weight_intervals is not None:
            raise ValueError(f"Provide one permutation of {FACTORS} or weight intervals")
        # Disjoint ordinal bands about normalized descending weights, intersected with the simplex.
        n = len(FACTORS)
        floor = cfg["weight_regimes"]["W_ordinal"]["minimum"]
        step = (1 - n*floor) / sum(range(1, n+1))
        weight_intervals = {k: [floor + (n-i-.5)*step, floor + (n-i+.5)*step]
                            for i, k in enumerate(custom_weight_order)}
    if weight_intervals is not None:
        if set(weight_intervals) != set(FACTORS):
            raise ValueError(f"Weight intervals require {FACTORS}")
        weight_regime = "W_interval"
        cfg["weight_regimes"][weight_regime] = weight_intervals
    cfg["primary_regime"] = weight_regime
    cfg["weight_regimes"] = {weight_regime: cfg["weight_regimes"][weight_regime]}
    rates = catalog["treatments"]
    for kind in ("treatment_overrides", "cost_overrides"):
        for tid, spec in meta.overrides.get(kind, {}).items():
            if isinstance(spec, (int, float)):
                spec = {f"price_{k}": spec for k in ("lo", "mid", "hi")}
            base = rates.get(spec.get("rule_treatment", tid), {})
            rates[tid] = base | spec | {"source_ref": f"{meta.project_id}/{tid}", "price_proxy": "项目情景价"}
    if params := getattr(meta, "parameters", None):
        for tid, rate in params.rates.items():
            rates[tid] = rates[tid] | rate.model_dump(exclude={"source"}) | {"source_ref": rate.source or f"{meta.project_id}/{tid}",
                                                            "price_proxy": "项目设定单价"}
    if "pci_threshold" in meta.overrides.get("threshold_overrides", {}):
        cfg["risk"]["pci_threshold"] = meta.overrides["threshold_overrides"]["pci_threshold"]
    return cfg, catalog


@lru_cache(maxsize=1)
def _mounted_flags():
    with MOUNT["h2"].open() as stream:
        safety = {r["segment_id"] for r in map(json.loads, stream)
                  if "safety_recheck" in r.get("need", {}).get("actions", [])}
    with MOUNT["h1"].open() as stream:
        blocked = [(r["route_id"], r["start_stake_m"]) for r in map(json.loads, stream)
                   if r["status"] == "quality_blocked"]
    return safety, blocked


def _mounted_adapter(cfg, routes):
    filters = [("route_id", "in", routes)] if routes else None
    fields = ["segment_id", "route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m",
              "source_record_id", "as_of_year", "spatial_block_id", "pci_standard_t", "pqi_t", "pbi_t",
              "rqi_t", "sri_t", "rdi_t", "structure_category", "dominant_structure_coverage_t",
              "has_thickness_conflict", "service_age_years", "natural_traffic_veh_per_day", "traffic_year",
              "distress_source_record_id"]
    u = pd.read_parquet(MOUNT["observations"], columns=fields, filters=filters).rename(
        columns={"distress_source_record_id": "detail_id"})
    if u.empty:
        raise ValueError("No operational rows in selected routes")
    safety, blocked = _mounted_flags()
    u["safety_recheck"] = u.segment_id.isin(safety)
    u["structure_review"] = u.dominant_structure_coverage_t.ne(1) | u.has_thickness_conflict
    with duckdb.connect(str(mounted_database()), read_only=True) as db:
        areas = db.execute("""
            SELECT source_record_id AS detail_id, inspected_area_m2 AS area_m2, source_locator AS area_source,
                   route_id, direction_code, lane_code, start_stake_m, end_stake_m
            FROM inspections WHERE source_table_type='asphalt_PCI' AND evaluation_year=?
        """, [int(u.as_of_year.unique().item())]).df()
        obstructions = db.execute("""
            SELECT m.segment_id, min(s.start_stake_m) AS obstruction_start_m, max(s.end_stake_m) AS obstruction_end_m,
                   sum(m.overlap_length_m) AS special_overlap_m,
                   first(m.structure_category ORDER BY m.overlap_length_m DESC, m.structure_id) AS obstruction_category,
                   string_agg(m.structure_id, ',' ORDER BY m.structure_id) AS special_structure_ids,
                   string_agg(m.seg_struct_map_id, ',' ORDER BY m.structure_id) AS structure_map_ids
            FROM segment_structure_mapping m JOIN pavement_structures s USING (structure_id)
            WHERE m.structure_category IN (SELECT unnest(?)) AND m.overlap_length_m > 0 GROUP BY m.segment_id
        """, [sum(cfg["structure"]["categories"].values(), [])]).df()
    location = ["detail_id", "route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m"]
    u = u.merge(areas, on=location, how="left", validate="1:1").merge(
        obstructions, on="segment_id", how="left", validate="1:1")
    u["physical_obstruction"] = u.obstruction_category.notna()
    spec = cfg["anomaly"]
    blocks = {spec["block_template"].format(route_id=r, block=int(s // spec["block_width_m"])) for r, s in blocked}
    evidence = pd.read_parquet(MOUNT["matrix"], filters=filters, columns=[
        "segment_id", "route_id", "direction_code", "lane_code", "start_m", "end_m", "source_record_id",
        "detail_id", "highway_grade", "pavement_type", "candidate", "candidate_inclusive", "candidate_state",
        "treatment_id", "region", "Bel_eff", "l2_missing", "pretreatment_codes", "requires_pretreatment"])
    forecast = pd.read_parquet(MOUNT["forecasts"], filters=filters)
    envelope = pd.read_parquet(MOUNT["envelope"], filters=[*(filters or []), ("scenario", "=", cfg["ipcw_scenario"])])
    return DecisionNetworkAdapter(u, evidence, forecast, envelope, config=cfg, anomaly_blocks=blocks)


def safety_flags(frame, meta, cfg):
    limits = {(m["pavement_type"], g): row["skid_lt"] for m in cfg["matrix"]
              for g in m["grades"] for row in m["rows"] if "skid_lt" in row}
    override = meta.overrides.get("threshold_overrides", {}).get("skid_lt")
    pairs = frame.reindex(columns=["pavement_type", "highway_grade"]).itertuples(index=False, name=None)
    threshold = pd.Series([max(override, limits.get(p, 0.)) if override is not None else limits.get(p) for p in pairs],
                          index=frame.index, dtype=float)
    skid = frame.reindex(columns=["sri_t", "pwi_t", "pwi"]).min(axis=1)
    flags = frame.reindex(columns=["safety_recheck", "poor_skid_resistance"])
    known = flags.notna().any(axis=1) | (skid.notna() & threshold.notna())
    triggered = flags.eq(True).any(axis=1) | skid.lt(threshold)
    if "invalid_safety_input" in frame:
        triggered |= frame.invalid_safety_input
    return triggered.astype("boolean").where(known | triggered)


def _external_adapter(manager, meta, cfg, routes, segments, require_area):
    u = select_rows(manager.units(meta.project_id), routes).copy()
    if u.empty or (segments is not None and not u.segment_id.isin(segments).any()):
        raise NoCurrentObservations(f"No current-year observations in scope for as_of_year={max(meta.years)}")
    width = meta.parameters.width_m
    u = pricing_geometry(u, width)
    gaps = ~field_presence(u.set_index("segment_id"))
    scope = gaps if segments is None else gaps.loc[gaps.index.isin(segments)]
    fields = GEOMETRY if require_area else RANK_FIELDS
    if scope[fields].any(axis=1).all():
        raise MissingInputs([k for k in fields if scope[k].any()], _coverage(scope))
    # Build topology with all locatable neighbours. An unknown structure is
    # special review only, and missing area rules out pricing and gap bridging.
    located = ~gaps[RANK_FIELDS].any(axis=1)
    if require_area:
        located &= ~gaps.lane_code
    u = u.loc[located.to_numpy()].copy()
    # This is a topology key for an undivided assessment, never an inferred up/down measurement.
    if "direction_code" not in u:
        u["direction_code"] = "原表不分方向"
    elif u.direction_code.isna().any():
        u["direction_code"] = u.direction_code.fillna("原表不分方向")
    for key in ("lane_code", "structure_category"):
        if key not in u:
            u[key] = None
    engine = screening_engine(meta)
    units = complete_network(u, engine, "strict_upper_open")
    if require_area:
        evidence = pd.DataFrame([decision_row(unit, d) for unit in units for d in engine.screen_unit(unit)])
        for field in ("l2_missing", "pretreatment_codes"):
            evidence[field] = evidence[field].map(json.dumps)
    else:
        # Ranking consumes only admissibility and belief, not full construction receipts.
        evidence = pd.DataFrame.from_records(
            ((unit.segment_id, unit.candidate, unit.candidate_inclusive, unit.candidate_state,
              d.treatment_id, d.region, d.Bel_eff) for unit in units for d in engine.screen_unit(unit)),
            columns=["segment_id", "candidate", "candidate_inclusive", "candidate_state",
                     "treatment_id", "region", "Bel_eff"])
    forecast, _ = forecast_frame(meta.project_id, manager, route_ids=routes)
    if "pqi_t" not in u:
        u["pqi_t"] = u.segment_id.map(forecast.set_index("segment_id").pqi_t)
    forecast = forecast.drop(columns="pqi_t")
    # Keep the imported value distinct from the effective, grade/override-resolved threshold.
    u = u.rename(columns={"tau_crit": "raw_tau_crit"})
    u["area_source"] = u.source_locator
    u.loc[u.area_estimated, "area_source"] += f" · 桩号长度 × 项目设定宽度 {width} 米（估算）"
    u["safety_recheck"] = safety_flags(u, meta, engine.config).fillna(False).astype(bool)
    if "invalid_safety_input" in u:
        # Keep the source flag unknown. A malformed safety instruction needs
        # separate review before the unit can participate in ordinary works.
        pending = u.invalid_safety_input
        u["structure_review"] = pending
        u["verification_reason"] = np.where(pending, "安全复核标记无效，待核实", "")
    return DecisionNetworkAdapter(u, evidence, forecast, config=cfg, allow_unlaned=not require_area), scope


def decision_pool(manager, meta, cfg, *, route_ids=None, segment_ids=None, allowed_treatments=None,
                  excluded_treatments=None, boundary="strict_upper_open", scenario="Scenario-Full",
                  gap_mode="pure_candidates", require_area=True):
    if boundary not in cfg["boundary_conventions"] or gap_mode not in cfg["gap_modes"]:
        raise ValueError("Invalid boundary or gap mode")
    def base_pool():
        if meta.project_id == ROAD:
            adapter, gaps = _mounted_adapter(cfg, route_ids), pd.DataFrame()
        else:
            adapter, gaps = _external_adapter(manager, meta, cfg, route_ids, segment_ids, require_area)
        if segment_ids is not None:
            u = adapter.network
            outside = ~u.segment_id.isin(segment_ids)
            u.loc[outside, ["candidate", "candidate_inclusive"]] = False
            u.loc[outside, "candidate_state"] = "outside_scope"
        pool = adapter.select(boundary, scenario, gap_mode)
        if solver_cache.get() is not None and require_area:
            # Mixed nested audit details stay in screening receipts, outside the numerical cache.
            pool.evidence = pool.evidence[["segment_id", "treatment_id", "region", "Bel_eff",
                                           "l2_missing", "pretreatment_codes", "requires_pretreatment"]]
        return pool.units, pool.evidence, pool.pending, adapter.evidence[["treatment_id"]].drop_duplicates(), gaps

    units, evidence, pending, methods, gaps = stage_frames("forecast", base_pool)
    known = set(methods.treatment_id)
    requested, banned = set(allowed_treatments or []), set(excluded_treatments or [])
    if (requested | banned) - known:
        raise ValueError(f"Unknown treatment in this network: {sorted((requested | banned)-known)}")
    allowed = (known if allowed_treatments is None else requested) - banned
    if allowed != known:
        # Recompute the SMAA evidence criterion and ledger backups from the same restricted pool.
        evidence = evidence[evidence.treatment_id.isin(allowed)]
        valid = evidence.region.isin(cfg["epistemic"]["eligible_regions"])
        best = evidence[valid].groupby("segment_id").Bel_eff.max()
        units["max_bel_eff"] = units.segment_id.map(best).fillna(0.)
    return ProjectPool(units, evidence, pending, _coverage(gaps))


def interactive_ranks(units, cfg):
    # The full archive retains several dense draw matrices and an n-by-n table.
    if len(units) * max(cfg["smaa_samples"], len(units)) <= 5_000_000:
        archive = run_smaa(units, cfg)
        return archive.primary(cfg), archive.matrices[cfg["primary_regime"]]
    return batched_ranks(units, cfg)


def live_ranks(pool, cfg):
    return interactive_ranks(pool.candidates, cfg)[0]
