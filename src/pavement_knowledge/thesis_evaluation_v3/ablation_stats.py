"""Paired estimands, grouped resampling, K1–K3 and traceable long-form export."""
import csv
from itertools import combinations
import json

import numpy as np
import pandas as pd

from pavement_knowledge.knowledge_v4_1 import load_config
from pavement_knowledge.prediction_v3_1.integrity import write_json
from . import A, K4, ROOT, relative, unique_index


class Suite:
    """Every row in both exports describes the same signed contrast, model minus reference."""

    def __init__(self, settings):
        self.cfg = settings
        self.rows = []

    def add(self, exp, metric, stratum, model, value, sources, note, *, reference=None, before=None,
            n=None, unit=None, budget=None, mode=None, inference=None):
        if not note or not sources or any(not p.is_file() for p in sources):
            raise ValueError(f"Missing provenance for {exp}/{metric}")
        if (reference is None) != (before is None) or not np.isfinite(value):
            raise ValueError("Invalid estimand or unpaired reference")
        row = dict(experiment="Exp-"+exp, metric=metric, stratum=stratum, gap_mode=mode, budget_yuan=budget,
                   reference=reference, model=model, reference_value=before, value=value,
                   delta=None if before is None else float(value)-float(before), unit=unit, n=n,
                   blocks=None, test="descriptive", resamples=None, seed=None, ci_low=None,
                   ci_high=None, paired_p_value=None, method_note=note,
                   source_artifact=" | ".join(relative(p) for p in dict.fromkeys(sources)))
        if inference:
            row.update(inference)
        self.rows.append(row)

    def export(self, out):
        with (out/"ablation_master_summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(self.rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(self.rows)
        write_json(out/"statistical_tests.json", dict(
            sign="model - reference", confidence_level=0.95, scope="exploratory_post_unsealing",
            multiplicity="unadjusted; budget nodes and forecasts are not independent trials",
            permutation="Two-sided within-question D/E sign exchange, including tied questions. Plus-one correction.",
            route_sensitivity="Equal-weight route MAE sign exchange. Full enumeration includes the observed pattern. "
                              "Overlapping donor folds limit inference across networks.",
            spatial_bootstrap="Paired route × floor(start_m/1000) cluster resampling with replacement. "
                              "Row-weighted means, percentile CI. Two-sided centered-null p with plus-one correction. "
                              "Recompute ECE within each draw. Counts use the original exposure n × resampled rate.",
            tests=self.rows))


def permutation(differences, cfg):
    """Random sign exchange of entire questions, never of individual anchors within them."""
    d = np.asarray(differences, dtype=float)
    if d.ndim != 1 or not len(d) or not np.isfinite(d).all():
        raise ValueError("Need one finite paired difference per scoring question")
    b, seed = cfg["permutations"], cfg["seed"]
    signs = 2*np.random.default_rng(seed).integers(0, 2, size=(b, len(d)))-1
    p = (1+np.count_nonzero(np.abs(signs @ d) >= abs(d.sum())))/(b+1)
    return dict(test="paired_permutation", resamples=b, seed=seed, paired_p_value=p)


class BlockSample:
    """Block sufficient statistics share the same multinomial draws for both competitors."""

    def __init__(self, blocks, cfg):
        self.ids, labels = pd.factorize(pd.Index(blocks), sort=True)
        self.k = len(labels)
        if self.k < 2 or (self.ids < 0).any():
            raise ValueError("Need at least two nonmissing spatial blocks for inference")
        self.b, self.seed = cfg["bootstrap"], cfg["seed"]
        self.weights = np.random.default_rng(self.seed).multinomial(
            self.k, np.full(self.k, 1/self.k), size=self.b).astype(float)
        self.den = self.weights @ np.bincount(self.ids)

    def means(self, values):
        x = np.asarray(values, float)
        if x.shape != self.ids.shape or not np.isfinite(x).all():
            raise ValueError("Unpaired rows or missing score")
        return (self.weights @ np.bincount(self.ids, weights=x))/self.den

    def ece(self, y, p, bins):
        """Sum |Σ(p-y)| across bins after recombining resampled blocks."""
        if np.any((p < 0) | (p > 1)) or not np.isfinite(p+y).all():
            raise ValueError("Invalid probabilities")
        index = self.ids*bins + np.minimum((p*bins).astype(int), bins-1)
        hist = np.bincount(index, weights=p-y, minlength=self.k*bins).reshape(self.k, bins)
        return np.abs(hist.sum(0)).sum()/len(y), np.abs(self.weights @ hist).sum(1)/self.den

    def interval(self, delta, draws, *, test=True):
        lo, hi = np.quantile(draws, [.025, .975])
        p = (1+np.count_nonzero(abs(draws-delta) >= abs(delta)))/(self.b+1) if test else None
        return dict(blocks=self.k, test="paired_cluster_bootstrap_1km" if test else "cluster_CI_1km",
                    resamples=self.b, seed=self.seed, ci_low=lo, ci_high=hi, paired_p_value=p)

    def paired(self, old, new, *, count=False):
        diff = np.asarray(new, float)-np.asarray(old, float)
        scale = len(diff) if count else 1
        return self.interval(diff.mean()*scale, self.means(diff)*scale)


def screening(suite):
    paths = [K4/"evidential_unit_matrix.csv", A/"evidential_unit_matrix_v4_1.parquet"]
    keys = ["segment_id", "treatment_id"]
    cols = keys+["source_record_id", "candidate", "region", "l2_verified", "pssi"]
    old = pd.read_csv(paths[0], usecols=cols)
    new = pd.read_parquet(paths[1], columns=cols+["l2_missing", "Bel_hard"])
    missing = new.l2_missing.ne("[]")
    if (new.l2_verified[missing].any() or new.Bel_hard[missing].gt(.65+1e-12).any()):
        raise ValueError("Unresolved project checks lost their L2 mass")
    triage = A/"network_triage_queues_v4_1.csv"
    queue = unique_index(pd.read_csv(triage), "segment_id")
    states = {"preventive_candidate", "rehab_review_queue", "fallback_low_pci_inspection_queue", "routine_monitoring"}
    candidates = set(new.loc[new.candidate, "segment_id"])
    if (set(queue.index) != set(new.segment_id) or set(queue.maintenance_triage) != states
            or set(queue.index[queue.candidate]) != candidates
            or not queue.candidate.equals(queue.maintenance_triage.eq("preventive_candidate"))):
        raise ValueError("Incomplete or conflicting operational triage")
    for name, group in queue.groupby("maintenance_triage"):
        suite.add("K1", "triage_units", name, "v4_1", len(group), [paths[1], triage],
                  "运营名册每个单元归入且仅归入一组，修复复核与单指标补检不计入预防性候选。", n=len(queue), unit="units")
    rehab = queue[queue.maintenance_triage.eq("rehab_review_queue") & queue.input_mode.eq("full_5")]
    if not rehab.rehab_screening.map(lambda x: len(json.loads(x)) == 4).all():
        raise ValueError("Incomplete rehabilitation rule review")
    suite.add("K1", "rehab_screened", "full_5", "v4_1", len(rehab), [triage],
              "五项齐全的修复复核单元逐条运行四条已审核规则，仅作初筛。", n=int(queue.maintenance_triage.eq("rehab_review_queue").sum()))
    suite.add("K1", "max_Bel_hard", "unresolved_l2", "v4_1", new.Bel_hard[missing].max(), [paths[1]],
              "全路网缺 L2 核心字段的单元与工法对保留至少 0.35 待核质量。", n=int(missing.sum()))
    old, new = (d[d.candidate].copy() for d in (old, new))
    matched = old.merge(new, on=keys+["source_record_id"], suffixes=("_old", ""), validate="1:1")
    if len(matched) != len(old) or not matched.pssi.fillna(-1).equals(matched.pssi_old.fillna(-1)):
        raise ValueError("Candidate, method, or strength observation drift")
    neg = matched[matched.region_old.eq("NEG")]
    note = "严格候选按单元、工法及来源一对一匹配。分母为旧版 NEG。状态恢复尚需项目核验。"
    for region in ["BND_ADVISORY", "POS_PRETREAT", "NEG"]:
        suite.add("K1", "old_NEG_to_"+region, "common_methods", "v4_1", int(neg.region.eq(region).sum()),
                  paths, note, n=len(neg), unit="pairs")
    recovered = int(neg.region.ne("NEG").sum())
    suite.add("K1", "recovered_NEG", "common_methods", "v4_1", recovered, paths, note, n=len(neg), unit="pairs")
    suite.add("K1", "recovery_rate", "common_methods", "v4_1", recovered/len(neg), paths, note, n=len(neg))
    hir = matched[matched.treatment_id.eq(suite.cfg["hir"])]
    for stratum, rows in [("HIR_all", hir), ("HIR_missing_pssi", hir[hir.pssi.isna()])]:
        suite.add("K1", "l2_verified", stratum, "v4_1", int(rows.l2_verified.sum()), paths,
                  "同一批就地热再生候选，核查缺 PSSI 与其他核心操作数时的核验标志。", n=len(rows),
                  reference="v4", before=int(rows.l2_verified_old.sum()), unit="pairs")
    for level in ("l1", "l2"):
        counts = []
        for d in (old, new):
            positive = d.l2_verified if level == "l2" else ~d.region.isin(["NEG", "BND", "BND_L1_MISSING"])
            counts.append(int(positive.groupby(d.segment_id).sum().ge(2).sum()))
        suite.add("K1", "dual_"+level, "native_catalog", "v4_1", counts[1], paths,
                  "各自完整目录中每单元至少两个不同工法。目录规模不同，L1 包含附条件存活项。",
                  reference="v4", before=counts[0], n=new.segment_id.nunique(), unit="units")


def frontier(suite):
    source = A/"combinatorial_voi_frontier.csv"
    table = pd.read_csv(source)
    table["delta_U_per_10000"] = table.delta_U_hard*10000/table.spent_yuan
    for budget, g in table.groupby("budget_yuan"):
        by = unique_index(g, "method")
        if by.spent_yuan.gt(budget).any():
            raise ValueError("VoI ceiling exceeded")
        for metric in ["spent_yuan", "mobilisations", "tested_units", "delta_U_hard", "delta_U_per_10000",
                       "expected_dual_unlocks", "optimistic_dual_unlocks", "objective"]:
            for ref in ("cost_aware_greedy", "single_field_greedy"):
                suite.add("K2", metric, "package_frontier", "milp", by.at["milp", metric], [source],
                          "同进场与单元价格。成本贪心每步以边际目标增量除以含首次进场的增量费用。"
                          "综合目标为期望 ΔU 与新增双 L2 期望数之和，通过率和报价均为情景输入。",
                          budget=budget, reference=ref, before=by.at[ref, metric])


def pcst(suite):
    spec = load_config()["pcst"]
    path = A/"pcst_graph_ablation_v4_1.csv"
    data = pd.read_csv(path)
    ref = pd.read_csv(ROOT/spec["regression_reference"])
    ref = ref[(ref.cohort == "regression") & (ref.design == "fixed_budget") & (ref.method == "E")]
    gold = {r.query_id: len(json.loads(r.required_groups)) for r in ref.itertuples()}
    for split, key in [("regression", "regression_questions"), ("knowledge_v4_unexposed", "questions")]:
        files = [path, ROOT/spec[key]]
        questions = [json.loads(line) for line in files[1].read_text().splitlines()]
        if split == "regression":
            files.append(ROOT/spec["regression_reference"])
            required = {q["id"]: gold[q["id"]] for q in questions}
        else:
            required = {q["query_id"]: sum(len(q.get(f, [])) for f in (
                "required_groups", "engineering_source_ids", "required_rule_ids")) for q in questions}
        groups = {}
        for version, g in data[data.split.eq(split)].groupby("version"):
            g = unique_index(g, "query_id").sort_index()
            if (g.required_count.to_dict() != required or (g.used_chars > spec["char_budget"]).any()
                    or not g.delta_vs_E.eq(g.D_hits-g.E_hits).all()):
                raise ValueError("Unbound question, budget or D/E mismatch")
            g = g[g.required_count.gt(0)]
            groups[version] = g
            note = (f"{len(questions)} 题，{len(g)} 题计分，{int(g.required_count.sum())} 个必需组。"
                    "零必需组控制题不计。密度用总锚点或总命中除以总字符千数。")
            params = dict(n=len(g))
            for metric, value in dict(questions_in_file=len(questions), zero_target_controls=len(questions)-len(g),
                    required_groups=g.required_count.sum(), D_hits=g.D_hits.sum(),
                    E_hits=g.E_hits.sum(), D_recall=g.D_hits.sum()/g.required_count.sum(),
                    lost_groups=g.lost_vs_E.map(lambda x: len(json.loads(x))).sum(),
                    anchors_per_1k=1000*g.anchors.sum()/g.used_chars.sum(),
                    required_per_1k=1000*g.D_hits.sum()/g.used_chars.sum()).items():
                suite.add("K3", metric, split, version, value, files, note, **params)
            suite.add("K3", "D_minus_E", split, version, g.delta_vs_E.sum(), files,
                      note+" 同题整组翻转 D−E 符号，双侧检验。PCST 的非挤出由约束保证。", **params,
                      unit="groups", inference=permutation(g.delta_vs_E, suite.cfg))
        for a, b in combinations(sorted(groups), 2):
            if not groups[a].E_hits.equals(groups[b].E_hits):
                raise ValueError("Different direct-retrieval baselines")
            left, right = (groups[k].delta_vs_E for k in (a, b))
            suite.add("K3", "change_D_minus_E", split, b, right.sum(), files,
                      "同一题跨版本的 (D−E) 差做双侧配对符号置换。描述证据交付，不评价对话。",
                      n=len(left), reference=a, before=left.sum(), unit="groups",
                      inference=permutation(right-left, suite.cfg))


def evaluate(out, cfg):
    from .prediction_stats import predictions
    from .decision_stats import decisions

    suite = Suite(cfg)
    screening(suite)
    frontier(suite)
    pcst(suite)
    predictions(suite)
    decisions(suite, out)
    suite.export(out)
    return pd.DataFrame(suite.rows)
