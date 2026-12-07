"""Read-only knowledge service. The same operations are available to Python callers."""

from csv import DictReader
from datetime import date
from functools import cached_property
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
import subprocess
from threading import RLock
from urllib.parse import quote

import duckdb
import yaml

from pavement_knowledge.api.research import load_research_catalog
from pavement_knowledge.api.standard_graph import StandardGraphReader, StandardGraphUnavailable
from pavement_knowledge.config import load_config
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig, Neo4jGraphClient
from pavement_knowledge.ingestion.locator import fetch_excel_cell
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.query_parser import norm, parse
from pavement_knowledge.retrieval.structured import (
    facts, resolve_segments, route_maintenance_groups, rows,
)
from pavement_knowledge.retrieval.text import read_lines
from pavement_knowledge.schemas.knowledge import (
    KnowledgeRequest,
    KnowledgeResponse,
    Pagination,
)

LOG = logging.getLogger(__name__)
ROAD_OPERATIONS = {
    "get_segment_info": "segments",
    "get_inspection_history": "inspection_history",
    "get_distress_history": "distress",
    "get_structure_info": "structures",
    "get_traffic_history": "traffic",
    "get_maintenance_history": "maintenance_history",
}
OPERATIONS = (
    *ROAD_OPERATIONS,
    "get_treatment_info",
    "get_cost_reference",
    "retrieve_standard",
    "retrieve_similar_cases",
    "retrieve_knowledge_graph",
    "retrieve_standard_graph",
    "search_standard_graph",
    "get_standard_graph_evidence",
    "check_applicability",
    "get_knowledge_context",
    "rag_query",
    "enhance_query",
    "get_source_evidence",
)
UNAVAILABLE_ERRORS = (duckdb.Error, OSError, RuntimeError, subprocess.SubprocessError)


def source_ids(items):
    ids = {
        identity
        for item in items
        for identity in (
            item.get("source_record_id"),
            item.get("source_id"),
            *item.get("source_ids", []),
        )
    }
    return sorted(str(identity) for identity in ids if identity)


def listed(q, items, *, message=None, **data):
    start = (q.page - 1) * q.limit
    displayed = items[start : start + q.limit]
    return KnowledgeResponse(
        status="ok" if displayed else "no_data",
        data={"items": displayed, **data},
        source_ids=source_ids(displayed),
        message=message or (None if displayed else "当前查询范围内无匹配证据"),
        page=Pagination(
            page=q.page,
            limit=q.limit,
            total=len(items),
            has_next=start + q.limit < len(items),
        ),
    )


class KnowledgeService:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.config = load_config(root=self.root)
        self.processed = self.root / self.config.paths.processed_dir
        self._lock = RLock()

    @cached_property
    def db(self):
        return duckdb.connect(
            str(self.root / self.config.paths.duckdb_path), read_only=True
        )

    @cached_property
    def retrieval(self):
        return Retrieval(self.root)

    @cached_property
    def routes(self):
        return rows(self.db, "SELECT * FROM routes ORDER BY route_id")

    @cached_property
    def taxonomy(self):
        return yaml.safe_load(
            (self.root / "ontology/treatment_taxonomy.yaml").read_text("utf8")
        )["treatments"]

    @cached_property
    def concepts(self):
        return yaml.safe_load(
            (self.root / "ontology/concept_dictionary.yaml").read_text("utf8")
        )

    @cached_property
    def standards(self):
        return {
            item["id"]: item for item in read_lines(self.processed / "standards.jsonl")
        }

    @cached_property
    def clauses(self):
        return {
            item["id"]: item for item in read_lines(self.processed / "clauses.jsonl")
        }

    @cached_property
    def treatment_knowledge(self):
        return {
            item["treatment_id"]: item
            for item in read_lines(self.processed / "treatment_knowledge.jsonl")
        }

    @cached_property
    def assets(self):
        path = self.root / self.config.paths.audit_output_dir / "source_manifest.csv"
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return {r["source_id"]: r for r in DictReader(handle)}

    @cached_property
    def research_catalog(self):
        return load_research_catalog(self.root)

    @cached_property
    def standard_graph(self):
        return StandardGraphReader(self.root)

    @cached_property
    def normative_v2(self):
        from pavement_knowledge.retrieval.normative_index_v2 import NormativeIndexV2

        return NormativeIndexV2(self.root)

    @cached_property
    def langchain_orchestrator(self):
        from pavement_knowledge.retrieval.langchain_orchestrator import (
            LangChainKnowledgeOrchestrator,
        )

        return LangChainKnowledgeOrchestrator(
            self.retrieval,
            self.normative_v2,
            standard_graph_reader=self.standard_graph,
        )

    def close(self):
        with self._lock:
            for key in ("retrieval", "db", "normative_v2"):
                if key in self.__dict__:
                    self.__dict__.pop(key).close()
            self.__dict__.pop("langchain_orchestrator", None)
        from pavement_knowledge.retrieval.model_client import close_all_model_clients

        close_all_model_clients()

    def invoke(
        self, operation: str, request: KnowledgeRequest | dict
    ) -> KnowledgeResponse:
        q = KnowledgeRequest.model_validate(request)
        if operation == "get_knowledge_context" and q.llm_assist and q.page == 1:
            from pavement_knowledge.api.query_assistant import assist_context

            try:
                taxonomy, concepts = self.taxonomy, self.concepts
            except OSError:
                return self._invoke(operation, q)
            return assist_context(
                self.root, q, taxonomy, concepts,
                lambda terms: self._invoke(operation, q, clause_terms=terms),
            )
        return self._invoke(operation, q)

    def _invoke(self, operation, q, *, clause_terms=()):
        if operation in {
            "standard_graph_catalog", "retrieve_standard_graph", "search_standard_graph",
            "get_standard_graph_evidence",
        }:
            try:
                if q.strict or q.as_of_date:
                    raise ValueError("独立规范图谱仅供当前快照查阅，请使用回顾性查询且清空截止日")
                return getattr(self, operation)(q)
            except StandardGraphUnavailable as exc:
                LOG.warning("%s unavailable", operation)
                return KnowledgeResponse(status="unavailable", message=str(exc))
        with self._lock:
            try:
                if operation in ROAD_OPERATIONS:
                    return self._road(q, ROAD_OPERATIONS[operation])
                if operation == "get_knowledge_context":
                    return self.get_knowledge_context(q, clause_terms=clause_terms)
                if operation == "rag_query":
                    return self.rag_query(q)
                if operation in (
                    *OPERATIONS,
                    "catalog",
                    "experiments",
                    "health",
                    "rrf_calibration",
                ):
                    return getattr(self, operation)(q)
                raise ValueError("未定义的知识服务操作")
            except UNAVAILABLE_ERRORS as exc:
                LOG.warning("%s unavailable (%s)", operation, type(exc).__name__)
                return KnowledgeResponse(
                    status="unavailable", message="所需本地数据或索引暂不可用"
                )
            except ValueError as exc:
                if "Rebuild P7 index" in str(exc):
                    LOG.warning("%s requires an index rebuild", operation)
                    return KnowledgeResponse(
                        status="unavailable", message="P7 索引与数据或模型版本不匹配"
                    )
                raise

    def _envelope(self, result, q, operation):
        # The case summary observations are retrospective and have no per-value availability dates.
        if operation in {"retrieve_similar_cases", "get_knowledge_context"} and not q.strict:
            self._attach_case_observations(result["retrieved_cases"])
        graph_error = result["graph"]["status"] == "service_error"
        selected = {
            "retrieve_similar_cases": "retrieved_cases",
            "check_applicability": "rule_trace",
        }.get(operation)
        if selected:
            items = result[selected]
            extra = (
                {"filter_counts": result["case_filter_counts"]}
                if selected == "retrieved_cases"
                else {
                    "inputs": result["rule_inputs"],
                    "input_inspections": result["rule_input_inspections"],
                }
            )
            reply = listed(
                q,
                items,
                **extra,
                message="；".join(result["missing_information"]) or None,
            )
            if selected == "rule_trace":
                reply.source_ids = source_ids(
                    rule for item in items for rule in item["rules"]
                )
            return reply
        lengths = []
        if (
            not q.strict
            and not q.segment_id
            and not result.get("parsed", {}).get("stakes")
            and re.search(r"(?:路段|路线|公路)(?:的)?(?:长度|里程)|全长", q.text)
        ):
            lengths = [
                {key: row[key] for key in (
                    "route_id", "display_name", "route_length_km",
                    "source_record_id", "source_locator",
                )}
                for row in result["road_context"].get("routes", [])
                if row.get("route_length_km") is not None
            ]
            if lengths:
                result["route_lengths"] = lengths
        content = any(
            [
                lengths,
                result["road_context"]["segments"],
                result.get("route_profiles"),
                (result.get("route_maintenance") or {}).get("groups"),
                result["inspection_history"],
                result["retrieved_clauses"],
                result["retrieved_cases"],
                result["rule_trace"],
                result["graph"]["paths"],
            ]
        )
        return KnowledgeResponse(
            status=(
                ("partial" if content else "unavailable")
                if graph_error
                else ("ok" if content else "no_data")
            ),
            data=result,
            source_ids=sorted({v["id"] for v in result["evidence_sources"] if v["id"]}),
            message="；".join(result["missing_information"]) or None,
        )

    def _attach_case_observations(self, matches):
        if not matches:
            return
        observations = rows(
            self.db,
            """
            SELECT case_id, reported_year, before_eval_year, after_eval_year,
                   pre_pqi, post_pqi, observed_pqi_delta,
                   pre_pci_standard, post_pci_standard,
                   pre_rqi, post_rqi, observed_rqi_delta,
                   pre_rdi, post_rdi, observed_rdi_delta,
                   pre_sri, post_sri, observed_sri_delta,
                   pre_pssi, post_pssi
            FROM maintenance_cases
            WHERE case_id IN (SELECT unnest(?))
            """,
            [[item["case_id"] for item in matches]],
        )
        by_id = {row.pop("case_id"): row for row in observations}
        for item in matches:
            item.update(by_id.get(item["case_id"], {}))

    def _request_text(self, q):
        return f"{q.text} {q.year}年".strip() if q.year else q.text

    def _time(self, q, parsed_years=()):
        cutoff = q.as_of_date
        if not cutoff and parsed_years:
            year = max(parsed_years)
            return year, f"{year}-12-31"
        if not cutoff:
            return 9999, None
        return cutoff.year - ((cutoff.month, cutoff.day) != (12, 31)), q.cutoff

    def _road(self, q, key):
        if not (q.segment_id or q.route_id or q.text):
            raise ValueError("请提供 segment_id、route_id 或含路线桩号的问题")
        if q.strict and key == "segments":
            return listed(q, [], message="当前道路档案缺少核实的资料可用日期")
        parsed = parse(self._request_text(q), self.routes, self.taxonomy, self.concepts)
        if q.route_id:
            parsed["route_ids"] = [q.route_id]
        if parsed["route_ambiguous"] and not (q.segment_id or q.route_id):
            return listed(q, [], message="路线名称有歧义，请指定管养区段")
        if (
            q.route_id
            and not q.segment_id
            and not parsed["stakes"]
            and key == "segments"
        ):
            route = next((v for v in self.routes if v["route_id"] == q.route_id), None)
            return listed(q, [route] if route else [], record_type="route")
        segments = resolve_segments(self.db, parsed, q.segment_id, 51)
        limited = len(segments) > 50
        segments = segments[:50]
        if not segments:
            return listed(
                q, [], message="未解析到道路单元，请确认路线、方向、车道和桩号"
            )
        details = {}
        if key == "segments":
            route_ids = {v["route_id"] for v in segments}
            details["routes"] = [v for v in self.routes if v["route_id"] in route_ids]
            items = segments
        else:
            year, cutoff = self._time(q, parsed["years"])
            items = facts(
                self.db, segments, year, parsed["years"], cutoff if q.strict else None
            )[key]
            if cutoff and key == "inspection_history":
                for item in items:
                    item.pop("maintenance_history_raw", None)
            if key == "maintenance_history" and items:
                for item in items:
                    record = self.db.execute(
                        "select source_record_id from maintenance_observation_sources where source_locator=? limit 1",
                        [item["sample_source_locator"]],
                    ).fetchone()
                    if record:
                        item["source_record_id"] = record[0]
        reply = listed(
            q,
            items,
            **details,
            message=(
                "仅在匹配的前 50 个道路单元中查询，请缩小区间"
                if limited
                else (
                    "当前工程记录缺少可核实的资料可用日期"
                    if q.strict and not items
                    else None
                )
            ),
        )
        if key == "segments":
            reply.source_ids = source_ids(details["routes"])
        return reply

    def _run_retrieval(self, q, *, text=None, limit=50, clause_terms=()):
        engine = self.retrieval
        search = self._request_text(q) if text is None else text
        if q.route_id and not q.segment_id:
            search = f"{q.route_id} {search}"
        if q.case_id and q.case_id not in engine.cases:
            return None
        query = engine.query
        options = {}
        if q.retrieval_strategy == "langchain":
            return self.langchain_orchestrator.run(
                {
                    "text": search,
                    "segment_id": q.segment_id,
                    "as_of_date": q.cutoff,
                    "knowledge_time_mode": q.knowledge_time_mode,
                    "case_id": q.case_id,
                    "level": q.level,
                    "cross_road": q.cross_road,
                    "features": q.features.model_dump(exclude_none=True) if q.features else None,
                    "treatment_id": q.treatment_id,
                    "inputs": q.model_dump(mode="json")["inputs"],
                    "standard": q.standard,
                    "hops": q.hops,
                    "limit": limit,
                    "clause_terms": clause_terms,
                    "llm_assist": q.llm_assist,
                    "query_enhance": q.query_enhance,
                    "reasoning_enabled": q.reasoning_enabled,
                    "clause_expansion_enabled": q.clause_expansion_enabled,
                    "case_ranker": q.case_ranker,
                    "use_v2_index": True if not q.use_v2_index else q.use_v2_index,
                    "use_reranker": q.use_reranker,
                    "include_pending_standards": q.include_pending_standards,
                    "privacy_mode": q.privacy_mode,
                }
            )
        if q.retrieval_strategy != "legacy":
            from pavement_knowledge.retrieval.adaptive_fusion import execute_adaptive_or_upgraded_fusion
            from functools import partial

            query = partial(execute_adaptive_or_upgraded_fusion, engine)
            options = dict(retrieval_strategy=q.retrieval_strategy,
                           reasoning_enabled=q.reasoning_enabled,
                           clause_expansion_enabled=q.clause_expansion_enabled,
                           case_ranker=q.case_ranker)
        if clause_terms:
            options["clause_terms"] = clause_terms
        result = query(
            search,
            segment_id=q.segment_id,
            as_of_date=q.cutoff,
            knowledge_time_mode=q.knowledge_time_mode,
            case_id=q.case_id,
            level=q.level,
            cross_road=q.cross_road,
            features=q.features.model_dump(exclude_none=True) if q.features else None,
            treatment_id=q.treatment_id,
            inputs=q.model_dump(mode="json")["inputs"],
            standard=q.standard,
            hops=q.hops,
            limit=limit,
            **options,
        )
        if q.retrieval_strategy == "legacy" and re.search(r"如果|假如|否则|若(?!干)", search) and result["rule_trace"]:
            # The legacy engine is retained for the E5-2 comparison. At the
            # service boundary its hypothetical verdicts must stay conditional.
            for verdict in result["rule_trace"]:
                verdict["conditional_status"] = verdict["status"]
                verdict["status"] = "insufficient_information"
            result["candidate_treatments"] = []
            result["excluded_treatments"] = []
            result["missing_information"].append("旧版融合未核实条件前件；校核仅为条件性结果，前件核查可使用 adaptive")
        return result

    def _attach_route_answers(self, q, result):
        query = norm(q.text)
        lane = re.search(r"(?:几|多少)(?:条|个)?车道|车道(?:总)?数", query)
        grade = re.search(r"(?:公路|道路)(?:技术)?等级|技术等级", query)
        history = re.search(r"养护(?:历史|记录|标注)|历年养护|做过哪些养护", query)
        if not (lane or grade or history):
            return
        parsed = result.get("parsed", {})
        if q.segment_id or parsed.get("stakes"):
            return
        missing = result["missing_information"]
        if q.strict:
            if "工程来源缺少核实的资料可用日期" not in missing:
                missing.append("路线档案和养护标注需要已核实的资料可用日期，当前严格历史截面无法引用")
            return
        routes = result["road_context"].get("routes", [])
        if len(routes) != 1 or parsed.get("route_ambiguous"):
            missing.append("请补充唯一的管养路段名称或路线编号，以查询路线档案或养护历史")
            return
        route = routes[0]
        if lane or grade:
            profile = {key: route.get(key) for key in (
                "route_id", "display_name", "source_record_id", "source_locator",
            )}
            if lane:
                profile["lane_count"] = route.get("lane_count") or None
                if profile["lane_count"] is None:
                    missing.append("当前路线档案缺少可核实的车道数")
            if grade:
                profile["highway_grade"] = route.get("highway_grade") or None
                if profile["highway_grade"] is None:
                    missing.append("当前路线档案缺少可核实的公路技术等级")
            result["route_profiles"] = [profile]
        if not history:
            return
        if parsed.get("directions") or parsed.get("lane"):
            missing.append("查询指定方向或车道的养护记录时，请补充桩号或道路单元编号")
            return
        relative = re.search(r"(?:最近|近|过去)([1-9]\d?|[一二两三四五六七八九十])年", query)
        years = parsed.get("years", [])
        cutoff = result.get("as_of_date")
        end_year = start_year = None
        if cutoff or relative:
            day = date.fromisoformat(cutoff) if cutoff else date.today()
            end_year = day.year - ((day.month, day.day) != (12, 31))
        if relative:
            value = relative[1].replace("两", "二")
            count = int(value) if value.isdecimal() else "一二三四五六七八九十".index(value) + 1
            start_year = end_year - count + 1
        groups = route_maintenance_groups(
            self.db, route["route_id"], start_year, end_year, years, q.limit,
        )
        total = groups[0]["total_groups"] if groups else 0
        for group in groups:
            group.pop("total_groups")
            locator = group["sample_source_locator"]
            if locator:
                source = {"id": None, "locator": locator}
                if source not in result["evidence_sources"]:
                    result["evidence_sources"].append(source)
        result["route_maintenance"] = {
            "route_id": route["route_id"], "display_name": route["display_name"],
            "start_year": start_year, "end_year": end_year, "years": years,
            "total_groups": total, "groups": groups,
        }
        if not groups:
            missing.append("所查范围内未检出可引用的养护标注，档案空白无法确认养护情况")
        elif total > len(groups):
            missing.append(f"共检出 {total} 组养护标注，当前展示 {len(groups)} 组，可缩小年份范围继续查询")

    def enhance_query(self, q):
        if not q.text:
            raise ValueError("请输入需要增强的工程或规范问题")
        from pavement_knowledge.llm.query_enhancer import enhance_user_query

        enhanced = enhance_user_query(
            self.root,
            q.text,
            self.taxonomy,
            self.concepts,
            standard=q.standard,
            segment_id=q.segment_id,
            case_id=q.case_id,
        )
        return KnowledgeResponse(status="ok", data=enhanced)

    def get_knowledge_context(self, q, *, clause_terms=()):
        if not (
            q.text
            or q.segment_id
            or q.case_id
            or q.treatment_id
            or q.route_id
            or q.features
        ):
            raise ValueError("请提供问题、道路单元、案例或工法")
        if q.page != 1:
            raise ValueError("统一上下文使用单次限量返回，独立结果请用对应通道接口分页")
        result = self._run_retrieval(q, limit=q.limit, clause_terms=clause_terms)
        if result is None:
            return KnowledgeResponse(status="no_data", message="未找到指定案例")
        self._attach_route_answers(q, result)
        return self._envelope(result, q, "get_knowledge_context")

    def rag_query(self, q):
        """LangChain/LangGraph multi-source retrieval + citation-grounded synthesis endpoint."""
        if not (
            q.text
            or q.segment_id
            or q.case_id
            or q.treatment_id
            or q.route_id
            or q.features
        ):
            raise ValueError("请提供问题、道路单元、案例或工法")
        search = self._request_text(q)
        if q.route_id and not q.segment_id:
            search = f"{q.route_id} {search}"
        if q.case_id and q.case_id not in self.retrieval.cases:
            return KnowledgeResponse(status="no_data", message="未找到指定案例")
        result = self.langchain_orchestrator.run(
            {
                "text": search,
                "segment_id": q.segment_id,
                "as_of_date": q.cutoff,
                "knowledge_time_mode": q.knowledge_time_mode,
                "case_id": q.case_id,
                "level": q.level,
                "cross_road": q.cross_road,
                "features": q.features.model_dump(exclude_none=True) if q.features else None,
                "treatment_id": q.treatment_id,
                "inputs": q.model_dump(mode="json")["inputs"],
                "standard": q.standard,
                "hops": q.hops,
                "limit": q.limit,
                "llm_assist": True if q.llm_assist else False,
                "query_enhance": q.query_enhance,
                "reasoning_enabled": q.reasoning_enabled,
                "clause_expansion_enabled": True,
                "case_ranker": q.case_ranker,
                "use_v2_index": True,
                "use_reranker": q.use_reranker,
                "include_pending_standards": q.include_pending_standards,
                "privacy_mode": q.privacy_mode,
            }
        )
        self._attach_route_answers(q, result)
        return self._envelope(result, q, "get_knowledge_context")

    def retrieve_similar_cases(self, q):
        if not (q.case_id or q.features or q.segment_id or q.text):
            raise ValueError("请提供 case_id、features 或路段条件")
        result = self._run_retrieval(q, text=f"{self._request_text(q)} 相似案例")
        return (
            self._envelope(result, q, "retrieve_similar_cases")
            if result
            else listed(q, [], message="未找到指定案例")
        )

    def retrieve_knowledge_graph(self, q):
        from pavement_knowledge.retrieval.graph import PATHS, paths

        parsed = parse(self._request_text(q), self.routes, self.taxonomy, self.concepts)
        if q.route_id:
            parsed["route_ids"] = [q.route_id]
        segments = resolve_segments(self.db, parsed, q.segment_id, 10)
        anchors = [("Segment", s["segment_id"]) for s in segments]
        anchors.extend(
            ("Treatment", t)
            for t in ([q.treatment_id] if q.treatment_id else parsed["treatment_ids"])
        )
        anchors.extend(("DistressType", d) for d in parsed["distresses"])
        if not anchors and not parsed["stakes"] and len(parsed["route_ids"]) == 1:
            anchors = [("Route", parsed["route_ids"][0])]
        if not anchors:
            return listed(
                q,
                [],
                graph_status="not_routed",
                message="请提供可解析的道路单元、路线、病害或工法",
            )
        _, cutoff = self._time(q, parsed["years"])
        indicators = parsed["indicators"]
        preferred = tuple(
            name
            for name, enabled in (
                (
                    "PQI",
                    any(i in indicators for i in ("PQI", "RQI", "RDI", "SRI", "PSSI")),
                ),
                ("MQI", any(i in indicators for i in ("MQI", "SCI", "TCI", "BCI"))),
                ("asphalt_PCI", any(i.startswith("PCI") for i in indicators)),
                ("cement_PCI", any(i.startswith("PCI") for i in indicators)),
            )
            if enabled
        )
        graph = paths(
            self.root,
            anchors,
            q.hops,
            50,
            cutoff,
            q.strict,
            inspection_years=parsed["years"],
            preferred_inspection_types=preferred,
        )
        graph_paths = graph["paths"]
        if preferred or parsed["years"]:
            # Keep the retriever's within-template order when paginating all templates.
            graph_paths = sorted(
                graph_paths,
                key=lambda path: path["relations"][:1] != ["HAS_INSPECTION"],
            )
        reply = listed(
            q,
            graph_paths,
            graph_status=graph["status"],
            anchors=[a[1] for a in anchors],
        )
        if graph["status"] == "service_error":
            reply.status = "unavailable"
            reply.message = "Neo4j 查询暂不可用"
        elif q.strict:
            reply.message = "图谱路径缺少核实的资料可用日期"
        reply.source_ids = sorted(
            {
                identity
                for p in reply.data["items"]
                for identity in [
                    *(e.get("source_id") for e in p["evidence"]),
                    *p["nodes"],
                ]
                if identity and identity.startswith(("SRC_", "SREC_"))
            }
        )
        return reply

    def retrieve_standard(self, q):
        if not (q.text or q.treatment_id):
            raise ValueError("请提供条款问题或工法 ID")
        terms = q.text or next(
            (v["standard_name"] for v in self.taxonomy if v["id"] == q.treatment_id),
            q.treatment_id,
        )
        parsed = parse(self._request_text(q), self.routes, self.taxonomy, self.concepts)
        _, cutoff = self._time(q, parsed["years"])
        pavement = q.inputs.get("pavement_type")
        scope = q.inputs.get("highway_grade", "expressway")

        if not q.use_v2_index:
            items = self.retrieval.index.search(
                terms,
                cutoff,
                q.standard,
                pavement,
                scope,
                50,
                q.strict,
            )
            if q.strict and not items:
                return listed(q, [], message="截止日前无符合范围的已审核条款")
            return listed(q, items)

        enhancement = None
        queries = [terms]
        target_std = q.standard
        if q.llm_assist:
            from pavement_knowledge.llm.query_enhancer import enhance_user_query

            enhancement = enhance_user_query(
                self.root,
                terms,
                self.taxonomy,
                self.concepts,
                standard=q.standard,
                segment_id=q.segment_id,
                case_id=q.case_id,
            )
            for rq in enhancement.get("rewritten_queries", [])[:2]:
                if rq not in queries:
                    queries.append(rq)
            if not target_std and enhancement.get("detected_standard"):
                target_std = enhancement["detected_standard"]
            if not pavement and enhancement.get("detected_pavement_type"):
                pavement = enhancement["detected_pavement_type"]

        adj = None
        if q.clause_expansion_enabled:
            from pavement_knowledge.retrieval.clause_graph import build_and_audit_clause_edges

            _, adj = build_and_audit_clause_edges(self.root)

        if len(queries) == 1:
            items = self.normative_v2.search(
                queries[0],
                cutoff=cutoff,
                standard=target_std,
                pavement=pavement,
                scope=scope,
                limit=50,
                strict=q.strict,
                use_reranker=q.use_reranker,
                include_pending_standards=q.include_pending_standards,
                clause_adj=adj,
                char_budget=None,
            )
        else:
            by_id: dict[str, dict] = {}
            rrf_pool: dict[str, float] = {}
            for q_idx, q_str in enumerate(queries):
                hits = self.normative_v2.search(
                    q_str,
                    cutoff=cutoff,
                    standard=target_std,
                    pavement=pavement,
                    scope=scope,
                    limit=24,
                    strict=q.strict,
                    use_reranker=False,
                    include_pending_standards=q.include_pending_standards,
                    clause_adj=adj,
                    char_budget=None,
                )
                w = 1.0 if q_idx == 0 else 0.55
                for rk, hit in enumerate(hits, 1):
                    by_id.setdefault(hit["id"], hit)
                    rrf_pool[hit["id"]] = rrf_pool.get(hit["id"], 0.0) + w / (60 + rk)
            for cid, hit in by_id.items():
                hit["rrf"] = round(rrf_pool[cid], 8)
            items = sorted(by_id.values(), key=lambda c: (-c["rrf"], c["id"]))[:50]
            rerank_cfg = self.normative_v2.rerank_cfg
            if q.use_reranker and rerank_cfg.get("enabled") and rerank_cfg.get("model") and len(items) > 1:
                from pavement_knowledge.retrieval.chunking import _plain_text
                from pavement_knowledge.retrieval.model_client import get_model_client

                top_n = int(rerank_cfg.get("top_n", 20))
                top_pool = items[:top_n]
                client = get_model_client(self.normative_v2.settings["embedding"], rerank_cfg)
                scores = client.rerank(
                    terms,
                    [
                        f"[标准: {c['standard']} | 条款: {c.get('clause_number', '')}]\n{_plain_text(c.get('raw_text', ''))[:1000]}"
                        for c in top_pool
                    ],
                    batch_size=int(rerank_cfg.get("batch_size", 16)),
                    max_tokens=int(rerank_cfg.get("max_tokens", 512)),
                )
                for item, sc in zip(top_pool, scores, strict=True):
                    item["rerank_score"] = round(float(sc), 6)
                    role_bias = -0.08 if item.get("clause_type") == "commentary" else (0.02 if item.get("clause_type") == "table" else 0.0)
                    item["_sort"] = float(sc) + role_bias
                top_pool.sort(key=lambda c: (-c.pop("_sort", 0.0), -c["rrf"], c["id"]))
                items = top_pool + items[top_n:]

        if q.strict and not items:
            return listed(q, [], message="截止日前无符合范围的已审核条款", query_enhancement=enhancement)
        return listed(q, items, query_enhancement=enhancement)

    def standard_graph_catalog(self, q):
        data = self.standard_graph.catalog()
        partial = data["vector_status"] == "unavailable"
        return KnowledgeResponse(
            status="partial" if partial else "ok", data=data, message=data.get("vector_message"),
        )

    def search_standard_graph(self, q):
        if not q.text:
            raise ValueError("请输入规范检索问题")
        enhancement = None
        rewrites: list[str] = []
        target_std = q.standard
        if q.llm_assist:
            from pavement_knowledge.llm.query_enhancer import enhance_user_query

            enhancement = enhance_user_query(
                self.root,
                q.text,
                self.taxonomy,
                self.concepts,
                standard=q.standard,
            )
            rewrites = list(enhancement.get("rewritten_queries", []))[:2]
            if not target_std and enhancement.get("detected_standard"):
                target_std = enhancement["detected_standard"]
        snapshot, hits = self.standard_graph.search(
            q.text, target_std, q.limit, rewritten_queries=rewrites
        )
        data = {"snapshot_id": snapshot, "items": hits}
        if enhancement is not None:
            data["query_enhancement"] = enhancement
        return KnowledgeResponse(
            status="ok" if hits else "no_data",
            data=data,
            message=None if hits else "当前规范范围内没有匹配的条款。",
        )

    def retrieve_standard_graph(self, q):
        if not q.node_id:
            raise ValueError("请提供规范图谱节点 ID")
        data = self.standard_graph.neighborhood(q.node_id, q.include_candidates)
        return KnowledgeResponse(
            status="ok" if data else "no_data", data=data,
            message=None if data else "当前规范图谱快照中没有该节点。",
        )

    def get_standard_graph_evidence(self, q):
        if not q.node_id:
            raise ValueError("请提供规范图谱证据节点 ID")
        data = self.standard_graph.evidence(q.node_id)
        return KnowledgeResponse(
            status="ok" if data else "no_data", data=data,
            source_ids=[data["source_id"]] if data and data.get("source_id") else [],
            message=None if data else "当前规范图谱中没有该节点的原文。",
        )

    def check_applicability(self, q):
        if not (
            q.treatment_id
            or parse(q.text, self.routes, self.taxonomy, self.concepts)["treatment_ids"]
        ):
            raise ValueError("请提供工法 ID 或明确的工法名称")
        result = self._run_retrieval(q, limit=10)
        if result is None:
            return listed(q, [], message="未找到指定案例")
        return self._envelope(result, q, "check_applicability")

    def _treatments(self, q):
        return (
            [q.treatment_id]
            if q.treatment_id
            else parse(q.text, self.routes, self.taxonomy, self.concepts)[
                "treatment_ids"
            ]
        )

    def get_treatment_info(self, q):
        treatments = self._treatments(q)
        if not treatments:
            return listed(q, [], message="未识别该工法")
        if q.strict:
            return listed(
                q,
                [],
                message="工法字典快照缺少独立的历史可用日期，请查询指定版本的条款",
            )
        historical = rows(
            self.db,
            "select * from treatment_dictionary where treatment_id in (select unnest(?)) order by treatment_id",
            [treatments],
        )
        dictionary = {}
        for item in historical:
            item["aliases"] = json.loads(item.pop("aliases_json") or "[]")
            dictionary[item["treatment_id"]] = item
        known = set(dictionary) | set(self.treatment_knowledge)
        return listed(
            q,
            [
                dictionary.get(key, {}) | self.treatment_knowledge.get(key, {})
                for key in treatments
                if key in known
            ],
        )

    def get_cost_reference(self, q):
        treatments = self._treatments(q)
        if q.as_of_date or q.year:
            return listed(q, [], message="费用和寿命参考缺少核实的资料可用日期")
        if not treatments:
            return listed(q, [], message="未识别该工法")
        items = [
            item
            for table in ("cost_references", "life_references")
            for item in rows(
                self.db,
                f"select * from {table} where treatment_id in (select unnest(?)) order by id",
                [treatments],
            )
        ]
        return listed(q, items, reference_only=True)

    def _standard_available(self, standard, cutoff):
        return bool(
            standard
            and standard["review_status"] == "approved"
            and standard.get("publish_date")
            and standard.get("valid_from")
            and standard["publish_date"] <= cutoff
            and standard["valid_from"] <= cutoff
            and (not standard.get("valid_to") or cutoff <= standard["valid_to"])
            and (
                not standard.get("superseded_year")
                or int(cutoff[:4]) < standard["superseded_year"]
            )
        )

    def get_source_evidence(self, q):
        if bool(q.source_id) == bool(q.locator):
            raise ValueError("source_id 与 locator 需提供且只能提供一项")
        token = q.source_id or q.locator
        clause = (
            self.clauses.get(token)
            if q.source_id
            else next(
                (v for v in self.clauses.values() if v["page_or_location"] == token),
                None,
            )
        )
        if clause and (
            not q.strict
            or (
                clause["review_status"] == "approved"
                and self._standard_available(
                    self.standards.get(clause["standard_id"]), q.cutoff
                )
            )
        ):
            return KnowledgeResponse(
                status="ok",
                data={"kind": "clause", **clause},
                source_ids=[clause["source_id"]],
            )
        asset = self.assets.get(token) if q.source_id else None
        known_standard = next(
            (v for v in self.standards.values() if v.get("source_id") == token), None
        )
        if asset and (
            not q.strict or self._standard_available(known_standard, q.cutoff)
        ):
            return KnowledgeResponse(
                status="ok",
                data={"kind": "document", **asset},
                source_ids=[asset["source_id"]],
            )
        if q.strict:
            return KnowledgeResponse(
                status="no_data", message="截止日前无已核实可用的该来源"
            )
        field = "source_record_id" if q.source_id else "source_locator"
        records = rows(
            self.db,
            f"select * from source_records where {field}=? order by source_record_id limit 1",
            [token],
        )
        observation = None
        if not records and q.locator:
            matches = rows(
                self.db,
                "select * from maintenance_observation_sources where source_locator=? limit 1",
                [token],
            )
            if matches:
                observation = matches[0]
                records = rows(
                    self.db,
                    "select * from source_records where source_record_id=?",
                    [observation["source_record_id"]],
                )
        cell = None
        if not records and q.locator:
            match = re.fullmatch(
                r"(.+\.xlsx)#sheet=(.+)!([A-Z]{1,3})([1-9][0-9]{0,7})", token
            )
            if match:
                relative, sheet, _, number = match.groups()
                if (self.root / relative).resolve().is_relative_to(self.root):
                    records = rows(
                        self.db,
                        """
                        select * from source_records where relative_path=? and sheet_name=? and row_number=?
                        order by source_record_id limit 1
                    """,
                        [relative, sheet, int(number)],
                    )
                    if records:
                        sample = fetch_excel_cell(self.root, token)
                        cell = {
                            "locator": sample.locator,
                            "value": sample.value,
                            "formula": sample.formula,
                        }
        if not records:
            return KnowledgeResponse(
                status="no_data", message="该 ID 或位置未登记为来源"
            )
        record = records[0]
        record["raw_values"] = json.loads(record.pop("raw_values_json") or "{}")
        if observation:
            record["observation"] = observation
        if cell:
            record["cell"] = cell
        return KnowledgeResponse(
            status="ok",
            data={"kind": "raw_row", **record},
            source_ids=sorted({record["source_record_id"], record["source_id"]}),
        )

    def catalog(self, q):
        segments = rows(
            self.db,
            """
            SELECT m.segment_id, m.route_id, m.direction_code, m.lane_code,
                   m.start_stake_m, m.end_stake_m
            FROM segment_master m
            JOIN (SELECT DISTINCT segment_id FROM maintenance_cases WHERE case_quality_grade='B'
                  AND before_pqi_inspection_id IS NOT NULL AND segment_id IS NOT NULL) b USING(segment_id)
            QUALIFY row_number() over(partition by m.route_id order by m.segment_id) <= 2
            ORDER BY m.route_id, m.segment_id
        """,
        )
        cases = rows(
            self.db,
            """
            SELECT case_id,case_level,route_id,route_display_name,decision_cutoff_year,
                   reported_year,start_stake_m,end_stake_m,lane_code,case_quality_grade
            FROM maintenance_cases WHERE case_quality_grade='B' AND before_pqi_inspection_id IS NOT NULL
            QUALIFY row_number() over(partition by route_id,case_level order by reported_year desc, case_id) = 1
            ORDER BY route_id,case_level
        """,
        )
        return KnowledgeResponse(
            status="ok",
            data={
                "routes": self.routes,
                "example_segments": segments,
                "example_cases": cases,
                "treatments": [
                    {"treatment_id": t["id"], "standard_name": t["standard_name"]}
                    for t in self.taxonomy
                ],
            },
        )

    def rrf_calibration(self, q):
        artifact = self.root / "results/delivery/rrf_calibration.json"
        manifest = self.root / self.config.paths.retrieval_index_dir / "manifest.json"
        if not (artifact.is_file() and manifest.is_file()):
            return KnowledgeResponse(status="no_data", message="缺少可用的 RRF 校准")
        calibration = json.loads(artifact.read_text("utf8"))
        if (
            calibration["index_manifest_sha256"]
            != sha256(manifest.read_bytes()).hexdigest()
            or calibration["standards_sha256"]
            != sha256((self.processed / "standards.jsonl").read_bytes()).hexdigest()
        ):
            return KnowledgeResponse(
                status="no_data", message="规范索引已变更，需要重新校准"
            )
        return KnowledgeResponse(
            status="ok",
            data={"model": calibration["model"], "target": calibration["target"]},
        )

    def experiments(self, q):
        output = self.root / "results/evaluation"
        manifest = json.loads((output / "run_manifest.json").read_text("utf8"))
        with (output / "metrics.csv").open(encoding="utf-8-sig", newline="") as handle:
            summary = [
                row
                | {
                    "mean": float(row["mean"]),
                    "n": int(row["n"]),
                    "k": int(row["k"]) if row["k"] else None,
                }
                for row in DictReader(handle)
                if row["split"] == "test"
                and (row["scope"] == "all" or row["task"] == "availability")
                and row["mean"]
                and row["k"] in ("10", "")
                and row["metric"]
                in (
                    "ndcg",
                    "complete_task",
                    "macro_f1",
                    "accuracy",
                    "edition_gate_correct",
                    "abstained_and_explained",
                    "engineering_records_returned",
                )
            ]
        figures = {}
        for path in sorted((output / "figures").glob("*")):
            extension = path.suffix.lower().lstrip(".")
            if extension in {"png", "pdf", "svg"} and path.is_file():
                figures.setdefault(path.stem, {})[extension] = (
                    "/research/figures/" + quote(path.name)
                )
        if (self.root / "results/ontology/schema_paths.svg").is_file():
            figures["schema_paths"] = {"svg": "/research/schema_paths.svg"}
        v2_eval_path = self.root / "results/research/retrieval_v2_eval/summary.json"
        v2_eval = json.loads(v2_eval_path.read_text("utf8")) if v2_eval_path.is_file() else None
        return KnowledgeResponse(
            status="ok",
            data={
                "version": manifest["evaluation"]["version"],
                "summary": summary,
                "scope": "P8 冻结基线",
                "research_topics": self.research_catalog[0],
                "figures": [
                    {"id": stem, "formats": formats} for stem, formats in figures.items()
                ],
                "rule_confusion": json.loads(
                    (output / "rule_confusion.json").read_text("utf8")
                ),
                **({"retrieval_v2_eval": v2_eval} if v2_eval else {}),
            },
        )

    def health(self, q):
        tables = {r[0] for r in self.db.execute("show tables").fetchall()}
        missing = sorted(
            {
                "routes",
                "segment_master",
                "inspections",
                "maintenance_cases",
                "applicability_rules",
            }
            - tables
        )
        index_state = "missing"
        index = {}
        index_path = self.root / self.config.paths.retrieval_index_dir / "manifest.json"
        if index_path.is_file():
            index = json.loads(index_path.read_text("utf8"))
            index_state = (
                "ready"
                if all(
                    sha256((self.processed / file).read_bytes()).hexdigest()
                    == index.get(key)
                    for file, key in (
                        ("clauses.jsonl", "corpus_sha256"),
                        ("maintenance_cases.jsonl", "cases_sha256"),
                    )
                )
                else "stale"
            )
        graph_ok, _ = Neo4jGraphClient(
            Neo4jConfig.from_env(self.root)
        ).probe_availability()
        status = (
            "ok" if not missing and graph_ok and index_state == "ready" else "partial"
        )
        return KnowledgeResponse(
            status=status,
            data={
                "version": self.config.project.version,
                "phase": self.config.project.phase,
                "duckdb": "ready" if not missing else "missing_tables",
                "missing_tables": missing,
                "neo4j": "reachable" if graph_ok else "unavailable",
                "index": index_state,
                "index_version": index.get("version"),
            },
        )
