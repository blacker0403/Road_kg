import json
import re
from collections import Counter
from time import perf_counter

import numpy as np

from ..agent_v6.evidence_graph import EmbeddedKnowledgeGraph, pack_normative_subgraph
from ..agent_v6.knowledge_index import _standards, _unit_vectors, _vectors
from . import CONFIG
from .eval_k1_governance import BLOCKED, EDGES, pending, records
from .schemas import Normative
from .stats import aggregate, compare, scores, wilson

SPARSE, DENSE, HYBRID, RERANK, GREEDY, PCST = ARMS = (
    "M1_sparse",
    "M2_dense_only",
    "M3_hybrid_rrf",
    "M4_rrf_rerank",
    "M5_rerank_greedy_graph",
    "M6_rerank_online_pcst",
)
VERSIONS = {"v4_3": "v4_3", "v4_1": "v4_1", "v4_2_approved": "v4_2"}
BUDGET = 3200
METRICS = tuple(scores([], ["gold"]))
COMPLETENESS = ("node_complete_rate", "edge_chain_hit_rate")
STRATA = ("explicit_locator", "implicit_engineering", "multihop_subgraph", "negative_boundary")


def validate_implicit(text):
    # The authored implicit set needs no numeric literals or citation symbols.
    if re.search(
        r"JTG|GD-|CLS_|§|\d|第[一二三四五六七八九十百]+条|(?:表|公式)[一二三四五六七八九十]",
        text,
        re.IGNORECASE,
    ):
        raise ValueError(f"Implicit question contains a locator: {text}")


def load_suite():
    suite = json.loads((CONFIG / "normative_eval_v4_3.json").read_bytes())
    explicit = json.loads((CONFIG.parent / "knowledge_v4_2/corpus_completeness_queries.json").read_bytes())[
        "queries"
    ]
    if suite[STRATA[0]] != explicit or [len(suite[s]) for s in STRATA] != [24, 36, 20, 16]:
        raise ValueError("Continuity or suite size")
    corpus = _standards("v4_3")
    edges = {e["edge_id"]: e for e in records(EDGES) if e["review_status"] == "approved"}
    items = [dict(q, stratum=s) for s in STRATA for q in suite[s]]
    if len({q["query_id"] for q in items}) != 96:
        raise ValueError("Duplicate query ID")
    counts = Counter(q["standard_code"] for q in suite[STRATA[1]])
    codes = {r["standard_code"] for r in corpus.rows}
    if counts.keys() != codes or not set(counts.values()) <= {4, 5}:
        raise ValueError("Implicit coverage")
    hops = suite[STRATA[2]]
    negative = suite[STRATA[3]]
    if (
        {len(q["edge_ids"]) for q in hops} != {1, 2}
        or {rel for q in hops for rel in q["relations"]} != {e["relation_type"] for e in edges.values()}
        or Counter(q["boundary"] for q in negative) != {"temporal": 4, "edition_scope": 4, "quarantine": 8}
        or {q["standard_code"] for q in negative if q["boundary"] == "quarantine"} != BLOCKED.keys()
    ):
        raise ValueError("Graph or boundary coverage")
    for q in items:
        s, code = q["stratum"], q["standard_code"]
        if s == STRATA[1]:
            validate_implicit(q["query"])
        if s == STRATA[3]:
            if q["expected_clause_ids"] or code not in q["query"]:
                raise ValueError(q["query_id"])
            if q["boundary"] == "quarantine":
                if code not in BLOCKED or q["expected_issue"] != "standard_quarantined":
                    raise ValueError(q["query_id"])
                continue
            r = corpus.by_id[q["blocked_clause_id"]]
            if (
                not corpus._anchor(r["id"])
                or r["standard_code"] != code
                or r["clause_number"] not in q["query"]
                or (q["boundary"] == "temporal" and not q["as_of_year"] == 2022 < r["effective_year"])
                or (q["boundary"] == "edition_scope" and q["scope"] not in codes - {code})
            ):
                raise ValueError(q["query_id"])
            continue
        if s == STRATA[2]:
            chain = [q["seed_clause_id"]]
            for eid, rel in zip(q["edge_ids"], q["relations"], strict=True):
                edge = edges[eid]
                if (edge["from_clause_id"], edge["relation_type"]) != (chain[-1], rel):
                    raise ValueError(eid)
                chain.append(edge["to_id"])
            if not 2 <= len(chain) <= 3 or chain != q["required_clause_ids"] or "CLS_" in q["query"]:
                raise ValueError(q["query_id"])
        else:
            chain = q["expected_clause_ids"]
        cards = [corpus._anchor(k) for k in chain]
        if (
            not all(cards)
            or cards[0]["standard"] != code
            or s != STRATA[2]
            and cards[0]["source_locator"] != q["source_locator"]
        ):
            raise ValueError(q["query_id"])
        q["gold"] = chain
    return items


def dense_only(corpus, provider, q):
    vector = _unit_vectors(provider.encode([q["query"]]), 1)[0]
    matrix = _vectors(provider, corpus.corpus.texts, vector, corpus.corpus.digest)
    order = np.argsort(-(matrix @ vector), kind="stable")
    # No lexical filters on scored queries. Negative controls test typed scope only.
    ids = []
    for i in order:
        r = corpus.rows[i]
        if q.get("boundary") and (
            r["standard_code"] != q["standard_code"]
            or r["standard_code"] != q.get("scope", r["standard_code"])
            or not corpus.eligible(r["id"], q.get("as_of_year"))
        ):
            continue
        ids.append(r["id"])
        if len(ids) == 10:
            break
    return ids


def pack(graph, seeds, arm):
    if arm == PCST:
        out = pack_normative_subgraph(seeds, graph, char_budget=BUDGET, max_hops=2)
        return (
            [n["clause_id"] for n in out["nodes"] if not n.get("metadata_only")],
            out["edges"],
            out["used_chars"],
        )
    queue = [(k, 0, None) for k in seeds]
    ids, edges, used = [], [], 0
    for key, depth, edge in queue:
        if key in ids or not graph.eligible(key) or not (card := graph.corpus._anchor(key)):
            continue
        size = len(card["text"])
        if used + size > BUDGET:
            continue
        ids.append(key)
        used += size
        if edge:
            edges.append(edge)
        if arm == GREEDY and depth < 2:
            queue.extend((e["to_id"], depth + 1, e) for e in graph.approved_from(key))
    return ids, edges, used


def packing_rows(q, graph, seeds, track, forbidden, seed_ms=0.0):
    required_edges = q.get("edge_ids", [])
    for arm in (RERANK, GREEDY, PCST):
        start = perf_counter()
        ids, edges, chars = pack(graph, seeds, arm)
        elapsed = 1000 * (perf_counter() - start)
        hits = len(set(q["gold"]) & set(ids))
        complete = hits == len(q["gold"])
        # Score only traversed arcs. Two independently retrieved seeds do not establish a link.
        traversed = {(e["edge_id"], e["from_id"], e["to_id"]) for e in edges}
        missing_edges = [
            eid
            for i, eid in enumerate(required_edges)
            if (eid, q["gold"][i], q["gold"][i + 1]) not in traversed
        ]
        yield {
            "query_id": q["query_id"],
            "stratum": q["stratum"],
            "standard": q["standard_code"],
            "track": track,
            "arm": arm,
            "seeds": seeds,
            "packed_ids": ids,
            "edges": edges,
            "used_chars": chars,
            "required": len(q["gold"]),
            "hits": hits,
            "required_edge_ids": required_edges,
            "missing_edge_ids": missing_edges,
            "node_complete_rate": int(complete),
            "edge_chain_hit_rate": int(complete and not missing_edges),
            "retained": len(set(seeds) & set(ids)),
            "pending": sum((e["from_id"], e["to_id"]) in forbidden for e in edges),
            "quarantine": sum(k not in graph.corpus.by_id for k in ids),
            "latency_ms": seed_ms + elapsed,
            **scores(ids, q["gold"]),
        }


def pack_summary(rows, **labels):
    total = lambda key: sum(r[key] for r in rows)
    seeds = sum(len(r["seeds"]) for r in rows)
    return aggregate(rows, [*COMPLETENESS, *METRICS], **labels) | {
        "micro_recall": total("hits") / total("required"),
        "required": total("required"),
        "hits": total("hits"),
        "anchors_per_1k": 1000 * total("hits") / max(1, total("used_chars")),
        "seed_retention": total("retained") / max(1, seeds),
        "pending": total("pending"),
        "quarantine": total("quarantine"),
        "edge_query_count": sum(bool(r["required_edge_ids"]) for r in rows),
        "node_complete_ci95": wilson(total("node_complete_rate"), len(rows)),
        "edge_chain_hit_ci95": wilson(total("edge_chain_hit_rate"), len(rows)),
    }


def _groups(rows):
    yield "all", "all", rows
    for field in ("stratum", "standard"):
        for value in sorted({r[field] for r in rows}):
            yield field, value, [r for r in rows if r[field] == value]


def _summaries(t):
    rows, packing = t["retrieval"], t["packing"]
    tables, packed, contrasts = [], [], []

    def pick(version, arm, common=False):
        return [
            r
            for r in rows
            if r["version"] == version and r["arm"] == arm and (not common or r["stratum"] in STRATA[:2])
        ]

    for v in VERSIONS:
        for arm in ARMS[:4]:
            for group, value, batch in _groups(pick(v, arm)):
                if batch:
                    tables.append(aggregate(batch, METRICS, version=v, arm=arm, group=group, value=value))
            if v != "v4_3" and arm != DENSE:
                contrasts.extend(
                    compare(
                        pick("v4_3", arm, True),
                        pick(v, arm),
                        METRICS,
                        method_arm=arm,
                        reference=arm,
                        contrast="v4_3 - " + v,
                        track="common_60",
                    )
                )
    for arm in (SPARSE, HYBRID, RERANK):
        tables.append(
            aggregate(
                pick("v4_3", arm, True), METRICS, version="v4_3", arm=arm, group="common", value="common_60"
            )
        )
    for a, b in ((HYBRID, SPARSE), (RERANK, HYBRID), (RERANK, DENSE)):
        contrasts.extend(
            compare(
                pick("v4_3", a),
                pick("v4_3", b),
                METRICS,
                method_arm=a,
                reference=b,
                contrast=a + " - " + b,
                track="retrieval_80",
            )
        )
    for track in ("end_to_end", "oracle_seed"):
        by_arm = {a: [r for r in packing if r["track"] == track and r["arm"] == a] for a in ARMS[3:]}
        for arm, part in by_arm.items():
            for group, value, batch in _groups(part):
                packed.append(pack_summary(batch, arm=arm, track=track, group=group, value=value))
        for ref in (RERANK, GREEDY):
            for scope in ["all", "multihop_subgraph"] if track == "end_to_end" else ["all"]:

                def select(a, groups=by_arm, stratum=scope):
                    return [r for r in groups[a] if stratum == "all" or r["stratum"] == stratum]

                contrasts.extend(
                    compare(
                        select(PCST),
                        select(ref),
                        ["micro_recall", *COMPLETENESS, *METRICS],
                        method_arm=PCST,
                        reference=ref,
                        contrast=PCST + " - " + ref,
                        track=track + "/" + scope,
                    )
                )
    t.update(ablation=tables, packing_summary=packed, contrasts=contrasts)


def run(providers):
    suite = load_suite()
    result = Normative()
    t = result.tables
    t.update(queries=suite, retrieval=[], packing=[], boundaries=[])
    forbidden = {(e["from_clause_id"], e["to_id"]) for e in pending()}
    errors = []
    for label, version in VERSIONS.items():
        corpus = _standards(version)
        graph = EmbeddedKnowledgeGraph(corpus)
        indexes = {
            a: providers.index(version, dense=a != SPARSE, rerank=a in (RERANK, PCST), pcst=a == PCST)
            for a in (SPARSE, HYBRID, RERANK, PCST)
        }
        # Prepare embeddings outside the timed queries.
        vec = _unit_vectors(providers.encoder.encode(["沥青路面"]), 1)[0]
        _vectors(providers.encoder, corpus.corpus.texts, vec, corpus.corpus.digest)
        print(f"K-E2 {label} {len(corpus.rows)}", flush=True)
        for q in suite:
            if label != "v4_3" and q["stratum"] not in STRATA[:2]:
                continue
            base = {
                "query_id": q["query_id"],
                "stratum": q["stratum"],
                "standard": q["standard_code"],
                "version": label,
            }
            for arm in ARMS[:4]:
                if arm == DENSE and label != "v4_3":
                    continue
                start = perf_counter()
                issues = []
                if arm == DENSE:
                    ids = dense_only(corpus, providers.encoder, q)
                else:
                    out = indexes[arm].lookup_normative_clauses(
                        q["query"], top_k=10, standard_code=q.get("scope"), as_of_year=q.get("as_of_year")
                    )
                    ids = [r["clause_id"] for r in out.rows]
                    issues = [i["code"] for i in out.issues]
                    if (
                        any("unavailable" in i for i in issues)
                        or any(("dense" in r["retrieval_channels"]) != (arm != SPARSE) for r in out.rows)
                        or bool(out.metrics["reranked_count"]) != bool(ids and arm == RERANK)
                    ):
                        errors.append(dict(**base, arm=arm, issues=issues))
                ms = 1000 * (perf_counter() - start)
                row = dict(**base, arm=arm, retrieved_ids=ids, issues=issues, latency_ms=ms)
                if "boundary" in q:
                    good = not ids and (
                        arm == DENSE or not q.get("expected_issue") or q["expected_issue"] in issues
                    )
                    t["boundaries"].append(dict(**row, boundary=q["boundary"], passed=good))
                else:
                    t["retrieval"].append(dict(**row, gold=q["gold"], **scores(ids, q["gold"])))
            if label != "v4_3":
                continue
            if "boundary" in q:
                for arm in (GREEDY, PCST):
                    start = perf_counter()
                    idx = indexes[PCST if arm == PCST else RERANK]
                    out = idx.lookup_normative_clauses(
                        q["query"],
                        top_k=3,
                        standard_code=q.get("scope"),
                        as_of_year=q.get("as_of_year"),
                        expand_edges=False,
                    )
                    seeds = [r["clause_id"] for r in out.rows]
                    ids, edges, _ = pack(graph, seeds, arm)
                    issues = [i["code"] for i in out.issues]
                    good = (
                        not seeds
                        and not ids
                        and not edges
                        and (not q.get("expected_issue") or q["expected_issue"] in issues)
                    )
                    t["boundaries"].append(
                        dict(
                            **base,
                            arm=arm,
                            retrieved_ids=ids,
                            issues=issues,
                            seeds=seeds,
                            latency_ms=1000 * (perf_counter() - start),
                            boundary=q["boundary"],
                            passed=good,
                        )
                    )
                continue
            # top_k changes production rerank depth (20 vs 40). Obtain a fresh shared top-3.
            start = perf_counter()
            out = indexes[PCST].lookup_normative_clauses(q["query"], top_k=3, expand_edges=False)
            ms = 1000 * (perf_counter() - start)
            seeds = [r["clause_id"] for r in out.rows]
            if (
                out.issues
                or not out.metrics["reranked_count"]
                or any("dense" not in r["retrieval_channels"] for r in out.rows)
            ):
                errors.append(dict(**base, arm=PCST, issues=out.issues))
            t["packing"].extend(packing_rows(q, graph, seeds, "end_to_end", forbidden, ms))
            if "seed_clause_id" in q:
                t["packing"].extend(packing_rows(q, graph, [q["seed_clause_id"]], "oracle_seed", forbidden))
        providers.telemetry()
    result.check("channels", errors, [])
    result.check("boundary_leakage", [r for r in t["boundaries"] if not r["passed"]], [])
    result.check(
        "packing_integrity",
        [r for r in t["packing"] if r["pending"] or r["quarantine"] or r["used_chars"] > BUDGET],
        [],
    )
    result.check(
        "retrieval_quarantine",
        [
            r
            for r in t["retrieval"]
            if r["version"] == "v4_3" and any(k not in _standards("v4_3").by_id for k in r["retrieved_ids"])
        ],
        [],
    )
    _summaries(t)
    result.kpis = {
        "questions": len(suite),
        "scored": 80,
        "boundaries": len(t["boundaries"]),
        "boundary_failures": sum(not r["passed"] for r in t["boundaries"]),
        "ablation": [r for r in t["ablation"] if r["group"] == "all"],
        "packing": [r for r in t["packing_summary"] if r["group"] == "all"],
        "multihop_packing": [
            r for r in t["packing_summary"] if r["group"] == "stratum" and r["value"] == STRATA[2]
        ],
    }
    return result
