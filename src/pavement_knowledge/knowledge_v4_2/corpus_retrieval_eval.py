"""Exp-K3b on Apple Silicon. Run with python -m pavement_knowledge.knowledge_v4_2.corpus_retrieval_eval."""
from __future__ import annotations

import json
from math import log2
import os
from pathlib import Path
from statistics import fmean
from time import perf_counter

import torch

from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.knowledge_index import (
    KnowledgeIndex, LocalBGE, _DEFAULT_CACHE, _model, _setting, _standards,
    _unit_vectors, _vectors, model_path,
)
from pavement_knowledge.agent_v6.schemas import canonical
from pavement_knowledge.core.hashing import digest, sha256
from pavement_knowledge.core.io import write_csv, write_json

from . import CONFIG, ROOT

QUERIES = CONFIG.with_name("corpus_completeness_queries.json")
OUT = ROOT / "results/research/knowledge_v4_2"
STEM = "exp_k3b_corpus_retrieval"
ARMS = (
    ("v4_1", "v4_1", False, 2468),
    ("v4_2_approved", "v4_2", False, 2816),
    ("v4_2", "v4_2", True, 3091),
)
PENDING_ONLY_STANDARDS = {"JTG 5210-2018", "JTG/T 5521-2019"}
PROBE_STANDARDS = {"JTG 5211-2024", "GD-APPENDIX-A-COST"}
MODES = ("sparse", "hybrid", "reranked")
METRICS = ("recall_at_1", "recall_at_3", "recall_at_5", "recall_at_10", "mrr_at_10", "ndcg_at_3")


def _telemetry(model: LocalBGE) -> dict:
    name = "bge-reranker-v2-m3" if model.reranker else "bge-m3"
    if (model_path(model.reranker).name != name or model.device != "mps"
            or model.dtype != torch.float16 or model.fallbacks != 0
            or any(p.device.type != "mps" or p.dtype != torch.float16 for p in model.model.parameters())):
        raise RuntimeError(f"{name} must remain on MPS in float16 with zero fallbacks")
    return dict(model=name, device=model.device, dtype=str(model.dtype), fallbacks=model.fallbacks,
                fingerprint=model.fingerprint)


def _warm_cache(standards, encoder, vector):
    """Use the production cache writer and verify the corresponding on-disk artifact."""
    corpus = standards.corpus
    key = digest(canonical([encoder.fingerprint, corpus.digest]))
    path = _setting("PK_V6_EMBED_CACHE_DIR", _DEFAULT_CACHE).resolve() / f"{key}.npy"
    existed = path.is_file()
    started = perf_counter()
    vectors = _vectors(encoder, corpus.texts, vector, corpus.digest)
    torch.mps.synchronize()
    elapsed = perf_counter() - started
    _telemetry(encoder)
    return dict(corpus_size=len(standards.rows), corpus_sha256=standards.corpus_sha256,
                include_verbatim_verified_pending=standards.include_verbatim_verified_pending,
                approved=standards.inventory["approved"],
                pending_searchable=sum(r["review_status"] == "pending_review" for r in standards.rows),
                index_sha256=corpus.digest, cache_key_sha256=key, cache_file_sha256=sha256(path),
                cache_preexisting=existed, cache_shape=list(vectors.shape), cache_prepare_s=elapsed)


def _scores(rank: int | None) -> dict:
    """Each scored question has one exact gold clause. Missing top-10 ranks score zero."""
    return {f"recall_at_{k}": int(rank is not None and rank <= k) for k in (1, 3, 5, 10)} | {
        "mrr_at_10": 1 / rank if rank and rank <= 10 else 0.0,
        "ndcg_at_3": 1 / log2(rank + 1) if rank and rank <= 3 else 0.0,
    }


def _retrieve(index, standards, arm, mode, item, *, probe):
    # Pass only the original text to the public lookup, with no gold filters.
    started = perf_counter()
    result = index.lookup_normative_clauses(item["query"], top_k=10)
    elapsed = (perf_counter() - started) * 1000
    ids = [row["clause_id"] for row in result.rows]
    issues = [issue["code"] for issue in result.issues]
    reranked = result.metrics["reranked_count"]
    qid = item["query_id"]
    pending_quarantined = (
        not probe and standards.corpus_version == "v4_2"
        and not standards.include_verbatim_verified_pending
        and item["standard_code"] in PENDING_ONLY_STANDARDS
    )
    expected_issues = ["standard_quarantined"] if (probe or pending_quarantined) else []
    if issues != expected_issues or ((probe or pending_quarantined) and ids):
        raise RuntimeError(f"{qid}: unexpected retrieval issues {issues} or quarantine leakage")
    if any(key not in standards.by_id or not row["anchor_verified"]
           for key, row in zip(ids, result.rows, strict=True)):
        raise RuntimeError(f"{qid}: unverified or quarantined result")
    if (any(("dense" in r["retrieval_channels"]) != (mode != "sparse") for r in result.rows)
            or bool(reranked) != (mode == "reranked" and bool(ids))):
        raise RuntimeError(f"{qid}: retrieval channels disagree with {mode}")
    gold = None if probe else item["expected_clause_ids"][0]
    rank = ids.index(gold) + 1 if gold in ids else None
    scores = dict.fromkeys(METRICS) if probe else _scores(rank)
    return dict(arm=arm, corpus_version=arm, mode=mode, query_id=qid,
                standard_code=item["standard_code"], quarantine_probe=probe, gold_clause_id=gold,
                gold_in_corpus=None if probe else gold in standards.by_id, rank_at_10=rank,
                **scores, retrieved_ids=ids, review_statuses=[r["review_status"] for r in result.rows],
                reranked_count=reranked, issues=issues,
                quarantine_leakage_count=len(ids) if probe else 0, latency_ms=elapsed)


def _aggregate(rows):
    return dict(queries=len(rows), gold_in_corpus=sum(r["gold_in_corpus"] for r in rows),
                **{key: fmean(r[key] for r in rows) for key in METRICS})


def _summarize(rows):
    scored = [r for r in rows if not r["quarantine_probe"]]
    codes = sorted({r["standard_code"] for r in scored})
    return dict(**_aggregate(scored), quarantine_probes=len(rows) - len(scored),
                quarantine_leakage_count=sum(r["quarantine_leakage_count"] for r in rows),
                queries_with_results=sum(bool(r["retrieved_ids"]) for r in scored),
                reranked_candidates=sum(r["reranked_count"] for r in scored),
                mean_query_ms=fmean(r["latency_ms"] for r in scored),
                total_lookup_s=sum(r["latency_ms"] for r in rows) / 1000,
                by_standard={c: _aggregate([r for r in scored if r["standard_code"] == c]) for c in codes})


def _gains(old, new):
    def delta(a, b):
        return {key: b[key] - a[key] for key in METRICS}

    return dict(**delta(old, new), by_standard={
        code: delta(old["by_standard"][code], values) for code, values in new["by_standard"].items()})


def run_exp_k3b():
    """Return per-query rows and the summary after all nine real retrieval arms pass."""
    started = perf_counter()
    if not torch.backends.mps.is_available() or os.getenv("PYTORCH_ENABLE_MPS_FALLBACK", "0") != "0":
        raise RuntimeError("Exp-K3b requires MPS with PyTorch CPU fallback disabled")
    suite = json.loads(QUERIES.read_text(encoding="utf-8"))
    queries, probes = suite["queries"], suite["quarantine_probes"]
    if (len(queries) != 24 or len(probes) != 4 or len({q["query_id"] for q in queries + probes}) != 28
            or any(len(q["expected_clause_ids"]) != 1 for q in queries)
            or {q["standard_code"] for q in probes} != PROBE_STANDARDS
            or any(q["expected_clause_ids"] or q["expected_issue"] != "standard_quarantined" for q in probes)):
        raise ValueError("Unexpected Exp-K3b question set")

    encoder, reranker = _model(), _model(True)
    _telemetry(encoder)
    _telemetry(reranker)
    warmup = "路面养护"
    vector = _unit_vectors(encoder.encode([warmup]), 1)[0]
    reranker.score(warmup, [warmup])
    torch.mps.synchronize()
    model_setup_s = perf_counter() - started
    records, corpora, metrics = [], {}, {}
    for arm, version, include_pending, size in ARMS:
        before = perf_counter()
        indexes = {mode: KnowledgeIndex(
            corpus_version=version, include_verbatim_verified_pending=include_pending,
            dense_provider=encoder, reranker_provider=reranker,
            flags=FeatureFlags(enable_dense_retrieval=mode != "sparse", enable_reranker=mode == "reranked"),
        ) for mode in MODES}
        standards = indexes["sparse"].standards or _standards()
        if len(standards.rows) != size or sha256(standards.corpus_path) != standards.corpus_sha256:
            raise ValueError(f"{arm}: unexpected corpus size or stale index")
        if version == "v4_2":
            if standards.inventory["approved"] != 2816 or standards.include_verbatim_verified_pending is not include_pending:
                raise ValueError(f"{arm}: unexpected approved inventory or pending flag")
            for item in queries:
                if not include_pending and item["standard_code"] in PENDING_ONLY_STANDARDS:
                    continue
                card = standards._anchor(item["expected_clause_ids"][0])
                if not card or (card["standard"], card["source_locator"]) != (
                        item["standard_code"], item["source_locator"]):
                    raise ValueError(f"Invalid target for {item['query_id']}")
        index_setup_s = perf_counter() - before
        print(f"{arm}: preparing {size} clause embeddings on MPS", flush=True)
        corpora[arm] = _warm_cache(standards, encoder, vector) | dict(
            corpus_version=version, index_setup_s=index_setup_s)
        metrics[arm] = {}
        for mode, index in indexes.items():
            rows = [_retrieve(index, standards, arm, mode, item, probe=probe)
                    for probe, group in ((False, queries), (True, probes)) for item in group]
            _telemetry(encoder)
            _telemetry(reranker)
            records.extend(rows)
            summary = metrics[arm][mode] = _summarize(rows)
            print(f"{arm} {mode}: Recall@10={summary['recall_at_10']:.6f}, "
                  f"leakage={summary['quarantine_leakage_count']}", flush=True)
    if (len({c["corpus_sha256"] for c in corpora.values()}) != 2
            or any(len({c[key] for c in corpora.values()}) != 3
                   for key in ("index_sha256", "cache_key_sha256", "cache_file_sha256"))):
        raise RuntimeError("Corpus or embedding cache collision")
    report = dict(
        experiment="Exp-K3b", runner_sha256=sha256(Path(__file__)),
        index_code_sha256=sha256(ROOT / "src/pavement_knowledge/agent_v6/knowledge_index.py"),
        queries_sha256=sha256(QUERIES), queries=len(queries), quarantine_probes=len(probes),
        top_k=10, max_rerank_candidates=40, torch_version=str(torch.__version__), mps_available=True,
        encoder=_telemetry(encoder), reranker=_telemetry(reranker), corpora=corpora, metrics=metrics,
        gains_v4_2_approved_minus_v4_1={m: _gains(metrics["v4_1"][m], metrics["v4_2_approved"][m]) for m in MODES},
        gains_v4_2_minus_v4_1={m: _gains(metrics["v4_1"][m], metrics["v4_2"][m]) for m in MODES},
        quarantine_leakage_count=sum(r["quarantine_leakage_count"] for r in records),
        scoring="Macro mean over 24 questions with one exact clause ID each. Missing independent anchors "
                "and top-10 misses score zero. Pending-only standards return standard_quarantined under "
                "v4_2_approved and score zero. Probes are checked separately. Query timings use warm caches.",
        model_setup_s=model_setup_s, total_s=perf_counter() - started,
    )
    return records, report


def write_results(out=OUT):
    records, report = run_exp_k3b()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / f"{STEM}.csv"
    write_csv(csv_path, records)
    report["csv_sha256"] = sha256(csv_path)
    write_json(out / f"{STEM}.json", report)
    return report


if __name__ == "__main__":
    write_results()
