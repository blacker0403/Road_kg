"""Lane topology is built *before* filtering candidates, evidence or anomaly blocks."""
from dataclasses import dataclass
import json

import duckdb
import numpy as np
import pandas as pd

from . import LANE, METHOD, ROOT, UNIT, load_config

ALIASES = {"direction_code": "direction", "lane_code": "lane", "start_stake_m": "start_m",
           "end_stake_m": "end_m", "structure_category": "structure"}
LOCATION = [*LANE, "start_m", "end_m"]
IDENTITY = [UNIT, *LOCATION, "source_record_id", "detail_id", "highway_grade", "pavement_type",
            "candidate", "candidate_inclusive", "candidate_state", "as_of_year", "spatial_block_id"]


def _frame(data):
    df = data.copy() if isinstance(data, pd.DataFrame) else pd.read_parquet(data)
    df = df.rename(columns=ALIASES)
    if not df.columns.is_unique or UNIT not in df or df[UNIT].isna().any():
        raise ValueError("Ambiguous columns or missing segment ID")
    df[UNIT] = df[UNIT].astype(str)
    return df


def _join(units, values):
    """Never silently drop, duplicate or relocate a unit on a join."""
    same = [c for c in units if c in values and c != UNIT]
    a = units.set_index(UNIT)
    b = values.set_index(UNIT)
    missing = ~a.index.isin(b.index)
    if not a.index.is_unique or not b.index.is_unique or (missing & ~a.quarantined).any():
        raise ValueError("Duplicate units or incomplete network join")
    b = b.reindex(a.index)
    for c in same:
        if not (missing | a[c].eq(b[c]).fillna(False) | (a[c].isna() & b[c].isna())).all():
            raise ValueError(f"Conflicting source or location: {c}")
    return pd.concat([a, b.drop(columns=same)], axis=1).reset_index()


def _topology(frame, cfg, *, allow_unlaned=False):
    u = frame.sort_values(LOCATION).reset_index(drop=True)
    required = [k for k in LOCATION if not (allow_unlaned and k == "lane")]
    if u[required + [UNIT, "highway_grade"]].isna().any().any():
        raise ValueError("Missing direction, lane, grade, ID or geometry")
    # Preserve intervening lanes even when they have no candidate in this plan.
    u["lane_position"] = u.groupby(["route_id", "direction"]).lane.rank(method="dense")
    lengths = u.end_m - u.start_m
    # A direction-level observation has no lane neighbours or construction continuity.
    same_lane = u.lane.notna() & u.lane.shift().notna() & u[LANE].eq(u[LANE].shift()).all(axis=1)
    gap = u.start_m - u.end_m.shift()
    if (not np.isfinite(lengths).all() or (lengths <= 0).any()
            or (same_lane & gap.lt(-1e-7)).any()):
        raise ValueError("Non-positive or overlapping lane intervals")
    u["length_m"] = lengths
    if "area_m2" not in u:
        u["area_m2"] = lengths * u.get("width_m", np.nan)
    if not np.isfinite(u.area_m2.dropna()).all() or u.area_m2.le(0).any():
        raise ValueError("Invalid area")
    spec = cfg["structure"]
    categories = {alias: k for k, names in spec["categories"].items() for alias in names}
    asset = u.structure.map(categories)
    if "obstruction_category" in u:
        asset = asset.fillna(u.obstruction_category.map(categories))
    blocked = asset.notna() | u.get("physical_obstruction", False)
    review = u.lane.isna() | ~u.structure.isin(spec["roadbed"]) | u.get("structure_review", False) | blocked
    u["special_kind"] = asset.fillna("boundary").where(review, "")
    u["is_special"] = review
    # Missing spatial support or a quarantined neighbour never creates a physical exemption.
    touching = same_lane & gap.abs().le(1e-7)
    left = touching & blocked.shift(fill_value=False)
    right = touching.shift(-1, fill_value=False) & blocked.shift(-1, fill_value=False)
    group = (~touching | blocked | left).cumsum()
    u["corridor_id"] = group
    # An excluded mixed unit can contain a roadbed stub. Measure the physical gap between
    # structures, even though the mixed unit itself cannot enter ordinary construction.
    begin = u.get("obstruction_start_m", u.start_m).fillna(u.start_m).clip(lower=u.start_m)
    end = u.get("obstruction_end_m", u.end_m).fillna(u.end_m).clip(upper=u.end_m)
    if (blocked & (end <= begin)).any():
        raise ValueError("Structure does not intersect its mapped interval")
    u["corridor_start_m"] = u.start_m.mask(left & ~blocked, end.shift()).groupby(group).transform("min")
    u["corridor_end_m"] = u.end_m.mask(right & ~blocked, begin.shift(-1)).groupby(group).transform("max")
    u["corridor_length_m"] = u.corridor_end_m - u.corridor_start_m
    u["physical_pocket"] = (~blocked & left.groupby(group).transform("any")
                            & right.groupby(group).transform("any"))
    u["predecessor_id"] = u.groupby(group)[UNIT].shift()
    u["successor_id"] = u.groupby(group)[UNIT].shift(-1)
    return u


def _forecast_provenance(d):
    if "as_of_year" not in d or d.as_of_year.isna().any():
        raise ValueError("Missing forecast origin")
    if "trained_through" in d and not d.trained_through.le(d.as_of_year).fillna(False).all():
        raise ValueError("Invalid training cutoff")
    if "knowledge_kind" in d and not d.knowledge_kind.eq("model_prediction").fillna(False).all():
        raise ValueError("Forecast evidence is not model_prediction")
    if "advisory_only" in d and not d.advisory_only.eq(True).fillna(False).all():
        raise ValueError("Non-advisory forecast")


def _envelope(frame, cfg):
    d = _frame(frame)
    if "scenario" in d:
        d = d.loc[d.scenario.eq(cfg["ipcw_scenario"])]
    if d.empty or (d.horizon < 1).any() or (d.horizon % 1 != 0).any():
        raise ValueError("Missing IPCW scenario or invalid horizon")
    _forecast_provenance(d)
    if "target_year" in d and not d.target_year.eq(d.as_of_year+d.horizon).fillna(False).all():
        raise ValueError("Inconsistent IPCW forecast year")
    keys = [k for k in [UNIT, "route_id", "as_of_year", "input_mode"] if k in d]
    out = d.pivot(index=keys, columns="horizon", values=cfg["ipcw_column"])
    if list(out) != list(range(1, len(out.columns)+1)) or not np.isfinite(out).all().all():
        raise ValueError("Incomplete IPCW trajectory")
    return out.add_prefix("ipcw_pci_").reset_index()


@dataclass
class DecisionPool:
    units: pd.DataFrame
    evidence: pd.DataFrame
    pending: pd.DataFrame

    @property
    def candidates(self):
        return self.units.loc[~self.units.is_transition].reset_index(drop=True)


class DecisionNetworkAdapter:
    """External inputs use stable, network-unique segment IDs and metre coordinates."""

    def __init__(self, network, evidence, forecasts, envelope=None, *, config=None, anomaly_blocks=(),
                 allow_unlaned=False):
        self.cfg = config or load_config()
        e = _frame(evidence)
        if e.duplicated([UNIT, METHOD]).any() or e[METHOD].isna().any():
            raise ValueError("Duplicate or missing treatment key")
        if not e.Bel_eff.between(0, 1).all() or e.Bel_eff.isna().any():
            raise ValueError("Invalid Bel_eff")
        meta = e[[k for k in IDENTITY if k in e]].drop_duplicates()
        raw = _frame(network)
        if "quarantined" not in raw:
            raw["quarantined"] = False
        if raw.quarantined.isna().any() or not pd.api.types.is_bool_dtype(raw.quarantined):
            raise ValueError("Expected Boolean quarantined")
        u = _join(raw, meta)
        f = _frame(forecasts)
        _forecast_provenance(f)
        if "target_year" in f and not f.target_year.eq(f.as_of_year+1).fillna(False).all():
            raise ValueError("Inconsistent annual forecast origin")
        u = _join(u, f)
        if envelope is not None:
            u = _join(u, _envelope(envelope, self.cfg))
        if "traffic_year" in u and (u.traffic_year > u.as_of_year).any():
            raise ValueError("Future traffic")
        if not (u.quarantined | u.pci_standard_t.between(0, 100).fillna(False)).all():
            raise ValueError("Invalid origin PCI")
        if not (u.quarantined | u.pci_standard_prob_lt90_cdf.between(0, 1).fillna(False)).all():
            raise ValueError("Missing or invalid calibrated risk")
        defaults = dict(safety_recheck=False, candidate=True, ood_warning_level="UNKNOWN",
                        pavement_type="asphalt", service_age_years=np.nan,
                        natural_traffic_veh_per_day=np.nan, pqi_t=np.nan,
                        structure_review=False, verification_reason="", input_mode="full_5", sri_t=np.nan,
                        physical_obstruction=False, source_record_id=None, detail_id=None)
        for column, default in defaults.items():
            if column not in u:
                u[column] = default
        if "candidate_inclusive" not in u:
            u["candidate_inclusive"] = u.candidate
        for flag in ("candidate", "candidate_inclusive", "structure_review", "safety_recheck",
                     "physical_obstruction"):
            if u[flag].isna().any() or not pd.api.types.is_bool_dtype(u[flag]):
                raise ValueError(f"Expected Boolean {flag}")
        if (u.candidate & ~u.candidate_inclusive).any():
            raise ValueError("Inclusive set does not contain the strict set")
        if "spatial_block_id" not in u:
            u["spatial_block_id"] = _block_ids(u, self.cfg)
        if u.spatial_block_id.isna().any():
            raise ValueError("Missing spatial block")
        self.anomaly_blocks = set(anomaly_blocks) | set(self.cfg["anomaly"]["additional_block_ids"])
        self.anomaly_blocks.update(u.loc[u.quarantined, "spatial_block_id"])
        self.network = _topology(u, self.cfg, allow_unlaned=allow_unlaned)
        self.evidence = e.loc[e[UNIT].isin(u[UNIT])].reset_index(drop=True)

    @classmethod
    def from_dataframe(cls, *args, **kwargs):
        return cls(*args, **kwargs)

    @classmethod
    def from_parquet(cls, *args, **kwargs):
        return cls(*args, **kwargs)

    def select(self, boundary="strict_upper_open", scenario="Scenario-Full", gap_mode="pure_candidates"):
        if scenario not in self.cfg["anomaly"]["scenarios"]:
            raise ValueError(f"Unknown quarantine scenario: {scenario}")
        u = self.network
        requested = u[self.cfg["boundary_conventions"][boundary]]
        masked = u.quarantined | ((scenario == "Scenario-Block-Clean") & u.spatial_block_id.isin(self.anomaly_blocks))
        pending = u.loc[requested & masked].copy()
        pending["queue"] = "PendingFieldReinspectionQueue"
        pending["reason"] = np.where(pending.quarantined, "quarantined_record", "shared_anomaly_block")
        candidate = requested & ~masked
        bridge = pd.Series(False, index=u.index)
        limit = self.cfg["gap_modes"][gap_mode]["max_gap_bridge_m"]
        if limit > 0:
            eligible = ~u.is_special & ~masked & ~u.area_m2.isna()
            if "candidate_state" in u:
                eligible &= candidate | u.candidate_state.eq("no")
            eligible &= candidate | ~u.safety_recheck
            # Each permitted gap has two real candidate endpoints. No synthetic infill.
            chain = (u.corridor_id.ne(u.corridor_id.shift()) | ~eligible | ~eligible.shift(fill_value=False)).cumsum()
            left = u.end_m.where(candidate).groupby(chain).ffill()
            right = u.start_m.where(candidate).groupby(chain).bfill()
            bridge = eligible & ~candidate & (right-left).between(0, limit + 1e-7)
        part = u.loc[candidate | bridge].copy()
        part["is_transition"] = bridge.loc[part.index]
        # Masked observations cannot supply even an imputation bound.
        traffic = u.natural_traffic_veh_per_day.mask(masked)
        if "traffic_year" in u:
            traffic = traffic.where(u.traffic_year.le(u.as_of_year))
        part["natural_traffic_veh_per_day"] = traffic.loc[part.index]
        for label, agg in (("lo", "min"), ("hi", "max")):
            bound = traffic.groupby(u.route_id).agg(agg)
            part["traffic_"+label] = part.natural_traffic_veh_per_day.fillna(part.route_id.map(bound))
        evidence = self.evidence[self.evidence[UNIT].isin(part[UNIT])].copy()
        valid = evidence.region.isin(self.cfg["epistemic"]["eligible_regions"])
        best = evidence[valid].groupby(UNIT).Bel_eff.max()
        part["max_bel_eff"] = part[UNIT].map(best).fillna(0.)
        return DecisionPool(part.reset_index(drop=True), evidence, pending.reset_index(drop=True))


def _block_ids(frame, cfg):
    spec = cfg["anomaly"]
    return [spec["block_template"].format(route_id=r, block=int(s // spec["block_width_m"]))
            for r, s in zip(frame.route_id, frame.start_m)]


def local_network(cfg):
    """Read the verified H1/H2 grid and H3 cross-checks. No local counts enter the adapter."""
    spec = cfg["local"]
    matrix = pd.read_parquet(ROOT/spec["phase_a"]/"evidential_unit_matrix_v4_1.parquet")
    cols = ["segment_id", "route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m",
            "source_record_id", "as_of_year", "spatial_block_id", "pci_standard_t", "pqi_t", "pbi_t",
            "rqi_t", "sri_t", "rdi_t", "structure_category", "structure_id", "dominant_structure_coverage_t",
            "has_thickness_conflict", "service_age_years", "natural_traffic_veh_per_day", "traffic_year",
            "traffic_source_granularity", "traffic_source_record_id", "distress_source_record_id"]
    u = pd.read_parquet(ROOT/spec["observations"], columns=cols).rename(columns={"distress_source_record_id": "detail_id"})
    with (ROOT/spec["h1"]/"units.jsonl").open() as stream:
        quarantine = pd.DataFrame([(r["route_id"], r["start_stake_m"]) for r in map(json.loads, stream)
                                   if r["status"] == "quality_blocked"], columns=["route_id", "start_m"])
    with (ROOT/spec["h2"]/"assessments.jsonl").open() as stream:
        safety = {r[UNIT] for r in map(json.loads, stream) if "need" in r and "safety_recheck" in r["need"]["actions"]}
    u["safety_recheck"] = u[UNIT].isin(safety)
    u["structure_review"] = u.dominant_structure_coverage_t.ne(1) | u.has_thickness_conflict
    with duckdb.connect(str(ROOT/spec["database"]), read_only=True) as con:
        area = con.execute("""
            SELECT source_record_id AS detail_id, inspected_area_m2 AS area_m2,
                   source_locator AS area_source, route_id, direction_code, lane_code, start_stake_m, end_stake_m
            FROM inspections WHERE source_table_type='asphalt_PCI' AND evaluation_year=?
            """, [int(u.as_of_year.unique().item())]).df()
        mixed = con.execute("""
            SELECT m.segment_id, min(s.start_stake_m) AS obstruction_start_m,
                   max(s.end_stake_m) AS obstruction_end_m, sum(m.overlap_length_m) AS special_overlap_m,
                   first(m.structure_category ORDER BY m.overlap_length_m DESC, m.structure_id) AS obstruction_category,
                   string_agg(m.structure_id, ',' ORDER BY m.structure_id) AS special_structure_ids,
                   string_agg(m.seg_struct_map_id, ',' ORDER BY m.structure_id) AS structure_map_ids
            FROM segment_structure_mapping m JOIN pavement_structures s USING (structure_id)
            WHERE m.structure_category IN (SELECT unnest(?)) AND m.overlap_length_m > 0
            GROUP BY m.segment_id
            """, [sum(cfg["structure"]["categories"].values(), [])]).df()
    u = u.merge(area, how="left", on=["detail_id", "route_id", "direction_code", "lane_code",
                                      "start_stake_m", "end_stake_m"], validate="1:1")
    u = u.merge(mixed, how="left", on=UNIT, validate="1:1")
    u["physical_obstruction"] = u.obstruction_category.notna()
    h3 = pd.read_csv(ROOT/spec["h3"]/"projects.csv").set_index("单元ID")
    u["verification_reason"] = u[UNIT].map(h3["普通路段试算限制"]).fillna("")
    u["project_id"] = u[UNIT].map(h3["草案ID"])
    u["h3_original_structure"] = u[UNIT].map(h3["原构造物"])
    network = DecisionNetworkAdapter(u, matrix, ROOT/spec["predictions"], ROOT/spec["envelope"],
                                     config=cfg, anomaly_blocks=_block_ids(quarantine, cfg))
    strict = network.select().candidates.set_index(UNIT)
    if set(strict.index) != set(h3.index):
        raise ValueError("Strict candidate mismatch with H3")
    h3 = h3.loc[strict.index]
    for values, expected in ((strict.safety_recheck, h3.H2复核事项.str.contains("safety_recheck")),
                             (strict.is_special, h3.普通路段试算限制.notna()), (strict.area_m2, h3["检测面积㎡"]),
                             (strict.source_record_id, h3.评分来源), (strict.start_m, h3.起点米),
                             (strict.end_m, h3.终点米)):
        if not values.eq(expected).fillna(False).all():
            raise ValueError(f"H3 cross-check failed: {values.name}")
    return network
