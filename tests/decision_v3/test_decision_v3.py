"""Independent geometry, economics, transfer and delivered-artifact checks for Phase C."""
from itertools import product
import json
from copy import deepcopy
from math import comb

import numpy as np
import pandas as pd
import pytest
from openpyxl import load_workbook
from scipy.special import entr

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import published_path
from pavement_knowledge.decision_v3 import LANE, METHOD, OUT, ROOT, UNIT, load_catalog, load_config
from pavement_knowledge.decision_v3.engineering_ledger_exporter import design_sections, field_orders, quality_items, stake, verify_standards
from pavement_knowledge.decision_v3.experiments import GREEDY, OPT, REPLAY, budget_grid
from pavement_knowledge.decision_v3.external_network import fixture, generalizability
from pavement_knowledge.decision_v3.integrity import check_file, code_hashes, verify_inputs, verify_prices
from pavement_knowledge.decision_v3.lcca_catalog import (
    AREA, LEGACY, OBJECTIVES, RISK, SCORE, URGENCY, eligible, price_options, untreated,
)
from pavement_knowledge.decision_v3.network_decision_adapter import DecisionNetworkAdapter, local_network
from pavement_knowledge.decision_v3.sectional_milp import SectionalMILP
from pavement_knowledge.decision_v3.smaa_full_archive import FACTORS, replay_appendix_d, run_smaa, sample_weights
from pavement_knowledge.decision_v3.tiered_queues import SafetyPreemptionQueue, StructureSpecialQueue

CFG, CAT = load_config(), load_catalog()


@pytest.fixture(scope="module")
def local():
    verify_inputs(CFG, CAT)
    return local_network(CFG)


@pytest.fixture(scope="module")
def priced(local):
    ranks = pd.read_csv(OUT/"smaa_unit_rankings.csv")
    ranks = ranks[ranks.weight_regime.eq(CFG["primary_regime"])].set_index(UNIT)
    pool = local.select(gap_mode="allow_gap_bridging")
    options, rejected = price_options(pool, ranks, CFG, CAT)
    return pool, ranks, options, rejected


def test_seals_and_input_rejection(tmp_path):
    audit = verify_inputs(CFG, CAT)
    assert audit["core"]["all_intact"] and not audit["drift"]
    assert len(audit["core"]["manifests"]) == 9 and len(audit["frontend"]) == 5
    assert sum(item["checked"] for item in audit["core"]["manifests"].values()) == 830
    for path in (CFG["local"]["predictions"], CFG["local"]["envelope"],
                 CFG["local"]["phase_a"]+"/evidential_unit_matrix_v4_1.parquet",
                 CFG["local"]["phase_a"]+"/voi_workorder_preview.csv"):
        assert audit["inputs_sha256"][path] == sha256(ROOT/path)
        broken = tmp_path/"modified"
        broken.write_bytes(b"not an upstream file")
        with pytest.raises(ValueError, match="SHA-256"):
            check_file(broken, audit["inputs_sha256"][path])


def test_registered_benchmark_and_spatial_mask(local):
    a, b = local.select(), local.select("inclusive_boundary")
    c = local.select(scenario="Scenario-Block-Clean")
    assert (len(a.candidates), len(b.candidates)) == (388, 389)
    assert a.candidates.safety_recheck.sum() == 95
    assert a.candidates.is_special.sum() == 78
    assert a.candidates[UNIT].is_unique and set(a.candidates[UNIT]) < set(b.candidates[UNIT])
    assert len(c.pending) == 138 and set(c.pending.queue) == {"PendingFieldReinspectionQueue"}
    assert set(c.pending[UNIT]).isdisjoint(c.candidates[UNIT])
    assert set(c.pending[UNIT]) | set(c.candidates[UNIT]) == set(a.candidates[UNIT])
    assert set(c.candidates.spatial_block_id).isdisjoint(local.anomaly_blocks)
    np.testing.assert_allclose(a.candidates.length_m, a.candidates.end_m - a.candidates.start_m)
    assert a.candidates.length_m.nunique() > 1
    assert not a.units.is_transition.any()
    assert local.select(gap_mode="allow_gap_bridging").units.is_transition.any()


def test_external_validation():
    result = generalizability(CFG, CAT)
    assert set(result["grades"]) == set(CFG["design_life_years"])
    assert len(result["routes"]) > 1 and min(result["lengths_m"]) == 100 and max(result["lengths_m"]) == 300
    assert all(result["checks"].values()) and result["spend_yuan"] <= result["budget_yuan"]


@pytest.mark.parametrize("failure", ["duplicate", "source", "future", "year", "overlap", "zero", "nan", "bel",
                                    "advisory", "route", "missing", "ipcw"])
def test_bad_joins_rejected(failure):
    cfg, _, (u, e, f, p) = fixture(CFG, CAT)
    if failure == "duplicate":
        e = pd.concat([e, e.iloc[:1]])
    elif failure == "source":
        u["source_record_id"], f["source_record_id"] = "one", "other"
    elif failure == "future":
        u.loc[0, "traffic_year"] = 2040
    elif failure == "year":
        f.loc[0, "target_year"] += 1
    elif failure == "overlap":
        u.loc[1, "start_m"] -= 1
    elif failure == "zero":
        u.loc[1, "end_m"] = u.loc[1, "start_m"]
    elif failure == "nan":
        f.loc[0, "pci_standard_prob_lt90_cdf"] = np.nan
    elif failure == "bel":
        e.loc[0, "Bel_eff"] = -1.
    elif failure == "advisory":
        f["advisory_only"] = False
    elif failure == "route":
        f.loc[0, "route_id"] = "misassigned"
    elif failure == "missing":
        f = f.iloc[1:]
    elif failure == "ipcw":
        p = p.iloc[1:]
    with pytest.raises(ValueError):
        DecisionNetworkAdapter(u, e, f, p, config=cfg)


def test_block_quarantine_and_short_physical_pockets():
    cfg, _, (u, e, f, p) = fixture(CFG, CAT)
    u["quarantined"] = False
    u.loc[0, "quarantined"] = True
    a = DecisionNetworkAdapter(u, e, f, p, config=cfg)
    full = a.select(gap_mode="allow_gap_bridging")
    assert u.at[0, UNIT] not in set(full.units[UNIT]) and u.at[1, UNIT] in set(full.units[UNIT])
    assert u.at[1, UNIT] in set(a.select(scenario="Scenario-Block-Clean").pending[UNIT])
    assert u.at[2, UNIT] in set(full.units[full.units.is_transition][UNIT])
    assert full.units.set_index(UNIT).loc[u.at[5, UNIT], "physical_pocket"]
    assert not full.units.set_index(UNIT).loc[u.at[1, UNIT], "physical_pocket"]
    cfg["gap_modes"]["allow_gap_bridging"]["max_gap_bridge_m"] = u.at[2, "end_m"]-u.at[2, "start_m"]-.5
    assert u.at[2, UNIT] not in set(a.select(gap_mode="allow_gap_bridging").units[UNIT])


@pytest.mark.parametrize("regime", CFG["weight_regimes"])
def test_weight_polytope(regime):
    spec = CFG["weight_regimes"][regime]
    w = sample_weights(regime, spec, np.random.default_rng(CFG["seed"]), 2048)
    assert w.shape == (2048, len(FACTORS)) and np.all(w >= 0)
    np.testing.assert_allclose(w.sum(axis=1), 1)
    if regime == "W_ordinal":
        assert (np.diff(w, axis=1) <= 0).all() and w.min() >= spec["minimum"]
    if regime == "W_interval":
        for j, key in enumerate(FACTORS):
            lo, hi = spec[key]
            assert np.all((lo <= w[:, j]) & (w[:, j] <= hi))


def test_table_d_and_quality_sources():
    replay = replay_appendix_d(CFG)
    assert [r["id"] for r in replay["results"]] == [10, 4, 6, 1, 9, 7, 2, 3, 8, 5]
    lines = (ROOT/CFG["local"]["standards"]["decisions"]).read_text().splitlines()
    for rank, r in enumerate(replay["results"], 1):
        assert r["table_rank"] == rank and float(r["from_displayed_parts"]) == r["table"]
        assert lines[r["source_line"]-1] == r["verbatim"]
    assert len(verify_standards(CFG)) >= len(CFG["local"]["standards"])
    for table in ["5.2.2", "5.3.2", "5.4.2", "5.5.2"]:
        items = quality_items(CFG, table)
        assert {i["category"] for i in items} >= {"基本要求", "实测项目", "外观质量"}
        assert all(i["inspection_method"] for i in items if i["category"] == "实测项目")


@pytest.mark.parametrize("regime", CFG["weight_regimes"])
def test_complete_rank_archive(regime):
    rankings = pd.read_csv(OUT/"smaa_unit_rankings.csv")
    r = rankings[rankings.weight_regime.eq(regime)].set_index(UNIT)
    suffix = "" if regime == CFG["primary_regime"] else "_"+regime
    b = pd.read_parquet(OUT/("smaa_rank_acceptability_matrix"+suffix+".parquet"))
    assert list(b.index) == list(r.index) and b.shape == (len(r), len(r))
    assert (b >= 0).all().all()
    for axis in (0, 1):
        np.testing.assert_allclose(b.sum(axis=axis), 1)
    np.testing.assert_allclose(b.to_numpy() @ np.arange(1, len(r)+1), r.expected_rank)
    np.testing.assert_allclose(entr(b.to_numpy()).sum(axis=1), r.rank_entropy_nats)
    np.testing.assert_allclose(b.iloc[:, :CFG["top_k"]].sum(axis=1), r.p_top_k)
    for prefix in ["central", "top_k"]:
        c = r.filter(regex=f"^{prefix}_weight_")
        support = r[prefix+"_draws"] > 0
        assert c[~support].isna().all().all()
        np.testing.assert_allclose(c[support].sum(axis=1), 1)
    pairs = pd.read_csv(OUT/"smaa_contested_pairs.csv")
    pairs = pairs[pairs.weight_regime.eq(regime)]
    assert len(pairs) == comb(r.stability.eq("CONTESTED").sum(), 2)
    assert not pairs.duplicated(["left_segment_id", "right_segment_id"]).any()
    np.testing.assert_allclose(pairs.p_left_preferred + pairs.p_right_preferred, 1)
    np.testing.assert_allclose(pairs.left_wins/pairs.samples, pairs.p_left_preferred)


def test_tied_pool_and_singleton_are_finite():
    cfg, _, frames = fixture(CFG, CAT)
    pool = DecisionNetworkAdapter(*frames, config=cfg).select()
    same = pd.concat([pool.candidates.iloc[[0]]]*3, ignore_index=True)
    same[UNIT] = ["one", "two", "three"]
    same["traffic_lo"] = same["traffic_hi"] = np.nan
    cfg.update(smaa_samples=2400, top_k=1)
    for k in list(same):
        if "_q" in k:
            same[k] = 88.
    rank = run_smaa(same, cfg)
    np.testing.assert_allclose(rank.primary(cfg).p_top_k, 1/3, atol=.04)
    pd.testing.assert_frame_equal(rank.rankings, run_smaa(same.iloc[::-1], cfg).rankings)
    one = run_smaa(same.iloc[:1], cfg).primary(cfg)
    assert one.expected_rank.iloc[0] == 1 and one.rank_entropy_nats.iloc[0] == 0


def test_lcca_cost_curves_credit_and_reference(priced):
    pool, ranks, all_options, rejected = priced
    main = eligible(all_options, CFG)
    assert not main[UNIT].isin(pool.candidates[pool.candidates.is_special][UNIT]).any()
    assert set(main.region) <= set(CFG["epistemic"]["eligible_regions"])
    assert {"POS_PRETREAT", "BND_ADVISORY"} <= set(main.region)
    assert "no_reference_price" in set(rejected.reason)
    assert (main.var_cost_lo_yuan <= main.var_cost_mid_yuan).all()
    assert (main.var_cost_mid_yuan <= main.var_cost_hi_yuan).all()
    np.testing.assert_allclose(main.var_cost_yuan, main.main_cost_yuan+main.ancillary_yuan+main.pretreatment_yuan)
    strict = eligible(all_options, CFG, regions=CFG["epistemic"]["strict_pos_regions"])
    assert set(strict.region) <= {"POS_FULL", "POS_L1"} and len(strict) < len(main)
    pre = main[main.region == "POS_PRETREAT"]
    assert not pre.empty and (pre.pretreatment_yuan > 0).all()
    assert not eligible(main, CFG, threshold=.5).Bel_eff.lt(.5).any()
    green, _ = price_options(pool, ranks, CFG, CAT, gamma=1.)
    credit = green[METHOD].map({k: v.get("rap_credit_per_m2", 0) for k, v in CAT["treatments"].items()})
    np.testing.assert_allclose(all_options.var_cost_yuan-green.var_cost_yuan, all_options.area_m2*credit)
    assert credit.gt(0).any()
    regular = main[~main.is_transition]
    spread = regular.groupby(UNIT)[[LEGACY, *OBJECTIVES, SCORE]].nunique()
    assert spread[LEGACY].eq(1).all() and (spread[list(OBJECTIVES)] > 1).any().all()
    np.testing.assert_allclose(regular[URGENCY], regular.area_m2 * regular.expected_mri/100 * regular.Bel_eff)
    for _, row in main.groupby(METHOD).first().iterrows():
        n, r, life, c = CFG["horizon_years"], CFG["discount_rate"], row.service_life_years, row.var_cost_yuan
        renew = list(range(0, n, int(life)))
        residual = c*(1-(n-renew[-1])/life)
        pvc = sum(c/(1+r)**t for t in renew)-residual/(1+r)**n
        assert row.lcca_pvc_yuan == pytest.approx(pvc, abs=.006)
        assert row.lcca_euac_yuan == pytest.approx(pvc*r/(1-(1+r)**-n), abs=.006)
        setup = sum(row.setup_yuan/(1+r)**t for t in renew)
        assert row.setup_pvc_yuan == pytest.approx(setup, abs=.006)
        base, treated = map(json.loads, (row.baseline_curves, row.treated_curves))
        assert all(len(path) == n+1 for path in base.values())
        w = CFG["pqi_weights"][row.pavement_type][row.highway_grade]
        area = sum(w[k]*np.trapezoid(np.array(treated[k])-v) for k, v in base.items())
        assert row[AREA] == pytest.approx(row.area_m2*area/100)


def test_input_trajectory_and_sensitivity(priced):
    pool, ranks, options, _ = priced
    u = pool.candidates.iloc[0].to_dict()
    base = untreated(u, CFG)["pci"]
    np.testing.assert_allclose(base[1:6], [u[f"ipcw_pci_{t}"] for t in range(1, 6)])
    assert all((np.diff(json.loads(x)["pci"]) <= 1e-6).all() for x in options.baseline_curves)
    rising = u | {"ipcw_pci_1": 101, "ipcw_pci_3": 100}
    assert (np.diff(untreated(rising, CFG)["pci"]) <= 1e-6).all()
    u["ipcw_pci_3"] -= 2.
    assert untreated(u, CFG)["pci"][3] == pytest.approx(base[3]-2)
    life, _ = price_options(pool, ranks, CFG, CAT, life_case="hi", discount=.03)
    assert (life.service_life_years >= options.service_life_years).all()
    assert (life.lcca_euac_yuan != options.lcca_euac_yuan).any()
    assert (life[AREA] != options[AREA]).any()


def _small(lengths, methods=("A", "B"), *, minimum=(300, 500), setups=(7., 12.), connectors=()):
    rows = []
    x = 0.
    for i, length in enumerate(lengths):
        for k, method in enumerate(methods):
            value = (i*13+5*k) % 17 + 5
            rows.append(dict(segment_id=f"u{i}", treatment_id=method, route_id="Q", direction="north",
                lane="outer", corridor_id="corridor", predecessor_id=f"u{i-1}" if i else None,
                successor_id=f"u{i+1}" if i < len(lengths)-1 else None, start_m=x, end_m=x+length,
                length_m=length, is_transition=i in connectors, physical_pocket=False,
                corridor_length_m=sum(lengths), safety_recheck=False, sri_t=90., restores_skid=True, pocket_exempt_allowed=True,
                min_length_m=minimum[k], setup_yuan=setups[k], var_cost_yuan=9.+i%3+3*k,
                setup_penalty_m2=setups[k]/10, **{SCORE: -2 if i in connectors else value,
                RISK: value/2, AREA: value*1.5, URGENCY: value-1, LEGACY: i+5}))
        x += length
    return pd.DataFrame(rows)


def _enumerate(frame, budget):
    # Enumerate all label sequences. Validate entire runs in metres, independently of x/z windows.
    units = list(frame[UNIT].unique())
    lookup = {(r.segment_id, r.treatment_id): r for r in frame.itertuples()}
    best = 0.
    for pattern in product([None, *frame[METHOD].unique()], repeat=len(units)):
        i = 0
        cost = score = 0.
        while i < len(pattern):
            method = pattern[i]
            if method is None:
                i += 1
                continue
            j = i+1
            while j < len(pattern) and pattern[j] == method:
                j += 1
            run = [lookup[sid, method] for sid in units[i:j]]
            if (run[0].is_transition or run[-1].is_transition
                    or sum(r.end_m-r.start_m for r in run) < run[0].min_length_m):
                break
            cost += run[0].setup_yuan + sum(r.var_cost_yuan for r in run)
            score += sum(getattr(r, SCORE) for r in run)-run[0].setup_penalty_m2
            i = j
        else:
            if cost <= budget:
                best = max(score, best)
    return best


@pytest.mark.parametrize("connectors", [(), (1,), (2, 3)])
@pytest.mark.parametrize("budget", [0, 29, 43, 67, 100])
def test_sectional_matches_exhaustive_oracle(connectors, budget):
    data = _small([100, 220, 75.5, 124.5, 180, 140], connectors=connectors)
    audit = _enumerate(data, budget)
    m = SectionalMILP(data.sample(frac=1, random_state=7))
    p = m.solve(budget)
    assert m.value(p) == pytest.approx(audit)
    assert p.spend <= budget and p.gap <= 1e-4
    for strategy in GREEDY:
        g = m.greedy(budget, strategy=strategy)
        assert m.value(g) <= audit+1e-6 and g.spend <= budget


def test_right_terminal_start_gap_and_exemptions():
    data = _small([100, 200, 120, 180], ("A",))
    data[SCORE] = [-50, -50, 5, 5]
    m = SectionalMILP(data)
    p = m.solve(100)
    assert p.chosen == {2, 3} and p.starts == {2}
    assert p.spend == 9+11+7 and 3 not in m.windows
    assert not SectionalMILP(data.iloc[[0, 2]]).solve(100).chosen
    island = data.iloc[[-1]].copy()
    island["corridor_length_m"] = island.length_m
    assert not SectionalMILP(island).solve(100).chosen
    island["physical_pocket"] = True
    assert SectionalMILP(island).solve(100).chosen == {0}
    forbidden = island.assign(pocket_exempt_allowed=False, treatment_id="TRT_HOT_IN_PLACE_RECYCLING")
    assert not SectionalMILP(forbidden).solve(100).chosen
    island["corridor_length_m"] = island.min_length_m
    assert not SectionalMILP(island).solve(100).chosen
    split = _small([250, 100, 250], ("A",), connectors=(1,))
    assert SectionalMILP(split).solve(100).chosen == {0, 1, 2}
    for cut in ([0, 1], [1, 2], [0, 2], [1]):
        assert not SectionalMILP(split.iloc[cut]).solve(100).chosen


def test_zero_length_ablation_exact_free_starts_and_illegal_edges():
    data = _small([90, 100, 110], ("A",), setups=(0,), minimum=(0,))
    data[SCORE] = [20, -30, 25]
    model = SectionalMILP(data)
    assert model.solve(100).starts == {0, 2}
    assert model.solve(100, objective=AREA).starts == {0}
    for key, val in [("predecessor_id", "u0"), ("lane", "inner"), ("route_id", "P"),
                     ("direction", "west"), ("start_m", 192), ("var_cost_yuan", -2.)]:
        other = data.copy()
        other.loc[2, key] = val
        with pytest.raises(ValueError):
            SectionalMILP(other)
    with pytest.raises(ValueError):
        SectionalMILP(pd.concat([data, data.iloc[:1]]))
    with pytest.raises(ValueError):
        SectionalMILP(data, mip_rel_gap=.01)


def test_epsilon_and_route_share_constraints():
    a = _small([150, 150], ("A",))
    b = a.assign(route_id="R", segment_id=["b0", "b1"], predecessor_id=[None, "b0"])
    m = SectionalMILP(pd.concat([a, b]))
    assert m.solve(100, route_limit=25).spend == 0
    p = m.solve(52, route_limit=26)
    assert p.spend == 52 and len(p.starts) == 2
    for strategy in GREEDY:
        assert m.greedy(100, route_limit=25, strategy=strategy).spend == 0
        assert m.greedy(52, route_limit=26, strategy=strategy).spend == 52
    assert m.solve(52, floors={RISK: m.value(p, RISK)+1}) is None
    assert m.solve(52, floors={URGENCY: m.value(p, URGENCY)}, objective=AREA).chosen == p.chosen


def test_high_pci_preemption_and_explicit_warnings():
    data = _small([300, 300, 300, 300], ("A",), setups=(0,))
    data.safety_recheck = [True, True, True, False]
    data.restores_skid = [True, False, True, True]
    data["pci_standard_t"] = [100., 98., 98., 70.]
    data.sri_t = [66., 80., 80., 94.]
    data[SCORE] = [1, 2, 3, 500]
    data.var_cost_yuan = [10, 10, 41, 30]
    m = SectionalMILP(data)
    q = SafetyPreemptionQueue(m, 30, CFG)
    assert q.reserve.chosen == {0} and q.reserve.spend <= .35*30
    assert 0 in q.solve().chosen
    free = SafetyPreemptionQueue(m, 30, CFG, policy="unconstrained_tradeoff")
    assert free.solve().chosen == {3} and not free.reserve.chosen
    flags = data.assign(special_kind="", is_special=False)
    flags = pd.concat([flags, flags.iloc[:1].assign(segment_id="unpriced"),
                       flags.iloc[:1].assign(segment_id="special", special_kind="bridge", is_special=True)])
    ledger = q.ledger(flags, q.solve()).set_index(UNIT)
    assert set(ledger.index) == {"u0", "u1", "u2", "unpriced", "special"}
    assert ledger.at["u0", "preempted"] and ledger.at["u0", "covered"]
    assert ledger.at["u1", "status"] == "routine_spot_remediation"
    assert ledger.at["special", "status"] == "pending"
    assert ledger.at["u1", "warning_reason"] == "no_skid_restoring_option"
    assert ledger.at["u2", "warning_reason"] == "budget_or_route_limit"
    assert ledger.at["special", "warning_reason"] == "structure_special_verification"
    assert ledger.at["unpriced", "warning_reason"] == "unpriced_or_evidence_excluded"
    assert StructureSpecialQueue(CFG).schedule(flags).reserve_yuan.sum() == (
        300*CFG["structure"]["reserve_per_m_yuan"]["bridge"])
    zero = SafetyPreemptionQueue(m, 0, CFG)
    assert not zero.ledger(flags, zero.solve()).covered.any()
    no_price = SafetyPreemptionQueue(SectionalMILP(pd.DataFrame()), 120, CFG)
    assert no_price.ledger(flags, no_price.solve()).warning_reason.str.len().gt(0).all()


def test_archived_matching_and_true_gains():
    frame = pd.read_csv(OUT/"matched_baseline_duel.csv")
    o = eligible(pd.read_parquet(OUT/"unit_treatment_lcca.parquet"), CFG).set_index([UNIT, METHOD], drop=False)
    assert len(frame) == 4*len(CFG["gap_modes"])*len(CFG["budget_grid_yuan"])
    assert frame.feasible.all() and frame.non_exempt_short_sections.eq(0).all()
    assert frame.non_exempt_isolated_100m.eq(0).all()
    assert set(frame.cost_basis) == {CFG["cost_basis"]}
    assert frame.mip_gap.dropna().le(1e-4).all()
    wins = 0
    for _, group in frame.groupby(["gap_mode", "budget_yuan"]):
        assert set(group.strategy) == {OPT, REPLAY, *GREEDY}
        assert group.priority_keys.nunique() == group.priority_commitment_yuan.nunique() == 1
        assert group.route_cap_yuan.nunique() == group.priority_cap_yuan.nunique() == 1
        table = group.set_index("strategy")
        best = table.loc[list(GREEDY), SCORE].max()
        assert table.at[OPT, SCORE] >= best - 1e-6
        assert table.at[OPT, "gain_vs_best_greedy_pct"] == pytest.approx(
            100*(table.at[OPT, SCORE]/best-1), abs=1e-9)
        assert table.at[REPLAY, "optimized_objective"] == LEGACY
        assert table.at[REPLAY, LEGACY]+1e-4*table.at[REPLAY, LEGACY] >= group[LEGACY].max()-1e-6
        wins += table.at[OPT, SCORE] > best+1e-6
    assert wins > 0
    # Recover every payment and objective directly from unsummed option rows.
    for r in frame.itertuples():
        keys = [tuple(k) for k in json.loads(r.selected_keys)]
        assert {tuple(k) for k in json.loads(r.priority_keys)} <= set(keys)
        x = o.loc[keys].reset_index(drop=True)
        assert len(x) == x[UNIT].nunique() == r.n_units
        if r.gap_mode == "pure_candidates":
            assert not x.is_transition.any()
        x = x.sort_values([*LANE, "start_m"])
        start = (x[LANE+[METHOD]].ne(x[LANE+[METHOD]].shift()).any(axis=1)
                 | x.start_m.ne(x.end_m.shift()) | x.corridor_id.ne(x.corridor_id.shift()))
        assert start.sum() == r.n_sections
        assert not (start & x.is_transition).any()
        assert not (start.shift(-1, fill_value=True) & x.is_transition).any()
        assert x.var_cost_yuan.sum() == pytest.approx(r.var_cost_yuan)
        assert x.loc[start, "setup_yuan"].sum() == pytest.approx(r.setup_yuan)
        assert r.var_cost_yuan+r.setup_yuan == pytest.approx(r.total_cost_yuan)
        assert r.total_cost_yuan <= r.budget_yuan
        euac = x.lcca_euac_yuan.sum() + x.loc[start, "setup_euac_yuan"].sum()
        assert euac == pytest.approx(r.lcca_euac_yuan)
        end = x.groupby(start.cumsum()).end_m.max().to_numpy()
        begin = x.loc[start]
        exempt = begin.pocket_exempt_allowed & begin.physical_pocket & begin.corridor_length_m.lt(begin.min_length_m)
        assert ((end-begin.start_m >= begin.min_length_m) | exempt).all()
        raw = x.loc[~x.is_transition, list(OBJECTIVES)].sum()
        for key in OBJECTIVES:
            assert raw[key] == pytest.approx(getattr(r, key))
        w = CFG["objective"]
        score = (w["risk_weight"]*raw[RISK]+w["area_weight"]*raw[AREA]/CFG["horizon_years"]
                 +w["urgency_weight"]*raw[URGENCY]-w["euac_penalty_m2_per_yuan"]*euac)
        assert score == pytest.approx(getattr(r, SCORE))
    high = "share_TRT_HIGH_TOUGHNESS_ULTRA_THIN"
    historical = pd.read_csv(OUT/"frozen_v2_replay.csv")
    old = historical[historical.strategy.eq("S3_robust_mckp_milp")]
    assert old[high].eq(0).all()
    new = frame[frame.strategy.eq(OPT)]
    assert new.share_TRT_HET_P.gt(0).any() and new.share_TRT_ULTRA_BOND_WEARING.gt(0).any()
    assert not new.duplicated(["gap_mode", "selected_keys"]).any()
    # Two of the four short pockets in the frozen plan use non-exempt hot recycling.
    reference = old[old.budget_yuan.eq(CFG["ledger_budget_yuan"])].iloc[0]
    assert (reference.isolated_100m, reference.exempt_isolated_100m, reference.non_exempt_isolated_100m) == (78, 2, 76)


def test_epsilon_efficiency_and_scenarios():
    eps = pd.read_csv(OUT/"epsilon_pareto_grid.csv")
    groups = len(CFG["budget_grid_yuan"])*len(CFG["gap_modes"])
    assert len(eps) == groups*len(CFG["epsilon_fractions"])**2
    assert eps.loc[~eps.feasible, SCORE].isna().all()
    assert not eps.loc[~eps.feasible, "nondominated_on_grid"].any()
    for _, group in eps[eps.feasible].groupby(["budget_yuan", "gap_mode"]):
        assert (group[RISK] >= group.risk_floor-1e-6).all() and (group[URGENCY] >= group.urgency_floor-1e-6).all()
        x = group[list(OBJECTIVES)].to_numpy()
        delta = x[:, None, :]-x[None, :, :]
        dominated = ((delta >= -1e-7).all(axis=2) & (delta > 1e-7).any(axis=2)).any(axis=0)
        np.testing.assert_array_equal(~dominated, group.nondominated_on_grid)
    policies = pd.read_csv(OUT/"safety_policy_sensitivity.csv")
    assert len(policies) == groups*(len(CFG["safety"]["sensitivity_grid"])+1)
    assert (policies.priority_commitment_yuan <= policies.priority_cap_yuan).all()
    assert (policies.safety_covered >= policies.safety_prioritized).all()
    assert policies.safety_high_pci_covered.gt(0).any()
    counts = policies[policies.safety_cap_ratio.isin([0, CFG["safety"]["safety_budget_cap_ratio"]])]
    paired = counts.pivot(index=["budget_yuan", "gap_mode"], columns="policy", values="safety_covered")
    assert (paired.mandatory_preempt > paired.unconstrained_tradeoff).any()
    sens = pd.read_csv(OUT/"scenario_sensitivity.csv")
    assert (sens.max_route_spend_yuan <= sens.route_cap_yuan+1e-6).all()
    for _, g in sens.groupby("gap_mode"):
        for key, grid in [("gamma", "gamma_green_grid"), ("discount", "discount_grid"),
                          ("route_cap", "route_equity_cap_grid")]:
            assert set(g.loc[g.group.eq(key), "setting"].astype(float)) == set(CFG[grid])
        assert set(g.loc[g.group.eq("recovery_ci"), "setting"]) == {"lo", "hi"}
        assert set(g.loc[g.group.eq("evidence"), "setting"]) == {"eligible_regions", "strict_pos_regions"}
        assert set(g.loc[g.group.eq("minimum_length"), "setting"]) == {"unit", "long"}
        assert set(g.loc[g.group.eq("evidence"), "bel_eff_threshold"]) == set(CFG["epistemic"]["bel_eff_thresholds"])
        assert set(g.loc[g.group.eq("network"), "setting"]) == {
            f"{a}/{b}" for a, b in product(CFG["boundary_conventions"], CFG["anomaly"]["scenarios"])}


def test_six_ledgers_reconcile(priced):
    pool, _, _, _ = priced
    files = sorted((OUT/"ledgers").glob("0*"))
    assert len(files) == 6 and files[-1].name == "06_budget_route_summary.xlsx"
    sections, safety, special, work, quality = map(pd.read_csv, files[:-1])
    x = pd.read_parquet(OUT/"frontier_selected_options.parquet")
    x = x[x.budget_yuan.eq(CFG["ledger_budget_yuan"]) & x.gap_mode.eq(CFG["ledger_gap_mode"])]
    assert set(x.section_id) == set(sections.section_id) == set(quality.section_id)
    assert sections.section_id.is_unique and safety[UNIT].is_unique and special[UNIT].is_unique
    assert set(safety[UNIT]) == set(pool.candidates.loc[pool.candidates.safety_recheck, UNIT])
    assert set(special[UNIT]) == set(pool.candidates.loc[pool.candidates.is_special, UNIT])
    assert set(special[UNIT]).isdisjoint(x[UNIT]) and safety.loc[~safety.covered, "warning_reason"].notna().all()
    assert set(safety.loc[safety.covered, UNIT]) == set(x.loc[x.safety_recheck & x.restores_skid, UNIT])
    assert (special.reserve_yuan == special.length_m*special.reserve_per_m_yuan).all()
    assert special.structure_map_ids.notna().all() and special.special_structure_ids.notna().all()
    assert (special.special_overlap_m > 0).all() and (special.special_overlap_m <= special.length_m).all()
    assert ((special.structure.eq("subgrade")) & special.special_kind.eq("bridge")).any()
    assert special.loc[special.special_overlap_m.lt(special.length_m), "verification"].str.contains("跨界").all()
    assert sections.total_cost_yuan.sum() == pytest.approx(x.var_cost_yuan.sum()+x.charged_setup_yuan.sum())
    positive = pool.evidence[pool.evidence.region.isin(CFG["epistemic"]["eligible_regions"])]
    methods = positive.groupby(UNIT)[METHOD].agg(set).to_dict()
    assert stake(123400.5) == "K123+400.5" and stake(1000.) == "K1+000"
    for row in sections.itertuples():
        trace = x[x.section_id.eq(row.section_id)]
        ids = json.loads(row.segment_ids)
        assert ids == trace[UNIT].tolist()
        assert row.station_range == f"{stake(row.start_m)} ~ {stake(row.end_m)}"
        assert row.length_m == row.end_m-row.start_m == trace.length_m.sum()
        assert row.setup_yuan == CAT["treatments"][row.primary_treatment_id]["setup_yuan"]
        assert row.Bel_eff == pytest.approx(trace.Bel_eff.min())
        assert row.primary_treatment_id != row.backup_l1_treatment_id
        assert all({row.primary_treatment_id, row.backup_l1_treatment_id} <= methods[sid] for sid in ids)
        assert (row.backup_status == "同段可试算") == pd.notna(row.backup_euac_yuan)
        sub = quality[quality.section_id.eq(row.section_id)]
        assert set(sub.treatment_id) == {row.primary_treatment_id}
        assert set(sub.table) == {CAT["treatments"][row.primary_treatment_id]["quality_table"]}
    lines = (ROOT/CFG["local"]["standards"]["quality"]).read_text().splitlines()
    assert all(lines[v.source_line-1] == v.verbatim for v in quality.itertuples())
    assert not quality.duplicated(["section_id", "source_line"]).any()
    for headings in quality.loc[quality.category.eq("实测项目"), "original_headings"].unique():
        assert json.loads(headings) and all(h in lines for h in json.loads(headings))
    original = pd.read_csv(ROOT/CFG["local"]["phase_a"]/"voi_workorder_preview.csv")
    original = original[original.method.eq("milp") & original.budget_yuan.eq(CFG["voi_budget_yuan"])]
    required = work[work.workorder_tier.eq("selected_section_mandatory")]
    reserve = work[work.workorder_tier.eq("reserve_candidate_voi")]
    assert set(required[UNIT]) == set(x[UNIT]) and required.additional_l2_fields.eq("[]").all()
    assert set(required.loc[required.is_transition, UNIT]) == set(x.loc[x.is_transition, UNIT])
    hir = x.loc[x[METHOD].eq("TRT_HOT_IN_PLACE_RECYCLING")]
    assert not hir.empty and not hir.length_exempt.any() and not hir.restores_skid.any()
    assert set(hir[UNIT]) == set(required.loc[required.package_id.eq("PKG_RAP_LAB"), UNIT])
    assert set(reserve[UNIT]).isdisjoint(x[UNIT]) and not reserve.empty
    keys = [UNIT, "package_id", "source_record_id", "unit_cost_yuan"]
    assert set(map(tuple, reserve[keys].values)) <= set(map(tuple, original[keys].values))
    assert work.groupby(["route_id", "package_id"]).first_on_route.sum().eq(1).all()
    assert not work.duplicated([UNIT, "package_id"]).any()
    assert work.total_cost_yuan.sum() <= CFG["voi_budget_yuan"]
    assert set(sections.adjacent_lane_status) <= {"selected", "candidate", "none"}
    spots = safety.special_kind.isna() & ~safety.has_sectional_skid_option
    assert spots.any() and safety.status.eq("routine_spot_remediation").equals(spots)
    book = load_workbook(files[-1], data_only=True)
    assert book.sheetnames == ["预算总览", "路线分配", "工法组成", "预算对照"]
    front, routes, mix, grid = book.worksheets
    assert front["C8"].value == CFG["ledger_budget_yuan"] - sections.total_cost_yuan.sum()
    assert front["C14"].value == special.reserve_yuan.sum() and front["C15"].value == work.total_cost_yuan.sum()
    assert routes.cell(routes.max_row, 9).value == mix.cell(mix.max_row, 7).value == sections.total_cost_yuan.sum()
    assert grid.max_row == 5+len(CFG["budget_grid_yuan"])*len(CFG["gap_modes"])
    assert all(cell.data_type != "e" for sheet in book for row in sheet for cell in row)
    book.close()
    formula = load_workbook(files[-1])
    assert formula.worksheets[0]["C8"].value == "=C6-C7"
    formula.close()


def test_partial_structure_edges_count_unbuildable_stubs():
    cfg, _, frames = fixture(CFG, CAT)
    u, e, f, p = frames
    # The whole roadbed unit at index 5 is 150 m. Two mixed adjoining units add
    # 75 m on each side. At exactly 300 m no short-pocket waiver is permitted.
    u["obstruction_start_m"] = np.nan
    u["obstruction_end_m"] = np.nan
    u.loc[4, "obstruction_end_m"] = u.at[4, "end_m"]-75
    u.loc[6, "obstruction_start_m"] = u.at[6, "start_m"]+75
    a = DecisionNetworkAdapter(u, e, f, p, config=cfg)
    pocket = a.network.set_index(UNIT).loc[u.at[5, UNIT]]
    assert pocket.physical_pocket and pocket.corridor_length_m == 300
    assert pocket.corridor_start_m == u.at[4, "obstruction_end_m"]
    assert pocket.corridor_end_m == u.at[6, "obstruction_start_m"]
    isolated = _small([150], ("A",)).assign(physical_pocket=True, corridor_length_m=pocket.corridor_length_m)
    assert not SectionalMILP(isolated).solve(100).chosen
    assert SectionalMILP(isolated.assign(corridor_length_m=299.99)).solve(100).chosen


def test_quarantine_without_forecast_or_evidence_and_no_traffic_leak():
    cfg, _, (u, e, f, p) = fixture(CFG, CAT)
    u["quarantined"] = False
    u.loc[0, "quarantined"] = True
    u.loc[0, "natural_traffic_veh_per_day"] = 1e9
    anomaly = u.at[0, UNIT]
    a = DecisionNetworkAdapter(u, *(v[v[UNIT].ne(anomaly)] for v in (e, f, p)), config=cfg)
    assert set(a.select().pending[UNIT]) == {anomaly}
    assert a.select().units.traffic_hi.max() < 1e9
    assert a.select(scenario="Scenario-Block-Clean").pending.shape[0] > 1
    with pytest.raises(ValueError):
        DecisionNetworkAdapter(u, e, f, p.assign(knowledge_kind="observed"), config=cfg)


def test_no_prices_and_missing_quantity_remain_visible():
    cfg, cat, frames = fixture(CFG, CAT)
    cfg.update(smaa_samples=75, ledger_budget_yuan=50000, budget_grid_yuan=[50000])
    frames[0].loc[0, "width_m"] = np.nan
    pool = DecisionNetworkAdapter(*frames, config=cfg).select()
    ranks = run_smaa(pool.candidates, cfg).primary(cfg)
    _, rejected = price_options(pool, ranks, cfg, cat)
    assert set(rejected.loc[rejected[UNIT].eq(frames[0].at[0, UNIT]), "reason"]) == {"missing_quantity"}
    options, rejected = price_options(pool, ranks, cfg, cat | {"treatments": {}})
    assert options.empty and set(rejected.reason) == {"no_reference_price"}
    duel, _, _, _, (q, plan, _), _ = budget_grid(options, cfg, "pure_candidates")
    assert all(r["total_cost_yuan"] == 0 and r["selected_keys"] == "[]" for r in duel)
    ledger = q.ledger(pool.candidates, plan)
    assert len(ledger) == pool.candidates.safety_recheck.sum()
    assert ledger.warning_reason.str.len().gt(0).all()


def test_partial_voi_preserves_unfunded_needs(priced):
    pool, *_ = priced
    x = pd.read_parquet(OUT/"frontier_selected_options.parquet")
    x = x[x.budget_yuan.eq(CFG["ledger_budget_yuan"]) & x.gap_mode.eq(CFG["ledger_gap_mode"])]
    preview = pd.read_csv(ROOT/CFG["local"]["phase_a"]/"voi_workorder_preview.csv")
    minimum = preview.budget_yuan.min()
    orders = field_orders(preview, pool, x, CFG | {"voi_budget_yuan": minimum})
    assert set(pool.candidates[UNIT]) <= set(orders[UNIT])
    missing = orders[~orders.is_transition & orders.package_id.isna()]
    assert len(missing) > 0 and missing.total_cost_yuan.isna().all()
    assert missing.workorder_status.str.contains("未分配").all()
    assert orders.total_cost_yuan.sum() <= minimum
    assert orders.workorder_status.str.contains("必测缺口").any()
    assert not orders.workorder_tier.eq("reserve_candidate_voi").any()


def test_tight_spend_witnesses():
    table = pd.read_csv(OUT/"matched_spend_audit.csv")
    duel = pd.read_csv(OUT/"matched_baseline_duel.csv")
    assert len(table) == len(CFG["budget_grid_yuan"])*len(CFG["gap_modes"])
    assert (table.total_cost_yuan <= table.greedy_spend_yuan).all()
    assert (table[SCORE]+1e-6 >= table.greedy_score).all()
    assert ((table[SCORE] > table.greedy_score+1e-6) & (table.total_cost_yuan < table.greedy_spend_yuan)).any()
    model_options = eligible(pd.read_parquet(OUT/"unit_treatment_lcca.parquet"), CFG)
    for mode, g in table.groupby("gap_mode"):
        frame = model_options if mode == "allow_gap_bridging" else model_options[~model_options.is_transition]
        model = SectionalMILP(frame)
        pairs = dict(zip(zip(model.ids, model.o[METHOD]), range(model.n)))
        for row in g.itertuples():
            same = duel[duel.budget_yuan.eq(row.budget_yuan) & duel.gap_mode.eq(mode)]
            best = same[same.strategy.isin(GREEDY)].sort_values([SCORE, "total_cost_yuan"],
                                                                ascending=[False, True]).iloc[0]
            assert row.greedy_score == pytest.approx(best[SCORE]) and row.greedy_spend_yuan == best.total_cost_yuan
            assert row.priority_keys == best.priority_keys
            selected = {pairs[tuple(k)] for k in json.loads(row.selected_keys)}
            assert {pairs[tuple(k)] for k in json.loads(row.priority_keys)} <= selected
            plan = model._plan(selected, row.greedy_spend_yuan, row.route_cap_yuan, row.mip_gap)
            assert plan.spend == row.total_cost_yuan
            assert model.value(plan) == pytest.approx(getattr(row, SCORE))


def test_release_manifest_and_file_bytes():
    release = json.loads((OUT/"manifest.json").read_text())
    assert release["phase"] == "C" and not release["drift"]
    assert release["code_sha256"] == {p: sha256(published_path(ROOT, p)) for p in code_hashes()}
    assert release["byte_reproducibility"] == {"independent_builds": 2, "verified": True}
    assert release["metadata"] == CFG["metadata"] and release["external_calls"] == 0
    actual = {str(p.relative_to(OUT)): sha256(p) for p in OUT.rglob("*")
              if p.is_file() and p.name not in (".DS_Store", "manifest.json")}
    assert release["outputs_sha256"] == actual
    acceptance = json.loads((OUT/"acceptance.json").read_text())
    assert all(acceptance["checks"].values())
    assert acceptance["max_mip_gap"] <= CFG["mip_rel_gap"]

def test_catalog_reference_bounds_and_approval():
    methods = CAT["treatments"]
    assert len(methods) == 7
    assert methods["TRT_HET_P"]["life_open_upper_bound"] and methods["TRT_HET_P"]["life_years"] == [6, 6]
    assert methods["TRT_MICRO_SURFACING"]["recovery"]["pci"] == .365
    assert methods["TRT_HET_P"]["recovery"]["pci"] == .902
    for key, spec in methods.items():
        assert spec["restores_skid"] == spec["pocket_exempt_allowed"] == (key != "TRT_HOT_IN_PLACE_RECYCLING")
    for field, value in (("price_lo", 69), ("life_open_upper_bound", False), ("source_ref", "CREF_013")):
        changed = deepcopy(CAT)
        changed["treatments"]["TRT_HET_P"][field] = value
        with pytest.raises(ValueError, match="mismatch"):
            verify_prices(changed, ROOT/CFG["local"]["h3"]/"prices.json")


def test_adjacent_lane_requires_positive_overlap_and_same_direction(priced):
    pool, _, options, _ = priced
    x = pd.read_parquet(OUT/"frontier_selected_options.parquet")
    x = x[x.budget_yuan.eq(CFG["ledger_budget_yuan"]) & x.gap_mode.eq(CFG["ledger_gap_mode"])]
    section = x[x.section_id.eq(x.section_id.iloc[0])].copy()
    first = section.iloc[0]
    sample = deepcopy(pool)
    sample.units = pool.units[pool.units[UNIT].isin(section[UNIT])].copy()
    adjacent = sample.units.iloc[:1].assign(segment_id="neighbor", is_transition=False,
                                           start_m=first.start_m, end_m=first.end_m)
    adjacent["lane_position"] += 1
    sample.units = pd.concat([sample.units, adjacent], ignore_index=True)
    def status():
        design = design_sections(section, sample, options, CAT, CFG)
        assert design.backup_status.item() == "同段可试算"
        return design.adjacent_lane_status.item()
    assert status() == "candidate"
    sample.units.loc[sample.units[UNIT].eq("neighbor"), "direction"] = "opposite"
    assert status() == "none"
    sample.units.loc[sample.units[UNIT].eq("neighbor"), ["direction", "start_m", "end_m"]] = [
        first.direction, section.end_m.max(), section.end_m.max()+100]
    assert status() == "none"
