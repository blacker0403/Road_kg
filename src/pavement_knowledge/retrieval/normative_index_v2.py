"""Normative retrieval index v2: structure-aware chunks, domain BM25, native Qdrant filters, and local reranker."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from qdrant_client import QdrantClient, models
from rank_bm25 import BM25Okapi
import yaml

from pavement_knowledge.config import load_config, load_retrieval_settings
from pavement_knowledge.knowledge_extraction.standard_graph_sources import (
    _scope_clause_ids,
    _verify_lines,
    file_hash,
)
from pavement_knowledge.knowledge_extraction.standards_parser import (
    STANDARD_SPECS,
    StandardSpec,
    _parse_markdown_standard_clauses,
    link_continuation_tables,
)
from pavement_knowledge.retrieval.chunking import (
    ClauseChunk,
    DomainTokenizer,
    _plain_text,
    build_clause_chunks,
)
from pavement_knowledge.retrieval.model_client import get_model_client
from pavement_knowledge.retrieval.text import encode, read_lines


def _date_to_int(value: str | None, default: int) -> int:
    if not value:
        return default
    digits = "".join(ch for ch in str(value)[:10] if ch.isdigit())
    if len(digits) == 8:
        return int(digits)
    if len(digits) == 4:
        return int(digits + "0101")
    return default


def load_v2_normative_corpus(root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load non-quarantined standards with formula-boundary guard, continuation links, and registered additions."""
    cfg = load_config(root=root)
    processed = root / cfg.paths.processed_dir
    sg_settings = yaml.safe_load((root / "configs/standard_graph.yaml").read_text("utf-8"))
    additions = {item["id"]: item for item in sg_settings.get("additional_standards", [])}
    specs_by_id = {spec.id: spec for spec in STANDARD_SPECS}

    frozen_clauses_by_std: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in read_lines(processed / "clauses.jsonl"):
        frozen_clauses_by_std[row["standard_id"]].append(row)

    standards: list[dict[str, Any]] = []
    clauses: list[dict[str, Any]] = []

    for std in read_lines(processed / "standards.jsonl"):
        if std.get("has_filename_content_conflict") or std.get("review_status") == "conflict":
            # Keep quarantined rural JTG 5211-2024 completely out of v2 corpus
            continue
        rel_path = std["relative_path"]
        if rel_path.endswith(".md") and std["id"] in specs_by_id:
            spec = specs_by_id[std["id"]]
            raw_bytes = (root / rel_path).read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()
            if sha != std["file_sha256"]:
                raise ValueError(f"Registered standard changed on disk: {rel_path}")
            lines = raw_bytes.decode("utf-8-sig").splitlines()
            parsed = _parse_markdown_standard_clauses(
                spec,
                std["source_id"],
                sha,
                lines,
                guard_formula_boundaries=True,
            )
            parsed = _verify_lines(root, rel_path, sha, parsed)
            for row in parsed:
                # Preserve top-level standard review/effective metadata cleanly
                row["review_status"] = std.get("review_status", row["review_status"])
                row["valid_from"] = std.get("valid_from", row.get("valid_from"))
                row["valid_to"] = std.get("valid_to", row.get("valid_to"))
            std_copy = dict(std, clause_count=len(parsed))
            standards.append(std_copy)
            clauses.extend(parsed)
        else:
            # e.g. DOCX reference material
            standards.append(dict(std))
            for row in frozen_clauses_by_std[std["id"]]:
                clauses.append(dict(row, relative_path=rel_path))

    for item in additions.values():
        rel_path = item["path"]
        raw_bytes = (root / rel_path).read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        if sha != item["sha256"]:
            raise ValueError(f"Additional standard changed since registration: {rel_path}")
        lines = raw_bytes.decode("utf-8-sig").splitlines()
        spec = StandardSpec(
            id=item["id"],
            relative_path=rel_path,
            claimed_code=item["code"],
            claimed_title=item["title"],
            actual_code=item["code"],
            actual_title=item["title"],
            standard_level="industry_standard",
            publish_date=item["publish_date"],
            effective_date=item["effective_date"],
            publish_year=int(item["publish_date"][:4]),
            effective_year=int(item["effective_date"][:4]),
            supersedes_code=item.get("supersedes"),
            superseded_year=None,
            applicable_scope=item["scope"],
            highway_grades_applicable=item["highway_grades"],
            pavement_type="composite",
            validity_status="issued",
            review_status="pending_review",
            audit_note="official_source_spot_checked",
        )
        source_id = f"NORM_SRC_{sha[:20]}"
        parsed = _parse_markdown_standard_clauses(
            spec,
            source_id,
            sha,
            lines,
            scan_annotations=True,
            guard_formula_boundaries=True,
        )
        parsed = _verify_lines(root, rel_path, sha, parsed)
        _scope_clause_ids(parsed, sha)
        for row in parsed:
            row["pdf_page"] = item.get("verified_pdf_pages", {}).get(row["clause_number"])
        standards.append(
            {
                "id": item["id"],
                "knowledge_kind": "normative_clause",
                "standard_code": item["code"],
                "claimed_standard_code": item["code"],
                "title": item["title"],
                "standard_level": "industry_standard",
                "publish_date": item["publish_date"],
                "effective_date": item["effective_date"],
                "publish_year": int(item["publish_date"][:4]),
                "effective_year": int(item["effective_date"][:4]),
                "supersedes_code": item.get("supersedes"),
                "superseded_year": None,
                "applicable_scope": item["scope"],
                "highway_grades_applicable": item["highway_grades"],
                "pavement_type": "composite",
                "validity_status": "issued",
                "review_status": "pending_review",
                "has_filename_content_conflict": False,
                "clause_count": len(parsed),
                "source_id": source_id,
                "relative_path": rel_path,
                "file_sha256": sha,
                "valid_from": item["effective_date"],
            }
        )
        clauses.extend(parsed)

    link_continuation_tables(clauses)
    return standards, clauses


def _clause_allowed_v2(
    clause: Mapping[str, Any],
    standards: Mapping[str, Mapping[str, Any]],
    *,
    cutoff: str | None = None,
    standard: str | None = None,
    pavement: str | None = None,
    scope: str = "expressway",
    strict: bool = False,
    include_pending_standards: bool = True,
) -> bool:
    s = standards.get(clause["standard_id"], {})
    allowed_statuses = {"approved", "pending_review"} if include_pending_standards else {"approved"}
    if (
        clause.get("review_status") not in allowed_statuses
        or s.get("review_status") not in allowed_statuses
        or scope not in (s.get("highway_grades_applicable") or [])
    ):
        return False
    if standard and standard not in (s.get("id"), s.get("standard_code")):
        return False
    if pavement and clause.get("pavement_type") not in (pavement, "composite"):
        return False
    if cutoff and (
        not clause.get("valid_from")
        or clause["valid_from"] > cutoff
        or (clause.get("valid_to") and clause["valid_to"] < cutoff)
        or (s.get("superseded_year") and s["superseded_year"] <= int(cutoff[:4]))
    ):
        return False
    if strict and (not s.get("publish_date") or s["publish_date"] > cutoff):
        return False
    return True


def _rerank_text(clause: Mapping[str, Any], best_chunk_text: str) -> str:
    prefix = f"[标准: {clause.get('standard_code', '')} | 章节: {clause.get('section_title', '')} | 条款: {clause.get('clause_number', '')}]\n"
    plain = _plain_text(str(clause.get("clean_text") or clause.get("raw_text") or ""))
    if len(plain) <= 1100:
        return prefix + plain
    return best_chunk_text + "\n" + plain[:500]


class NormativeIndexV2:
    """Hybrid BM25 + BGE-M3 Qdrant + optional clause-graph expansion + BGE-Reranker-v2-m3."""

    COLLECTION_NAME = "normative_v2_chunks"

    def __init__(
        self,
        root: Path,
        directory: Path | None = None,
        *,
        build: bool = False,
    ) -> None:
        self.root = root.resolve()
        self.settings = load_retrieval_settings(self.root)
        v2_cfg = self.settings.get("v2", {})
        self.chunk_cfg = v2_cfg.get("chunking", {})
        self.rerank_cfg = self.settings.get("reranker", {})
        self.directory = (directory or (self.root / v2_cfg.get("index_dir", "databases/p7_index_v2"))).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.tokenizer = DomainTokenizer(self.root)

        clauses_file = self.directory / "v2_clauses.jsonl"
        standards_file = self.directory / "v2_standards.jsonl"
        manifest_file = self.directory / "manifest.json"

        standards_list, clauses_list = load_v2_normative_corpus(self.root)
        chunks = build_clause_chunks(
            clauses_list,
            text_target_chars=int(self.chunk_cfg.get("text_target_chars", 450)),
            text_max_chars=int(self.chunk_cfg.get("text_max_chars", 550)),
            text_overlap_chars=int(self.chunk_cfg.get("text_overlap_chars", 80)),
            table_rows_per_chunk=int(self.chunk_cfg.get("table_rows_per_chunk", 6)),
            include_section_headers=bool(self.chunk_cfg.get("include_section_headers", False)),
        )

        signature = {
            "schema_version": 2,
            "standards_sha256": {s["id"]: s["file_sha256"] for s in standards_list},
            "chunking": self.chunk_cfg,
            "clauses_count": len(clauses_list),
            "chunks_count": len(chunks),
            "chunking_code_sha256": file_hash(Path(__file__).with_name("chunking.py")),
        }

        previous = json.loads(manifest_file.read_text("utf-8")) if manifest_file.is_file() else None
        compatible = previous == signature and clauses_file.is_file() and standards_file.is_file()

        if not compatible and not build:
            raise ValueError("Rebuild normative v2 index (run scripts/build/build_retrieval_index_v2.py)")

        self.standards = {s["id"]: s for s in standards_list}
        self.clauses = {c["id"]: c for c in clauses_list}
        self.chunks: list[ClauseChunk] = chunks
        self.bm25 = BM25Okapi([self.tokenizer.tokenize(ch.text) for ch in self.chunks])
        self.db = QdrantClient(path=str(self.directory / "qdrant"))
        self._query_vec_cache: dict[str, list[float]] = {}

        if not compatible or not self.db.collection_exists(self.COLLECTION_NAME) or self.db.count(self.COLLECTION_NAME, exact=True).count != len(self.chunks):
            if not build:
                self.db.close()
                raise ValueError("Rebuild normative v2 index (Qdrant collection missing or stale)")
            self._rebuild_collection(standards_list, clauses_list, manifest_file, signature)

    def _rebuild_collection(
        self,
        standards_list: list[dict[str, Any]],
        clauses_list: list[dict[str, Any]],
        manifest_file: Path,
        signature: dict[str, Any],
    ) -> None:
        (self.directory / "v2_standards.jsonl").write_text(
            "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in standards_list),
            encoding="utf-8",
        )
        (self.directory / "v2_clauses.jsonl").write_text(
            "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in clauses_list),
            encoding="utf-8",
        )
        emb_cfg = dict(self.settings["embedding"])
        emb_cfg["max_tokens"] = int(self.chunk_cfg.get("max_tokens", 512))
        emb_cfg["batch_size"] = int(self.chunk_cfg.get("batch_size", emb_cfg.get("batch_size", 16)))
        vectors = encode([ch.text for ch in self.chunks], emb_cfg)

        if self.db.collection_exists(self.COLLECTION_NAME):
            self.db.delete_collection(self.COLLECTION_NAME)
        self.db.create_collection(
            self.COLLECTION_NAME,
            vectors_config=models.VectorParams(
                size=int(vectors.shape[1]),
                distance=models.Distance.COSINE,
            ),
        )

        payloads = []
        for ch in self.chunks:
            std = self.standards[ch.standard_id]
            clause = self.clauses[ch.parent_clause_id]
            payloads.append(
                {
                    "chunk_id": ch.chunk_id,
                    "clause_id": ch.parent_clause_id,
                    "standard_id": ch.standard_id,
                    "standard_code": ch.standard_code,
                    "clause_number": ch.clause_number,
                    "clause_type": ch.clause_type,
                    "section_title": ch.section_title,
                    "pavement_type": clause.get("pavement_type", "composite"),
                    "highway_grades": list(std.get("highway_grades_applicable") or []),
                    "review_status": clause.get("review_status", "pending_review"),
                    "valid_from_int": _date_to_int(clause.get("valid_from"), 0),
                    "valid_to_int": _date_to_int(clause.get("valid_to"), 99991231),
                    "publish_date_int": _date_to_int(std.get("publish_date"), 0),
                    "superseded_year": int(std["superseded_year"]) if std.get("superseded_year") else 9999,
                    "locator": clause.get("page_or_location"),
                    "source_id": clause.get("source_id"),
                    "text": ch.text,
                }
            )
        self.db.upload_collection(
            collection_name=self.COLLECTION_NAME,
            ids=list(range(len(self.chunks))),
            vectors=vectors,
            payload=payloads,
            wait=True,
        )
        manifest_file.write_text(json.dumps(signature, ensure_ascii=False, indent=2), encoding="utf-8")

    def close(self) -> None:
        self.db.close()

    def _query_vector(self, query: str) -> list[float]:
        if query not in self._query_vec_cache:
            emb_cfg = dict(self.settings["embedding"])
            emb_cfg["max_tokens"] = int(self.chunk_cfg.get("max_tokens", 512))
            self._query_vec_cache[query] = encode([query], emb_cfg)[0].tolist()
        return self._query_vec_cache[query]

    def _qdrant_filter(
        self,
        *,
        cutoff: str | None,
        standard: str | None,
        pavement: str | None,
        scope: str,
        strict: bool,
        include_pending_standards: bool,
    ) -> models.Filter:
        statuses = ["approved", "pending_review"] if include_pending_standards else ["approved"]
        must: list[models.Condition] = [
            models.FieldCondition(key="review_status", match=models.MatchAny(any=statuses)),
            models.FieldCondition(key="highway_grades", match=models.MatchAny(any=[scope])),
        ]
        if standard:
            key = "standard_id" if standard.startswith("STD_") else "standard_code"
            must.append(models.FieldCondition(key=key, match=models.MatchValue(value=standard)))
        if pavement:
            must.append(models.FieldCondition(key="pavement_type", match=models.MatchAny(any=[pavement, "composite"])))
        if cutoff:
            cutoff_int = _date_to_int(cutoff, 99991231)
            cutoff_year = int(cutoff[:4])
            must.extend(
                [
                    models.FieldCondition(key="valid_from_int", range=models.Range(gt=0, lte=cutoff_int)),
                    models.FieldCondition(key="valid_to_int", range=models.Range(gte=cutoff_int)),
                    models.FieldCondition(key="superseded_year", range=models.Range(gt=cutoff_year)),
                ]
            )
            if strict:
                must.append(models.FieldCondition(key="publish_date_int", range=models.Range(gt=0, lte=cutoff_int)))
        return models.Filter(must=must)

    def search(
        self,
        query: str,
        *,
        cutoff: str | None = None,
        standard: str | None = None,
        pavement: str | None = None,
        scope: str = "expressway",
        limit: int = 8,
        strict: bool = False,
        method: str = "hybrid",
        use_reranker: bool = True,
        include_pending_standards: bool = True,
        clause_adj: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        char_budget: int | None = 8000,
    ) -> list[dict[str, Any]]:
        if method not in ("bm25", "dense", "hybrid"):
            raise ValueError(f"Unknown text retrieval method: {method}")
        if not query or not query.strip():
            return []

        allowed_clause_ids = {
            cid
            for cid, c in self.clauses.items()
            if _clause_allowed_v2(
                c,
                self.standards,
                cutoff=cutoff,
                standard=standard,
                pavement=pavement,
                scope=scope,
                strict=strict,
                include_pending_standards=include_pending_standards,
            )
        }
        if not allowed_clause_ids:
            return []

        depth = max(limit * 4, int(self.settings["text"].get("candidates", 40)))
        rrf_k = int(self.settings["text"].get("rrf_k", 60))

        bm25_chunks: list[int] = []
        if method in ("bm25", "hybrid"):
            q_tokens = self.tokenizer.tokenize(query)
            if q_tokens:
                scores = self.bm25.get_scores(q_tokens)
                for idx in np.argsort(-scores, kind="stable"):
                    if scores[idx] <= 0:
                        break
                    if self.chunks[idx].parent_clause_id in allowed_clause_ids:
                        bm25_chunks.append(int(idx))
                        if len(bm25_chunks) >= depth:
                            break

        dense_chunks: list[tuple[str, str, str]] = []
        if method in ("dense", "hybrid"):
            q_filter = self._qdrant_filter(
                cutoff=cutoff,
                standard=standard,
                pavement=pavement,
                scope=scope,
                strict=strict,
                include_pending_standards=include_pending_standards,
            )
            points = self.db.query_points(
                collection_name=self.COLLECTION_NAME,
                query=self._query_vector(query),
                query_filter=q_filter,
                limit=depth,
                with_payload=True,
            ).points
            for p in points:
                cid = p.payload["clause_id"]
                if cid in allowed_clause_ids:
                    dense_chunks.append((cid, p.payload["chunk_id"], p.payload["text"]))

        # Aggregate chunk ranks by parent_clause_id
        parent_ranks: dict[str, dict[str, int]] = {}
        best_chunk_by_clause: dict[str, str] = {}
        for rank, idx in enumerate(bm25_chunks, 1):
            ch = self.chunks[idx]
            parent_ranks.setdefault(ch.parent_clause_id, {}).setdefault("bm25", rank)
            best_chunk_by_clause.setdefault(ch.parent_clause_id, ch.text)
        for rank, (cid, _, ctext) in enumerate(dense_chunks, 1):
            parent_ranks.setdefault(cid, {}).setdefault("dense", rank)
            best_chunk_by_clause.setdefault(cid, ctext)

        fused: list[tuple[float, str, dict[str, int]]] = []
        for cid, ch_ranks in parent_ranks.items():
            score = sum(1.0 / (rrf_k + rk) for rk in ch_ranks.values())
            fused.append((score, cid, ch_ranks))
        fused.sort(key=lambda item: (-item[0], item[1]))

        # Optional 1-hop approved clause graph expansion
        exp_support: dict[str, dict[str, Any]] = {}
        if clause_adj and fused:
            seed_m = min(6, len(fused))
            for seed_rk, (_, seed_cid, _) in enumerate(fused[:seed_m], 1):
                for edge in clause_adj.get(seed_cid, ()):
                    if edge.get("review_status") != "approved":
                        continue
                    tgt_id = edge["to_clause_id"]
                    if tgt_id not in allowed_clause_ids:
                        continue
                    rel_prio = {"REFERENCES": 0, "REQUIRES": 1, "EXCLUDES": 1, "DEFINES": 2, "CONFLICTS_WITH": 3, "SUPPLEMENTS": 4}.get(
                        edge["relation_type"], 5
                    )
                    pseudo_rank = seed_rk + 2 + rel_prio
                    prev = exp_support.get(tgt_id)
                    if prev is None or pseudo_rank < prev["pseudo_rank"]:
                        exp_support[tgt_id] = {
                            "pseudo_rank": pseudo_rank,
                            "relation_type": edge["relation_type"],
                            "from_seed": seed_cid,
                            "edge_id": edge["edge_id"],
                        }

        base_rank_map = {cid: rk for rk, (_, cid, _) in enumerate(fused, 1)}
        candidate_ids = sorted(set(base_rank_map) | set(exp_support))
        candidates: list[dict[str, Any]] = []
        for cid in candidate_ids:
            c = self.clauses[cid]
            score = 0.0
            if cid in base_rank_map:
                score += 1.0 / (rrf_k + base_rank_map[cid])
            if cid in exp_support:
                w = 0.75 if exp_support[cid]["relation_type"] != "SUPPLEMENTS" else 0.45
                score += w / (rrf_k + exp_support[cid]["pseudo_rank"])
            ranks = dict(parent_ranks.get(cid, {}))
            if cid in exp_support:
                ranks["graph_expansion"] = exp_support[cid]["pseudo_rank"]
            best_text = best_chunk_by_clause.get(cid) or (
                f"[标准: {c.get('standard_code', '')} | 章节: {c.get('section_title', '')} | 条款: {c.get('clause_number', '')}]\n"
                + _plain_text(c.get("clean_text", ""))[:500]
            )
            candidates.append(
                {
                    "id": cid,
                    "rrf": round(score, 8),
                    "rerank_score": None,
                    "ranks": ranks,
                    "standard": c["standard_code"],
                    "standard_id": c["standard_id"],
                    "clause_number": c["clause_number"],
                    "clause_type": c["clause_type"],
                    "section_title": c.get("section_title"),
                    "review_status": c["review_status"],
                    "locator": c["page_or_location"],
                    "pdf_page": c.get("pdf_page"),
                    "raw_text": c["raw_text"],
                    "source_id": c["source_id"],
                    "table_headers": c.get("table_headers", []),
                    "table_footnotes": c.get("table_footnotes", []),
                    "continuation_of_clause_id": c.get("continuation_of_clause_id"),
                    "expansion_trace": exp_support.get(cid),
                    "_rerank_doc": _rerank_text(c, best_text),
                }
            )
        candidates.sort(key=lambda item: (-item["rrf"], item["id"]))

        top_n = int(self.rerank_cfg.get("top_n", 20))
        if use_reranker and self.rerank_cfg.get("enabled") and self.rerank_cfg.get("model") and len(candidates) > 1:
            pool = candidates[:top_n]
            client = get_model_client(self.settings["embedding"], self.rerank_cfg)
            rerank_scores = client.rerank(
                query,
                [item["_rerank_doc"] for item in pool],
                batch_size=int(self.rerank_cfg.get("batch_size", 16)),
                max_tokens=int(self.rerank_cfg.get("max_tokens", 512)),
            )
            for item, r_score in zip(pool, rerank_scores, strict=True):
                item["rerank_score"] = round(float(r_score), 6)
                role_bias = -0.08 if item.get("clause_type") == "commentary" else (0.02 if item.get("clause_type") == "table" else 0.0)
                item["_sort_score"] = float(r_score) + role_bias
            pool.sort(key=lambda item: (-item.pop("_sort_score", 0.0), -item["rrf"], item["id"]))
            candidates = pool + candidates[top_n:]

        results: list[dict[str, Any]] = []
        used_chars = 0
        for item in candidates:
            item.pop("_rerank_doc", None)
            size = len(item.get("raw_text", ""))
            if char_budget is not None and results and used_chars + size > char_budget:
                continue
            results.append(item)
            used_chars += size
            if len(results) >= limit:
                break
        return results
