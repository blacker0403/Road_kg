"""Audit inherited artifacts and rerun P14 safely, without replacing prior results."""
from pathlib import Path
import csv
import importlib.util
import json
from time import perf_counter

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.artifact_paths import recorded_artifact
from pavement_knowledge.evaluation.research_support import (
    ensure_isolated_index_dir, read_jsonl, sha256_file, write_csv, write_json, write_jsonl,
)
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig, Neo4jGraphClient
from pavement_knowledge.retrieval.clause_graph import build_and_audit_clause_edges, search_with_clause_expansion
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.text import encode


def run():
    root = find_project_root()
    out = root / "results/research/standard_retrieval/resumed"
    out.mkdir(parents=True, exist_ok=True)
    inherited = json.loads((root / "results/research/provenance/inherited_artifact_hashes.json").read_text("utf-8"))
    changed = [p for p, h in inherited.items() if not recorded_artifact(root, p).exists() or sha256_file(recorded_artifact(root, p)) != h]
    stages = []
    for stage in ("p11", "p12", "p13", "p14"):
        manifest = json.loads(recorded_artifact(root, f"results/route_a/{stage}/run_manifest.json").read_text("utf-8"))
        benchmark = manifest.get("benchmark_path")
        stages.append(dict(stage=stage, inherited_gate=manifest.get("gate_status"),
                           benchmark_hash_matches=(sha256_file(recorded_artifact(root, benchmark)) == manifest["benchmark_sha256"])
                           if benchmark and manifest.get("benchmark_sha256") else None,
                           scope="inherited artifact verification, not independent scientific validation"))
    edges, adj = build_and_audit_clause_edges(root)
    write_csv(out / "clause_edge_audit.csv", edges)
    write_jsonl(out / "human_review_queue.jsonl", [dict(e, reviewer_kind="human", reviewed_at=None,
                  reviewer_id=None, review_status="pending") for e in edges])
    # Quarantine only the previously imported P14 projection. Preserve its exact
    # properties before mutation; P5/P6 relations and structured facts stay intact.
    client = Neo4jGraphClient(Neo4jConfig.from_env(root))
    online, message = client.probe_availability()
    graph = dict(online=online, message=message)
    if online:
        snapshot = out / "neo4j_before_quarantine.json"
        if not snapshot.exists():
            write_json(snapshot, client.run_cypher_query(
                "MATCH ()-[r:CLAUSE_RELATION {p14_build_tag: $tag}]->() RETURN properties(r) AS properties",
                {"tag": "1.0.0-p14"}))
        graph["quarantined"] = client.run_cypher_query(
            "MATCH ()-[r:CLAUSE_RELATION {p14_build_tag: $tag}]->() "
            "WHERE NOT r.edge_key IN $approved "
            "SET r.review_status='pending', r.review_blocker='missing_human_review_receipt' RETURN count(r) AS n",
            {"tag": "1.0.0-p14", "approved": [e["edge_id"] for e in edges if e["review_status"] == "approved"]})[0]["n"]
    spec = importlib.util.spec_from_file_location("p14_legacy_evaluation", root / "scripts/experiments/evaluate_standard_retrieval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ensure_isolated_index_dir(root)
    engine = Retrieval(root)
    observations = []
    try:
        questions = read_jsonl(root / "data/benchmark/research/normative_benchmark.jsonl")
        texts = list(dict.fromkeys(q["question"] for q in questions))
        engine.index.cache.update(zip(texts, encode(texts, engine.index.cfg["embedding"])))
        for q in questions:
            for method in ("E4-0", "E4-1", "E4-2", "E4-3", "E4-4", "E4-5"):
                start = perf_counter()
                hits = search_with_clause_expansion(engine.index, adj, q["question"], method_id=method,
                    cutoff=q["as_of_date"], standard=q["standard"], pavement=q["pavement"],
                    strict=q["knowledge_time_mode"] == "strict_as_of", limit=10, char_budget=6000)
                observations.append(dict(query_id=q["query_id"], group_id=q["group_id"], split=q["split"],
                    subtype=q["subtype"], method=method, returned_ids=[h["id"] for h in hits],
                    raw_text_chars=sum(len(h["raw_text"]) for h in hits), duration_ms=(perf_counter()-start)*1000,
                    **module._score_normative_item(q, hits, engine.index.standards, engine.index.clauses)))
    finally:
        engine.close()
    write_jsonl(out / "observations.jsonl", observations)
    write_csv(out / "retrieval_comparison.csv", observations)
    audit = dict(stage_audits=stages, inherited_artifacts_changed=changed,
                 candidates=len(edges), approved=sum(e["review_status"] == "approved" for e in edges),
                 graph=graph, observations=len(observations),
                 budget_violations=sum(r["raw_text_chars"] > 6000 for r in observations),
                 scope_violations=sum(r["version_or_scope_violations"] for r in observations),
                 status="ENGINEERING_CORRECTED_HUMAN_REVIEW_BLOCKED", evaluation_status="regression_not_fresh_test")
    write_json(out / "audit.json", audit)
    (out / "report.md").write_text(
        "# P14 接管审计与修正验收\n\n"
        "原报告和逐题结果原样保留；本目录为接管后的回归，不作为新的独立测试。\n\n"
        f"候选关系 {len(edges)} 条；具有独立人工审核凭据的启用边 {audit['approved']} 条。"
        "自动正则命中、端点存在和代码内 curated 清单均不能冒充人工审核。"
        "CONFLICTS_WITH 还须核对适用范围是否一致，跨规范阈值不同不自动成立冲突。\n\n"
        "修正：关系默认 pending；审核凭据绑定端点原文、关系类型和提取依据的 SHA-256；"
        "逐跳再查边状态；按实际原文字数执行 6000 字预算；旧概率不用于扩展排序。\n\n"
        f"复跑 40 题 × 6 方法 = {len(observations)} 条；预算违规 {audit['budget_violations']}，"
        f"版本/范围违规 {audit['scope_violations']}。原 RQ4 增益未达标结论保留；"
        "当前无审核边，不宣称完成已审核关系扩展的科研验证。\n\n"
        "人工审核队列见 human_review_queue.jsonl。审核者填 reviewer_kind=human、reviewer_id、reviewed_at、"
        "review_status；逐条核实后放入 ontology/clause_edge_reviews.jsonl。外部规范缺失项继续 pending。\n\n"
        "命令：`uv run --frozen python scripts/experiments/audit_standard_retrieval.py`。"
        "图谱原属性保存在 neo4j_before_quarantine.json；只隔离 P14 的 CLAUSE_RELATION，"
        "恢复须以审核凭据重建并调用原有幂等导入器，不能直接恢复未经审核的 approved。\n",
        encoding="utf-8")
    print(json.dumps(audit, ensure_ascii=False, default=str))


if __name__ == "__main__":
    run()
