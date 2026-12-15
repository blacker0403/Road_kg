"""Paired quantitative comparison of v1 vs v2 chunking, MPS reranking, graph expansion, and LangChain+DeepSeek RAG."""

from __future__ import annotations

import csv
import json
from math import log2
from pathlib import Path
import sys
from time import perf_counter
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import (
    BLUE,
    GRID,
    ORANGE,
    PURPLE,
    TEAL,
    configure_matplotlib_chinese,
)
from pavement_knowledge.retrieval.clause_graph import (
    build_and_audit_clause_edges,
    search_with_clause_expansion,
)
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.langchain_orchestrator import LangChainKnowledgeOrchestrator
from pavement_knowledge.retrieval.model_client import close_all_model_clients
from pavement_knowledge.retrieval.normative_index_v2 import NormativeIndexV2
from scripts.experiments.evaluate_standard_retrieval import (
    _build_p14_40_questions,
    _score_normative_item,
)


def _mrr(ret_ids: list[str], qrels: dict[str, int]) -> float:
    for rk, cid in enumerate(ret_ids, 1):
        if qrels.get(cid, 0) > 0:
            return 1.0 / rk
    return 0.0


def _recall_k(ret_ids: list[str], qrels: dict[str, int], k: int) -> float:
    pos = {cid for cid, g in qrels.items() if g > 0}
    if not pos:
        return 0.0
    return len(set(ret_ids[:k]) & pos) / len(pos)


def _evaluate_run(
    method: str,
    questions: list[dict[str, Any]],
    runner,
    standards: dict[str, dict[str, Any]],
    clauses: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for q in questions:
        t0 = perf_counter()
        res, extra = runner(q)
        dt_ms = (perf_counter() - t0) * 1000
        sc = _score_normative_item(q, res, standards, clauses, k=10)
        ret_ids = [r["id"] for r in res[:10]]
        qrels = {cid: int(g) for cid, g in q["qrels"].items()}
        sc["recall_5"] = _recall_k(ret_ids, qrels, 5) if q["expected_available"] else None
        sc["mrr_10"] = _mrr(ret_ids, qrels) if q["expected_available"] else None
        sc["duration_ms"] = round(dt_ms, 2)
        sc.update(extra)
        rows.append(
            {
                "method": method,
                "query_id": q["query_id"],
                "subtype": q["subtype"],
                "split": q["split"],
                "expected_available": q["expected_available"],
                "returned_ids": ret_ids,
                "metrics": sc,
            }
        )

    answerable = [r["metrics"] for r in rows if r["expected_available"]]
    unanswerable = [r["metrics"] for r in rows if not r["expected_available"]]
    comp = [r["metrics"] for r in rows if r["subtype"] == "compositional"]
    summary: dict[str, Any] = {
        "method": method,
        "n_total": len(rows),
        "n_answerable": len(answerable),
        "n_unanswerable": len(unanswerable),
        "recall_5": round(float(np.mean([m["recall_5"] for m in answerable])), 4),
        "recall_10": round(float(np.mean([m["recall_10"] for m in answerable])), 4),
        "ndcg_10": round(float(np.mean([m["ndcg_10"] for m in answerable])), 4),
        "mrr_10": round(float(np.mean([m["mrr_10"] for m in answerable])), 4),
        "evidence_group_coverage": round(float(np.mean([m["evidence_group_coverage"] for m in answerable])), 4),
        "complete_evidence_pass": round(float(np.mean([m["complete_evidence_pass"] for m in answerable])), 4),
        "compositional_complete_pass": round(float(np.mean([m["complete_evidence_pass"] for m in comp])), 4) if comp else None,
        "correct_abstention": round(float(np.mean([m["correct_abstention"] for m in unanswerable])), 4) if unanswerable else None,
        "total_violations": int(sum(r["metrics"]["version_or_scope_violations"] for r in rows)),
        "mean_latency_ms": round(float(np.mean([r["metrics"]["duration_ms"] for r in rows])), 2),
    }
    if any("grounding_verified" in m for m in answerable):
        gv = [float(bool(m["grounding_verified"])) for r in rows for m in [r["metrics"]] if "grounding_verified" in m]
        summary["citation_grounding_rate"] = round(float(np.mean(gv)), 4)
    return summary, rows


def _plot_comparison(summaries: list[dict[str, Any]], out_png: Path) -> None:
    configure_matplotlib_chinese()
    methods = [s["method"] for s in summaries]
    x = np.arange(len(methods))
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 4.0), layout="constrained")

    ax1.set_title("规范检索与多阶段精排对比（40题 P14 基准）", fontsize=10, fontweight="bold")
    ax1.grid(axis="y", color=GRID)
    w = 0.2
    ax1.bar(x - 1.5 * w, [s["recall_5"] for s in summaries], width=w, color=BLUE, label="Recall@5")
    ax1.bar(x - 0.5 * w, [s["recall_10"] for s in summaries], width=w, color=TEAL, label="Recall@10")
    ax1.bar(x + 0.5 * w, [s["ndcg_10"] for s in summaries], width=w, color=PURPLE, label="NDCG@10")
    ax1.bar(x + 1.5 * w, [s["complete_evidence_pass"] for s in summaries], width=w, color=ORANGE, label="完整依据通过率")
    ax1.set_xticks(x, methods, rotation=18, ha="right", fontsize=8)
    ax1.set_ylim(0, 1.12)
    ax1.set_ylabel("得分")
    ax1.legend(loc="lower right", fontsize=8)

    ax2.set_title("平均单次查询耗时 (ms)", fontsize=10, fontweight="bold")
    ax2.grid(axis="y", color=GRID)
    ax2.bar(x, [s["mean_latency_ms"] for s in summaries], width=0.5, color=BLUE)
    ax2.set_xticks(x, methods, rotation=18, ha="right", fontsize=8)
    ax2.set_ylabel("延迟 (ms)")
    fig.savefig(out_png, dpi=180)
    plt.close(fig)


def run_evaluation(root: Path | None = None, *, skip_llm: bool = False) -> dict[str, Any]:
    root = (root or find_project_root()).resolve()
    out_dir = root / "results/research/retrieval_v2_eval"
    out_dir.mkdir(parents=True, exist_ok=True)

    excl_path = root / "data/benchmark/research/historical_exclusion_registry.json"
    if excl_path.is_file():
        excl_doc = json.loads(excl_path.read_text("utf-8"))
        p8_norm_texts = {
            item["normalized_question"]
            for item in excl_doc["items"]
            if item["question_type"] == "normative"
        }
    else:
        p8_norm_texts = set()
    questions = _build_p14_40_questions(p8_norm_texts)

    all_edges, adj = build_and_audit_clause_edges(root)
    approved_edge_count = sum(1 for e in all_edges if e.get("review_status") == "approved")
    service = Retrieval(root)
    index_v2 = NormativeIndexV2(root)

    summaries: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []

    try:
        # Warm persistent worker once before timing
        _ = index_v2.search("微表处适用条件", limit=2, use_reranker=True)

        def run_v1(q):
            res = search_with_clause_expansion(
                service.index,
                adj,
                q["question"],
                method_id="E4-2",
                cutoff=q["as_of_date"],
                standard=q["standard"],
                pavement=q["pavement"],
                limit=10,
                strict=q["knowledge_time_mode"] == "strict_as_of",
                char_budget=8000,
            )
            return res, {}

        def run_v2_hybrid(q):
            res = index_v2.search(
                q["question"],
                cutoff=q["as_of_date"],
                standard=q["standard"],
                pavement=q["pavement"],
                limit=10,
                strict=q["knowledge_time_mode"] == "strict_as_of",
                use_reranker=False,
                include_pending_standards=False,
                char_budget=8000,
            )
            return res, {}

        def run_v2_rerank(q):
            res = index_v2.search(
                q["question"],
                cutoff=q["as_of_date"],
                standard=q["standard"],
                pavement=q["pavement"],
                limit=10,
                strict=q["knowledge_time_mode"] == "strict_as_of",
                use_reranker=True,
                include_pending_standards=False,
                char_budget=8000,
            )
            return res, {}

        def run_v2_rerank_graph(q):
            res = index_v2.search(
                q["question"],
                cutoff=q["as_of_date"],
                standard=q["standard"],
                pavement=q["pavement"],
                limit=10,
                strict=q["knowledge_time_mode"] == "strict_as_of",
                use_reranker=True,
                include_pending_standards=False,
                clause_adj=adj,
                char_budget=8000,
            )
            return res, {}

        configs = [
            ("v1_hybrid", run_v1, service.index.standards, service.index.clauses),
            ("v2_chunk_hybrid", run_v2_hybrid, index_v2.standards, index_v2.clauses),
            ("v2_hybrid_rerank", run_v2_rerank, index_v2.standards, index_v2.clauses),
            ("v2_hybrid_rerank_graph", run_v2_rerank_graph, index_v2.standards, index_v2.clauses),
        ]

        if not skip_llm:
            orch = LangChainKnowledgeOrchestrator(service, index_v2)

            def run_langchain(q):
                out = orch.run(
                    {
                        "text": q["question"],
                        "as_of_date": q["as_of_date"],
                        "knowledge_time_mode": q["knowledge_time_mode"],
                        "standard": q["standard"],
                        "inputs": {"pavement_type": q["pavement"]} if q["pavement"] else {},
                        "limit": 10,
                        "llm_assist": True,
                        "reasoning_enabled": False,
                        "clause_expansion_enabled": True,
                        "use_v2_index": True,
                        "use_reranker": True,
                        "include_pending_standards": False,
                        "privacy_mode": "normative_synthesis",
                    }
                )
                return out["retrieved_clauses"], {
                    "grounding_verified": out["rag_synthesis"]["grounding_verified"],
                    "query_plan_status": out["query_plan_status"],
                }

            configs.append(("v2_langchain_deepseek", run_langchain, index_v2.standards, index_v2.clauses))

        for name, fn, stds, cls in configs:
            summ, rows = _evaluate_run(name, questions, fn, stds, cls)
            summaries.append(summ)
            all_rows.extend(rows)

        # Separate verification for new JTG 5210-2018 availability when include_pending_standards=True
        jtg5210_hits = index_v2.search(
            "水泥混凝土路面行驶质量指数 RQI 等级划分",
            standard="JTG 5210-2018",
            limit=5,
            use_reranker=True,
            include_pending_standards=True,
        )
        jtg5210_check = {
            "query": "水泥混凝土路面行驶质量指数 RQI 等级划分",
            "hit_count": len(jtg5210_hits),
            "top_clauses": [
                {"id": h["id"], "clause_number": h["clause_number"], "rerank_score": h["rerank_score"]}
                for h in jtg5210_hits[:3]
            ],
        }
    finally:
        index_v2.close()
        service.close()
        close_all_model_clients()

    (out_dir / "per_query.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in all_rows),
        encoding="utf-8",
    )
    if summaries:
        keys = list(dict.fromkeys(k for s in summaries for k in s))
        with (out_dir / "comparison.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(summaries)
        _plot_comparison(summaries, out_dir / "retrieval_v2_comparison.png")

    report = {
        "benchmark": "P14 40-question normative retrieval benchmark",
        "approved_clause_edges": approved_edge_count,
        "summaries": summaries,
        "jtg_5210_2018_v2_check": jtg5210_check,
    }
    (out_dir / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-llm", action="store_true", help="Skip DeepSeek LangChain condition")
    args = parser.parse_args()
    print(json.dumps(run_evaluation(skip_llm=args.skip_llm), ensure_ascii=False, indent=2))
