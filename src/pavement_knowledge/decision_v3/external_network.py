"""A deterministic transfer exercise, with no local identifiers, prices or measured observations."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from . import METHOD, UNIT
from .experiments import record
from .lcca_catalog import SCORE, eligible, price_options
from .network_decision_adapter import DecisionNetworkAdapter
from .sectional_milp import SectionalMILP
from .smaa_full_archive import run_smaa
from .tiered_queues import SafetyPreemptionQueue, StructureSpecialQueue


def fixture(cfg, catalog):
    cfg = deepcopy(cfg)
    cfg["structure"]["categories"]["special"].append("movable_span")
    specs = {}
    for key, cost, setup, minimum, recovery in [
        ("EX_SEAL", 29, 4200, 300, (.4, .3, .9, .2)),
        ("EX_SURFACE", 56, 8100, 500, (.8, .7, .7, .5)),
    ]:
        specs[key] = dict(name=key, source_ref="synthetic", price_lo=cost-3, price_mid=cost, price_hi=cost+3,
                          setup_yuan=setup, min_length_m=minimum, life_years=[3, 5],
                          recovery=dict(zip(("pci", "rqi", "sri", "rdi"), recovery)), restores_skid=True, pocket_exempt_allowed=True,
                          quality_table="5.4.2" if key == "EX_SEAL" else "5.2.2", quality_scope="合成测试")
    catalog = catalog | dict(treatments=specs, ancillary_per_m2={"striping": 1.5},
                             price_basis="synthetic", pretreatments_per_m2={"EX_PRE": 6.})
    units, evidence, forecasts, paths = [], [], [], []
    lengths = [100, 200, 125, 175, 300, 150, 200, 125, 275, 100, 250, 300]
    rng = np.random.default_rng(cfg["seed"])
    for r, grade in enumerate(cfg["design_life_years"]):
        route = f"DELTA-{r+1}"
        for direction, lane in [("E", "inner"), ("W", "outer")]:
            start = 0
            for i, length in enumerate(lengths):
                sid = f"{route}/{direction}/{lane}/{i}"
                asset = {4: "bridge", 6: "movable_span", 10: "tunnel"}.get(i, "roadbed")
                observed = round(rng.uniform(80, 100), 2)
                only_pci = direction == "W" and i == 8
                safety = i in (0, 4, 7)
                u = dict(route_id=route, segment_id=sid, direction=direction, lane=lane, highway_grade=grade,
                         start_m=start, end_m=start+length, width_m=3.2+.1*r, structure=asset,
                         candidate=i not in (2, 9), candidate_inclusive=i != 2, safety_recheck=safety,
                         spatial_block_id=f"{route}:{i//3}", pci_standard_t=observed,
                         pqi_t=None if only_pci else observed, service_age_years=r+2, traffic_year=2031,
                         natural_traffic_veh_per_day=None if i == 3 else 2400+500*r,
                         rqi_t=88., rdi_t=89., pbi_t=98., sri_t=65. if safety else 88.)
                units.append(u)
                for method in specs:
                    pre = i == 8 and method == "EX_SEAL"
                    evidence.append(dict(segment_id=sid, route_id=route, treatment_id=method,
                                         region="POS_PRETREAT" if pre else "POS_L1",
                                         Bel_eff=.65 if pre else .8, requires_pretreatment=pre,
                                         pretreatment_codes='["EX_PRE"]' if pre else '[]'))
                forecasts.append(dict(segment_id=sid, route_id=route, as_of_year=2031, target_year=2032,
                    input_mode="pci_fallback" if only_pci else "full_5", ood_warning_level="SYNTHETIC_UNSEEN",
                    pci_standard_prob_lt90_cdf=float(np.clip((100-observed)/20, .02, .98)),
                    pci_standard_q10=observed-4, pci_standard_q50=observed-1, pci_standard_q90=observed,
                    pqi_q10=None if only_pci else observed-3, pqi_q50=None if only_pci else observed-1,
                    pqi_q90=None if only_pci else observed))
                for h in range(1, 6):
                    paths.append(dict(segment_id=sid, route_id=route, as_of_year=2031, horizon=h,
                                      pci_stabilized_ipcw=observed-h*.8))
                start += length
    return cfg, catalog, [pd.DataFrame(a) for a in (units, evidence, forecasts, paths)]


def generalizability(cfg, catalog):
    cfg, catalog, frames = fixture(cfg, catalog)
    blocked = [frames[0].spatial_block_id.iloc[0]]
    adapter = DecisionNetworkAdapter.from_dataframe(*frames, config=cfg, anomaly_blocks=blocked)
    with TemporaryDirectory() as temp:
        paths = []
        for i, frame in enumerate(frames):
            path = Path(temp)/f"panel_{i}.parquet"
            frame.to_parquet(path, index=False)
            paths.append(path)
        alternate = DecisionNetworkAdapter.from_parquet(*paths, config=cfg, anomaly_blocks=blocked)
    pd.testing.assert_frame_equal(adapter.network, alternate.network)
    pd.testing.assert_frame_equal(adapter.evidence, alternate.evidence)
    pool = adapter.select(gap_mode="allow_gap_bridging")
    clean = alternate.select(scenario="Scenario-Block-Clean", gap_mode="allow_gap_bridging")
    rankings = run_smaa(pool.candidates, cfg).primary(cfg)
    options, _ = price_options(pool, rankings, cfg, catalog)
    ordinary = eligible(options, cfg)
    m = SectionalMILP(ordinary, cfg["mip_rel_gap"])
    q = SafetyPreemptionQueue(m, 900000, cfg, route_cap=.4)
    plan = q.solve()
    selected = m.selected(plan)
    special = StructureSpecialQueue(cfg).schedule(pool.candidates)
    comparison = [q.greedy(name) for name in ("Unit-Greedy", "Corridor-Greedy")]
    check = record(q, plan, "allow_gap_bridging")
    results = dict(
        parquet_matches_dataframe=True,
        custom_structure="movable_span" in set(special.structure),
        special_assets_excluded=not set(special[UNIT]) & set(selected[UNIT]),
        physical_pocket_exercised=bool(selected.length_exempt.any()),
        quarantined_blocks_excluded=bool(len(clean.pending) and not clean.units.spatial_block_id.isin(blocked).any()),
        transitional_work_exercised=bool(selected.is_transition.any()),
        inclusive_changes_pool=len(adapter.select("inclusive_boundary").candidates) > len(pool.candidates),
        custom_prices=set(ordinary[METHOD]) == set(catalog["treatments"]),
        variable_lengths=bool(np.allclose(selected.length_m, selected.end_m-selected.start_m)),
        route_cap_met=check["max_route_spend_yuan"] <= q.route_limit,
        matched_greedy_bound=all(m.value(plan)+1e-6 >= m.value(p) for p in comparison),
        partial_forecasts_preserved=bool((~ordinary.pqi_gain_available & ordinary.lcca_euac_yuan.gt(0)).any()),
        no_illegal_fragments=check["non_exempt_short_sections"] == 0)
    if not all(results.values()):
        raise ValueError(f"External exercise failed: {results}")
    return dict(scope="synthetic_interface_and_numerical_validation_only", seed=cfg["seed"],
                n_units=len(adapter.network), routes=sorted(adapter.network.route_id.unique()),
                grades=sorted(adapter.network.highway_grade.unique()), lengths_m=sorted(adapter.network.length_m.unique()),
                methods=sorted(catalog["treatments"]), n_pending=len(clean.pending), n_special=len(special),
                n_candidates=len(pool.candidates), n_selected=len(selected), score=m.value(plan, SCORE),
                budget_yuan=q.budget, spend_yuan=plan.spend, mip_gap=plan.gap, checks=results)
