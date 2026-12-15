"""Phase E regression. Never read the real permutation key or run an analyzer on master forms."""
from collections import Counter
import csv
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import numpy as np
import pandas as pd
from PIL import Image
import pytest
from scipy.stats import rankdata
from sklearn.metrics import cohen_kappa_score

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import release_path
from pavement_knowledge.decision_v3 import load_config
from pavement_knowledge.decision_v3.lcca_catalog import eligible
from pavement_knowledge.decision_v3.sectional_milp import SectionalMILP
from pavement_knowledge.thesis_evaluation_v3 import A, B, C, OUT, ROOT, protocol
from pavement_knowledge.thesis_evaluation_v3 import blind_pack, figures, generalizability_e2e, integrity
from pavement_knowledge.thesis_evaluation_v3.ablation_stats import BlockSample, Suite, pcst, permutation
from pavement_knowledge.thesis_evaluation_v3.blind_analysis import agreement, analyze, signed_rank
from pavement_knowledge.thesis_evaluation_v3.blind_cases import DISTRESS, LABEL, PAIR, _condition_summary, pair_order
from pavement_knowledge.thesis_evaluation_v3.decision_stats import KEYS, OPTIONS, gini
from pavement_knowledge.thesis_evaluation_v3.prediction_stats import LOW, align, route_exchange

CFG = protocol()
STATS = CFG["statistics"]
BLIND = CFG["blind"]
MASTER = OUT/"blind_pack"


@pytest.fixture(scope="module")
def results():
    return pd.DataFrame(json.loads((OUT/"statistical_tests.json").read_text())["tests"])


def test_question_level_permutations_and_controls():
    s = Suite(STATS)
    pcst(s)
    d = pd.DataFrame(s.rows)
    net = d[d.metric.eq("D_minus_E")]
    assert set(net.resamples) == {10000} and net.paired_p_value.between(1/10001, 1).all()
    groups = d[d.metric.eq("required_groups")]
    assert set(zip(groups.n, groups.value)) == {(96, 240), (19, 61)}
    assert net[net.model.eq("v4_1")].set_index("stratum").value.to_dict() == {
        "regression": 4, "knowledge_v4_unexposed": 23}
    assert permutation([0, 0], STATS)["paired_p_value"] == 1
    assert permutation([-1, 2, 1], STATS) == permutation([1, -2, -1], STATS)
    with pytest.raises(ValueError):
        permutation([0, np.nan], STATS)


def test_unequal_cluster_bootstrap_explicit_replay():
    b = BlockSample(["a", "a", "b", "c", "c", "c"], dict(seed=31, bootstrap=64))
    p = np.array([0., .3, .59, .51, .3, 1.])
    y = np.array([1., 0., 1., 0., 1., 1.])
    _, ece = b.ece(y, p, 2)
    expected, mean = [], []
    for weights in b.weights.astype(int):
        idx = np.repeat(np.arange(len(y)), weights[b.ids])
        gap = p[idx]-y[idx]
        expected.append(sum(abs(gap[mask].sum()) for mask in (p[idx] < .5, p[idx] >= .5))/len(idx))
        mean.append(gap.mean())
    np.testing.assert_allclose(ece, expected)
    np.testing.assert_allclose(b.means(p-y), mean, atol=1e-15)
    np.testing.assert_allclose(1, b.paired(y, y)["paired_p_value"])
    np.testing.assert_allclose(np.quantile(np.array(mean)*len(p), [.025, .975]),
                               [b.paired(y, p, count=True)[k] for k in ("ci_low", "ci_high")])
    with pytest.raises(ValueError):
        BlockSample(["one", "one"], STATS)
    with pytest.raises(ValueError):
        b.means([np.nan]*len(y))


def test_route_exchange_is_exact_for_small_network_and_bounded_for_large():
    assert route_exchange([1, -1, 0], STATS)["paired_p_value"] == 1
    assert route_exchange([2, 2, 1], STATS)["paired_p_value"] == 2/8
    assert route_exchange([1]*18, STATS) == permutation([1]*18, STATS)


def test_alignment_rejects_changed_identities():
    x = pd.DataFrame(dict(panel_row_id=[3, 7], route_id=["a", "b"], pci_standard_t=[89., 91.]))
    y = x.set_index("panel_row_id")
    pd.testing.assert_frame_equal(align(x.iloc[::-1], y), y)
    with pytest.raises(ValueError):
        align(pd.concat([x, x]), y)
    with pytest.raises((ValueError, AssertionError)):
        align(x.assign(route_id=["a", "c"]), y)


def test_gini_keeps_zero_spend_routes():
    assert gini([0, 100, 0]) == pytest.approx(2/3)
    assert gini([1, 1, 1]) == 0
    with pytest.raises(ValueError):
        gini([0, 0])


def test_ordinal_agreement_independent_formula():
    a = [1, 1, 2, 3, 5, 5, 5]
    b = [1, 2, 3, 3, 4, 5, 2]
    r = agreement(a, b)
    for power in ("linear", "quadratic"):
        assert r["kappa_"+power] == pytest.approx(cohen_kappa_score(a, b, weights=power, labels=range(1, 6)))
    pool = a+b
    freq = Counter(pool)

    def dist(i, j):
        lo, hi = sorted((i, j))
        return (sum(freq[k] for k in range(lo, hi+1))-(freq[lo]+freq[hi])/2)**2

    observed = np.mean([dist(i, j) for i, j in zip(a, b)])
    expected = np.mean([dist(x, y) for i, x in enumerate(pool) for j, y in enumerate(pool) if i != j])
    assert r["alpha_ordinal"] == pytest.approx(1-observed/expected)
    assert agreement(a, a)["alpha_ordinal"] == 1
    assert agreement([4, 4], [4, 4])["alpha_ordinal"] is None
    with pytest.raises(ValueError):
        agreement([2.5, 6], [1, 2])


@pytest.mark.parametrize("delta", [[1, -2, 2, 0, 3], [-.5, 1, 3, 0], [0, 0, 0], [1, 1, 1, 1]])
def test_tied_wilcoxon_matches_exhaustive_signs(delta):
    d = np.asarray([v for v in delta if v])
    ranks = rankdata(abs(d))
    observed = np.sign(d) @ ranks
    p = np.mean([abs(np.array(signs) @ ranks) >= abs(observed) for signs in product([-1, 1], repeat=len(d))])
    out = signed_rank(delta)
    assert out["wilcoxon_p_value"] == p
    if len(d):
        assert out["rank_biserial"] == pytest.approx(observed/ranks.sum())
    else:
        assert out["rank_biserial"] is None


def test_domain_separated_blinding_on_dummy_ids():
    seed = bytes(range(32))
    cfg = BLIND["track_a"]
    assignments = [pair_order(seed, "demo", str(i), cfg) for i in range(50)]
    assert all(set(v.values()) == set(cfg["systems"]) for v in assignments)
    assert len({tuple(d.values()) for d in assignments}) == 2
    assert assignments != [pair_order(seed, "other", str(i), cfg) for i in range(50)]


def test_observation_summary_preserves_traffic_grain_and_unknowns():
    g = pd.DataFrame(dict(segment_id=["u1", "u2", "u3"], detail_id=["d1", "d2", "d3"],
                          source_record_id=["s1", "s2", "s3"], pci_standard_t=[83., 89., 91.], sri_t=[87., 79., 90.]))
    obs = g.rename(columns={"detail_id": "distress_source_record_id"}).set_index("segment_id")
    obs = obs.assign(as_of_year=2032, rdi_t=92., traffic_source_record_id=["r1", "r1", None], traffic_year=2031,
        traffic_source_granularity="toll_section_direction", traffic_has_quality_flag=False,
        natural_traffic_veh_per_day=1280, heavy_vehicle_veh_per_day=225, **dict.fromkeys(DISTRESS, 0))
    obs.loc["u3", "distress_long_trans_count_t"] = 2
    summary = _condition_summary(g, obs)
    assert summary["收费区间方向交通量"] == "2031 年  1,280 / 225\n未提供"
    assert summary["病害正值条目"] == "纵横裂 2"
    assert summary["段内最低值"] == "PCI 83.00  RDI 92.00  SRI 79.00"
    obs.at["u2", "distress_source_record_id"] = "incorrect"
    with pytest.raises(AssertionError):
        _condition_summary(g, obs)


@pytest.fixture(scope="module")
def dummy(tmp_path_factory):
    root = tmp_path_factory.mktemp("fictional_returns")
    assert root.resolve().is_relative_to(Path("/private/tmp"))
    cfg = BLIND["track_b"]
    fields = blind_pack.input_names(BLIND, "track_b")
    pairs, scores = {}, [[], []]
    # Deliberately flip the left/right label in alternate pairs. These are wholly invented inputs.
    for i, (left, right) in enumerate([(1, 3), (4, 2), (2, 4), (3, 3)]):
        pair = f"dummy-{i}"
        systems = cfg["systems"][::-1] if i % 2 else cfg["systems"]
        pairs[pair] = dict(mapping=dict(zip(cfg["labels"], systems)), route_id=f"dummy-road-{i//2}")
        for label, model in pairs[pair]["mapping"].items():
            for j in range(2):
                rating = (left if model == cfg["systems"][0] else right)+j
                row = {PAIR: pair, LABEL: label, "示例": "虚拟材料", **dict.fromkeys(fields)}
                row.update(dict.fromkeys(cfg["dimensions"], rating))
                if label == cfg["labels"][0]:
                    row[BLIND["preference"]] = "并列"
                scores[j].append(row)
    files = []
    for i in range(3):
        rows = [r.copy() for r in scores[i % 2]]
        if i == 2:
            rows[-1][cfg["dimensions"][0]] = None
        sheets = [blind_pack._sheet(blind_pack.TAB, rows, cfg["dimensions"]),
                  blind_pack._sheet("桩号明细", [{"示例": "仅供合成测试"}])]
        files.append(root/f"dummy{i}.xlsx")
        blind_pack._workbook(files[-1], sheets)
    key = root/"dummy-key.json"
    identity = blind_pack.identity_hash(blind_pack.read_tables(files[0]), fields)
    key.write_text(json.dumps(dict(status="sealed_until_both_independent_returns",
        tracks=dict(track_b=dict(systems=cfg["systems"], pairs=pairs, identity_sha256=identity)))))
    return *files, key


def test_analyzer_cli_on_synthetic_returns_only(dummy):
    first, second, _, key = dummy
    cmd = [sys.executable, "-B", "-W", "error::FutureWarning", "scripts/thesis_evaluation_v3/analyze_blind_ratings.py",
           "--track", "track_b", "--returns", first, second, "--key", key, "--confirm-independent-returns"]
    report = json.loads(subprocess.check_output(cmd, cwd=ROOT, text=True))
    assert report["preferences"] == {"并列": 8}
    for r in report["dimensions"].values():
        assert r["paired"] == signed_rank([2, -2, 2, 0])
        assert r["route_sensitivity"] == signed_rank([0, 1])
        assert r["agreement"]["n"] == 8


def test_unrated_dummy_rejected_before_any_key_read(dummy):
    first, second, missing, key = dummy
    nonexistent = key.with_name("unreadable-synthetic-key.json")
    with pytest.raises(ValueError, match="Incomplete"):
        analyze(first, missing, nonexistent, "track_b", BLIND, confirmed=True)
    with pytest.raises(ValueError, match="confirmation"):
        analyze(first, second, nonexistent, "track_b", BLIND)
    with pytest.raises(ValueError, match="confirmation"):
        analyze(first, first, nonexistent, "track_b", BLIND, confirmed=True)


def test_synthetic_track_a_reversed_anonymous_pair(tmp_path):
    assert tmp_path.resolve().is_relative_to(Path("/private/tmp"))
    spec, pair = BLIND["track_a"], "fictional-pair"
    labels, systems = spec["labels"], spec["systems"]
    inputs = blind_pack.input_names(BLIND, "track_a")
    returns = [tmp_path/f"synthetic_{i}.xlsx" for i in range(2)]
    for i, path in enumerate(returns):
        rows = []
        for j, label in enumerate(labels):
            row = {PAIR: pair, LABEL: label, **dict.fromkeys(inputs)}
            row.update(dict.fromkeys(spec["dimensions"], 4+i-2*j))
            row[BLIND["preference"]] = labels[0] if j == 0 else None
            rows.append(row)
        blind_pack._workbook(path, [blind_pack._sheet(blind_pack.TAB, rows, spec["dimensions"]),
                                    blind_pack._sheet("工法依据", [{"模拟依据": "虚拟"}])])
    identity = blind_pack.identity_hash(blind_pack.read_tables(returns[0]), inputs)
    key = tmp_path/"fictional.json"
    pairs = {pair: dict(mapping=dict(zip(labels, reversed(systems))))}
    key.write_text(json.dumps(dict(status="sealed_until_both_independent_returns",
        tracks=dict(track_a=dict(systems=systems, pairs=pairs, identity_sha256=identity)))))
    report = analyze(*returns, key, "track_a", BLIND, confirmed=True)
    assert report["preferences"] == {systems[1]: 2}
    for dim in report["dimensions"].values():
        assert dim["paired"] == signed_rank([2]) and "route_sensitivity" not in dim


def test_complete_artifact_provenance_and_resampling(results):
    with (OUT/"ablation_master_summary.csv").open(encoding="utf-8-sig", newline="") as f:
        records = list(csv.DictReader(f))
    raw = json.loads((OUT/"statistical_tests.json").read_text())["tests"]
    assert len(results) == len(records) == len(raw)
    assert set(results.experiment) == {f"Exp-{prefix}{i+1}" for prefix, count in
                                        [("K", 3), ("P", 4), ("D", 2)] for i in range(count)}
    for r, s in zip(records, raw, strict=True):
        assert {k: "" if v is None else str(v) for k, v in s.items()} == r
        assert r["method_note"] and r["source_artifact"]
    for path in {x for r in records for x in r["source_artifact"].split(" | ")}:
        assert (ROOT/path).is_file()
    sampled = results[results.test.str.contains("1km")]
    assert sampled.resamples.eq(2000).all() and sampled.seed.eq(STATS["seed"]).all()
    assert sampled.ci_low.le(sampled.ci_high).all() and sampled.blocks.ge(2).all()
    assert results.paired_p_value.dropna().between(0, 1, inclusive="right").all()


def test_released_cases_and_tail_scores(results):
    assert figures.one(results, "old_NEG_to_BND_ADVISORY").value == 670
    assert figures.one(results, "old_NEG_to_POS_PRETREAT").value == 1
    hir = figures.one(results, "l2_verified", stratum="HIR_missing_pssi")
    assert 0 == hir.value < hir.reference_value == hir.n
    assert figures.one(results, "dual_l2").value == 0
    queues = figures.select(results, "triage_units").set_index("stratum").value
    assert queues.to_dict() == {"preventive_candidate": 388, "rehab_review_queue": 86,
                                "fallback_low_pci_inspection_queue": 268, "routine_monitoring": 13348}
    assert figures.one(results, "rehab_screened").value == 40
    assert figures.one(results, "max_Bel_hard").value <= .65
    voi = figures.select(results, "objective")
    assert set(voi.reference) == {"cost_aware_greedy", "single_field_greedy"}
    assert voi.groupby("budget_yuan").reference.nunique().eq(2).all()
    assert voi.value.ge(voi.reference_value-1e-8).all()
    low = figures.one(results, "pci_standard_coverage", stratum=LOW)
    assert (low.n, low.blocks, round(low.reference_value*low.n), round(low.value*low.n)) == (38, 21, 13, 30)
    assert figures.one(results, "joint_5_pci_full_width_n").value == 0
    brier = figures.one(results, "brier", stratum="pci_fallback", reference="v3")
    assert brier.ci_low < brier.delta < 0 < brier.ci_high
    for m in ("log_loss", "ece", "zero_probability_misses"):
        old_new = figures.one(results, m, stratum="pci_fallback", reference="v3")
        assert old_new.ci_high < 0 and old_new.value < old_new.reference_value
    assert (.07 < figures.one(results, "mean_risk", stratum="pci_fallback").value
            < figures.one(results, "observed_event_rate", stratum="pci_fallback").value)
    assert set(figures.select(results, "loro_mae", reference="v3").stratum)-{"micro"} == set(
        pd.read_csv(B/"operational_ood.csv").route_id)
    assert figures.one(results, "loro_mae", stratum="micro", reference="TwoStage+K1+K2abcd").ci_high < 0
    routes = figures.select(results, "loro_mae", reference="v3")
    routes = routes[routes.stratum.ne("micro")]
    influence = figures.select(results, "loro_mae_excluding_route")
    macro = figures.one(results, "loro_macro_mae")
    assert len(influence) == len(routes) and macro.resamples == 2**len(routes)
    assert macro.paired_p_value == pytest.approx(28/128)
    for r in influence.itertuples():
        kept = routes[routes.stratum.ne(r.stratum)]
        assert r.delta == pytest.approx(np.average(kept.delta, weights=kept.n))


def test_copula_matches_all_archived_values(results):
    archived = pd.read_csv(B/"pqi_copula_comparison.csv")
    assert set(archived.model) == {"gaussian", "student_t", "independent", "comonotonic", "v3_comonotonic"}
    assert json.loads((B/"selection_lock.json").read_text())["copula"] == "gaussian"
    assert figures.one(results, "pqi_raw_crps", model="gaussian", reference="student_t").ci_high < 0
    for r in archived.itertuples():
        for k in ("crps", "crps_grid", "coverage", "width", "winkler", "mean_bias", "brier"):
            published = figures.one(results, "pqi_raw_"+k, model=r.model, stratum="archived_or_control")
            assert published.value == getattr(r, k) and published.n == r.n
    for model in ("gaussian", "student_t"):
        delta = figures.one(results, "pqi_raw_crps", model=model, reference="independent")
        assert delta.n > 0 and (delta.ci_low < 0 < delta.ci_high if model == "gaussian" else delta.ci_low > 0)


def test_all_exact_cost_certificates(results):
    cfg = load_config()
    archive = pd.read_csv(C/"matched_baseline_duel.csv").set_index(["gap_mode", "budget_yuan", "strategy"])
    certs = pd.read_csv(OUT/"strict_equal_spend_certificates.csv")
    opts = eligible(pd.read_parquet(OPTIONS), cfg)
    assert len(certs) == 3*len(cfg["gap_modes"])*len(cfg["budget_grid_yuan"])
    bills = figures.select(results, "total_cost_yuan", stratum="strict_equal_spend")
    assert len(bills) == len(certs) and bills.delta.abs().le(1e-6).all()
    assert not certs.duplicated(["gap_mode", "budget_yuan", "reference"]).any()
    for mode, group in certs.groupby("gap_mode"):
        o = opts if cfg["gap_modes"][mode]["max_gap_bridge_m"] else opts[~opts.is_transition]
        model = SectionalMILP(o, mip_rel_gap=0)
        idx = {k: i for i, k in enumerate(model.o[KEYS].itertuples(index=False, name=None))}
        for r in group.itertuples():
            ref = archive.loc[(mode, r.budget_yuan, r.reference)]
            choices = {tuple(k) for k in json.loads(r.selected_keys)}
            assert {tuple(k) for k in json.loads(ref.priority_keys)} <= choices
            plan = model._plan(sorted(idx[k] for k in choices), r.reference_spend_yuan, ref.route_cap_yuan, r.mip_gap)
            np.testing.assert_allclose([plan.spend, r.actual_spend_yuan, model.value(plan), r.reference_score],
                [ref.total_cost_yuan, ref.total_cost_yuan, r.score, ref.net_benefit_m2], rtol=0, atol=1e-6)
            assert r.mip_gap <= 1e-8 and r.score+1e-6 >= r.reference_score
    best = certs[certs.best_greedy]
    delta = best.score-best.reference_score
    eps = STATS["signal_tolerance"]
    assert len(best) == len(cfg["gap_modes"])*len(cfg["budget_grid_yuan"])
    assert (delta > eps).sum() == figures.one(results, "wins", stratum="strict_best").value
    assert (delta.abs() <= eps).sum() == figures.one(results, "ties", stratum="strict_best").value
    assert (delta < -eps).sum() == figures.one(results, "losses", stratum="strict_best").value == 0


def test_equity_anomaly_and_ranks(results):
    for _, d in figures.select(results, "route_share").groupby(["gap_mode", "model", "budget_yuan"]):
        np.testing.assert_allclose([d.value.sum(), d.reference_value.sum()], 1, atol=1e-12)
    assert figures.select(results, "route_gini").value.between(0, 1).all()
    assert figures.one(results, "pending_blocks").value < figures.one(results, "anomaly_blocks").value
    assert len(figures.select(results, "kendall_tau_b")) == 3
    assert figures.select(results, "kendall_tau_b").value.abs().le(1).all()
    assert figures.one(results, "safety_coverage", stratum="feasible_skid_windows").value == 1
    assert figures.one(results, "safety_coverage", stratum="all_signals").value < 1


def test_real_expert_inputs_completely_blank_and_paired():
    checks = blind_pack.verify_blank(MASTER, BLIND)
    for track in ("track_a", "track_b"):
        cfg = BLIND[track]
        path = MASTER/(cfg["stem"]+".xlsx")
        with ZipFile(path) as z:
            assert len({entry.date_time for entry in z.infolist()}) == 1
        tables = blind_pack.read_tables(path)
        header, *rows = tables[0][1]
        inputs = blind_pack.input_names(BLIND, track)
        assert all(r[header.index(field)] is None for r in rows for field in inputs)
        with path.with_suffix(".csv").open(encoding="utf-8-sig", newline="") as stream:
            data = list(csv.DictReader(stream))
        assert all(r[k] == "" for r in data for k in inputs)
        assert not any(token in str(tables) for token in [*cfg["systems"], "sealed_key", "seed_hex"])
        assert checks[track]["rows"] == len(rows) == len(data)
        if track == "track_a":
            cells = Counter((r["评审任务"], r["资料模式"], r["结构假设"]) for r in data)
            assert len(cells) == 12 and set(cells.values()) == {10}
            assert all("RQI" not in r["已知资料"] for r in data if r["资料模式"] == "pci_fallback")
        else:
            grid = Counter((r["路线"], float(r["全网预算万元"])) for r in data)
            assert len(grid) == 14 and set(grid.values()) == {2}


def test_rebuild_never_replaces_existing_form(tmp_path):
    path = tmp_path/"do_not_overwrite.xlsx"
    path.write_bytes(b"synthetic return")
    with pytest.raises(FileExistsError):
        blind_pack.build(tmp_path, CFG)
    assert path.read_bytes() == b"synthetic return"


def test_phase_e_publish_excludes_frozen_expert_pack(tmp_path):
    frozen = integrity.frozen_pack()
    baseline = json.loads((ROOT/"archive/pre_remediation_20261215/thesis_evaluation_v3/manifest.json").read_text())
    expected = {p: h for p, h in baseline["outputs_sha256"].items() if p.startswith("blind_pack/")}
    assert frozen["files_sha256"] == expected and not expected.keys() & integrity.inventory(OUT).keys()
    (tmp_path/"blind_pack").mkdir()
    with pytest.raises(ValueError, match="must not contain a blind pack"):
        integrity.publish(tmp_path)
    assert integrity.frozen_pack() == frozen


def test_figure_rebuild_strict_and_byte_identical(results, tmp_path):
    audit = figures.render(results, tmp_path, STATS)
    assert audit == json.loads((OUT/"figure_audit.json").read_text())
    assert audit["missing_glyph_warnings"] == 0 and audit["text_contrast_min"] >= 4.5
    for stem in figures.STEMS:
        for ext in (".png", ".svg"):
            assert sha256(tmp_path/(stem+ext)) == sha256(OUT/"figures"/(stem+ext))
        with Image.open(tmp_path/(stem+".png")) as image:
            np.testing.assert_allclose(image.info["dpi"], 300, atol=.01)
        svg = (tmp_path/(stem+".svg")).read_text()
        assert "<dc:date>" not in svg and "<image" not in svg


def test_published_portable_release():
    doc = json.loads((OUT/"generalizability_master_audit.json").read_text())
    spec = CFG["synthetic"]
    assert doc["passed"] and doc["temporary_release_removed"] and not doc["independent_engineering_validation"]
    assert doc["grades"] == sorted({r["grade"] for r in spec["routes"]})
    assert doc["phase_a"]["pairs"] == doc["units"]*len(spec["treatments"])
    assert doc["phase_b"]["unseen_modes"] == doc["units"] == doc["phase_d"]["calls"]["unit"]
    assert doc["phase_b"]["target_training_rows"] == 0 and doc["phase_c"]["transition_units_across_plans"] > 0
    assert doc["phase_c"]["ordinary_works_on_structures"] == 0 and doc["phase_c"]["pocket_sections"] > 0
    assert doc["phase_d"]["ledger_routes"] == doc["routes"]
    assert doc["phase_d"]["ledger_treatments"] == doc["treatments"]
    assert doc["phase_d"]["evidence_pairs_checked"] == doc["phase_a"]["pairs"]
    assert not doc["phase_d"]["before_after_drift"]


def test_renamed_e2e_without_operational_inputs(monkeypatch):
    spec = protocol()["synthetic"]
    spec["routes"].pop()
    spec["lanes"]["UP"].pop()
    spec["origin"] += 2
    spec["lengths_m"][-1] += 25
    spec["budgets_yuan"][0] += 7000
    for i, route in enumerate(spec["routes"]):
        route["id"] = f"FOREST-{i+12}"
    for cat in ("packages", "treatments"):
        spec[cat] = {f"F-{cat}-{i}": value for i, value in enumerate(spec[cat].values())}
    forbidden = [ROOT/p for p in ["data/raw", "data/prediction_v2", "data/prediction_v3_1",
        "databases", "data/operational_inputs/h1", "data/operational_inputs/h2",
        "data/operational_inputs/pcst_candidate_pools.json.gz", "archive"]]+[A, B, C]
    for obj, name in [(Path, "open"), (pd, "read_csv"), (pd, "read_parquet")]:
        original = getattr(obj, name)

        def guard(p, *args, original=original, **kw):
            if isinstance(p, (str, Path)):
                assert not any(Path(p).resolve().is_relative_to(base) for base in forbidden), p
            return original(p, *args, **kw)

        monkeypatch.setattr(obj, name, guard)
    result = generalizability_e2e.audit(spec)
    assert result["phase_d"]["calls"]["ledger_download"] == 6
    assert result["phase_d"]["ledger_routes"] == sorted(r["id"] for r in spec["routes"])
    assert result["units"] == len(spec["routes"])*sum(map(len, spec["lanes"].values()))*len(spec["lengths_m"])
    assert result["phase_b"]["forecast_origin"] == spec["origin"]


def test_seal_chain_and_phase_e_manifest():
    result = integrity.verify()
    assert result["drift"] == [] and len(result["f0"]) == 9 and sum(result["f0"].values()) == 830
    assert len(result["upstream"]) == 4 and result["unexposed"] > 0
    manifest = json.loads((OUT/"manifest.json").read_text())
    assert manifest["byte_reproducibility"]["independent_builds"] == 2
    assert manifest["external_calls"] == manifest["llm_calls"] == 0


def test_original_and_active_versions_are_checked_separately(monkeypatch):
    from pavement_knowledge.core import manifests

    name = "configs/knowledge_v4_1/knowledge_v4_1.yaml"
    current, original = ROOT/name, release_path(ROOT, name)
    assert original == ROOT/"archive/pre_slim"/name
    assert sha256(original) != sha256(current)
    assert manifests.relocated(ROOT, "app/index.html") == ROOT/"archive/legacy_app/index.html"
    with pytest.raises(ValueError):
        manifests.relocated(ROOT, "../app/index.html")
    monkeypatch.setattr(manifests, "sha256", lambda path: "corrupt" if path == current else sha256(path))
    with pytest.raises(RuntimeError, match="knowledge_v4_1.yaml"):
        manifests.verify_mainline(ROOT)
