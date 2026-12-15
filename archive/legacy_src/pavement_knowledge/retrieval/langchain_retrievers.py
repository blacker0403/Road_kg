"""LangChain BaseRetriever and Runnable wrappers for the 5 deterministic knowledge channels."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import Runnable, RunnableConfig
from pydantic import ConfigDict

from pavement_knowledge.reasoning.rule_engine import infer
from pavement_knowledge.retrieval.case_rankers import run_case_ranker
from pavement_knowledge.retrieval.clause_graph import clause_allowed_at_query_scope
from pavement_knowledge.retrieval.graph import paths as graph_paths
from pavement_knowledge.retrieval.similarity import search_cases
from pavement_knowledge.retrieval.structured import facts, resolve_segments
from pavement_knowledge.retrieval.text import semantic_text


class NormativeHybridRetriever(BaseRetriever):
    """LangChain retriever over NormativeIndexV2 (Domain BM25 + BGE-M3 + Clause Graph + BGE-Reranker)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    index_v2: Any
    clause_adj: Mapping[str, Sequence[Mapping[str, Any]]] | None = None
    cutoff: str | None = None
    standard: str | None = None
    pavement: str | None = None
    scope: str = "expressway"
    limit: int = 8
    strict: bool = False
    method: str = "hybrid"
    use_reranker: bool = True
    include_pending_standards: bool = True
    char_budget: int | None = 8000

    def search_raw(self, query: str) -> list[dict[str, Any]]:
        return self.index_v2.search(
            query,
            cutoff=self.cutoff,
            standard=self.standard,
            pavement=self.pavement,
            scope=self.scope,
            limit=self.limit,
            strict=self.strict,
            method=self.method,
            use_reranker=self.use_reranker,
            include_pending_standards=self.include_pending_standards,
            clause_adj=self.clause_adj,
            char_budget=self.char_budget,
        )

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun | None = None,
    ) -> list[Document]:
        hits = self.search_raw(query)
        docs: list[Document] = []
        for hit in hits:
            meta = {k: v for k, v in hit.items() if k != "raw_text"}
            meta["knowledge_kind"] = "normative_clause"
            meta["privacy_scope"] = "public_normative"
            docs.append(Document(page_content=hit.get("raw_text", ""), metadata=meta))
        return docs


class EngineeringFactRetriever(BaseRetriever):
    """LangChain retriever wrapping DuckDB deterministic segment & engineering fact queries."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    db: Any
    parsed: Mapping[str, Any]
    segment_id: str | None = None
    year: int = 9999
    as_of_date: str | None = None
    strict: bool = False
    limit: int = 5

    def fetch_raw(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        empty = {"inspection_history": [], "maintenance_history": [], "structures": [], "traffic": [], "distress": []}
        if not (self.segment_id or self.parsed.get("stakes") or self.parsed.get("route_ids")):
            return [], [], empty
        matches = resolve_segments(self.db, dict(self.parsed), self.segment_id, self.limit + 1)
        segments = matches[: self.limit]
        if not segments:
            return matches, segments, empty
        data = facts(
            self.db,
            segments,
            self.year,
            list(self.parsed.get("years") or ()),
            self.as_of_date if self.strict else None,
        )
        return matches, segments, data

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun | None = None,
    ) -> list[Document]:
        _, _, data = self.fetch_raw()
        docs: list[Document] = []
        for kind, rows in data.items():
            for row in rows:
                docs.append(
                    Document(
                        page_content=json.dumps(row, ensure_ascii=False, default=str),
                        metadata={
                            "knowledge_kind": "empirical_fact",
                            "privacy_scope": "private_engineering",
                            "fact_table": kind,
                            "source_id": row.get("source_record_id") or row.get("source_id"),
                            "locator": row.get("source_locator") or row.get("sample_source_locator"),
                        },
                    )
                )
        return docs


class TemporalGraphRetriever(BaseRetriever):
    """LangChain retriever wrapping controlled Neo4j temporal KG paths & optional normative KG neighborhood."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    root: Path
    anchors: list[tuple[str, str]]
    hops: int = 3
    limit: int = 5
    as_of_date: str | None = None
    strict: bool = False
    inspection_years: Sequence[int] = ()
    preferred_inspection_types: Sequence[str] = ()
    standard_graph_reader: Any = None
    normative_clause_ids: Sequence[str] = ()
    include_candidates: bool = False

    def fetch_raw(self) -> dict[str, Any]:
        if not self.anchors and not self.normative_clause_ids:
            return {"status": "not_routed", "paths": [], "normative_neighbors": []}
        result = (
            graph_paths(
                self.root,
                self.anchors,
                self.hops,
                self.limit,
                self.as_of_date,
                self.strict,
                inspection_years=self.inspection_years,
                preferred_inspection_types=self.preferred_inspection_types,
            )
            if self.anchors
            else {"status": "ok", "paths": []}
        )
        norm_neighbors: list[dict[str, Any]] = []
        if self.standard_graph_reader is not None and self.normative_clause_ids:
            for cid in list(self.normative_clause_ids)[:2]:
                try:
                    nb = self.standard_graph_reader.neighborhood(cid, self.include_candidates)
                    if nb:
                        norm_neighbors.append(nb)
                except Exception:
                    pass
        result["normative_neighbors"] = norm_neighbors
        return result

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun | None = None,
    ) -> list[Document]:
        raw = self.fetch_raw()
        docs: list[Document] = []
        for path in raw.get("paths", []):
            docs.append(
                Document(
                    page_content=" -> ".join(str(x) for x in path.get("relations", [])),
                    metadata={
                        "knowledge_kind": "graph_path",
                        "privacy_scope": "private_engineering",
                        "nodes": path.get("nodes", []),
                        "evidence": path.get("evidence", []),
                    },
                )
            )
        return docs


class SimilarCaseRetriever(BaseRetriever):
    """LangChain retriever wrapping E3-5/E3-6/E3-7 pre-maintenance case similarity ranking."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    engine: Any
    query_case: dict[str, Any] | None
    case_ranker: str = "E3-5"
    level: str = "unit_subcase"
    as_of_date: str | None = None
    knowledge_time_mode: str = "retrospective"
    limit: int = 5
    cross_road: bool = False
    mmr_lambda: float = 0.5

    def fetch_raw(self, query: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
        if not self.query_case:
            return [], {}
        strict = self.knowledge_time_mode == "strict_as_of"
        feat_field = "decision_time_retrieval_features" if strict else "retrospective_pre_state_features"
        phrase = semantic_text(self.query_case.get(feat_field, {}))
        if phrase and phrase not in self.engine.index.semantic:
            self.engine.index.semantic[phrase] = self.engine.index.vector(phrase)

        if self.case_ranker == "E3-5":
            return search_cases(
                self.query_case,
                self.engine.cases.values(),
                self.engine.settings,
                self.engine.index.semantic,
                self.level,
                self.as_of_date,
                self.knowledge_time_mode,
                self.limit,
                self.cross_road,
            )
        profiles = {
            "default_general": self.engine.settings["case_weights"],
            "rutting_focused": {"condition": 0.20, "distress": 0.35, "structure": 0.20, "traffic": 0.10, "history": 0.10, "semantic": 0.05},
            "structural_distress": {"condition": 0.15, "distress": 0.25, "structure": 0.40, "traffic": 0.10, "history": 0.05, "semantic": 0.05},
            "preventive_experience": {"condition": 0.30, "distress": 0.20, "structure": 0.10, "traffic": 0.10, "history": 0.25, "semantic": 0.05},
        }
        cases, skipped, _ = run_case_ranker(
            self.case_ranker,
            self.query_case,
            list(self.engine.cases.values()),
            self.engine.settings,
            profiles,
            self.engine.index.semantic,
            query_text=query,
            level=self.level,
            cutoff=self.as_of_date,
            mode=self.knowledge_time_mode,
            limit=self.limit,
            cross_road=self.cross_road,
            mmr_lambda=self.mmr_lambda,
        )
        return cases, skipped

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun | None = None,
    ) -> list[Document]:
        cases, _ = self.fetch_raw(query)
        return [
            Document(
                page_content=f"{c['case_id']} ({c.get('historical_treatment')})",
                metadata={
                    "knowledge_kind": "historical_case",
                    "privacy_scope": "private_engineering",
                    "source_id": c.get("source_id"),
                    "locator": c.get("locator"),
                    **c,
                },
            )
            for c in cases
        ]


class ApplicabilityRuleRunnable(Runnable[dict[str, Any], dict[str, Any]]):
    """Deterministic applicability rule engine + DK01-DK07 derived assertion evaluator."""

    def __init__(self, engine: Any) -> None:
        self.engine = engine

    def invoke(self, input: dict[str, Any], config: RunnableConfig | None = None) -> dict[str, Any]:
        from pavement_knowledge.retrieval.adaptive_fusion import (
            _antecedent,
            _compute_derived_assertions_for_context,
        )

        text: str = str(input.get("text") or "")
        parsed: dict[str, Any] = dict(input.get("parsed") or {})
        segments: list[dict[str, Any]] = list(input.get("segments") or [])
        data: dict[str, list[dict[str, Any]]] = dict(input.get("data") or {})
        treatments: list[str] = list(input.get("treatments") or [])
        proposals: list[str] = list(input.get("proposals") or [])
        resolved_inputs: dict[str, Any] = dict(input.get("resolved_inputs") or {})
        input_evidence: dict[str, str] = dict(input.get("input_evidence") or {})
        as_of_date: str | None = input.get("as_of_date")
        standard: str | None = input.get("standard")
        strict: bool = bool(input.get("strict", False))
        mode: str = str(input.get("knowledge_time_mode") or "retrospective")
        reasoning_enabled: bool = bool(input.get("reasoning_enabled", True))
        enable_rules: bool = bool(input.get("enable_rules", True))

        if as_of_date:
            cutoff = date.fromisoformat(as_of_date)
            as_of_year = cutoff.year - int((cutoff.month, cutoff.day) != (12, 31))
        else:
            as_of_year = 9999

        missing: list[str] = []
        rule_trace: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []

        antecedent_status, antecedent_evidence = _antecedent(
            text, parsed.get("years", []), resolved_inputs, input_evidence
        )
        if antecedent_status == "verified_false":
            missing.append("档案观测不满足问题前件，未执行该分支的适用性校核")

        pavement = resolved_inputs.get("pavement_type") if isinstance(resolved_inputs.get("pavement_type"), str) else None
        scope = str(resolved_inputs.get("highway_grade", "expressway"))
        source_rules = (
            [
                r
                for r in self.engine.rules
                if r["source_clause_id"] in self.engine.index.clauses
                and clause_allowed_at_query_scope(
                    self.engine.index.clauses[r["source_clause_id"]],
                    self.engine.index.standards,
                    cutoff=as_of_date,
                    standard=standard,
                    strict=strict,
                    pavement=pavement,
                    scope=scope,
                )
            ]
            if (proposals or treatments)
            else []
        )

        if enable_rules and proposals and antecedent_status != "verified_false":
            for t in proposals:
                verdict = infer(
                    t,
                    resolved_inputs,
                    source_rules,
                    self.engine.fields,
                    as_of_date,
                    standard,
                    strict,
                    qualification=self.engine.settings["rule_qualification"],
                )
                rule_trace.append(verdict)
                missing.extend(verdict["missing_fields"])
                if not verdict["rules"]:
                    missing.append(f"{t} 在所选范围内缺少可执行的已审核规则")
                if verdict["status"] == "conflict" or not as_of_date:
                    conflicts += [
                        dict(
                            c,
                            applies_to_judgment=verdict["status"] == "conflict"
                            and c["conflict_type"] == "cross_standard_threshold_difference",
                        )
                        for c in self.engine.conflicts
                        if t in c["treatment_ids"].split("|")
                    ]

        derived_assertions: list[dict[str, Any]] = []
        if reasoning_enabled and (segments or treatments):
            derived_assertions = _compute_derived_assertions_for_context(
                self.engine.db,
                segments,
                data,
                treatments,
                resolved_inputs,
                source_rules if antecedent_status != "verified_false" else [],
                self.engine.fields,
                self.engine.settings["rule_qualification"],
                as_of_date=as_of_date,
                as_of_year=as_of_year,
                standard=standard,
                mode=mode,
            )
            for da in derived_assertions:
                if da["derivation_status"] == "conflict":
                    conflicts.append(
                        {
                            "conflict_id": da["assertion_id"],
                            "conflict_type": "engineering_data_contradiction",
                            "subject": da["subject_id"],
                            "detail": da["value"],
                            "source_ids": da["source_ids"],
                            "applies_to_judgment": True,
                        }
                    )

        if antecedent_status == "unknown":
            missing.append("条件分支前件尚未独立核实；校核仅为条件性结果")
            for verdict in rule_trace:
                verdict["conditional_status"] = verdict["status"]
                verdict["status"] = "insufficient_information"

        return {
            "rule_trace": rule_trace,
            "derived_assertions": derived_assertions,
            "conflicts": conflicts,
            "missing": missing,
            "antecedent_status": antecedent_status,
            "antecedent_evidence": antecedent_evidence,
        }
