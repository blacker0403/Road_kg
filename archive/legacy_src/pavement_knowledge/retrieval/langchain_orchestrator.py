"""LangGraph multi-source retrieval and citation-grounded QA orchestrator."""

from __future__ import annotations

from datetime import date
import hashlib
import json
import re
from time import perf_counter
from typing import Any, Literal, Mapping, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
import yaml

from pavement_knowledge.llm.deepseek_client import (
    LLMUnavailableError,
    build_deepseek_chat_model,
    invoke_structured,
)
from pavement_knowledge.retrieval.adaptive_fusion import classify_query_intents
from pavement_knowledge.retrieval.chunking import _plain_text
from pavement_knowledge.retrieval.clause_graph import (
    build_and_audit_clause_edges,
    clause_allowed_at_query_scope,
    search_with_clause_expansion,
)
from pavement_knowledge.retrieval.langchain_retrievers import (
    ApplicabilityRuleRunnable,
    EngineeringFactRetriever,
    NormativeHybridRetriever,
    SimilarCaseRetriever,
    TemporalGraphRetriever,
)
from pavement_knowledge.retrieval.model_client import get_model_client
from pavement_knowledge.retrieval.query_parser import parse
from pavement_knowledge.retrieval.text import read_lines

_STAKE_MASK_RE = re.compile(r"K\s*\d+\s*\+\s*\d+(?:\.\d+)?", re.IGNORECASE)
_CITE_RE = re.compile(r"\[(E\d+)\]")


class QueryPlan(BaseModel):
    intents: list[str] = Field(default_factory=list)
    rewritten_normative_queries: list[str] = Field(default_factory=list)
    target_standard: str | None = None
    target_pavement_type: Literal["asphalt", "cement", "composite"] | None = None
    needs_engineering_facts: bool = False
    needs_graph: bool = False
    needs_cases: bool = False
    needs_rules: bool = False


class SynthesizedAnswer(BaseModel):
    answer_markdown: str
    cited_evidence_ids: list[str] = Field(default_factory=list)
    unanswered_aspects: list[str] = Field(default_factory=list)


class KnowledgeRAGState(TypedDict, total=False):
    request: dict[str, Any]
    parsed: dict[str, Any]
    route_plan: dict[str, Any]
    query_plan: dict[str, Any]
    query_plan_status: str
    query_enhancement: dict[str, Any]
    as_of_date: str | None
    year: int
    strict: bool
    normative_queries: list[str]
    target_standard: str | None
    target_pavement: str | None
    matches: list[dict[str, Any]]
    segments: list[dict[str, Any]]
    data: dict[str, list[dict[str, Any]]]
    treatments: list[str]
    refs: list[dict[str, Any]]
    resolved_inputs: dict[str, Any]
    input_evidence: dict[str, str]
    clauses: list[dict[str, Any]]
    retrieved_cases: list[dict[str, Any]]
    skipped_cases: dict[str, int]
    rule_trace: list[dict[str, Any]]
    derived_assertions: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    graph: dict[str, Any]
    missing: list[str]
    evidence_sources: list[dict[str, Any]]
    evidence_cards: list[dict[str, Any]]
    synthesis: dict[str, Any]
    timings_ms: dict[str, float]
    result: dict[str, Any]


def _sanitize_query_for_cloud(text: str, segment_id: str | None, case_id: str | None) -> str:
    masked = _STAKE_MASK_RE.sub("<桩号区间>", text or "")
    if segment_id:
        masked = masked.replace(segment_id, "<道路单元>")
    if case_id:
        masked = masked.replace(case_id, "<案例标识>")
    return masked.strip()


def _build_evidence_cards(
    *,
    data: Mapping[str, Any],
    clauses: list[dict[str, Any]],
    retrieved_cases: list[dict[str, Any]],
    rule_trace: list[dict[str, Any]],
    conflicts: list[dict[str, Any]],
    graph: Mapping[str, Any],
    taxonomy: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    treatment_names = {item["id"]: item["standard_name"] for item in taxonomy}
    verdicts_cn = {
        "applicable": "适用",
        "not_applicable": "不适用",
        "conflict": "条件冲突",
        "insufficient_information": "信息不足",
    }
    cards: list[dict[str, Any]] = []

    def add_card(
        kind: str,
        text: str,
        sources: list[dict[str, Any]],
        privacy_scope: Literal["public_normative", "private_engineering"],
        extra: dict[str, Any] | None = None,
    ) -> None:
        clean_sources = [s for s in sources if s.get("id") or s.get("locator")]
        cards.append(
            {
                "id": f"E{len(cards) + 1}",
                "kind": kind,
                "privacy_scope": privacy_scope,
                "text": text,
                "sources": clean_sources,
                **(extra or {}),
            }
        )

    for v in rule_trace:
        state = verdicts_cn.get(v["status"], v["status"])
        tname = treatment_names.get(v["treatment_id"], v["treatment_id"])
        txt = f"{tname} 规则校核结论：{state}。"
        if v.get("missing_fields"):
            txt += "待核实字段：" + "、".join(v["missing_fields"]) + "。"
        refs = [
            {"id": r.get("clause_id") or r.get("source_id"), "locator": r.get("locator")}
            for r in v.get("rules", [])
        ]
        add_card("规则校核", txt, refs, "public_normative", {"treatment_id": v["treatment_id"], "status": v["status"]})

    for c in conflicts[:4]:
        txt = f"冲突保留（{c.get('conflict_type', 'conflict')}）：{c.get('detail') or c.get('conflict_note') or c.get('conflict_id')}"
        add_card(
            "冲突警示",
            txt,
            [{"id": c.get("conflict_id"), "locator": c.get("source_locator")}],
            "public_normative" if "standard" in str(c.get("conflict_type", "")) else "private_engineering",
        )

    for cl in clauses[:8]:
        excerpt = " ".join((cl.get("raw_text") or "").split())
        snippet = excerpt[:420] + ("…" if len(excerpt) > 420 else "")
        add_card(
            "规范条款",
            f"{cl.get('standard') or cl.get('standard_code', '')} {cl.get('clause_number', '')}：{snippet}".strip(),
            [{"id": cl.get("id"), "locator": cl.get("locator"), "source_id": cl.get("source_id")}],
            "public_normative",
            {
                "standard": cl.get("standard") or cl.get("standard_code"),
                "clause_number": cl.get("clause_number"),
                "review_status": cl.get("review_status"),
            },
        )

    for row in data.get("inspection_history", [])[:4]:
        metrics = [
            f"{k.upper()}={row[k]}"
            for k in ("pqi", "pci_standard", "rqi", "rdi", "sri", "pssi", "mqi")
            if row.get(k) is not None
        ]
        if metrics:
            txt = f"单元 {row.get('segment_id', '')} {row.get('evaluation_year', '')}年检测（{row.get('source_table_type', '')}）：" + "，".join(metrics)
            add_card(
                "检测记录",
                txt,
                [{"id": row.get("source_record_id"), "locator": row.get("source_locator")}],
                "private_engineering",
            )

    for row in data.get("distress", [])[:3]:
        txt = f"{row.get('evaluation_year', '')}年病害：{row.get('distress_name_cn')}（{row.get('severity')}）实测 {row.get('measured_value')} {row.get('unit')}"
        add_card("病害记录", txt, [{"id": row.get("distress_record_id"), "locator": row.get("source_locator")}], "private_engineering")

    for row in data.get("structures", [])[:2]:
        txt = f"路面结构：{row.get('raw_structure_category')} / 基层：{row.get('raw_base_category')}，面层厚 {row.get('surface_thickness_cm')} cm"
        add_card("路面结构", txt, [{"id": row.get("source_record_id"), "locator": row.get("source_locator")}], "private_engineering")

    for row in data.get("traffic", [])[:2]:
        txt = f"{row.get('traffic_year')}年交通量：{row.get('natural_traffic_veh_per_day')} {row.get('traffic_metric_unit', '')}"
        add_card("交通记录", txt, [{"id": row.get("source_record_id"), "locator": row.get("source_locator")}], "private_engineering")

    for row in data.get("maintenance_history", [])[:3]:
        txt = f"养护标注（{row.get('reported_year')}年）：{row.get('raw_measure_name')}（{row.get('event_status')}）"
        add_card("养护标注", txt, [{"id": row.get("event_id"), "locator": row.get("sample_source_locator")}], "private_engineering")

    for case in retrieved_cases[:3]:
        t_id = case.get("historical_treatment")
        txt = f"相似案例 {case['case_id']}：历史措施 {treatment_names.get(t_id, t_id)}，相似度 {case.get('similarity_score', '')}"
        add_card("相似案例", txt, [{"id": case.get("source_id"), "locator": case.get("locator")}], "private_engineering")

    for p in graph.get("paths", [])[:2]:
        chain = " → ".join(str(x) for x in p.get("relations", []))
        refs = [{"id": e.get("source_id"), "locator": e.get("locator")} for e in p.get("evidence", []) if e]
        add_card("图谱路径", f"关联路径：{chain}", refs, "private_engineering")

    return cards


def verify_and_finalize_answer(
    raw_answer: SynthesizedAnswer,
    cards: list[dict[str, Any]],
    *,
    privacy_mode: str,
    missing_information: list[str],
    conflicts: list[dict[str, Any]],
) -> dict[str, Any]:
    valid_ids = {c["id"] for c in cards}
    found_cites = _CITE_RE.findall(raw_answer.answer_markdown)
    invalid_cites = sorted({cid for cid in found_cites if cid not in valid_ids})
    valid_cites = sorted({cid for cid in found_cites if cid in valid_ids} | {cid for cid in raw_answer.cited_evidence_ids if cid in valid_ids})

    cleaned_md = raw_answer.answer_markdown
    for bad in invalid_cites:
        cleaned_md = cleaned_md.replace(f"[{bad}]", "[未核实引用已拦截]")

    private_cards = [c for c in cards if c["privacy_scope"] == "private_engineering"]
    if privacy_mode == "normative_synthesis" and private_cards:
        cleaned_md += "\n\n**本地工程实测证据（未上传外部模型）：**\n" + "\n".join(
            f"- [{c['id']}] {c['text']}" for c in private_cards
        )

    if conflicts:
        cleaned_md += f"\n\n**冲突保留提示：** 检出 {len(conflicts)} 条规则或数据冲突，请按原规范与台账人工核对。"
    if missing_information:
        cleaned_md += "\n\n**局限与待核实项：** " + "；".join(missing_information)

    grounding_verified = len(invalid_cites) == 0 and (bool(valid_cites) or not cards)
    return {
        "status": "assisted",
        "grounding_verified": grounding_verified,
        "invalid_citations_blocked": invalid_cites,
        "cited_evidence_ids": valid_cites,
        "answer_markdown": cleaned_md.strip(),
        "unanswered_aspects": raw_answer.unanswered_aspects,
        "privacy_mode": privacy_mode,
    }


class LangChainKnowledgeOrchestrator:
    """Compiled LangGraph multi-source retrieval & grounded QA orchestrator."""

    def __init__(
        self,
        engine: Any,
        index_v2: Any,
        *,
        standard_graph_reader: Any = None,
        llm_client: Any = None,
    ) -> None:
        self.engine = engine
        self.index_v2 = index_v2
        self.standard_graph_reader = standard_graph_reader
        self._explicit_llm = llm_client
        self.routing_cfg = yaml.safe_load(
            (engine.root / "configs/research/routing_rules.yaml").read_text("utf-8")
        )
        self.rule_runner = ApplicabilityRuleRunnable(engine)
        self._clause_adj: dict[str, list[dict[str, Any]]] | None = None
        self.graph_app = self._build_graph()

    def _get_llm(self) -> Any:
        if self._explicit_llm is not None:
            return self._explicit_llm
        return build_deepseek_chat_model(self.engine.root, temperature=0.0, timeout=25.0, max_tokens=1500)

    def _get_clause_adj(self) -> dict[str, list[dict[str, Any]]]:
        if self._clause_adj is None:
            _, self._clause_adj = build_and_audit_clause_edges(self.engine.root)
        return self._clause_adj

    def _build_graph(self):
        builder = StateGraph(KnowledgeRAGState)
        builder.add_node("parse_and_route", self._node_parse_and_route)
        builder.add_node("retrieve_and_reason", self._node_retrieve_and_reason)
        builder.add_node("fuse_and_protect", self._node_fuse_and_protect)
        builder.add_node("synthesize_answer", self._node_synthesize_answer)
        builder.add_edge(START, "parse_and_route")
        builder.add_edge("parse_and_route", "retrieve_and_reason")
        builder.add_edge("retrieve_and_reason", "fuse_and_protect")
        builder.add_edge("fuse_and_protect", "synthesize_answer")
        builder.add_edge("synthesize_answer", END)
        return builder.compile()

    def _node_parse_and_route(self, state: KnowledgeRAGState) -> dict[str, Any]:
        t0 = perf_counter()
        req = state["request"]
        text = str(req.get("text") or "")
        as_of_date = req.get("as_of_date")
        strict = req.get("knowledge_time_mode") == "strict_as_of"
        segment_id = req.get("segment_id")
        case_id = req.get("case_id")
        features = req.get("features")
        treatment_id = req.get("treatment_id")
        inputs = req.get("inputs")
        standard = req.get("standard")

        parsed = parse(text, self.engine.routes, self.engine.taxonomy, self.engine.concepts)
        if not as_of_date and parsed["years"]:
            as_of_date = f"{max(parsed['years']):04}-12-31"
        if strict and not as_of_date:
            raise ValueError("strict_as_of requires as_of_date")
        if as_of_date:
            cutoff = date.fromisoformat(as_of_date)
            year = cutoff.year - int((cutoff.month, cutoff.day) != (12, 31))
        else:
            year = 9999

        route_plan = classify_query_intents(
            text,
            parsed,
            self.routing_cfg["intent_patterns"],
            segment_id=segment_id,
            case_id=case_id,
            features=features,
            treatment_id=treatment_id,
            inputs=inputs,
            standard=standard,
        )

        normative_queries = [text] if text else []
        target_standard = standard
        target_pavement = (inputs or {}).get("pavement_type") if isinstance((inputs or {}).get("pavement_type"), str) else None
        query_plan_status = "deterministic"
        query_plan_dict: dict[str, Any] = {}

        llm = self._get_llm() if req.get("llm_assist", True) else None
        query_enhance_enabled = bool(req.get("query_enhance", True))
        privacy_mode = req.get("privacy_mode", "normative_synthesis")
        treatment_names = {item["id"]: item["standard_name"] for item in self.engine.taxonomy}
        distress_names = {item["id"]: item["name_cn"] for item in self.engine.concepts.get("distress_types", [])}
        local_terms = list(
            dict.fromkeys(
                [
                    *(treatment_names[t] for t in parsed["treatment_ids"] if t in treatment_names),
                    *(distress_names[d] for d in parsed["distresses"] if d in distress_names),
                    *parsed["indicators"],
                ]
            )
        )
        query_enhancement: dict[str, Any] = {
            "status": "local" if query_enhance_enabled else "disabled",
            "model": None,
            "original_query": text,
            "sanitized_query": _sanitize_query_for_cloud(text, segment_id, case_id),
            "rewritten_queries": [],
            "expanded_terms": local_terms[:6],
            "detected_standard": target_standard,
            "detected_pavement_type": target_pavement,
            "rationale": "已基于本地本体词典提取检索词。" if query_enhance_enabled else "未开启 Query 增强，直接使用原问题检索。",
        }
        if llm is not None and text.strip() and privacy_mode != "strict_local" and query_enhance_enabled:
            masked_q = _sanitize_query_for_cloud(text, segment_id, case_id)
            if masked_q:
                try:
                    sys_prompt = (
                        "你是高速公路路面养护知识库路由专家。"
                        "根据用户问题与受控本体术语，输出检索规划 QueryPlan。"
                        "rewritten_normative_queries 给出最多 3 个保留原意的专业规范检索改写词组；"
                        "仅当问题明确提到某本规范编号（如 JTG 5210-2018、JTG 5142-2019、JTG/T 5142-01-2021、JTG 5421-2018、JTG 5110-2023、JTG 5220-2020、JTG/T 5310-2026）时才填写 target_standard。"
                    )
                    plan = invoke_structured(
                        llm,
                        QueryPlan,
                        sys_prompt,
                        {
                            "question": masked_q,
                            "detected_intents": route_plan["intents"],
                            "detected_treatments": parsed["treatment_ids"],
                            "detected_indicators": parsed["indicators"],
                        },
                    )
                    query_plan_dict = plan.model_dump()
                    query_plan_status = "llm"
                    for rq in plan.rewritten_normative_queries[:2]:
                        if rq and rq.strip() and rq.strip() not in normative_queries:
                            normative_queries.append(rq.strip())
                    explicit_std_mentions = re.findall(r"(?:JTG(?:/T)?|JTJ|GB(?:/T)?)\s*[A-Z]?\d+", text, re.IGNORECASE)
                    if (
                        not target_standard
                        and len(explicit_std_mentions) == 1
                        and plan.target_standard in {s["standard_code"] for s in self.index_v2.standards.values()}
                    ):
                        target_standard = plan.target_standard
                    if not target_pavement and plan.target_pavement_type in {"asphalt", "cement"} and (
                        ("沥青" in text) != ("水泥" in text)
                    ):
                        target_pavement = plan.target_pavement_type
                    merged_intents = sorted(set(route_plan["intents"]) | set(plan.intents))
                    route_plan = dict(route_plan, intents=merged_intents)
                    query_enhancement.update(
                        {
                            "status": "enhanced",
                            "model": str(getattr(llm, "model_name", None) or getattr(llm, "model", "deepseek")),
                            "rewritten_queries": normative_queries[1:],
                            "detected_standard": target_standard,
                            "detected_pavement_type": target_pavement,
                            "rationale": "DeepSeek 已完成查询意图拆解与领域检索词改写。",
                        }
                    )
                except LLMUnavailableError:
                    query_plan_status = "fallback"
                    query_enhancement["status"] = "local_fallback"
                    query_enhancement["rationale"] = "DeepSeek 暂不可用，已降级为本地本体词典扩展。"

        if not normative_queries and treatment_id:
            normative_queries = [str(treatment_id)]

        timings = dict(state.get("timings_ms") or {})
        timings["parse_and_route"] = round((perf_counter() - t0) * 1000, 2)
        return {
            "parsed": parsed,
            "route_plan": route_plan,
            "query_plan": query_plan_dict,
            "query_plan_status": query_plan_status,
            "query_enhancement": query_enhancement,
            "as_of_date": as_of_date,
            "year": year,
            "strict": strict,
            "normative_queries": normative_queries,
            "target_standard": target_standard,
            "target_pavement": target_pavement,
            "timings_ms": timings,
        }

    def _node_retrieve_and_reason(self, state: KnowledgeRAGState) -> dict[str, Any]:
        t0 = perf_counter()
        req = state["request"]
        parsed = state["parsed"]
        route_plan = state["route_plan"]
        intents = set(route_plan["intents"])
        text = str(req.get("text") or "")
        as_of_date = state.get("as_of_date")
        year = state["year"]
        strict = state["strict"]
        segment_id = req.get("segment_id")
        case_id = req.get("case_id")
        features = req.get("features")
        treatment_id = req.get("treatment_id")
        limit = int(req.get("limit") or 5)
        hops = int(req.get("hops") or 3)
        level = str(req.get("level") or "unit_subcase")
        cross_road = bool(req.get("cross_road", False))
        clause_terms = tuple(req.get("clause_terms") or ())
        missing: list[str] = []

        query_case = None
        if case_id:
            query_case = self.engine.cases[case_id]
            case_year = query_case["retrospective_pre_state_features"]["decision_cutoff_year"]
            as_of_date = min(as_of_date or "9999-12-31", f"{case_year:04}-12-31")
            if as_of_date < f"{case_year:04}-12-31":
                query_case = dict(
                    query_case,
                    retrospective_pre_state_features={},
                    decision_time_retrieval_features={},
                )
                missing.append("查询截止日早于该案例前状态快照")

        # 1. Engineering Facts (DuckDB)
        fact_retriever = EngineeringFactRetriever(
            db=self.engine.db,
            parsed=parsed,
            segment_id=segment_id,
            year=year,
            as_of_date=as_of_date,
            strict=strict,
            limit=limit,
        )
        matches, segments, data = fact_retriever.fetch_raw()
        if len(matches) > limit:
            missing.append("道路单元超过返回上限，仅展示部分区间")
        if parsed["route_ambiguous"] and not segment_id:
            missing.append("路线名称有歧义，请指定管养区段或路线编号")
        if (segment_id or parsed["stakes"]) and not segments:
            missing.append("未找到指定道路单元")
        if strict and (segments or parsed["route_ids"]) and not any(data.values()):
            missing.append("工程来源缺少核实的资料可用日期")

        treatments = [treatment_id] if treatment_id else list(parsed["treatment_ids"])
        resolved_inputs = dict(req.get("inputs") or {})
        input_evidence: dict[str, str] = {}
        selected = [
            i
            for i in data["inspection_history"]
            if i["lane_code"] and i["confidence_status"] == "verified_lane_unit"
        ]
        if len(matches) == 1 and selected:
            latest_year = max(i["evaluation_year"] for i in selected)
            selected_latest = [i for i in selected if i["evaluation_year"] == latest_year]
            for key, column in (("pci", "pci_standard"), ("rqi", "rqi"), ("rdi", "rdi"), ("sri", "sri")):
                pool = [
                    i
                    for i in selected_latest
                    if i[column] is not None
                    and (i["source_table_type"].endswith("PCI") if key == "pci" else i["source_table_type"] == "PQI")
                ]
                if pool and key not in resolved_inputs:
                    if len({i[column] for i in pool}) > 1:
                        missing.append(f"{latest_year} 年同口径 {key.upper()} 记录不一致")
                        continue
                    sample = max(pool, key=lambda i: (i["evaluation_year"], i["inspection_id"]))
                    resolved_inputs[key] = {"value": sample[column], "unit": "index_0_100"}
                    input_evidence[key] = sample["inspection_id"]
            latest = max(selected_latest, key=lambda i: i["evaluation_year"])
            resolved_inputs.setdefault("pavement_type", latest["pavement_type"])
            resolved_inputs.setdefault("highway_grade", "expressway")

            if features is None and not case_id and "similar_case" in intents:
                features = {
                    "pre_" + ("pci_standard" if k == "pci" else k): resolved_inputs[k]["value"]
                    for k in input_evidence
                }
                features["pre_pavement_type"] = resolved_inputs["pavement_type"]
                features["route_id"] = segments[0]["route_id"]
                features["segment_id"] = segments[0]["segment_id"]

        # 2. Normative Hybrid Retrieval (v2 default in langchain strategy)
        use_v2 = bool(req.get("use_v2_index", True))
        use_reranker = bool(req.get("use_reranker", True))
        include_pending = bool(req.get("include_pending_standards", True))
        clause_expansion = bool(req.get("clause_expansion_enabled", True))
        pavement = state.get("target_pavement") or (
            resolved_inputs.get("pavement_type") if isinstance(resolved_inputs.get("pavement_type"), str) else None
        )
        scope = str(resolved_inputs.get("highway_grade", "expressway"))
        need_clauses = (
            bool(clause_terms)
            or bool(intents & {"normative_clause", "applicability_check"})
            or (not segments and not case_id and features is None and bool(treatments or parsed["distresses"] or text))
        )

        clauses_by_id: dict[str, dict[str, Any]] = {}
        if need_clauses and (state["normative_queries"] or clause_terms):
            adj = self._get_clause_adj() if clause_expansion else None
            if use_v2:
                norm_retriever = NormativeHybridRetriever(
                    index_v2=self.index_v2,
                    clause_adj=adj,
                    cutoff=as_of_date,
                    standard=state.get("target_standard"),
                    pavement=pavement,
                    scope=scope,
                    limit=max(limit * 2, 16),
                    strict=strict,
                    use_reranker=False,
                    include_pending_standards=include_pending,
                )
                multi_query_rrf: dict[str, float] = {}
                for q_idx, nq in enumerate(state["normative_queries"]):
                    q_full = f"{nq} {' '.join(clause_terms)}".strip() if clause_terms else nq
                    hits = norm_retriever.search_raw(q_full)
                    q_weight = 1.0 if q_idx == 0 else 0.55
                    for rk, hit in enumerate(hits, 1):
                        clauses_by_id.setdefault(hit["id"], hit)
                        multi_query_rrf[hit["id"]] = multi_query_rrf.get(hit["id"], 0.0) + q_weight / (60 + rk)
                for cid, hit in clauses_by_id.items():
                    hit["rrf"] = round(multi_query_rrf.get(cid, hit.get("rrf") or 0.0), 8)
                # Rerank merged candidates uniformly against the original user query
                rerank_cfg = self.index_v2.rerank_cfg
                if use_reranker and rerank_cfg.get("enabled") and rerank_cfg.get("model") and len(clauses_by_id) > 1:
                    sorted_pool = sorted(clauses_by_id.values(), key=lambda c: (-c["rrf"], c["id"]))[: int(rerank_cfg.get("top_n", 20))]
                    client = get_model_client(self.index_v2.settings["embedding"], rerank_cfg)
                    rerank_q = " ".join((text or state["normative_queries"][0], *clause_terms)).strip()
                    scores = client.rerank(
                        rerank_q,
                        [f"[标准: {c['standard']} | 条款: {c.get('clause_number', '')}]\n{_plain_text(c.get('raw_text', ''))[:1000]}" for c in sorted_pool],
                        batch_size=int(rerank_cfg.get("batch_size", 16)),
                        max_tokens=int(rerank_cfg.get("max_tokens", 512)),
                    )
                    for item, sc in zip(sorted_pool, scores, strict=True):
                        item["rerank_score"] = round(float(sc), 6)
            else:
                base_q = " ".join((*state["normative_queries"][:1], *clause_terms)).strip()
                if clause_expansion:
                    hits = search_with_clause_expansion(
                        self.engine.index,
                        adj or {},
                        base_q,
                        method_id="E4-5",
                        cutoff=as_of_date,
                        standard=state.get("target_standard"),
                        pavement=pavement,
                        scope=scope,
                        limit=limit,
                        strict=strict,
                    )
                else:
                    hits = self.engine.index.search(
                        base_q,
                        as_of_date,
                        state.get("target_standard"),
                        pavement,
                        scope,
                        limit,
                        strict,
                    )
                for hit in hits:
                    clauses_by_id[hit["id"]] = hit
            if not clauses_by_id:
                missing.append("给定范围内未检出条款")

        clauses = list(clauses_by_id.values())
        clauses.sort(
            key=lambda c: (
                -(
                    (c["rerank_score"] + (-0.08 if c.get("clause_type") == "commentary" else (0.02 if c.get("clause_type") == "table" else 0.0)))
                    if c.get("rerank_score") is not None
                    else -1.0
                ),
                -(c.get("rrf") or 0.0),
                c["id"],
            )
        )

        # 3. Similar Cases
        retrieved_cases: list[dict[str, Any]] = []
        skipped_cases: dict[str, int] = {}
        if case_id or features is not None:
            if not case_id:
                query_case = {
                    "retrospective_pre_state_features": features,
                    "decision_time_retrieval_features": features,
                }
            case_ret = SimilarCaseRetriever(
                engine=self.engine,
                query_case=query_case,
                case_ranker=str(req.get("case_ranker") or "E3-5"),
                level=level,
                as_of_date=as_of_date,
                knowledge_time_mode=str(req.get("knowledge_time_mode") or "retrospective"),
                limit=limit,
                cross_road=cross_road,
            )
            retrieved_cases, skipped_cases = case_ret.fetch_raw(text)
            if not retrieved_cases:
                missing.append("在当前范围和可用性条件下无可比案例")
        elif "similar_case" in intents:
            missing.append("缺少能确定查询对象的案例标识或可比养护前状态")

        # 4. Deterministic Applicability Rules + Derived Knowledge
        proposals = treatments if ("applicability_check" in intents or req.get("inputs")) else []
        if (case_id or features is not None) and proposals and query_case:
            st_feat = query_case["decision_time_retrieval_features" if strict else "retrospective_pre_state_features"]
            for k in ("pci", "rqi", "rdi", "sri"):
                v = st_feat.get("pre_pci_standard" if k == "pci" else "pre_" + k)
                if v is not None:
                    resolved_inputs.setdefault(k, {"value": v, "unit": "index_0_100"})
            if st_feat.get("pre_pavement_type") in ("asphalt", "cement"):
                resolved_inputs.setdefault("pavement_type", st_feat["pre_pavement_type"])
            if st_feat.get("route_id") in {r["route_id"] for r in self.engine.routes}:
                resolved_inputs.setdefault("highway_grade", "expressway")

        rule_out = self.rule_runner.invoke(
            {
                "text": text,
                "parsed": parsed,
                "segments": segments,
                "data": data,
                "treatments": treatments,
                "proposals": proposals,
                "resolved_inputs": resolved_inputs,
                "input_evidence": input_evidence,
                "as_of_date": as_of_date,
                "standard": state.get("target_standard"),
                "strict": strict,
                "knowledge_time_mode": req.get("knowledge_time_mode", "retrospective"),
                "reasoning_enabled": req.get("reasoning_enabled", True),
                "enable_rules": True,
            }
        )
        missing.extend(rule_out["missing"])

        # 5. Knowledge Graph
        anchors = [("Segment", s["segment_id"]) for s in segments]
        anchors += [("Treatment", t) for t in treatments] + [("DistressType", d) for d in parsed["distresses"]]
        if not anchors and len(parsed["route_ids"]) == 1:
            anchors = [("Route", parsed["route_ids"][0])]
        need_kg = bool(anchors) and ("multi_hop_relation" in intents or bool(clauses))
        if need_kg:
            tg_ret = TemporalGraphRetriever(
                root=self.engine.root,
                anchors=anchors,
                hops=hops,
                limit=limit,
                as_of_date=as_of_date,
                strict=strict,
                inspection_years=parsed["years"],
                standard_graph_reader=self.standard_graph_reader,
                normative_clause_ids=[c["id"] for c in clauses[:2]],
            )
            graph = tg_ret.fetch_raw()
            if graph.get("status") == "service_error":
                missing.append("Neo4j 查询未执行成功")
        else:
            graph = {"status": "not_routed", "paths": [], "normative_neighbors": []}

        timings = dict(state.get("timings_ms") or {})
        timings["retrieve_and_reason"] = round((perf_counter() - t0) * 1000, 2)
        return {
            "as_of_date": as_of_date,
            "matches": matches,
            "segments": segments,
            "data": data,
            "treatments": treatments,
            "resolved_inputs": resolved_inputs,
            "input_evidence": input_evidence,
            "clauses": clauses,
            "retrieved_cases": retrieved_cases,
            "skipped_cases": skipped_cases,
            "rule_trace": rule_out["rule_trace"],
            "derived_assertions": rule_out["derived_assertions"],
            "conflicts": rule_out["conflicts"],
            "graph": graph,
            "missing": missing,
            "timings_ms": timings,
        }

    def _node_fuse_and_protect(self, state: KnowledgeRAGState) -> dict[str, Any]:
        t0 = perf_counter()
        quotas = self.routing_cfg["quotas"]
        limit = int(state["request"].get("limit") or 5)
        as_of_date = state.get("as_of_date")
        standard = state.get("target_standard")
        strict = state["strict"]

        clauses = list(state["clauses"])
        rule_trace = list(state["rule_trace"])
        existing_cls = {c["id"] for c in clauses}
        required_ids: set[str] = set()

        # Quota protection: mandatory rule-supporting clauses must enter evidence
        for verdict in rule_trace:
            for rl in verdict.get("rules", []):
                cid = rl["clause_id"]
                required_ids.add(cid)
                if cid in self.index_v2.clauses and cid not in existing_cls:
                    c_obj = self.index_v2.clauses[cid]
                    if clause_allowed_at_query_scope(
                        c_obj,
                        self.index_v2.standards,
                        cutoff=as_of_date,
                        standard=standard,
                        strict=strict,
                    ):
                        clauses.append(
                            {
                                "id": cid,
                                "rrf": None,
                                "rerank_score": 1.0,
                                "mandatory_rule_evidence": True,
                                "ranks": {"mandatory_rule_quota": 1},
                                "standard": c_obj["standard_code"],
                                "clause_number": c_obj["clause_number"],
                                "review_status": c_obj["review_status"],
                                "locator": c_obj["page_or_location"],
                                "raw_text": c_obj["raw_text"],
                                "source_id": c_obj["source_id"],
                            }
                        )
                        existing_cls.add(cid)

        clauses.sort(key=lambda c: c["id"] not in required_ids)
        bounded, used, seen = [], 0, set()
        for cl in clauses:
            if cl["id"] in seen:
                continue
            size = len(cl.get("raw_text", ""))
            if len(bounded) < min(limit, quotas["max_clauses"]) and (
                not bounded or used + size <= quotas["max_char_budget"]
            ):
                bounded.append(cl)
                seen.add(cl["id"])
                used += size
        clauses = bounded

        data = state["data"]
        retrieved_cases = state["retrieved_cases"][: quotas["max_cases"]]
        graph = dict(state["graph"])
        graph["paths"] = graph.get("paths", [])[: quotas["max_graph_paths"]]
        conflicts = list({c["conflict_id"]: c for c in state["conflicts"]}.values())
        missing = sorted(set(state["missing"]))

        source_rows = [
            *data["inspection_history"],
            *data["structures"],
            *data["traffic"],
            *data["distress"],
            *clauses,
            *retrieved_cases,
            *[row for t in rule_trace for row in t.get("rules", [])],
        ] + [{"locator": e["sample_source_locator"]} for e in data["maintenance_history"]]
        evidence_pairs = {
            (r.get("source_record_id") or r.get("source_id"), r.get("source_locator") or r.get("locator"))
            for r in source_rows
        }
        evidence_sources = [{"id": k, "locator": v} for k, v in sorted(evidence_pairs, key=str) if k or v]

        cards = _build_evidence_cards(
            data=data,
            clauses=clauses,
            retrieved_cases=retrieved_cases,
            rule_trace=rule_trace,
            conflicts=conflicts,
            graph=graph,
            taxonomy=self.engine.taxonomy,
        )

        timings = dict(state.get("timings_ms") or {})
        timings["fuse_and_protect"] = round((perf_counter() - t0) * 1000, 2)
        return {
            "clauses": clauses,
            "retrieved_cases": retrieved_cases,
            "graph": graph,
            "conflicts": conflicts,
            "missing": missing,
            "evidence_sources": evidence_sources,
            "evidence_cards": cards,
            "timings_ms": timings,
        }

    def _node_synthesize_answer(self, state: KnowledgeRAGState) -> dict[str, Any]:
        t0 = perf_counter()
        req = state["request"]
        cards = state["evidence_cards"]
        privacy_mode = str(req.get("privacy_mode") or "normative_synthesis")
        llm_assist = bool(req.get("llm_assist", True))
        llm = self._get_llm() if llm_assist else None
        conflicts = state["conflicts"]
        missing = state["missing"]

        synthesis: dict[str, Any]
        if not cards:
            synthesis = {
                "status": "no_evidence",
                "grounding_verified": True,
                "invalid_citations_blocked": [],
                "cited_evidence_ids": [],
                "answer_markdown": "当前查询范围内未检出可引用的规范条款或工程证据。"
                + ("\n\n**局限与待核实项：** " + "；".join(missing) if missing else ""),
                "unanswered_aspects": missing,
                "privacy_mode": privacy_mode,
            }
        elif privacy_mode == "strict_local" or llm is None:
            local_lines = [f"- [{c['id']}]（{c['kind']}）{c['text']}" for c in cards[:8]]
            if conflicts:
                local_lines.append(f"- 冲突保留：共 {len(conflicts)} 条冲突记录。")
            if missing:
                local_lines.append("- 待核实：" + "；".join(missing))
            synthesis = {
                "status": "local",
                "grounding_verified": True,
                "invalid_citations_blocked": [],
                "cited_evidence_ids": [c["id"] for c in cards[:8]],
                "answer_markdown": "\n".join(local_lines),
                "unanswered_aspects": missing,
                "privacy_mode": privacy_mode,
            }
        else:
            allowed_cards = (
                [c for c in cards if c["privacy_scope"] == "public_normative"]
                if privacy_mode == "normative_synthesis"
                else cards
            )
            if not allowed_cards:
                local_lines = [f"- [{c['id']}]（{c['kind']}）{c['text']}" for c in cards[:8]]
                synthesis = {
                    "status": "local",
                    "grounding_verified": True,
                    "invalid_citations_blocked": [],
                    "cited_evidence_ids": [c["id"] for c in cards[:8]],
                    "answer_markdown": "\n".join(local_lines),
                    "unanswered_aspects": missing,
                    "privacy_mode": privacy_mode,
                }
            else:
                question_text = (
                    _sanitize_query_for_cloud(req.get("text", ""), req.get("segment_id"), req.get("case_id"))
                    if privacy_mode == "normative_synthesis"
                    else str(req.get("text") or "")
                )
                sys_prompt = (
                    "你是严谨的高速公路路面养护技术规范助手。"
                    "请严格依据提供的 evidence_cards 回答问题：\n"
                    "1. 每个技术结论或数值阈值后面必须附带证据编号引用，如 [E1]、[E2]；\n"
                    "2. 严禁编造卡片之外的条款编号、阈值或结论；\n"
                    "3. 若已有确定性规则校核结果或跨标准冲突，必须忠实转述，不得擅自更改结论；\n"
                    "4. 若问题涉及具体路段档案实测明细，本地系统会自动在回答末尾附加实测证据卡，你仅需专注规范条款与规则校核解读；\n"
                    "5. 若规范/规则证据不足以回答全部问题，在 unanswered_aspects 中明确指出。"
                )
                try:
                    raw_ans = invoke_structured(
                        llm,
                        SynthesizedAnswer,
                        sys_prompt,
                        {
                            "question": question_text,
                            "evidence_cards": [
                                {"id": c["id"], "kind": c["kind"], "text": c["text"]}
                                for c in allowed_cards
                            ],
                        },
                    )
                    synthesis = verify_and_finalize_answer(
                        raw_ans,
                        cards,
                        privacy_mode=privacy_mode,
                        missing_information=missing,
                        conflicts=conflicts,
                    )
                except LLMUnavailableError as exc:
                    local_lines = [f"- [{c['id']}]（{c['kind']}）{c['text']}" for c in cards[:8]]
                    synthesis = {
                        "status": "local_fallback",
                        "fallback_reason": str(exc),
                        "grounding_verified": True,
                        "invalid_citations_blocked": [],
                        "cited_evidence_ids": [c["id"] for c in cards[:8]],
                        "answer_markdown": "\n".join(local_lines),
                        "unanswered_aspects": missing,
                        "privacy_mode": privacy_mode,
                    }

        timings = dict(state.get("timings_ms") or {})
        timings["synthesize_answer"] = round((perf_counter() - t0) * 1000, 2)

        parsed = state["parsed"]
        segments = state["segments"]
        route_ids = sorted(set(parsed["route_ids"]) | {s["route_id"] for s in segments})
        data = dict(state["data"])
        context = {
            "route_ids": route_ids,
            "segments": segments if not state["strict"] else [],
            "structures": data.pop("structures"),
            "traffic": data.pop("traffic"),
            "references": [],
        }
        if not state["strict"]:
            context["routes"] = [r for r in self.engine.routes if r["route_id"] in route_ids]

        result = {
            "query_id": hashlib.sha256(
                json.dumps(req, sort_keys=True, default=str).encode()
            ).hexdigest()[:20],
            "query": req.get("text", ""),
            "parsed": parsed,
            "route_plan": state["route_plan"],
            "query_plan": state.get("query_plan", {}),
            "query_plan_status": state.get("query_plan_status", "deterministic"),
            "query_enhancement": state.get("query_enhancement", {}),
            "segment_id": req.get("segment_id") or (segments[0]["segment_id"] if len(state["matches"]) == 1 else None),
            "as_of_date": state.get("as_of_date"),
            "knowledge_time_mode": req.get("knowledge_time_mode", "retrospective"),
            "road_context": context,
            **data,
            "graph": state["graph"],
            "retrieved_clauses": state["clauses"],
            "retrieved_cases": state["retrieved_cases"],
            "case_filter_counts": state["skipped_cases"],
            "candidate_treatments": [r["treatment_id"] for r in state["rule_trace"] if r["status"] == "applicable"],
            "excluded_treatments": [r["treatment_id"] for r in state["rule_trace"] if r["status"] == "not_applicable"],
            "rule_inputs": state["resolved_inputs"],
            "rule_input_inspections": state["input_evidence"],
            "rule_trace": state["rule_trace"],
            "derived_assertions": state["derived_assertions"],
            "missing_information": missing,
            "conflicts": conflicts,
            "evidence_sources": state["evidence_sources"],
            "evidence_cards": cards,
            "rag_synthesis": synthesis,
            "timings_ms": timings,
            "retrieval_strategy": "langchain",
        }
        return {"synthesis": synthesis, "timings_ms": timings, "result": result}

    def run(self, request_dict: Mapping[str, Any]) -> dict[str, Any]:
        final_state = self.graph_app.invoke({"request": dict(request_dict)})
        return final_state["result"]
