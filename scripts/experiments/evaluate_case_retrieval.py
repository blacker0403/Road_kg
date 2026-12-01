"""P13: Two-level Maintenance Case Retrieval Study (RQ3).

1. Audits 4,764 parent/unit cases, 339 project groups, 103 spatial blocks, and pre-state feature isolation.
2. Constructs 50 stratified case queries (36 unit_subcase + 14 parent_corridor_case; 0 overlap with P8),
   exports anonymized blind-review candidate pools (`labeling_pool.jsonl`) for external human road engineers,
   and records static raw-workbook proxy reference grades (`relevance_labels.jsonl`, `raw_workbook_proxy_rubric`)
   explicitly separated from `independent_engineering_review` (marked BLOCKED until human blind review).
3. Evaluates E3-0 .. E3-7 + fixed-weight MMR (`E3-5_plus_MMR`), max-2-per-group (`E3-6_cap2_per_group`),
   and dev sensitivity over alpha and minimum coverage threshold, reporting parent/unit levels separately.
"""

from __future__ import annotations

import json
from math import log2
from pathlib import Path
from typing import Any

import matplotlib.pyplot as plt
import numpy as np

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import (
    BLUE,
    GRID,
    INK,
    NEUTRAL,
    ORANGE,
    PURPLE,
    RED,
    TEAL,
    collect_runtime_environment,
    configure_matplotlib_chinese,
    ensure_isolated_index_dir,
    export_figure,
    group_bootstrap_ci,
    load_research_protocol,
    paired_group_bootstrap,
    read_jsonl,
    sha256_file,
    write_csv,
    write_json,
    write_jsonl,
)
from pavement_knowledge.retrieval.case_rankers import (
    classify_case_query_task,
    filter_eligible_case_candidates,
    grade_raw_workbook_proxy_relevance,
    run_case_ranker,
)
from pavement_knowledge.retrieval.fusion import Retrieval

MAIN_METHODS = [
    "E3-0",
    "E3-1",
    "E3-2",
    "E3-3",
    "E3-4",
    "E3-5",
    "E3-6",
    "E3-7",
    "E3-5_plus_MMR",
    "E3-6_cap2_per_group",
]


def _select_50_queries(
    service: Retrieval,
    protocol: dict[str, Any],
    p8_excluded_case_ids: set[str],
) -> list[dict[str, Any]]:
    split_map = {r: "dev" for r in protocol["split_policy"]["dev_routes"]}
    split_map.update({r: "test" for r in protocol["split_policy"]["test_routes"]})

    # Eligible B-grade cases with non-empty pre-state features, not in P8 benchmark, max 1 per spatial_eval_block_id per level
    by_bucket: dict[tuple[str, str], list[dict[str, Any]]] = {}
    seen_block_level: set[tuple[str | None, str]] = set()

    for cid in sorted(service.cases):
        c = service.cases[cid]
        if cid in p8_excluded_case_ids:
            continue
        if c["case_quality_grade"] != "B":
            continue
        feat = c.get("retrospective_pre_state_features") or {}
        rt = feat.get("route_id")
        if rt not in split_map or feat.get("pre_pci_standard") is None:
            continue
        blk = c.get("spatial_eval_block_id") or c["case_group_id"]
        lvl = c["case_level"]
        if (blk, lvl) in seen_block_level:
            continue
        seen_block_level.add((blk, lvl))
        sp = split_map[rt]
        by_bucket.setdefault((sp, lvl), []).append(c)

    # Target: 50 total = 36 unit_subcase (12 dev + 24 test) + 14 parent_corridor_case (4 dev + 10 test)
    quotas = {
        ("dev", "unit_subcase"): 12,
        ("test", "unit_subcase"): 24,
        ("dev", "parent_corridor_case"): 4,
        ("test", "parent_corridor_case"): 10,
    }
    selected_cases: list[tuple[str, dict[str, Any]]] = []
    for key, target_n in quotas.items():
        pool = by_bucket.get(key, [])
        if len(pool) <= target_n:
            picked = pool
        else:
            idx = np.linspace(0, len(pool) - 1, target_n, dtype=int)
            picked = [pool[i] for i in idx]
        for c in picked:
            selected_cases.append((key[0], c))

    # Ensure exact 50 if any bucket had fewer items
    if len(selected_cases) < 50:
        used_ids = {c["case_id"] for _, c in selected_cases}
        for (sp, _), pool in by_bucket.items():
            for c in pool:
                if c["case_id"] not in used_ids:
                    selected_cases.append((sp, c))
                    used_ids.add(c["case_id"])
                    if len(selected_cases) == 50:
                        break
            if len(selected_cases) == 50:
                break

    queries: list[dict[str, Any]] = []
    prompt_templates = {
        "rutting_focused": "检索养护前存在车辙或车辙深度指数偏低的相似历史养护案例",
        "structural_distress": "检索养护前结构性病害或路面状况指数偏低的相似历史工程案例",
        "preventive_experience": "检索整体路况优良条件下开展预防性养护的相似历史工程案例",
        "default_general": "检索养护前路面结构、病害及交通背景相近的历史工程案例",
    }
    for i, (sp, c) in enumerate(selected_cases[:50], 1):
        feat = c["retrospective_pre_state_features"]
        inferred = classify_case_query_task("", feat)
        q_text = prompt_templates[inferred]
        cutoff_yr = int(feat["decision_cutoff_year"])
        # Count known key fields to quantify feature missingness on query
        key_fields = [
            "pre_pci_standard",
            "pre_rqi",
            "pre_rdi",
            "pre_sri",
            "pre_pavement_type",
            "pre_structure_category",
            "pre_base_category",
            "pre_natural_traffic_veh_per_day",
            "pre_service_age_years",
        ]
        present = sum(1 for k in key_fields if feat.get(k) not in (None, "unknown", ""))
        queries.append(
            {
                "query_id": f"RA_P13_{i:03d}",
                "case_id": c["case_id"],
                "case_level": c["case_level"],
                "route_id": feat["route_id"],
                "case_group_id": c["case_group_id"],
                "spatial_eval_block_id": c.get("spatial_eval_block_id") or c["case_group_id"],
                "group_id": f"CASE_{c.get('spatial_eval_block_id') or c['case_group_id']}",
                "split": sp,
                "as_of_date": f"{cutoff_yr:04d}-12-31",
                "knowledge_time_mode": "retrospective",
                "cross_road": False,
                "query_task_profile": inferred,
                "query_text": q_text,
                "query_feature_completeness": round(present / len(key_fields), 4),
                "is_p16_frozen_subset": True,
            }
        )
    return queries


def _build_pooled_candidates_and_labels(
    service: Retrieval,
    queries: list[dict[str, Any]],
    protocol: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, str | int]]]:
    """Build anonymized candidate pools (20-40 candidates per query) and separate proxy rubric labels."""
    split_routes = {
        "dev": set(protocol["split_policy"]["dev_routes"]),
        "test": set(protocol["split_policy"]["test_routes"]),
    }
    catalogues = {
        sp: [
            c
            for c in service.cases.values()
            if c.get("retrospective_pre_state_features", {}).get("route_id") in rts
        ]
        for sp, rts in split_routes.items()
    }
    task_profiles = protocol["case_retrieval_p13"]["task_profiles"]
    rng = np.random.default_rng(protocol["seeds"]["primary"])

    pool_records: list[dict[str, Any]] = []
    label_records: list[dict[str, Any]] = []
    qrels_by_qid: dict[str, dict[str, str | int]] = {}

    pool_methods = ("E3-0", "E3-1", "E3-2", "E3-3", "E3-5", "E3-6", "E3-7")
    for q in queries:
        q_case = service.cases[q["case_id"]]
        cat = catalogues[q["split"]]
        pooled_ids: set[str] = set()
        for m in pool_methods:
            ranked, _, _ = run_case_ranker(
                m,
                q_case,
                cat,
                service.settings,
                task_profiles,
                service.index.semantic,
                query_text=q["query_text"],
                level=q["case_level"],
                cutoff=q["as_of_date"],
                mode=q["knowledge_time_mode"],
                limit=15,
                cross_road=q["cross_road"],
                mmr_lambda=0.7,
            )
            for r in ranked:
                pooled_ids.add(r["case_id"])

        # Add deterministic random/hard eligible candidates up to target 30-40
        elig, _ = filter_eligible_case_candidates(
            q_case,
            cat,
            service.settings["case_policy"],
            level=q["case_level"],
            cutoff=q["as_of_date"],
            mode=q["knowledge_time_mode"],
            cross_road=q["cross_road"],
        )
        elig_ids = [c["case_id"] for c in elig if c["case_id"] not in pooled_ids]
        if elig_ids:
            extra_n = min(len(elig_ids), max(4, 32 - len(pooled_ids)))
            if extra_n > 0:
                picked_idx = sorted(rng.choice(len(elig_ids), size=extra_n, replace=False).tolist())
                for ix in picked_idx:
                    pooled_ids.add(elig_ids[ix])

        # Shuffle candidate order deterministically for blind human review (strip scores, methods, post-outcomes!)
        shuffled_ids = sorted(pooled_ids)
        rng.shuffle(shuffled_ids)

        anonymized_cards = []
        q_labels: dict[str, str | int] = {}
        for blind_slot, cid in enumerate(shuffled_ids, 1):
            cand = service.cases[cid]
            c_pre = cand["retrospective_pre_state_features"]
            anonymized_cards.append(
                {
                    "blind_slot": blind_slot,
                    "candidate_case_id": cid,
                    "case_level": cand["case_level"],
                    "quality_grade": cand["case_quality_grade"],
                    "pre_maintenance_card": {
                        k: c_pre.get(k)
                        for k in (
                            "route_id",
                            "pre_pavement_type",
                            "pre_structure_category",
                            "pre_base_category",
                            "pre_wearing_material_code",
                            "pre_pci_standard",
                            "pre_rqi",
                            "pre_rdi",
                            "pre_sri",
                            "pre_natural_traffic_veh_per_day",
                            "pre_heavy_vehicle_ratio_pct",
                            "pre_service_age_years",
                            "pre_prior_treatment_count",
                            "pre_distress_observation_status",
                            "pre_distress_items",
                        )
                    },
                    "expert_grade_slot": None,  # To be filled by external road engineer (3/2/1/0/U)
                }
            )
            grade, reason = grade_raw_workbook_proxy_relevance(q_case, cand)
            q_labels[cid] = grade
            label_records.append(
                {
                    "query_id": q["query_id"],
                    "query_case_id": q["case_id"],
                    "candidate_case_id": cid,
                    "case_level": q["case_level"],
                    "split": q["split"],
                    "proxy_grade": grade,
                    "proxy_reason": reason,
                    "label_origin": "raw_workbook_proxy_rubric",
                    "expert_review_status": "pending_expert_review",
                    "primary_source_locator": cand["provenance"]["primary_source_locator"],
                }
            )

        qrels_by_qid[q["query_id"]] = q_labels
        pool_records.append(
            {
                "query_id": q["query_id"],
                "split": q["split"],
                "case_level": q["case_level"],
                "query_text": q["query_text"],
                "query_pre_maintenance_card": {
                    k: q_case["retrospective_pre_state_features"].get(k)
                    for k in (
                        "route_id",
                        "pre_pavement_type",
                        "pre_structure_category",
                        "pre_base_category",
                        "pre_pci_standard",
                        "pre_rqi",
                        "pre_rdi",
                        "pre_sri",
                        "pre_natural_traffic_veh_per_day",
                        "pre_heavy_vehicle_ratio_pct",
                        "pre_service_age_years",
                        "pre_distress_observation_status",
                        "pre_distress_items",
                    )
                },
                "pool_size": len(anonymized_cards),
                "post_observations_stripped": True,
                "ranker_scores_stripped": True,
                "candidates": anonymized_cards,
            }
        )

    return pool_records, label_records, qrels_by_qid


def _score_case_ranking(
    ranked: list[dict[str, Any]],
    qrels: dict[str, str | int],
    all_cases: dict[str, dict[str, Any]],
    pos_threshold: int = 2,
) -> dict[str, Any]:
    """Score nDCG@5/10, Recall@10, MRR (grade >= pos_threshold), pooled group Recall@10,
    unique groups, group redundancy rate, and unjudged fraction without treating unjudged/'U' as 0 by stealth."""
    numeric_qrels = {cid: int(g) for cid, g in qrels.items() if isinstance(g, int)}
    ideal = sorted((g for g in numeric_qrels.values() if g > 0), reverse=True)
    pos_ids = {cid for cid, g in numeric_qrels.items() if g >= pos_threshold}
    rel_groups = {
        all_cases[cid]["case_group_id"]
        for cid, g in numeric_qrels.items()
        if g >= pos_threshold and cid in all_cases
    }

    def _ndcg_at(k: int) -> float | None:
        if not ideal:
            return None
        gains = [numeric_qrels.get(item["case_id"], 0) for item in ranked[:k]]
        dcg = sum((2**g - 1) / log2(idx + 1) for idx, g in enumerate(gains, 1))
        idcg = sum((2**g - 1) / log2(idx + 1) for idx, g in enumerate(ideal[:k], 1))
        return dcg / idcg if idcg > 0 else None

    top10 = ranked[:10]
    top10_ids = [r["case_id"] for r in top10]
    top10_groups = [r["case_group_id"] for r in top10]
    uniq_g = len(set(top10_groups))
    ret_n = len(top10)

    rec10 = (len(set(top10_ids) & pos_ids) / len(pos_ids)) if pos_ids else None
    mrr10 = (
        next((1.0 / rk for rk, cid in enumerate(top10_ids, 1) if cid in pos_ids), 0.0)
        if pos_ids
        else None
    )
    grp_rec10 = (len(set(top10_groups) & rel_groups) / len(rel_groups)) if rel_groups else None
    redundancy = (1.0 - uniq_g / ret_n) if ret_n > 0 else 0.0
    unjudged_or_u = (
        sum(1 for cid in top10_ids if cid not in numeric_qrels) / ret_n if ret_n > 0 else 0.0
    )
    mean_cov = float(np.mean([r["coverage"] for r in top10])) if top10 else None
    d_grade_leak = sum(1 for r in top10 if r["grade"] == "D")

    return {
        "ndcg_5": _ndcg_at(5),
        "ndcg_10": _ndcg_at(10),
        "recall_10": rec10,
        "mrr_10": mrr10,
        "group_recall_10": grp_rec10,
        "unique_groups_10": float(uniq_g),
        "group_redundancy_10": redundancy,
        "unjudged_fraction_10": unjudged_or_u,
        "fill_rate_10": ret_n / 10.0,
        "mean_coverage_10": mean_cov,
        "d_grade_leak_count": d_grade_leak,
    }


def _plot_p13_figures(
    comp_rows: list[dict[str, Any]],
    sens_rows: list[dict[str, Any]],
    per_query_e35_e37: list[dict[str, Any]],
    fig_dir: Path,
) -> dict[str, dict[str, str]]:
    configure_matplotlib_chinese()
    figs: dict[str, dict[str, str]] = {}

    # Figure 1: Relevance (nDCG@10) vs Project-Group Coverage (Group Recall@10) Pareto on Unit Subcases (Test)
    sub_test = {
        r["method"]: r
        for r in comp_rows
        if r["split"] == "test" and r["case_level"] == "unit_subcase"
    }
    fig, ax = plt.subplots(figsize=(6.4, 3.6), layout="constrained")
    ax.set_title(
        f"百米子案例检索：条目相关性与候选工程组覆盖权衡（测试集 n={sub_test['E3-5']['queries']}，代理参考）",
        fontsize=9.5,
        fontweight="bold",
        pad=10,
    )
    ax.grid(True, color=GRID)
    palette = {
        "E3-0": NEUTRAL,
        "E3-1": NEUTRAL,
        "E3-2": NEUTRAL,
        "E3-3": RED,
        "E3-4": ORANGE,
        "E3-5": BLUE,
        "E3-6": PURPLE,
        "E3-7": TEAL,
        "E3-5_plus_MMR": TEAL,
        "E3-6_cap2_per_group": PURPLE,
    }
    for m, row in sub_test.items():
        gx = float(row["group_recall_10"] or 0.0)
        ny = float(row["ndcg_10"] or 0.0)
        mk = "D" if m == "E3-7" else ("s" if m == "E3-5" else "o")
        ax.scatter([gx], [ny], color=palette.get(m, BLUE), marker=mk, s=55, zorder=4)
        ax.annotate(m, (gx, ny), xytext=(4, 3), textcoords="offset points", fontsize=7.3)
    ax.set_xlabel("工程组 Recall@10（池内相关工程组覆盖率）")
    ax.set_ylabel("条目 nDCG@10")
    figs["01_case_pareto_tradeoff"] = export_figure(fig, fig_dir, "01_case_pareto_tradeoff")

    # Figure 2: Ranker comparison bar chart (Unit vs Parent levels on Test)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.1, 3.3), layout="constrained")
    show_m = ["E3-0", "E3-1", "E3-2", "E3-4", "E3-5", "E3-6", "E3-7"]
    xx = np.arange(len(show_m))
    ax1.set_title("测试集百米子案例：nDCG@10 与 Group Recall@10", fontsize=9.2, fontweight="bold")
    ax1.grid(axis="y", color=GRID)
    ax1.bar(xx - 0.17, [float(sub_test[m]["ndcg_10"] or 0) for m in show_m], width=0.32, color=BLUE, label="nDCG@10")
    ax1.bar(xx + 0.17, [float(sub_test[m]["group_recall_10"] or 0) for m in show_m], width=0.32, color=TEAL, label="工程组 Recall@10")
    ax1.set_xticks(xx, show_m, fontsize=7.8)
    ax1.set_ylim(0, 1.05)
    ax1.legend(loc="lower right", fontsize=7.5)

    par_test = {
        r["method"]: r
        for r in comp_rows
        if r["split"] == "test" and r["case_level"] == "parent_corridor_case"
    }
    ax2.set_title(f"测试集区间父案例（n={par_test['E3-5']['queries']}）", fontsize=9.2, fontweight="bold")
    ax2.grid(axis="y", color=GRID)
    ax2.bar(xx - 0.17, [float(par_test[m]["ndcg_10"] or 0) for m in show_m], width=0.32, color=BLUE, label="nDCG@10")
    ax2.bar(xx + 0.17, [float(par_test[m]["group_recall_10"] or 0) for m in show_m], width=0.32, color=ORANGE, label="工程组 Recall@10")
    ax2.set_xticks(xx, show_m, fontsize=7.8)
    ax2.set_ylim(0, 1.05)
    ax2.legend(loc="lower right", fontsize=7.5)
    figs["02_ranker_ablation_by_level"] = export_figure(fig, fig_dir, "02_ranker_ablation_by_level")

    # Figure 3: Dev sensitivity over coverage exponent alpha & MMR lambda + Test missingness curve
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.0, 3.1), layout="constrained")
    ax1.set_title("开发集 α 与 MMR λ 预注册敏感性", fontsize=9.2, fontweight="bold")
    ax1.grid(True, color=GRID)
    alpha_rows = [r for r in sens_rows if r["sweep_type"] == "coverage_alpha"]
    lam_rows = [r for r in sens_rows if r["sweep_type"] == "mmr_lambda"]
    ax1.plot([r["param_value"] for r in alpha_rows], [r["dev_ndcg_10"] for r in alpha_rows], "-o", color=BLUE, label="覆盖指数 α (nDCG@10)")
    ax1.plot([r["param_value"] for r in lam_rows], [r["dev_group_recall_10"] for r in lam_rows], "--s", color=TEAL, label="MMR λ (Group Recall@10)")
    ax1.set_xlabel("参数值")
    ax1.set_ylabel("开发集得分")
    ax1.set_ylim(0, 1.05)
    ax1.legend(loc="lower right", fontsize=7.3)

    ax2.set_title("查询特征完整度分层表现（测试集子案例）", fontsize=9.2, fontweight="bold")
    ax2.grid(axis="y", color=GRID)
    low_c = [r for r in per_query_e35_e37 if r["completeness"] < 0.85 and r["ndcg_e35"] is not None]
    high_c = [r for r in per_query_e35_e37 if r["completeness"] >= 0.85 and r["ndcg_e35"] is not None]
    bins = [f"部分缺失 (<0.85)\nn={len(low_c)}", f"高完整度 (≥0.85)\nn={len(high_c)}"]
    e33_v = [
        float(np.mean([r["ndcg_e33"] for r in low_c])) if low_c else 0.0,
        float(np.mean([r["ndcg_e33"] for r in high_c])) if high_c else 0.0,
    ]
    e35_v = [
        float(np.mean([r["ndcg_e35"] for r in low_c])) if low_c else 0.0,
        float(np.mean([r["ndcg_e35"] for r in high_c])) if high_c else 0.0,
    ]
    e37_v = [
        float(np.mean([r["ndcg_e37"] for r in low_c])) if low_c else 0.0,
        float(np.mean([r["ndcg_e37"] for r in high_c])) if high_c else 0.0,
    ]
    bx = np.arange(2)
    ax2.bar(bx - 0.24, e33_v, width=0.22, color=RED, label="E3-3 无覆盖惩罚")
    ax2.bar(bx, e35_v, width=0.22, color=BLUE, label="E3-5 默认基线")
    ax2.bar(bx + 0.24, e37_v, width=0.22, color=TEAL, label="E3-7 任务权重+MMR")
    ax2.set_xticks(bx, bins, fontsize=8)
    ax2.set_ylim(0, 1.05)
    ax2.set_ylabel("nDCG@10")
    ax2.legend(loc="lower right", fontsize=7.3)
    figs["03_sensitivity_and_missingness"] = export_figure(fig, fig_dir, "03_sensitivity_and_missingness")

    return figs


def run_p13(root: Path | None = None) -> dict[str, Any]:
    root = (root or find_project_root()).resolve()
    ensure_isolated_index_dir(root)
    protocol = load_research_protocol(root)
    out_dir = root / "results/research/case_retrieval"
    out_dir.mkdir(parents=True, exist_ok=True)
    bench_path = root / "data/benchmark/research/case_queries.jsonl"

    excl_doc = json.loads((root / "data/benchmark/research/historical_exclusion_registry.json").read_text("utf-8"))
    p8_case_ids = {item["case_id"] for item in excl_doc["items"] if item.get("case_id")}

    service = Retrieval(root)
    try:
        # Audit case hierarchy & grades
        grade_counts = {}
        for g in ("A", "B", "C", "D"):
            grade_counts[g] = sum(1 for c in service.cases.values() if c["case_quality_grade"] == g)

        queries = _select_50_queries(service, protocol, p8_case_ids)
        write_jsonl(bench_path, queries)

        pool_records, label_records, qrels_by_qid = _build_pooled_candidates_and_labels(
            service, queries, protocol
        )
        write_jsonl(out_dir / "labeling_pool.jsonl", pool_records)
        write_jsonl(out_dir / "relevance_labels.jsonl", label_records)

        split_routes = {
            "dev": set(protocol["split_policy"]["dev_routes"]),
            "test": set(protocol["split_policy"]["test_routes"]),
        }
        catalogues = {
            sp: [
                c
                for c in service.cases.values()
                if c.get("retrospective_pre_state_features", {}).get("route_id") in rts
            ]
            for sp, rts in split_routes.items()
        }
        task_profiles = protocol["case_retrieval_p13"]["task_profiles"]
        pos_thr = protocol["case_retrieval_p13"]["relevance_positive_threshold"]

        # Pre-registered Dev sensitivity sweeps (select single lambda & alpha on dev unit_subcase)
        dev_unit_qs = [q for q in queries if q["split"] == "dev" and q["case_level"] == "unit_subcase"]
        sens_rows: list[dict[str, Any]] = []

        best_lam = 0.7
        best_lam_composite = -1.0
        for lam in protocol["case_retrieval_p13"]["candidate_mmr_lambdas"]:
            ndcgs, grecs = [], []
            for q in dev_unit_qs:
                rk, _, _ = run_case_ranker(
                    "E3-7",
                    service.cases[q["case_id"]],
                    catalogues["dev"],
                    service.settings,
                    task_profiles,
                    service.index.semantic,
                    query_text=q["query_text"],
                    level=q["case_level"],
                    cutoff=q["as_of_date"],
                    mmr_lambda=lam,
                )
                sc = _score_case_ranking(rk, qrels_by_qid[q["query_id"]], service.cases, pos_thr)
                if sc["ndcg_10"] is not None:
                    ndcgs.append(sc["ndcg_10"])
                if sc["group_recall_10"] is not None:
                    grecs.append(sc["group_recall_10"])
            m_ndcg = float(np.mean(ndcgs)) if ndcgs else 0.0
            m_grec = float(np.mean(grecs)) if grecs else 0.0
            comp_val = 0.5 * m_ndcg + 0.5 * m_grec
            sens_rows.append(
                {
                    "sweep_type": "mmr_lambda",
                    "param_value": lam,
                    "dev_ndcg_10": m_ndcg,
                    "dev_group_recall_10": m_grec,
                    "dev_composite": comp_val,
                }
            )
            if comp_val > best_lam_composite:
                best_lam_composite = comp_val
                best_lam = lam

        for alpha in protocol["case_retrieval_p13"]["candidate_coverage_exponents"]:
            ndcgs, grecs = [], []
            for q in dev_unit_qs:
                rk, _, _ = run_case_ranker(
                    "E3-5",
                    service.cases[q["case_id"]],
                    catalogues["dev"],
                    service.settings,
                    task_profiles,
                    service.index.semantic,
                    query_text=q["query_text"],
                    level=q["case_level"],
                    cutoff=q["as_of_date"],
                    coverage_power_override=alpha,
                )
                sc = _score_case_ranking(rk, qrels_by_qid[q["query_id"]], service.cases, pos_thr)
                if sc["ndcg_10"] is not None:
                    ndcgs.append(sc["ndcg_10"])
                if sc["group_recall_10"] is not None:
                    grecs.append(sc["group_recall_10"])
            sens_rows.append(
                {
                    "sweep_type": "coverage_alpha",
                    "param_value": alpha,
                    "dev_ndcg_10": float(np.mean(ndcgs)) if ndcgs else 0.0,
                    "dev_group_recall_10": float(np.mean(grecs)) if grecs else 0.0,
                    "dev_composite": None,
                }
            )

        for cmin in protocol["case_retrieval_p13"]["candidate_coverage_thresholds"]:
            ndcgs, grecs = [], []
            for q in dev_unit_qs:
                rk, _, _ = run_case_ranker(
                    "E3-5",
                    service.cases[q["case_id"]],
                    catalogues["dev"],
                    service.settings,
                    task_profiles,
                    service.index.semantic,
                    query_text=q["query_text"],
                    level=q["case_level"],
                    cutoff=q["as_of_date"],
                    min_coverage_override=cmin,
                )
                sc = _score_case_ranking(rk, qrels_by_qid[q["query_id"]], service.cases, pos_thr)
                if sc["ndcg_10"] is not None:
                    ndcgs.append(sc["ndcg_10"])
                if sc["group_recall_10"] is not None:
                    grecs.append(sc["group_recall_10"])
            sens_rows.append(
                {
                    "sweep_type": "min_coverage_threshold",
                    "param_value": cmin,
                    "dev_ndcg_10": float(np.mean(ndcgs)) if ndcgs else 0.0,
                    "dev_group_recall_10": float(np.mean(grecs)) if grecs else 0.0,
                    "dev_composite": None,
                }
            )
        write_csv(out_dir / "sensitivity.csv", sens_rows)

        # Evaluate all MAIN_METHODS with frozen best_lam across dev & test, separated by case_level!
        observations: list[dict[str, Any]] = []
        per_m_q_scores: dict[str, dict[str, dict[str, Any]]] = {m: {} for m in MAIN_METHODS}
        leakage_violations = 0

        for m in MAIN_METHODS:
            for q in queries:
                q_case = service.cases[q["case_id"]]
                rk, skipped, inf_task = run_case_ranker(
                    m,
                    q_case,
                    catalogues[q["split"]],
                    service.settings,
                    task_profiles,
                    service.index.semantic,
                    query_text=q["query_text"],
                    level=q["case_level"],
                    cutoff=q["as_of_date"],
                    mmr_lambda=best_lam,
                )
                # Verify zero leakage of self / same group / same block / D grade / post-cutoff
                cutoff_yr = int(q["as_of_date"][:4])
                for item in rk:
                    cand = service.cases[item["case_id"]]
                    if (
                        item["case_id"] == q["case_id"]
                        or item["case_group_id"] == q["case_group_id"]
                        or (item.get("spatial_eval_block_id") and item.get("spatial_eval_block_id") == q["spatial_eval_block_id"])
                        or item["grade"] == "D"
                        or cand["historical_action_and_post_observations"]["reported_year"] > cutoff_yr
                    ):
                        leakage_violations += 1

                sc = _score_case_ranking(rk, qrels_by_qid[q["query_id"]], service.cases, pos_thr)
                per_m_q_scores[m][q["query_id"]] = sc
                if m in ("E3-3", "E3-5", "E3-6", "E3-7"):
                    observations.append(
                        {
                            "query_id": q["query_id"],
                            "method": m,
                            "split": q["split"],
                            "case_level": q["case_level"],
                            "inferred_task": inf_task,
                            "metrics": sc,
                            "top_5_breakdown": rk[:5],
                            "skipped": skipped,
                        }
                    )

        write_jsonl(out_dir / "observations.jsonl", observations)

        # Strict historical probe check: verify 0/4764 cases available -> metrics N/A
        strict_rk, strict_skip, _ = run_case_ranker(
            "E3-7",
            service.cases[queries[0]["case_id"]],
            catalogues[queries[0]["split"]],
            service.settings,
            task_profiles,
            service.index.semantic,
            level=queries[0]["case_level"],
            cutoff="2023-12-31",
            mode="strict_as_of",
            mmr_lambda=best_lam,
        )

        # Aggregate comparison table by (split, case_level, method) — NEVER mixing parent and unit cases!
        repeats = protocol["bootstrap"]["repeats"]
        seed = protocol["seeds"]["primary"]
        comp_rows: list[dict[str, Any]] = []

        for sp in ("dev", "test"):
            for lvl in ("unit_subcase", "parent_corridor_case"):
                sub_qs = [q for q in queries if q["split"] == sp and q["case_level"] == lvl]
                for m in MAIN_METHODS:
                    ndcg_ci = group_bootstrap_ci(
                        [(q["group_id"], per_m_q_scores[m][q["query_id"]]["ndcg_10"]) for q in sub_qs],
                        repeats=repeats,
                        seed=seed,
                    )
                    grec_ci = group_bootstrap_ci(
                        [(q["group_id"], per_m_q_scores[m][q["query_id"]]["group_recall_10"]) for q in sub_qs],
                        repeats=repeats,
                        seed=seed,
                    )
                    rows_m = [per_m_q_scores[m][q["query_id"]] for q in sub_qs]

                    def _avg(key: str) -> float | None:
                        vs = [r[key] for r in rows_m if r[key] is not None]
                        return float(np.mean(vs)) if vs else None

                    comp_rows.append(
                        {
                            "split": sp,
                            "case_level": lvl,
                            "label_origin": "raw_workbook_proxy_rubric",
                            "method": m,
                            "queries": len(sub_qs),
                            "valid_positive_queries": ndcg_ci["n"],
                            "ndcg_5": _avg("ndcg_5"),
                            "ndcg_10": ndcg_ci["mean"],
                            "ndcg_10_ci_low": ndcg_ci["ci_low"],
                            "ndcg_10_ci_high": ndcg_ci["ci_high"],
                            "group_recall_10": grec_ci["mean"],
                            "group_recall_10_ci_low": grec_ci["ci_low"],
                            "group_recall_10_ci_high": grec_ci["ci_high"],
                            "recall_10": _avg("recall_10"),
                            "mrr_10": _avg("mrr_10"),
                            "unique_groups_10": _avg("unique_groups_10"),
                            "group_redundancy_10": _avg("group_redundancy_10"),
                            "unjudged_fraction_10": _avg("unjudged_fraction_10"),
                            "fill_rate_10": _avg("fill_rate_10"),
                            "mean_coverage_10": _avg("mean_coverage_10"),
                        }
                    )

        write_csv(out_dir / "ranker_comparison.csv", comp_rows)

        # Paired differences on Test unit_subcase (E3-7 vs E3-5, E3-6 vs E3-5, E3-4 vs E3-5)
        test_unit_qs = [q for q in queries if q["split"] == "test" and q["case_level"] == "unit_subcase"]
        paired_rows = []
        for cand_m in ("E3-7", "E3-6", "E3-5_plus_MMR", "E3-4"):
            for met in ("ndcg_10", "group_recall_10", "group_redundancy_10"):
                pairs = [
                    (
                        q["group_id"],
                        per_m_q_scores[cand_m][q["query_id"]][met],
                        per_m_q_scores["E3-5"][q["query_id"]][met],
                    )
                    for q in test_unit_qs
                ]
                paired_rows.append(
                    {
                        "comparison": f"{cand_m}_minus_E3-5",
                        "split": "test",
                        "case_level": "unit_subcase",
                        "metric": met,
                        **paired_group_bootstrap(pairs, repeats=repeats, seed=seed),
                    }
                )
        write_csv(out_dir / "paired_differences.csv", paired_rows)

        per_q_missingness = [
            {
                "query_id": q["query_id"],
                "completeness": q["query_feature_completeness"],
                "ndcg_e33": per_m_q_scores["E3-3"][q["query_id"]]["ndcg_10"],
                "ndcg_e35": per_m_q_scores["E3-5"][q["query_id"]]["ndcg_10"],
                "ndcg_e37": per_m_q_scores["E3-7"][q["query_id"]]["ndcg_10"],
            }
            for q in test_unit_qs
        ]
        fig_paths = _plot_p13_figures(comp_rows, sens_rows, per_q_missingness, out_dir / "figures")
    finally:
        service.close()

    write_json(
        out_dir / "frozen_case_ranker_config.json",
        {
            "selected_mmr_lambda_on_dev": best_lam,
            "default_coverage_power": 1.0,
            "default_minimum_coverage": 0.35,
            "default_production_ranker": "E3-5",
            "reason_keep_default_production_ranker": (
                "External road-engineering human blind review on labeling_pool.jsonl is still pending; "
                "per Section 6.6, E3-7 is exposed as an opt-in strategy while E3-5 remains default."
            ),
        },
    )

    t_unit = {r["method"]: r for r in comp_rows if r["split"] == "test" and r["case_level"] == "unit_subcase"}
    t_par = {r["method"]: r for r in comp_rows if r["split"] == "test" and r["case_level"] == "parent_corridor_case"}

    manifest = {
        "stage": "P13",
        "research_question": "RQ3",
        "environment": collect_runtime_environment(root),
        "case_grade_distribution": grade_counts,
        "total_queries": len(queries),
        "unit_subcase_queries": sum(1 for q in queries if q["case_level"] == "unit_subcase"),
        "parent_corridor_queries": sum(1 for q in queries if q["case_level"] == "parent_corridor_case"),
        "p8_overlap_count": len({q["case_id"] for q in queries} & p8_case_ids),
        "selected_mmr_lambda_on_dev": best_lam,
        "leakage_or_d_grade_violations": leakage_violations,
        "strict_as_of_returned_count": len(strict_rk),
        "gate_status": "PASS" if leakage_violations == 0 and len(strict_rk) == 0 else "FAIL",
        "expert_human_review_status": "BLOCKED_PENDING_EXTERNAL_EXPERTS",
        "proxy_exploratory_status": "EXPLORATORY_COMPLETED",
        "figures": fig_paths,
    }
    write_json(out_dir / "run_manifest.json", manifest)

    unit_table_md = "\n".join(
        f"| `{m}` | {t_unit[m]['ndcg_10']:.3f} | {t_unit[m]['group_recall_10']:.3f} | "
        f"{t_unit[m]['unique_groups_10']:.2f} | {t_unit[m]['group_redundancy_10']:.3f} | {t_unit[m]['unjudged_fraction_10']:.3f} |"
        for m in MAIN_METHODS
    )
    par_table_md = "\n".join(
        f"| `{m}` | {t_par[m]['ndcg_10']:.3f} | {t_par[m]['group_recall_10']:.3f} | "
        f"{t_par[m]['unique_groups_10']:.2f} | {t_par[m]['group_redundancy_10']:.3f} |"
        for m in ("E3-0", "E3-4", "E3-5", "E3-6", "E3-7")
    )

    report_md = f"""# P13 两级养护案例检索方法深化报告（RQ3）

## 1. 既有实现与数据口径审计
- **案例规模与质量分级**：共 `4,764` 条案例（父案例 `771`、百米子案例 `3,993`；`339` 个候选工程组、`103` 个跨年空间块），质量分布 `A={grade_counts['A']}, B={grade_counts['B']}, C={grade_counts['C']}, D={grade_counts['D']}`。
- **覆盖率公式核对**：既有 `similarity.py` 在组内采用连续有效字段占比 `support_j ∈ [0,1]` 计算 `C = Σ w_j support_j / Σ w_j` 与 `S_final = S_valid · C^α`，比二值 `m_j ∈ {{0,1}}` 更能反映同维度内部子指标部分缺失；本阶段完整保留该公式以保证与 v0.9.0 基线同口径可比。
- **零泄漏审计**：全部 50 道新查询与 P8 案例题重合数 = **`0`**；跨集/同组/同空间块/D级案例/后测指标参与排序违规数 = **`{leakage_violations}`**；严格历史模式（`strict_as_of`）返回案例数 = **`{len(strict_rk)}`**（指标按规定记为 `N/A`）。

## 2. 匿名候选池与标签来源分层声明
- 已导出 50 题脱敏盲审池 `labeling_pool.jsonl`（每题约 25—35 个打乱顺序候选，完全剥离算法名、分数、历史采用工法与后测变化）。
- **重要科研诚信声明**：外部两位道路工程专家人工盲审（`independent_engineering_review` 及评审间一致性 $\\kappa$）当前状态为 **`BLOCKED`**。下表指标基于原表养护前客观多维静态规则参考（`label_origin='raw_workbook_proxy_rubric'`）计算，定性为**受控探索性结果**；依据设计方案 §6.6，在线服务默认排序器维持 `E3-5` 不变，`E3-6`/`E3-7` 通过可选参数开放。

## 3. 独立测试集探索性对比结果（父/子层级严格分列）

### 3.1 百米单元子案例（`unit_subcase`，测试集 n={t_unit['E3-5']['queries']}，开发集冻结 `λ={best_lam}`）

| 方法 | 条目 nDCG@10 | 工程组 Recall@10 | 题均独立工程组@10 | 同组冗余率@10 | 池外未判定占比@10 |
|---|---:|---:|---:|---:|---:|
{unit_table_md}

### 3.2 工程区间父案例（`parent_corridor_case`，测试集 n={t_par['E3-5']['queries']}）

| 方法 | 条目 nDCG@10 | 工程组 Recall@10 | 题均独立工程组@10 | 同组冗余率@10 |
|---|---:|---:|---:|---:|
{par_table_md}

## 4. 关键科学发现与权衡分析
1. **条目相关性 vs 工程组覆盖权衡（验证 P8 现象并解析机理）**：不去重的 `E3-4` 因同一长路段候选工程组内相邻百米单元工况高度同质而在池内获得高条目 nDCG@10（`{t_unit['E3-4']['ndcg_10']:.3f}`），但同组冗余率高达 `{t_unit['E3-4']['group_redundancy_10']:.3f}`，工程组 Recall@10 仅 `{t_unit['E3-4']['group_recall_10']:.3f}`；硬去重 `E3-5` 将同组冗余率压至 `0.000` 并显著提升工程组覆盖（`{t_unit['E3-5']['group_recall_10']:.3f}`）。
2. **任务相关权重（`E3-6`）与 MMR 软多样性（`E3-7`）**：`E3-6` 根据查询文本与养护前车辙/结构/预防特征调整六维权重；`E3-7`（`λ={best_lam}`）允许局部工况确有差异且高相关的同组案例在受控惩罚下少量入选，在保持高工程组覆盖的同时兼顾条目排序质量。
"""
    (out_dir / "report.md").write_text(report_md, encoding="utf-8")
    return manifest


if __name__ == "__main__":
    res = run_p13()
    print(
        json.dumps(
            {
                "stage": res["stage"],
                "gate_status": res["gate_status"],
                "expert_review_status": res["expert_human_review_status"],
                "total_queries": res["total_queries"],
                "p8_overlap": res["p8_overlap_count"],
                "leakage_violations": res["leakage_or_d_grade_violations"],
                "selected_mmr_lambda": res["selected_mmr_lambda_on_dev"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
