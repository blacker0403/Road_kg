import csv
import json
from collections import Counter
from hashlib import sha256

from ..agent_v5 import domain_search
from ..agent_v6.evidence_graph import EmbeddedKnowledgeGraph, pack_normative_subgraph
from ..agent_v6.knowledge_index import _standards
from . import RESEARCH, ROOT
from .schemas import Governance

EDGES = ROOT / "ontology/clause_edge_reviews_v4.jsonl"
SIGNOFF = EDGES.with_name("normative_signoff_v4_3.jsonl")
AUDIT = RESEARCH / "knowledge_v4_3/normative_v4_3_audit.json"
PENDING = AUDIT.with_name("pending_clause_edges_v4_3.csv")
BLOCKED = {"JTG 5211-2024": 141, "GD-ADMIN-MEASURES": 56, "GD-APPENDIX-A-COST": 10}


def records(path):
    return list(map(json.loads, path.read_bytes().splitlines()))


def pending():
    with PENDING.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def run(providers):
    result = Governance()
    old, prior, corpus = map(_standards, ("v4_1", "v4_2", "v4_3"))
    graph = EmbeddedKnowledgeGraph(corpus)
    audit = json.loads(AUDIT.read_bytes())
    queued = pending()
    counts = {
        "v4_1": len(old.rows),
        "v4_2_approved": len(prior.rows),
        "v4_3": len(corpus.rows),
        "quarantined": len(corpus.quarantine),
        "approved_edges": len(graph.approved_edges),
        "pending_edges": len(queued),
    }
    result.check(
        "inventory",
        counts,
        {
            "v4_1": 2468,
            "v4_2_approved": 2816,
            "v4_3": 3091,
            "quarantined": 207,
            "approved_edges": 44,
            "pending_edges": 240,
        },
    )
    result.check("quarantine_partition", dict(Counter(corpus.quarantine.values())), BLOCKED)
    hashes = {
        "input": prior.corpus_path,
        "output": corpus.corpus_path,
        "signoff": SIGNOFF,
        "approved_edges": EDGES,
        "pending_edges": PENDING,
    }
    result.check(
        "audit_hashes",
        [k for k, p in hashes.items() if sha256(p.read_bytes()).hexdigest() != audit[k + "_sha256"]],
        [],
    )
    bad = [
        r["id"]
        for r in corpus.rows
        if not (
            r["source_locator"].startswith("data/standard/")
            and domain_search.check_span(r["source_locator"], r.get("verbatim_text", r["raw_text"]), ROOT)
        )
    ]
    result.check("verbatim_mismatches", len(bad), detail=bad)
    signed = records(SIGNOFF)
    before = {
        r["id"]: r
        for r in records(prior.corpus_path)
        if r["retrieval_tier"] == "verbatim_verified_pending_human_signoff"
    }
    promoted = {k for k, r in corpus.by_id.items() if r.get("signed_off_by")}
    errors = []
    for s in signed:
        k = s["clause_id"]
        r = corpus.by_id.get(k, {})
        if not (
            k in before
            and s["reviewer"] == r.get("signed_off_by") == audit["signed_off_by"]
            and s["decision"] == "approved"
            and s["verification_basis"] == r["verification_basis"]
            and sha256(r["raw_text"].encode()).hexdigest() == s["clause_content_sha256"]
            and all(
                s[f] == before[k][f] == r[f]
                for f in ("clause_number", "standard_code", "source_locator", "clause_content_sha256")
            )
        ):
            errors.append(k)
    result.check("signoff_count", len(signed), 275)
    result.check(
        "signoff_binding",
        len(before) == 275 and promoted == before.keys() == {s["clause_id"] for s in signed} and not errors,
        True,
        errors,
    )
    approved = {
        (e["edge_id"], e["from_clause_id"], e["to_id"])
        for e in records(EDGES)
        if e["review_status"] == "approved"
    }
    result.check(
        "reviewed_projection",
        {(e["edge_id"], e["from_id"], e["to_id"]) for e in graph.approved_edges} == approved,
        True,
    )
    index = providers.index("v4_3", dense=False, rerank=False, pcst=True)
    probes = result.tables["quarantine"] = []
    for code in BLOCKED:
        out = index.lookup_normative_clauses(code + " 适用范围", top_k=10)
        probes.append(
            {
                "code": code,
                "ids": [r["clause_id"] for r in out.rows],
                "issues": [i["code"] for i in out.issues],
            }
        )
    result.check(
        "quarantine_leakage", [p for p in probes if p["ids"] or "standard_quarantined" not in p["issues"]], []
    )
    ids = {e["edge_id"] for e in queued}
    pairs = {(e["from_clause_id"], e["to_id"]) for e in queued}
    result.check(
        "pending_inventory",
        len(ids) == len(pairs) == 240
        and all(
            e["review_status"] == "pending_review" and e["from_clause_id"] in corpus.by_id for e in queued
        ),
        True,
    )
    paths = result.tables["pending_sources"] = []
    for key in sorted({a for a, _ in pairs}):
        pack = pack_normative_subgraph([key], graph, max_hops=2)
        leaked = [e for e in pack["edges"] if e["edge_id"] in ids or (e["from_id"], e["to_id"]) in pairs]
        paths.append({"source": key, "traversed": [e["edge_id"] for e in pack["edges"]], "leaked": leaked})
    result.check("pending_traversals", [p for p in paths if p["leaked"]], [])
    temporal = result.tables["temporal"] = []
    for year in (2018, 2020, 2022):
        for query in sorted(set(corpus.edges) | set(corpus.rules)) + [
            "沥青路面病害",
            "养护决策目标",
            "结构强度",
        ]:
            rows = index.lookup_normative_clauses(query, top_k=5, as_of_year=year, expand_neighbors=True).rows
            seen = []
            for r in rows:
                seen.append((r.get("subgraph_role", "seed"), r["clause_id"], r["effective_year"]))
                for n in r.get("neighbors", []):
                    seen.append(("neighbor", n["clause_id"], corpus.by_id[n["clause_id"]]["effective_year"]))
                for e in r.get("related_edges", []):
                    seen.append(("edge", e["to_id"], corpus.by_id[e["to_id"]]["effective_year"]))
                for rule in r["matched_rules"]:
                    seen.append(("rule", rule["rule_id"], max(rule["effective_year"], rule["evidence_year"])))
            temporal.append(
                {
                    "year": year,
                    "query": query,
                    "checked": dict(Counter(x[0] for x in seen)),
                    "violations": [x for x in seen if x[2] > year],
                }
            )
    result.check("future_evidence", [t for t in temporal if t["violations"]], [])
    result.kpis = dict(
        **counts,
        signed=len(signed),
        verified=len(corpus.rows) - len(bad),
        mismatches=len(bad),
        pending_sources=len(paths),
        pending_traversals=sum(len(p["leaked"]) for p in paths),
        quarantined_hits=sum(len(p["ids"]) for p in probes),
        temporal_probes=len(temporal),
        future_nodes=sum(len(t["violations"]) for t in temporal),
    )
    return result
