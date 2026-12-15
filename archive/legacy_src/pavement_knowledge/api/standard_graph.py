"""Read-only queries against the published standards graph and its vector snapshot."""

from contextlib import contextmanager
from functools import cache
import json
from pathlib import Path
import re
import subprocess
from threading import Lock
from typing import Sequence

from neo4j import GraphDatabase, READ_ACCESS
from neo4j.exceptions import DriverError, Neo4jError
import numpy as np
from rank_bm25 import BM25Okapi

from pavement_knowledge.config import load_retrieval_settings
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig
from pavement_knowledge.knowledge_extraction.standard_graph import code_key
from pavement_knowledge.knowledge_extraction.standard_graph_sources import file_hash
from pavement_knowledge.knowledge_extraction.standard_graph_store import (
    load_settings,
    query_snapshot_vectors,
    verify_snapshot,
)
from pavement_knowledge.retrieval.chunking import DomainTokenizer
from pavement_knowledge.retrieval.model_client import get_model_client
from pavement_knowledge.retrieval.text import encode, read_lines


class StandardGraphUnavailable(RuntimeError):
    pass


_SNAPSHOT_ID = re.compile(r"normative_[0-9a-f]{24}")
_NODE = """{
    id: n.id, labels: labels(n), name: n.name,
    standard_code: n.standard_code, clause_number: n.clause_number,
    clause_type: n.clause_type, section_title: n.section_title,
    indicator_code: n.indicator_code, source_id: n.source_id,
    locator: coalesce(n.page_or_location, n.source_locator, n.relative_path),
    pdf_page: n.pdf_page, review_status: n.review_status
}"""
_EDGE = """{
    id: r.id, source: startNode(r).id, target: endNode(r).id,
    type: type(r), score: r.score, model: r.model, review_status: r.review_status,
    reasoning_enabled: r.reasoning_enabled, condition_summary: r.condition_summary,
    evidence: r.evidence_json
}"""


@cache
def _verified_model_file(path: Path, size: int, changed_ns: int, expected: str):
    return file_hash(path) == expected


class StandardGraphReader:
    def __init__(self, root):
        self.root = root
        self._vector_lock = Lock()
        self._bm25_cache: dict[str, tuple[DomainTokenizer, BM25Okapi, list[dict]]] = {}

    @contextmanager
    def _read(self):
        try:
            settings = load_settings(self.root)
            config = Neo4jConfig.from_env(self.root)
            database = settings["database"]
            if database in {"system", "neo4j", config.database} or not config.has_configured_credentials():
                raise StandardGraphUnavailable("独立规范图谱的 Neo4j 连接尚未配置。")
            with GraphDatabase.driver(
                config.uri, auth=(config.user, config.password), connection_timeout=3,
                connection_acquisition_timeout=5, notifications_min_severity="OFF",
            ) as driver:
                with driver.session(database=database, default_access_mode=READ_ACCESS) as session:
                    row = session.run(
                        "MATCH (c:NormativeCatalog {id:'normative'}) RETURN c.snapshot_id AS snapshot_id"
                    ).single()
                    snapshot = row["snapshot_id"] if row else ""
                    if not snapshot or not _SNAPSHOT_ID.fullmatch(snapshot):
                        raise StandardGraphUnavailable("规范图谱尚未发布有效快照。")
                    yield session, snapshot, self.root / settings["snapshots"] / snapshot
        except (Neo4jError, DriverError, OSError) as exc:
            raise StandardGraphUnavailable("独立规范图谱暂不可用，请检查 Neo4j 和已发布快照。") from exc

    def catalog(self):
        with self._read() as (session, snapshot, directory):
            standards = session.run(
                """
                MATCH (s:NormativeNode:Standard {snapshot_id:$sid})
                RETURN s.standard_code AS code,s.title AS title,s.review_status AS review_status
                ORDER BY code
                """, sid=snapshot,
            ).data()
            examples = session.run(
                """
                CALL {
                    MATCH (a:NormativeNode:Article {snapshot_id:$sid})-[:REFERENCES]->(t:Table)
                    WHERE t.pdf_page IS NOT NULL AND size(t.table_footnotes)>0
                    RETURN a, t, 0 AS priority
                    ORDER BY a.standard_code, a.clause_number LIMIT 1
                    UNION ALL
                    MATCH (a:NormativeNode:Article {snapshot_id:$sid})-[:REFERENCES]->(t:Table)
                          -[:HAS_REVIEWED_RULE]->(:ApplicabilityRule)
                    WHERE a.standard_id=t.standard_id AND '表'+a.clause_number=t.clause_number
                    RETURN DISTINCT a, t, 1 AS priority
                    ORDER BY a.standard_code, a.clause_number, a.id LIMIT 1
                }
                RETURN a.id AS id, a.standard_code AS standard_code, a.clause_number AS clause_number,
                       a.section_title AS section_title, t.clause_number AS table_number
                ORDER BY priority
                """, sid=snapshot,
            ).data()
        data = {"snapshot_id": snapshot, "standards": standards, "examples": examples}
        try:
            manifest = self._manifest(directory)
        except StandardGraphUnavailable as exc:
            return data | {"vector_status": "unavailable", "vector_message": str(exc)}
        return data | {
            "vector_status": "available", "encoder": manifest["encoder"]["name"],
            "counts": {"nodes": manifest["nodes"], "relations": manifest["edges"],
                       "vectors": manifest["qdrant"]["vectors"]},
        }

    @staticmethod
    def _manifest(directory):
        try:
            return verify_snapshot(directory)
        except (OSError, ValueError, KeyError) as exc:
            raise StandardGraphUnavailable("已发布的图谱快照缺少对应或完整的 Qdrant 文件。") from exc

    def search(self, text, standard, limit, *, rewritten_queries: Sequence[str] = ()):
        with self._read() as (session, snapshot, directory):
            editions = session.run(
                """MATCH (s:NormativeNode:Standard {snapshot_id:$sid})
                   RETURN s.standard_code AS code""", sid=snapshot,
            ).data()
        editions = {code_key(row["code"]): row["code"] for row in editions}
        if standard and code_key(standard) not in editions:
            return snapshot, []
        manifest = self._manifest(directory)
        try:
            retrieval_cfg = load_retrieval_settings(self.root)
            embedding = dict(retrieval_cfg["embedding"])
            for name, expected in manifest["encoder"]["files_sha256"].items():
                path = Path(embedding["model"]) / name
                details = path.stat()
                if not _verified_model_file(path, details.st_size, details.st_ctime_ns, expected):
                    raise StandardGraphUnavailable("本地编码器与规范向量快照的模型版本不一致。")
            embedding["max_tokens"] = manifest["encoder"]["max_tokens"]
            selected = editions.get(code_key(standard)) if standard else None
            queries = [text, *(q for q in rewritten_queries[:2] if q and q.strip() and q.strip() != text.strip())]
            with self._vector_lock:
                vectors = encode(queries, embedding).tolist()
                chunks_file = directory / "chunks.jsonl"
                if chunks_file.is_file():
                    hits = self._hybrid_snapshot_search(
                        directory, manifest, retrieval_cfg, queries, vectors, selected, limit
                    )
                else:
                    hits = query_snapshot_vectors(
                        directory, manifest, vectors[0], selected, limit=limit, unique_clauses=True,
                    )
        except StandardGraphUnavailable:
            raise
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
            raise StandardGraphUnavailable("规范语义检索暂不可用，请检查本地编码器和 Qdrant。") from exc
        return snapshot, hits

    def _hybrid_snapshot_search(self, directory, manifest, retrieval_cfg, queries, vectors, selected_code, limit):
        chunks_path = directory / "chunks.jsonl"
        cache_key = str(chunks_path)
        if cache_key not in self._bm25_cache:
            rows = read_lines(chunks_path)
            tok = DomainTokenizer(self.root)
            bm25 = BM25Okapi([tok.tokenize(r["text"]) for r in rows])
            self._bm25_cache[cache_key] = (tok, bm25, rows)
        tok, bm25, rows = self._bm25_cache[cache_key]

        rrf_k = int(retrieval_cfg.get("text", {}).get("rrf_k", 60))
        by_clause: dict[str, dict] = {}
        rrf_scores: dict[str, float] = {}

        for q_idx, (q_text, q_vec) in enumerate(zip(queries, vectors, strict=True)):
            q_weight = 1.0 if q_idx == 0 else 0.55
            dense_hits = query_snapshot_vectors(
                directory, manifest, q_vec, selected_code, limit=max(limit * 4, 24), unique_clauses=False,
            )
            bm25_scores = bm25.get_scores(tok.tokenize(q_text))
            lexical_hits = []
            for idx in np.argsort(-bm25_scores, kind="stable"):
                if bm25_scores[idx] <= 0:
                    break
                row = rows[int(idx)]
                if selected_code and row["standard_code"] != selected_code:
                    continue
                lexical_hits.append(row)
                if len(lexical_hits) >= max(limit * 4, 24):
                    break

            seen_dense: set[str] = set()
            dense_rk = 0
            for h in dense_hits:
                cid = h["clause_id"]
                if cid in seen_dense:
                    continue
                seen_dense.add(cid)
                dense_rk += 1
                by_clause.setdefault(cid, dict(h))
                rrf_scores[cid] = rrf_scores.get(cid, 0.0) + q_weight / (rrf_k + dense_rk)

            seen_bm25: set[str] = set()
            bm25_rk = 0
            for r in lexical_hits:
                cid = r["clause_id"]
                if cid in seen_bm25:
                    continue
                seen_bm25.add(cid)
                bm25_rk += 1
                by_clause.setdefault(cid, dict(r, score=0.0))
                rrf_scores[cid] = rrf_scores.get(cid, 0.0) + q_weight / (rrf_k + bm25_rk)

        pool = []
        for cid, item in by_clause.items():
            item["rrf"] = round(rrf_scores[cid], 6)
            item["score"] = item["rrf"]
            pool.append(item)
        pool.sort(key=lambda x: (-x["rrf"], x["clause_id"]))

        rerank_cfg = retrieval_cfg.get("reranker", {})
        if rerank_cfg.get("enabled") and rerank_cfg.get("model") and len(pool) > 1:
            top_pool = pool[: int(rerank_cfg.get("top_n", 20))]
            client = get_model_client(retrieval_cfg["embedding"], rerank_cfg)
            scores = client.rerank(
                queries[0],
                [x["text"] for x in top_pool],
                batch_size=int(rerank_cfg.get("batch_size", 16)),
                max_tokens=int(rerank_cfg.get("max_tokens", 512)),
            )
            for item, sc in zip(top_pool, scores, strict=True):
                item["rerank_score"] = round(float(sc), 6)
                item["score"] = item["rerank_score"]
                role_bias = -0.08 if item.get("clause_type") == "commentary" else (0.02 if item.get("clause_type") == "table" else 0.0)
                item["_sort"] = float(sc) + role_bias
            top_pool.sort(key=lambda x: (-x.pop("_sort", 0.0), -x["rrf"], x["clause_id"]))
            pool = top_pool + pool[len(top_pool) :]
        return pool[:limit]

    def neighborhood(self, node_id, include_candidates):
        with self._read() as (session, snapshot, _):
            anchor = session.run(
                f"""MATCH (n:NormativeNode {{snapshot_id:$sid, id:$id}})
                    WHERE NOT n:QuarantinedSource RETURN {_NODE} AS node""",
                sid=snapshot, id=node_id,
            ).single()
            if anchor is None:
                return None
            rows = session.run(
                f"""
                MATCH (root:NormativeNode {{snapshot_id:$sid,id:$id}})
                MATCH (root)-[r]-(n:NormativeNode {{snapshot_id:$sid}})
                WHERE NOT n:QuarantinedSource
                    AND ($candidates OR NOT type(r) STARTS WITH 'CANDIDATE_')
                WITH n, r, CASE
                    WHEN n:Table OR n:Formula THEN 0
                    WHEN type(r) IN ['HAS_REVIEWED_RULE','RULE_FOR_TREATMENT','RULE_USES_INDICATOR',
                                     'HAS_SUB_INDICATOR','DEFINES','TERM_FOR_CONCEPT'] THEN 1
                    WHEN type(r) STARTS WITH 'CANDIDATE_' THEN 2
                    WHEN type(r) IN ['REFERENCES','SUPPLEMENTS'] THEN 3
                    WHEN type(r)='MENTIONS' THEN 4 ELSE 5 END AS priority
                RETURN {_NODE} AS node, {_EDGE} AS edge
                ORDER BY priority, CASE WHEN r.score IS NULL THEN 1 ELSE 0 END,
                         r.score DESC, node.id, edge.id LIMIT 13
                """, sid=snapshot, id=node_id, candidates=include_candidates,
            ).data()
            primary = rows[:12]
            context = session.run(
                f"""
                MATCH (middle:NormativeNode {{snapshot_id:$sid}})-[r]->(n:NormativeNode {{snapshot_id:$sid}})
                WHERE middle.id IN $neighbors AND n.id<>$id
                  AND type(r) IN ['HAS_REVIEWED_RULE','RULE_FOR_TREATMENT','RULE_USES_INDICATOR','HAS_SUB_INDICATOR']
                RETURN {_NODE} AS node, {_EDGE} AS edge, middle.id AS via
                ORDER BY edge.type, node.id, edge.id LIMIT 7
                """, sid=snapshot, id=node_id, neighbors=[
                    row["node"]["id"] for row in primary
                    if row["edge"]["source"] == node_id and row["edge"]["type"] in {
                        "REFERENCES", "HAS_REVIEWED_RULE", "HAS_SUB_INDICATOR",
                    }
                ],
            ).data()
        nodes = {node_id: anchor["node"]}
        edges = {}
        for row in primary + context[:6]:
            nodes[row["node"]["id"]] = row["node"]
            edge = row["edge"]
            edges.setdefault(edge["id"], edge | {
                "evidence": json.loads(edge["evidence"] or "[]"), "via": row.get("via"),
            })
        return {"snapshot_id": snapshot, "anchor_id": node_id, "nodes": list(nodes.values()),
                "edges": list(edges.values()), "has_more": len(rows) > 12 or len(context) > 6}

    def evidence(self, node_id):
        with self._read() as (session, snapshot, _):
            row = session.run(
                f"""
                MATCH (n:NormativeNode {{snapshot_id:$sid,id:$id}})
                WHERE (n:Clause OR n:ApplicabilityRule OR n:SourceDocument OR n:Standard)
                    AND NOT n:QuarantinedSource
                OPTIONAL MATCH (s:Standard {{snapshot_id:$sid}})
                WHERE s.id=n.standard_id OR s.id=n.id OR (n:SourceDocument AND s.source_id=n.id)
                OPTIONAL MATCH (source:NormativeNode:Clause {{id:n.source_clause_id,snapshot_id:$sid}})
                RETURN {_NODE} AS node, n.raw_text AS raw_text, n.raw_source_excerpt AS raw_source_excerpt,
                       n.table_footnotes AS table_footnotes, coalesce(n.file_sha256,source.file_sha256) AS file_sha256,
                       n.start_line AS start_line, n.end_line AS end_line, n.review_basis AS review_basis,
                       n.applicable_scope AS applicable_scope, s.title AS standard_title, s.standard_code AS version,
                       s.official_notice AS official_notice
                """, sid=snapshot, id=node_id,
            ).single()
        if row is None:
            return None
        fields = row.data()
        node = fields.pop("node")
        return node | fields
