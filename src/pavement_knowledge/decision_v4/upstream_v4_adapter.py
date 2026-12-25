"""Bind H1/H2/H3 geometry, K4.2 decisions and P3.3 forecasts by physical unit."""
from dataclasses import dataclass
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v3 import OUT as V3
from pavement_knowledge.decision_v3.integrity import verify_prices
from pavement_knowledge.decision_v3.network_decision_adapter import DecisionPool, local_network
from pavement_knowledge.knowledge_v4_2.holistic_view import load_holistic_view
from pavement_knowledge.knowledge_v4_2.mechanism_screening import MechanismScreening

from . import KEY, ROOT, UNIT, load_catalog, load_config

ANNUAL = "data/prediction_v3_3/operational_annual_2025_v3_3.parquet"
PATHS = "data/prediction_v3_3/operational_5yr_multi_index_v3_3.parquet"
COPULA = "results/research/prediction_v3_3/p2/copula_fit.json"
SCREEN = "results/research/knowledge_v4_2/exp_k1_plus_preventive.csv"


@dataclass
class Upstream:
    pool: DecisionPool
    annual: pd.DataFrame
    paths: pd.DataFrame
    fit: dict
    delta: dict
    cement: dict
    inputs: dict


def checked(path: Path, expected: str) -> str:
    if not path.is_file() or sha256(path) != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")
    return expected


def verify_inputs(cfg, catalog, root=ROOT):
    hashes, manifests = {}, {}

    def verify(name, expected):
        hashes[name] = checked(root / name, expected)

    for key, pin in cfg["upstream_manifests"].items():
        verify(pin["path"], pin["sha256"])
        manifests[key] = json.loads((root / pin["path"]).read_text())
    k, p = manifests["knowledge_v4_2"], manifests["prediction_v3_3"]
    if k["drift"] or not p["registered_mainline_release"] or p["joint_subset_violations"]:
        raise ValueError("Unverified upstream release")
    for name in (ANNUAL, PATHS):
        verify(name, p["outputs_sha256"][name])
    verify(COPULA, p["inputs_sha256"][COPULA])
    verify(SCREEN, k["outputs_sha256"][Path(SCREEN).name])
    for name, expected in (k["inputs_sha256"] | k["code_sha256"]).items():
        if name.startswith(("src/pavement_knowledge/knowledge_v4_", "configs/knowledge_v4_",
                            "data/standard/", "data/operational_inputs/h2/", "ontology/", "databases/",
                            "src/pavement_knowledge/core/rules_eval")) or name.endswith("matrix_v4_1.parquet"):
            verify(name, expected)
    old, local = manifests["decision_v3"], cfg["local"]
    for name in ("network_candidates.csv", "smaa_unit_rankings.csv", "unit_treatment_lcca.parquet",
                 "pareto_budget_frontier.csv", "frontier_selected_options.parquet", "appendix_d_replay.json"):
        verify(f"results/research/decision_v3/{name}", old["outputs_sha256"][name])
    for name in ("configs/decision_v3/decision_v3.yaml", "configs/decision_v3/treatment_lcca_catalog.yaml",
                 "src/pavement_knowledge/core/economics.py"):
        verify(name, old["code_sha256"][name])
    for name in (local["observations"], local["predictions"], local["envelope"], catalog["source"],
                 local["h1"]+"/units.jsonl", local["h3"]+"/projects.csv", local["h3"]+"/prices.json",
                 "archive/legacy_configs/agent/h3_reference.yaml"):
        verify(name, old["protected"]["inputs_sha256"][name])
    support = catalog["recovery_support"]
    verify(support, manifests["prediction_v3_2"]["outputs_sha256"][support])
    return hashes


def cement_audit(database, year, asphalt_ids):
    with duckdb.connect(str(database), read_only=True) as con:
        rows = con.execute("""
            SELECT i.route_id, i.direction_code, i.lane_code, i.start_stake_m, i.end_stake_m,
                   i.source_record_id, m.segment_id
            FROM inspections i LEFT JOIN segment_inspection_mapping m USING(inspection_id)
            WHERE i.evaluation_year=? AND i.pavement_type='cement' AND i.source_table_type='cement_PCI'
            ORDER BY i.route_id, i.direction_code, i.lane_code, i.start_stake_m, m.segment_id
        """, [year]).df()
    ids = set(rows.segment_id.dropna())
    if ids.intersection(asphalt_ids):
        raise ValueError("Cement interval in asphalt forecast")
    raw = rows.drop_duplicates("source_record_id")
    lanes = raw.groupby(["route_id", "direction_code", "lane_code"], as_index=False).agg(
        from_m=("start_stake_m", "min"), to_m=("end_stake_m", "max"), records=("source_record_id", "size"))
    return dict(year=year, source="inspections.cement_PCI", pci_records=len(raw), mapped_segments=len(ids),
                unmapped_records=int(rows.segment_id.isna().sum()), asphalt_model_applied=False,
                forecast_overlap=0, lanes=lanes.to_dict("records"), segment_ids=sorted(ids))


def validate_annual(a):
    full = a.input_mode.eq("full_5")
    fallback = a.input_mode.eq("pci_fallback")
    joint = a.joint_any_exceed_prob
    pci = a.pci_standard_prob_lt90_cdf
    if (not a[UNIT].is_unique or not (full | fallback).all() or not pci.between(0, 1).all()
            or not a.target_year.eq(a.as_of_year + 1).all() or not a.trained_through.le(a.as_of_year).all()
            or not a.knowledge_kind.eq("model_prediction").all() or not a.advisory_only.eq(True).all()):
        raise ValueError("Invalid annual forecast identity, cutoff or marginal")
    forbidden = [c for c in a if (c.startswith(("pqi_", "joint_any_exceed_prob")) or c == "window_entry_prob")
                 and c not in {"pqi_risk_status", "pqi_copula", "pqi_t"}]
    if a.loc[fallback, forbidden].notna().any().any():
        raise ValueError("Fabricated PQI or joint risk on pci_fallback")
    bound = np.maximum(a.joint_any_exceed_prob_raw, a.prob_lt_threshold)
    if (not a.joint_any_exceed_prob_raw[full].between(0, 1).all()
            or not joint[full].between(0, 1).all() or not joint[full].eq(bound[full]).all()
            or not joint[full].ge(pci[full]).all() or not a.joint_copula[full].eq("global_gaussian").all()):
        raise ValueError("Incoherent joint risk")


def _evidence(view, wanted):
    engine = MechanismScreening()
    rows = []
    for u in view:
        if u.segment_id not in wanted:
            continue
        for d in engine.screen_unit(u):
            rows.append(dict(segment_id=u.segment_id, treatment_id=d.treatment_id, region=d.region,
                             Bel_hard=d.Bel_hard, Pl_hard=d.Pl_hard, Bel_eff=d.Bel_eff,
                             l2_verified=d.l2_verified, l2_missing=json.dumps(d.l2_missing),
                             pretreatment_codes=json.dumps(d.pretreatment_codes), clause_ids=json.dumps(d.clause_ids),
                             requires_pretreatment=d.requires_pretreatment))
    return pd.DataFrame(rows)


def _delta(net, pool, old, annual):
    frozen = pd.read_csv(V3 / "network_candidates.csv")
    strict = set(pool.candidates[UNIT])
    before = set(frozen.loc[frozen.candidate, UNIT])
    published = pd.read_csv(ROOT / SCREEN).set_index(KEY)
    cur = pool.evidence[pool.evidence[UNIT].isin(strict)].set_index(KEY)
    prev = old[old[UNIT].isin(before)].set_index(KEY)
    if not all(table.index.is_unique for table in (published, cur, prev)):
        raise ValueError("Duplicate screening pair")
    if not cur.index.sort_values().equals(published.index.sort_values()):
        raise ValueError("K4.2 preventive pair mismatch")
    pub = published.loc[cur.index]
    if not (cur.region.eq(pub.v42) & cur.l2_verified.eq(pub.l2_after)
            & cur.l2_missing.map(json.loads).eq(pub.missing_after.map(json.loads))).all():
        raise ValueError("K4.2 mechanism replay mismatch")
    shared = cur.index.intersection(prev.index)
    x, y = prev.loc[shared], cur.loc[shared]
    valid = net.cfg["epistemic"]["eligible_regions"]
    transitions = (x.region + " -> " + y.region).value_counts().to_dict()
    change = (y.Bel_eff - x.Bel_eff).abs()
    return dict(operational=len(annual), input_modes=annual.input_mode.value_counts().to_dict(),
                joint_available=int(annual.joint_any_exceed_prob.notna().sum()),
                joint_adjusted=int(annual.joint_any_exceed_prob.gt(annual.joint_any_exceed_prob_raw).sum()),
                fallback_joint_present=int(annual.loc[annual.input_mode.eq("pci_fallback"), "joint_any_exceed_prob"].count()),
                strict_v3=len(before), strict_v4=len(strict), added=sorted(strict-before), removed=sorted(before-strict),
                inclusive_v3=len(frozen), inclusive_v4=int(net.network.candidate_inclusive.sum()),
                connectors=int(pool.units.is_transition.sum()), special_review=int(pool.candidates.is_special.sum()),
                candidate_input_modes=pool.candidates.input_mode.value_counts().to_dict(),
                pairs_v41=len(prev), pairs_v42=len(cur), shared_pairs=len(shared),
                eligible_v41=int(prev.region.isin(valid).sum()), eligible_v42=int(cur.region.isin(valid).sum()),
                region_transitions=transitions, region_changed=int(x.region.ne(y.region).sum()),
                l2_missing_changed=int(x.l2_missing.map(json.loads).ne(y.l2_missing.map(json.loads)).sum()),
                l2_verified_v41=int(prev.l2_verified.sum()), l2_verified_v42=int(cur.l2_verified.sum()),
                pretreatment_v41=int(prev.requires_pretreatment.sum()), pretreatment_v42=int(cur.requires_pretreatment.sum()),
                bel_hard_changed=int((abs(x.Bel_hard-y.Bel_hard) > 1e-12).sum()),
                bel_eff_changed=int((change > 1e-12).sum()), max_abs_bel_eff_change=float(change.max()))


def load_upstream(cfg=None, catalog=None):
    cfg, catalog = cfg or load_config(), catalog or load_catalog()
    inputs = verify_inputs(cfg, catalog)
    local = cfg["local"]
    verify_prices(catalog, ROOT / local["h3"] / "prices.json", ROOT / local["database"])
    annual = pd.read_parquet(ROOT / ANNUAL)
    validate_annual(annual)
    cols = ["model", "scenario", "horizon", "target_year", "as_of_year", "trained_through", "input_mode",
            "knowledge_kind", "advisory_only", UNIT, "route_id", "pci_standard", "rqi", "rdi", "pbi", "sri", "pqi"]
    paths = pd.read_parquet(ROOT / PATHS, columns=cols)
    keys = [UNIT, "route_id", "as_of_year", "input_mode"]
    series = {(k, s) for k, cases in cfg["natural_paths"].items() for s in cases}
    h = cfg["planning_horizon"]
    if (len(paths) != len(annual)*len(series)*h or set(zip(paths.model, paths.scenario)) != series
            or paths.loc[paths.input_mode.eq("pci_fallback"), ["rqi", "rdi", "pbi", "sri", "pqi"]].notna().any().any()
            or paths.duplicated([UNIT, "model", "scenario", "horizon"]).any()
            or not paths.horizon.isin(range(1, h+1)).all()
            or not paths.target_year.eq(paths.as_of_year+paths.horizon).all()
            or not paths.trained_through.le(paths.as_of_year).all()
            or not paths.knowledge_kind.eq("model_prediction").all() or not paths.advisory_only.eq(True).all()
            or not pd.MultiIndex.from_frame(paths[keys].drop_duplicates()).sort_values().equals(
                pd.MultiIndex.from_frame(annual[keys]).sort_values())):
        raise ValueError("Incomplete or unbound natural paths")
    cement = cement_audit(ROOT / local["database"], int(annual.as_of_year.unique().item()), set(annual[UNIT]))
    net = local_network(cfg)
    old, grid = net.evidence, net.network
    view = load_holistic_view()
    facts = pd.DataFrame([dict(segment_id=u.segment_id, source_record_id=u.source_record_id, detail_id=u.detail_id,
                               input_mode=u.input_mode, candidate=u.candidate, candidate_inclusive=u.candidate_inclusive,
                               lane_count=u.lane_count, pavement_type=u.pavement_type) for u in view])
    # Retain only measured H1/H2 fields and physical topology. No old forecast columns survive.
    geometry = [UNIT, "route_id", "direction", "lane", "start_m", "end_m", "length_m", "corridor_id",
                "corridor_length_m", "physical_pocket", "predecessor_id", "successor_id", "is_special",
                "special_kind", "source_record_id", "detail_id", "area_m2", "area_source", "structure",
                "highway_grade", "pavement_type", "candidate_state", "as_of_year", "pci_standard_t",
                "pqi_t", "pbi_t", "rqi_t", "sri_t", "rdi_t", "service_age_years", "traffic_year",
                "natural_traffic_veh_per_day", "traffic_source_granularity", "traffic_source_record_id",
                "safety_recheck", "quarantined", "spatial_block_id"]
    bound = grid[geometry].merge(facts, validate="1:1").merge(annual, validate="1:1")
    if len(bound) != len(grid) or len(bound) != len(annual) or not bound.pavement_type.eq("asphalt").all():
        raise ValueError("Unmatched H2 observations, forecasts or pavement type")
    net.network = bound
    mode = "allow_gap_bridging"
    wanted = set(net.select(gap_mode=mode).units[UNIT])
    net.evidence = _evidence(view, wanted)
    pool = net.select(gap_mode=mode)
    delta = _delta(net, pool, old, annual)
    return Upstream(pool, annual, paths, json.loads((ROOT / COPULA).read_text()), delta, cement, inputs)
