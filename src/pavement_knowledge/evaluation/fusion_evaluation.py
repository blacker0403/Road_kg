"""Frozen inherited-reference regression for P15/P16; never creates human labels."""
from collections import Counter, defaultdict
import importlib.util
import json
from math import log2
from pathlib import Path
from time import perf_counter

import numpy as np

from pavement_knowledge.config import load_config
from pavement_knowledge.evaluation.artifact_paths import RESEARCH_RESULTS
from pavement_knowledge.retrieval.query_parser import norm
from pavement_knowledge.evaluation.research_support import (
    collect_runtime_environment, ensure_isolated_index_dir, group_bootstrap_ci, paired_group_bootstrap,
    read_jsonl, sha256_file, write_csv, write_json, write_jsonl,
)
from pavement_knowledge.retrieval.adaptive_fusion import execute_adaptive_or_upgraded_fusion
from pavement_knowledge.retrieval.clause_graph import search_with_clause_expansion
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.text import encode

METHODS = {
    "E5-0": {"text_method": "E4-0"},
    "E5-1": {"text_method": "E4-2"},
    "E5-2": {"legacy": True},
    "E5-3": {"retrieval_strategy": "fixed", "deduplicate_and_quota_protect": False},
    "E5-4": {"retrieval_strategy": "adaptive", "deduplicate_and_quota_protect": False},
    "E5-5": {"retrieval_strategy": "adaptive"},
    "E5-6_no_KG": {"retrieval_strategy": "adaptive", "enable_kg": False},
    "E5-6_no_Case": {"retrieval_strategy": "adaptive", "enable_cases": False},
    "E5-6_no_Rules": {"retrieval_strategy": "adaptive", "enable_rules": False},
    "E5-6_no_DK": {"retrieval_strategy": "adaptive", "reasoning_enabled": False},
    "SQL_replacement_exploratory": {"retrieval_strategy": "adaptive", "use_sql_for_kg": True},
}


def load_script(root, filename):
    spec = importlib.util.spec_from_file_location(filename.replace(".", "_"), root / "scripts/experiments" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inventory(root):
    """Reuse exactly the already designated P16 subsets; no padding to 300."""
    specs = [("alignment_benchmark.jsonl", "multi_source"),
             ("reasoning_benchmark.jsonl", None),
             ("case_queries.jsonl", "similar_case"),
             ("normative_benchmark.jsonl", "normative_clause")]
    records = []
    for filename, category in specs:
        for q in read_jsonl(root / "data/benchmark/research" / filename):
            if not q.get("is_p16_frozen_subset"):
                continue
            records.append(dict(q, task_category=category or q["task_category"],
                inherited_source=filename, evaluation_eligibility="inherited_regression_only",
                independent_review_status="pending_external_review",
                label_origin=q.get("label_origin", "raw_workbook_proxy_rubric")))
    return records


def freeze(root, out, records):
    paths = [p for folder in ("src", "configs", "ontology", "scripts")
             for p in (root / folder).rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    paths += [root / "uv.lock"]
    paths += list((root / "data/benchmark/research").glob("*.jsonl"))
    cfg = load_config(root=root)
    paths += [root / cfg.paths.duckdb_path, root / "results/audit/source_manifest.csv",
              root / "results/knowledge/rule_conflicts.jsonl", root / "results/research/case_retrieval/relevance_labels.jsonl",
              root / "data/benchmark/research/historical_exclusion_registry.json"]
    paths += [root / cfg.paths.processed_dir / f for f in ("standards.jsonl", "clauses.jsonl", "maintenance_cases.jsonl")]
    index = ensure_isolated_index_dir(root)
    index_paths = [index / f for f in ("manifest.json", "case_semantics.npy", "case_semantics.json")]
    write_json(out / "final_manifest.json", dict(
        purpose="frozen regression candidate; not a fresh independent test",
        independent_main_comparison="BLOCKED_prior_test_exposure_and_missing_independent_review",
        files={p.relative_to(root).as_posix(): sha256_file(p) for p in sorted(set(paths))},
        index={p.name: sha256_file(p) for p in index_paths},
        environment=collect_runtime_environment(root),
        methods=METHODS, p14_expansion=False, case_ranker="E3-5", seed=42,
        bootstrap_repeats=2000, questions=len(records),
        budgets=dict(max_clauses=8, max_cases=5, max_paths=15, normative_text_chars=6000),
        timing="warm query embeddings; serial runs; excludes batch pre-encoding; not cold end-to-end latency"))


def request_for(q):
    category = q["task_category"]
    base = dict(limit=8, knowledge_time_mode=q.get("knowledge_time_mode", "retrospective"),
                as_of_date=q.get("as_of_date"))
    if category == "normative_clause":
        # P14 scope is a public request field, independent of the references.
        return dict(base, text=q["question"], standard=q.get("standard"))
    if category == "similar_case":
        return dict(base, text=q["query_text"], case_id=q["case_id"], level=q["case_level"], cross_road=q["cross_road"])
    if category == "multi_source":
        text = {"inspection_to_structure": "路面结构层和原始来源", "inspection_to_traffic": "交通量和来源",
                "inspection_to_mqi": "MQI 历年检测和来源", "inspection_to_maintenance": "期间养护档案和来源",
                "inspection_to_inspection": "历年检测状态变化和来源"}[q["alignment_type"]]
        return dict(base, text=text, segment_id=q["segment_id"], as_of_date=q.get("as_of_date") or f"{q['as_of_year']}-12-31")
    if category == "multi_hop":
        anchor = q["anchor_id"]
        return dict(base, text=q["text_query"] + " 多跳关联路径",
                    **({"treatment_id": anchor} if anchor.startswith("TRT_") else {"segment_id": anchor}),
                    as_of_date=f"{q['cutoff_year']}-12-31")
    raise ValueError(category)


def bound_context(result):
    """Same returned evidence budgets for the inherited fixed baseline too."""
    kept, used = [], 0
    for c in result.get("retrieved_clauses", []):
        size = len(c.get("raw_text", ""))
        if len(kept) < 8 and used + size <= 6000:
            kept.append(c)
            used += size
    result["retrieved_clauses"] = kept
    result["retrieved_cases"] = result.get("retrieved_cases", [])[:5]
    result.setdefault("graph", {"status": "not_routed", "paths": []})["paths"] = result.get("graph", {}).get("paths", [])[:15]
    return result


def evidence_ids(result, *, include_paths=True):
    return set(evidence_occurrences(result, include_paths=include_paths))


def evidence_occurrences(result, *, include_paths=True):
    ids = []
    for key in ("inspection_history", "maintenance_history", "distress"):
        for row in result.get(key, []):
            ids.extend(str(row[k]) for k in ("inspection_id", "event_id", "distress_record_id") if row.get(k))
    for key in ("structures", "traffic"):
        for row in result.get("road_context", {}).get(key, []):
            ids.extend(str(row[k]) for k in ("structure_id", "traffic_record_id") if row.get(k))
    ids.extend(c["id"] for c in result.get("retrieved_clauses", []))
    ids.extend(c["case_id"] for c in result.get("retrieved_cases", []))
    ids.extend(r["clause_id"] for v in result.get("rule_trace", []) for r in v["rules"])
    if include_paths:
        for path in result.get("graph", {}).get("paths", []):
            ids.extend(str(n) for n in path["nodes"] if str(n).startswith(("CLS_", "INSP_", "STR_", "TRF_", "MEVT_", "CASE_")))
    return ids


def score(q, result, case_labels):
    category = q["task_category"]
    groups, forbidden = [], set()
    if category == "normative_clause":
        ids = {c["id"] for c in result.get("retrieved_clauses", [])}
        groups = q["required_groups"]
        if not q["expected_available"]:
            return dict(coverage=None, complete_pass=float(not result.get("retrieved_clauses")),
                        metric_scope="normative_abstention", ndcg=None)
    elif category == "multi_source":
        ids = evidence_ids(result, include_paths=False)
        groups = [[r["candidate_id"]] for r in q["references"] if r["gold_status"] == "accepted"]
        forbidden = {r["candidate_id"] for r in q["references"] if r["gold_status"] == "rejected"}
    elif category == "multi_hop":
        groups = {tuple(t) for t in q["gold_tuples"]}
        paths = {tuple(p["nodes"]) for p in result["graph"]["paths"]}
        hits = len(groups & paths)
        return dict(coverage=hits / len(groups) if groups else None,
                    complete_pass=float(hits == len(groups)) if groups else None,
                    evidence_precision=hits / len(paths) if paths else None,
                    metric_scope="exact_p12_sql_reference_path_parity", ndcg=None)
    elif category == "similar_case":
        labels = case_labels.get(q["query_id"], {})
        ranked = [c["case_id"] for c in result.get("retrieved_cases", [])]
        judged = {cid: grade for cid, grade in labels.items() if isinstance(grade, int)}
        ideal = sorted(judged.values(), reverse=True)[:5]
        denom = sum((2**g-1)/log2(i+2) for i,g in enumerate(ideal))
        ndcg = sum((2**judged.get(cid,0)-1)/log2(i+2) for i,cid in enumerate(ranked))/denom if denom else None
        return dict(coverage=None, complete_pass=None, metric_scope="pooled_proxy_ndcg_at_5_not_engineering_correctness", ndcg=ndcg,
                    unknown_candidate_count=sum(cid not in judged for cid in ranked), returned_cases=len(ranked))
    hits = sum(bool(set(g) & ids) for g in groups)
    return dict(coverage=hits/len(groups) if groups else None,
                complete_pass=float(hits == len(groups) and not (forbidden & ids)) if groups else None,
                metric_scope="reference_evidence_only_not_answer_correctness", ndcg=None)


def summarize(out, observations):
    summary = []
    for method in METHODS:
        tasks = sorted({r["task_category"] for r in observations if r["method"] == method})
        for task in tasks:
            rs = [r for r in observations if r["method"] == method and r["task_category"] == task and not r.get("error")]
            for metric in ("coverage", "complete_pass", "ndcg", "backend_calls", "duration_ms", "char_count",
                           "duplicate_evidence_rate", "required_channel_recall", "extra_channels", "evidence_precision"):
                stat = group_bootstrap_ci([(r["group_id"], r.get(metric)) for r in rs])
                summary.append(dict(method=method, task_category=task, metric=metric,
                                    eligible_questions=len(rs), na_count=len(rs)-stat["n"], **stat))
    write_csv(out / "metrics_by_task.csv", summary)
    write_csv(out / "fusion_comparison.csv", summary)
    overall = []
    for method in METHODS:
        rs = [r for r in observations if r["method"] == method and not r.get("error")]
        if rs:
            duration = [r["duration_ms"] for r in rs]
            overall.append(dict(method=method, n=len(rs), p50_ms=float(np.median(duration)),
                p95_ms=float(np.quantile(duration, .95)),
                **{metric: group_bootstrap_ci([(r["group_id"], r.get(metric)) for r in rs])["mean"]
                   for metric in ("complete_pass", "coverage", "char_count", "backend_calls", "duplicate_evidence_rate")}))
    write_csv(out / "fusion_efficiency.csv", overall)
    pairs = []
    for left, right in (("E5-3", "E5-2"), ("E5-4", "E5-3"), ("E5-5", "E5-4"), ("E5-5", "E5-3")):
        a = {r["query_id"]: r for r in observations if r["method"] == left and not r.get("error")}
        b = {r["query_id"]: r for r in observations if r["method"] == right and not r.get("error")}
        for metric in ("coverage", "complete_pass", "duration_ms", "backend_calls", "duplicate_evidence_rate"):
            for task in ["pooled_diagnostic", *sorted({r["task_category"] for r in a.values()})]:
                values = [(a[k]["group_id"],a[k].get(metric),b[k].get(metric))
                          for k in sorted(a.keys() & b.keys()) if task == "pooled_diagnostic" or a[k]["task_category"] == task]
                pairs.append(dict(method_a=left, method_b=right, metric=metric, task_category=task,
                                  **paired_group_bootstrap(values)))
    write_csv(out / "paired_differences.csv", pairs)
    return summary


def run_fusion(root, stage):
    out = root / "results/research" / RESEARCH_RESULTS[f"p{stage}"]
    out.mkdir(parents=True, exist_ok=True)
    records = inventory(root)
    split = "dev" if stage == 15 else "test"
    selected = [q for q in records if q["split"] == split and q["task_category"] != "derived_knowledge"]
    if stage == 16:
        write_jsonl(root / "data/benchmark/research/inherited_query_registry.jsonl", records)
        groups = defaultdict(set)
        clause_splits = defaultdict(set)
        p8 = json.loads((root / "data/benchmark/research/historical_exclusion_registry.json").read_text("utf8"))["items"]
        old_text = {norm(r["normalized_question"]) for r in p8}
        old_cases = {r["case_id"] for r in p8 if r.get("case_id")}
        for q in records:
            groups[q["group_id"]].add(q["split"])
            for cid, grade in q.get("qrels", {}).items():
                if grade > 0:
                    clause_splits[cid].add(q["split"])
        write_json(out / "benchmark_stats.json", dict(total=len(records),
            categories=dict(Counter(q["task_category"] for q in records)),
            splits=dict(Counter(q["split"] for q in records)),
            declared_group_split_conflicts=[g for g,s in groups.items() if len(s)>1],
            positive_clause_cross_split_ids=sorted(c for c,s in clause_splits.items() if len(s)>1),
            p8_exact_text_matches=[q["query_id"] for q in records if any(norm(q.get(k,"")) in old_text for k in ("question", "query_text", "text_query"))],
            p8_case_id_matches=[q["query_id"] for q in records if q.get("case_id") in old_cases],
            planned_total=300, missing_tasks=["single_fact", "historical_state", "missing_conflict"],
            fresh_independent_test_n=0, human_review="BLOCKED", near_duplicate_review="BLOCKED_manual_semantic_review"))
    labels = defaultdict(dict)
    for r in read_jsonl(root / "results/research/case_retrieval/relevance_labels.jsonl"):
        labels[r["query_id"]][r["candidate_case_id"]] = r["proxy_grade"]
    output = out / "routing_observations.jsonl"
    # Do not overwrite any completed or interrupted run on rerun.
    if output.exists():
        archive = out / "previous_runs"
        archive.mkdir(exist_ok=True)
        count = len(list(archive.glob("run_*")))+1
        run_dir = archive / f"run_{count:03d}"
        run_dir.mkdir()
        for name in ("routing_observations.jsonl", "observations.jsonl", "final_manifest.json", "metrics_by_task.csv",
                     "fusion_comparison.csv", "fusion_efficiency.csv", "paired_differences.csv", "run_status.json",
                     "error_taxonomy.csv", "derived_regression.jsonl"):
            if (out / name).exists():
                (out / name).rename(run_dir / name)
    freeze(root, out, records)
    engine = Retrieval(root)
    observations = []
    try:
        texts = list(dict.fromkeys(request_for(q)["text"] for q in selected))
        engine.index.cache.update(zip(texts, encode(texts, engine.index.cfg["embedding"])))
        for qi, q in enumerate(selected):
            request = request_for(q)
            # Deterministic rotation reduces systematic first-method cache advantage.
            methods = list(METHODS)
            offset = qi % len(methods)
            for method in methods[offset:] + methods[:offset]:
                options = METHODS[method]
                if "text_method" in options and q["task_category"] != "normative_clause":
                    continue
                row = dict(query_id=q["query_id"], group_id=q["group_id"], split=split,
                           task_category=q["task_category"], method=method, label_origin=q["label_origin"])
                start = perf_counter()
                try:
                    if "text_method" in options:
                        hits = search_with_clause_expansion(engine.index, {}, request["text"],
                            method_id=options["text_method"], cutoff=request.get("as_of_date"),
                            standard=request.get("standard"), strict=request["knowledge_time_mode"] == "strict_as_of", limit=8)
                        result = dict(retrieved_clauses=hits)
                    elif options.get("legacy"):
                        result = engine.query(**request)
                    else:
                        result = execute_adaptive_or_upgraded_fusion(engine, **request, **options)
                    result = bound_context(result)
                    trace = result.get("route_trace", {})
                    expected_channel = {"normative_clause": "standard_text", "similar_case": "case_retrieval",
                                        "multi_hop": "knowledge_graph", "multi_source": "structured_facts"}[q["task_category"]]
                    invoked = set(trace.get("channels_invoked", []))
                    if "knowledge_graph_sql" in invoked:
                        invoked.add("knowledge_graph")
                        invoked.remove("knowledge_graph_sql")
                    occurrences = evidence_occurrences(result)
                    row.update(score(q, result, labels), duration_ms=(perf_counter()-start)*1000,
                        backend_calls=trace.get("total_backend_calls"),
                        char_count=sum(len(c["raw_text"]) for c in result["retrieved_clauses"]),
                        required_channel_recall=float(expected_channel in invoked) if trace else None,
                        extra_channels=len(invoked - {expected_channel}) if trace else None,
                        duplicate_evidence_rate=1-len(set(occurrences))/len(occurrences) if occurrences else 0.0,
                        returned_ids=sorted(evidence_ids(result)), route_trace=trace,
                        rule_trace=result.get("rule_trace", []), derived_assertions=result.get("derived_assertions", []),
                        missing_information=result.get("missing_information", []),
                        graph_status=result["graph"]["status"],
                        status="inherited_reference_regression")
                except Exception as exc:
                    row.update(error=f"{type(exc).__name__}: {exc}", duration_ms=(perf_counter()-start)*1000)
                observations.append(row)
                with output.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            print(f"P{stage} {qi+1}/{len(selected)} {q['query_id']}", flush=True)
        if stage == 16:
            module = load_script(root, "evaluate_reasoning.py")
            dk_rows = []
            for q in records:
                if q["split"] != "test" or q["task_category"] != "derived_knowledge":
                    continue
                try:
                    result, duration = module._run_dk_from_sql(engine.db, engine, q)
                    dk_rows.append(dict(query_id=q["query_id"], group_id=q["group_id"], expected=q["expected_status"],
                        actual=result["derivation_status"], correct=result["derivation_status"] == q["expected_status"],
                        result=result, duration_ms=duration, evidence_scope="P12_known_question_regression"))
                except Exception as exc:
                    dk_rows.append(dict(query_id=q["query_id"], expected=q["expected_status"], actual=None,
                                        error=f"{type(exc).__name__}: {exc}"))
            write_jsonl(out / "derived_regression.jsonl", dk_rows)
    finally:
        engine.close()
    summarize(out, observations)
    write_jsonl(out / "observations.jsonl", observations)
    errors = [r for r in observations if r.get("error")]
    write_csv(out / "error_taxonomy.csv", [dict(query_id=r["query_id"], method=r["method"],
        category="execution_error" if r.get("error") else "incomplete_reference_evidence",
        detail=r.get("error",r.get("metric_scope"))) for r in observations if r.get("error") or r.get("complete_pass") == 0])
    write_json(out / "run_status.json", dict(questions=len(selected), observations=len(observations),
        execution_errors=len(errors), formal_scientific_gate="BLOCKED",
        reason="Previously exposed stage benchmarks; missing independent engineering and relation review",
        hypothesis_status="NOT_EVALUABLE_INDEPENDENTLY", default_strategy="legacy"))
    print(f"P{stage}: {len(observations)} observations; {len(errors)} execution errors", flush=True)
    return observations
