"""Problem-Driven Adaptive Multi-Source Knowledge Router, Subquery Decomposer,
and Unified Evidence Fusion Engine (E5-2 to E5-6) for Stage P15 (RQ5).

Reuses `Retrieval` (DuckDB facts, Neo4j/SQL competency paths, TextIndex/P14 expansion,
P13 case rankers, P9 rule engine, and P12 DK01-DK07 derived assertions) without LLM dependency
or online access to evaluation gold labels.
"""

from __future__ import annotations

from datetime import date
import hashlib
import json
import operator
import re
from time import perf_counter
from typing import Any, Mapping, Sequence

import yaml

from pavement_knowledge.graph.sql_cypher_equivalence import execute_sql_competency
from pavement_knowledge.reasoning.derived_rules import (
    evaluate_dk02_observed_delta,
    evaluate_dk05_event_between,
    evaluate_dk06_record_conflict,
    evaluate_dk07_missing_evidence,
)
from pavement_knowledge.reasoning.rule_engine import infer
from pavement_knowledge.retrieval.case_rankers import run_case_ranker
from pavement_knowledge.retrieval.clause_graph import (
    build_and_audit_clause_edges,
    clause_allowed_at_query_scope,
    search_with_clause_expansion,
)
from pavement_knowledge.retrieval.graph import paths as graph_paths
from pavement_knowledge.retrieval.query_parser import parse
from pavement_knowledge.retrieval.similarity import search_cases
from pavement_knowledge.retrieval.structured import facts, resolve_segments, rows
from pavement_knowledge.retrieval.text import semantic_text


def classify_query_intents(
    text: str,
    parsed: Mapping[str, Any],
    patterns: Mapping[str, Any],
    *,
    segment_id: str | None = None,
    case_id: str | None = None,
    features: Mapping[str, Any] | None = None,
    treatment_id: str | None = None,
    inputs: Mapping[str, Any] | None = None,
    standard: str | None = None,
) -> dict[str, Any]:
    """Deterministic multi-label intent classification & conditional subquery decomposition."""
    q = (text or "").strip()
    q_norm = q.replace("规范PCI", "路面损坏指数")
    intents: set[str] = set()

    def matches(intent, text=q):
        return any(k in text for k in patterns[intent]["keywords"])

    has_loc = bool(segment_id or parsed["stakes"] or parsed["route_ids"])
    has_trt = bool(treatment_id or parsed["treatment_ids"])
    has_case_cue = bool(case_id or features is not None or matches("similar_case"))

    if has_case_cue:
        intents.add("similar_case")

    if matches("applicability_check") or (has_trt and inputs):
        intents.add("applicability_check")

    if (
        standard
        or matches("normative_clause", q_norm)
        or (has_trt and not has_loc and not inputs and not has_case_cue)
    ):
        intents.add("normative_clause")

    if matches("missing_or_conflict"):
        intents.add("missing_or_conflict")

    if (
        len(parsed["years"]) >= 2
        or matches("temporal_state")
    ):
        intents.add("temporal_state")

    if matches("multi_hop_relation"):
        intents.add("multi_hop_relation")

    if has_loc and not (intents & {"multi_hop_relation", "temporal_state"}):
        intents.add("single_fact")

    compound_markers = [m for m in patterns["compound_conditional"]["markers"] if m in q]
    is_compound = bool(compound_markers) or len(intents) >= 3
    if is_compound:
        intents.add("compound_conditional")

    fallback = False
    fallback_reason = None
    if not intents:
        fallback = True
        fallback_reason = "no_explicit_intent_matched_fallback_to_fixed"
        intents = {"single_fact", "normative_clause", "multi_hop_relation"}
    elif parsed["route_ambiguous"] and not segment_id:
        fallback_reason = "ambiguous_route_clarification_required"

    # Build explicit subqueries when compound or multi-intent
    subqueries: list[dict[str, Any]] = []
    if has_loc and ("single_fact" in intents or "temporal_state" in intents or "applicability_check" in intents or "missing_or_conflict" in intents):
        subqueries.append({"subquery_id": "SQ1_facts", "role": "engineering_facts_and_provenance", "conditional_on": None})
    if "multi_hop_relation" in intents:
        subqueries.append({"subquery_id": "SQ2_graph", "role": "multi_hop_relationship_paths", "conditional_on": None})
    if "temporal_state" in intents or "missing_or_conflict" in intents:
        subqueries.append({"subquery_id": "SQ3_derived", "role": "deterministic_derived_assertions", "conditional_on": "SQ1_facts"})
    if "normative_clause" in intents or "applicability_check" in intents:
        subqueries.append({"subquery_id": "SQ4_normative", "role": "normative_clauses_and_citations", "conditional_on": None})
    if "similar_case" in intents:
        subqueries.append({"subquery_id": "SQ5_cases", "role": "pre_maintenance_similar_cases", "conditional_on": "SQ1_facts" if (has_loc and not case_id and not features) else None})
    if "applicability_check" in intents:
        cond_note = "antecedent_must_be_verified_never_assumed_true" if compound_markers else None
        subqueries.append({"subquery_id": "SQ6_rules", "role": "audited_applicability_check", "conditional_on": cond_note})

    return {
        "intents": sorted(intents),
        "is_compound": is_compound,
        "compound_markers": compound_markers,
        "fallback_triggered": fallback,
        "fallback_reason": fallback_reason,
        "subqueries": subqueries,
    }


def _antecedent(text, years, inputs, evidence):
    """Verify a single explicit indicator comparison against a located observed cell."""
    if not re.search(r"如果|假如|否则|若(?!干)", text):
        return "not_conditional", None
    match = re.search(r"(?:如果|假如|若)\s*(?:(\d{4})\s*年\s*)?(?:规范)?(PCI|RQI|RDI|SRI)\s*(>=|<=|≥|≤|>|<|=)\s*(\d+(?:\.\d+)?)\s*(?:分)?\s*[，,]", text, re.I)
    if not match or len(re.findall(r"如果|假如|否则|若(?!干)", text)) != 1 or len(years) > 1:
        return "unknown", None
    branch = text[match.end():].lstrip()
    if not re.match(r"(?:则|再|请)*(?:能否|可否)?(?:按所给假设工况)?(?:校核|检查|核查|采用|判断)", branch):
        return "unknown", None
    _, indicator, comparison, threshold = match.groups()
    key = indicator.lower()
    if key not in evidence:
        return "unknown", None
    compare = {">=": operator.ge, "≥": operator.ge, "<=": operator.le, "≤": operator.le,
               ">": operator.gt, "<": operator.lt, "=": operator.eq}[comparison]
    match_result = compare(inputs[key]["value"], float(threshold))
    return ("verified_true" if match_result else "verified_false"), evidence[key]


def _compute_derived_assertions_for_context(
    db,
    segments: Sequence[Mapping[str, Any]],
    data: Mapping[str, list[dict[str, Any]]],
    treatments: Sequence[str],
    inputs: Mapping[str, Any],
    rules: Sequence[Mapping[str, Any]],
    fields: Mapping[str, Any],
    qualification: Mapping[str, Any],
    *,
    as_of_date: str | None,
    as_of_year: int,
    standard: str | None,
    mode: str,
) -> list[dict[str, Any]]:
    assertions: list[dict[str, Any]] = []
    if len(segments) == 1:
        sid = segments[0]["segment_id"]
        # 1. Temporal delta (DK01 + DK02) on latest two comparable lane PQI/PCI inspections
        pqi_lane = sorted(
            [
                i
                for i in data["inspection_history"]
                if i.get("lane_code")
                and i.get("confidence_status") == "verified_lane_unit"
                and i.get("source_table_type") == "PQI"
            ],
            key=lambda x: (x["evaluation_year"], x["inspection_id"]),
        )
        if len(pqi_lane) >= 2:
            b_insp, a_insp = pqi_lane[-2], pqi_lane[-1]
            assertions.append(
                evaluate_dk02_observed_delta(
                    sid,
                    b_insp,
                    a_insp,
                    "pqi",
                    mode=mode,
                    as_of_year=as_of_year,
                    as_of_date=as_of_date,
                )
            )
            for ev in data["maintenance_history"][:2]:
                assertions.append(
                    evaluate_dk05_event_between(
                        sid,
                        b_insp,
                        a_insp,
                        ev,
                        mode=mode,
                        as_of_year=as_of_year,
                        as_of_date=as_of_date,
                    )
                )

        # 2. Conflict check (DK06) over structures, MQI, and maintenance events
        if data["structures"]:
            st_c = evaluate_dk06_record_conflict(
                sid,
                [dict(s, available_time_status="unknown_retrospective") for s in data["structures"]],
                "structure_thickness",
                mode=mode,
                as_of_year=as_of_year,
                as_of_date=as_of_date,
            )
            if st_c["derivation_status"] in ("conflict", "unknown"):
                assertions.append(st_c)

        mqi_rows = [i for i in data["inspection_history"] if i.get("source_table_type") == "MQI"]
        if len(mqi_rows) > 1:
            mq_c = evaluate_dk06_record_conflict(
                sid, mqi_rows, "mqi_direction", mode=mode, as_of_year=as_of_year, as_of_date=as_of_date
            )
            if mq_c["derivation_status"] == "conflict":
                assertions.append(mq_c)

        if data["maintenance_history"]:
            ev_c = evaluate_dk06_record_conflict(
                sid,
                data["maintenance_history"],
                "maintenance_event",
                mode=mode,
                as_of_year=as_of_year,
                as_of_date=as_of_date,
            )
            if ev_c["derivation_status"] == "conflict":
                assertions.append(ev_c)

    # 3. Normative missing evidence check (DK07) for explicitly requested treatments
    for t in treatments:
        dk07 = evaluate_dk07_missing_evidence(
            segments[0]["segment_id"] if len(segments) == 1 else t,
            t,
            inputs,
            rules,
            fields,
            qualification,
            as_of_date=as_of_date,
            standard=standard,
            mode=mode,
        )
        assertions.append(dk07)

    return assertions


def execute_adaptive_or_upgraded_fusion(
    engine,
    text: str = "",
    *,
    segment_id: str | None = None,
    as_of_date: str | None = None,
    knowledge_time_mode: str = "retrospective",
    case_id: str | None = None,
    features: dict[str, Any] | None = None,
    level: str = "unit_subcase",
    cross_road: bool = False,
    treatment_id: str | None = None,
    inputs: dict[str, Any] | None = None,
    standard: str | None = None,
    hops: int = 3,
    limit: int = 5,
    clause_terms: tuple[str, ...] = (),
    # Route A modular switches
    retrieval_strategy: str = "adaptive",  # "fixed" | "adaptive"
    reasoning_enabled: bool = True,
    case_ranker: str = "E3-5",  # "E3-5" | "E3-6" | "E3-7"
    clause_expansion_enabled: bool = False,
    deduplicate_and_quota_protect: bool = True,
    use_sql_for_kg: bool = False,
    enable_kg: bool = True,
    enable_cases: bool = True,
    enable_rules: bool = True,
    task_profiles: Mapping[str, Mapping[str, float]] | None = None,
    mmr_lambda: float = 0.5,
) -> dict[str, Any]:
    """Unified multi-source retrieval & reasoning supporting E5-3 (fixed+upgrades),
    E5-4 (+adaptive routing), E5-5 (+dedup/conflict/quota), SQL-for-KG, and E5-6 ablations."""
    t_start = perf_counter()
    if not hasattr(engine, "_research_routing"):
        engine._research_routing = yaml.safe_load((engine.root / "configs/research/routing_rules.yaml").read_text("utf-8"))
    routing_config = engine._research_routing
    quotas = routing_config["quotas"]
    if knowledge_time_mode not in ("strict_as_of", "retrospective") or not 1 <= limit <= 50:
        raise ValueError("invalid time mode or result limit")
    strict = knowledge_time_mode == "strict_as_of"

    parsed = parse(text, engine.routes, engine.taxonomy, engine.concepts)
    if not as_of_date and parsed["years"]:
        as_of_date = f"{max(parsed['years']):04}-12-31"

    missing: list[str] = []
    query_case = None
    if case_id:
        query_case = engine.cases[case_id]
        case_year = query_case["retrospective_pre_state_features"]["decision_cutoff_year"]
        as_of_date = min(as_of_date or "9999-12-31", f"{case_year:04}-12-31")
        if as_of_date < f"{case_year:04}-12-31":
            query_case = dict(
                query_case,
                retrospective_pre_state_features={},
                decision_time_retrieval_features={},
            )
            missing.append("查询截止日早于该案例前状态快照")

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
        routing_config["intent_patterns"],
        segment_id=segment_id,
        case_id=case_id,
        features=features,
        treatment_id=treatment_id,
        inputs=inputs,
        standard=standard,
    )
    intents = set(route_plan["intents"])
    adaptive = retrieval_strategy == "adaptive" and not route_plan["fallback_triggered"]

    timings: dict[str, float] = {}
    calls = {"duckdb": 0, "neo4j": 0, "text": 0, "cases": 0, "rules": 0, "dk": 0}
    channels_invoked: list[str] = []
    channels_skipped: list[str] = []

    # 1. Structured Facts Channel
    need_facts = (
        not adaptive
        or bool(segment_id or parsed["stakes"] or parsed["route_ids"])
        or bool(intents & {"single_fact", "multi_hop_relation", "temporal_state", "applicability_check", "missing_or_conflict", "similar_case"})
    )
    t0 = perf_counter()
    matches = []
    segments = []
    data = {"inspection_history": [], "maintenance_history": [], "structures": [], "traffic": [], "distress": []}
    if need_facts and (segment_id or parsed["stakes"] or parsed["route_ids"]):
        channels_invoked.append("structured_facts")
        calls["duckdb"] += 1
        matches = resolve_segments(engine.db, parsed, segment_id, limit + 1)
        segments = matches[:limit]
        if len(matches) > limit:
            missing.append("道路单元超过返回上限，仅展示部分区间")
        if segments:
            calls["duckdb"] += 1
            data = facts(engine.db, segments, year, parsed["years"], as_of_date if strict else None)
    else:
        channels_skipped.append("structured_facts")
    timings["structured_facts"] = (perf_counter() - t0) * 1000

    if parsed["route_ambiguous"] and not segment_id:
        missing.append("路线名称有歧义，请指定管养区段或路线编号")
    if (segment_id or parsed["stakes"]) and not segments:
        missing.append("未找到指定道路单元")
    if strict and (segments or parsed["route_ids"]) and not any(data.values()):
        missing.append("工程来源缺少核实的资料可用日期")

    treatments = [treatment_id] if treatment_id else list(parsed["treatment_ids"])
    refs = []
    if treatments and (not adaptive or any(k in text for k in ("费用", "造价", "单价", "寿命", "年限"))):
        if not as_of_date:
            calls["duckdb"] += 1
            for t in treatments:
                for table in ("cost_references", "life_references"):
                    refs += rows(engine.db, f"select * from {table} where treatment_id=? order by id", [t])
        else:
            missing.append("费用与寿命参考资料可用日期未核实")

    # Auto-populate comparable lane observations for rule checking / case query
    resolved_inputs = dict(inputs or {})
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
            pci_id = input_evidence.get("pci")
            if pci_id:
                features["pre_distress_items"] = [d for d in data["distress"] if d["inspection_id"] == pci_id]
                features["pre_distress_observation_status"] = next(
                    i["distress_observation_status"] for i in selected_latest if i["inspection_id"] == pci_id
                )
            if data["structures"]:
                st_top = max(data["structures"], key=lambda x: x["coverage_ratio"])
                features.update(
                    pre_structure_category=st_top["structure_category"],
                    pre_base_category=st_top["base_category"],
                )
            if data["traffic"]:
                tr_top = max(data["traffic"], key=lambda x: (x["traffic_year"], x["coverage_ratio"]))
                features.update(
                    pre_natural_traffic_veh_per_day=tr_top["natural_traffic_veh_per_day"],
                    pre_heavy_vehicle_ratio_pct=tr_top["heavy_vehicle_ratio_pct"],
                )

    # 2. Normative Text & Clause Relation Expansion Channel
    need_clauses = (
        not adaptive
        or bool(clause_terms)
        or bool(intents & {"normative_clause", "applicability_check"})
        or (not segments and not case_id and features is None and bool(treatments or parsed["distresses"]))
    )
    clauses: list[dict[str, Any]] = []
    t0 = perf_counter()
    if need_clauses and (text or treatment_id):
        channels_invoked.append("standard_text")
        calls["text"] += 1
        clause_query = " ".join((text or str(treatment_id), *clause_terms))
        if clause_expansion_enabled:
            if not hasattr(engine, "_p14_clause_adj"):
                _, engine._p14_clause_adj = build_and_audit_clause_edges(engine.root)
            clauses = search_with_clause_expansion(
                engine.index,
                engine._p14_clause_adj,
                clause_query,
                method_id="E4-5",
                cutoff=as_of_date,
                standard=standard,
                pavement=resolved_inputs.get("pavement_type") if isinstance(resolved_inputs.get("pavement_type"), str) else None,
                scope=str(resolved_inputs.get("highway_grade", "expressway")),
                limit=limit,
                strict=strict,
                seed_m=6,
            )
        else:
            clauses = engine.index.search(
                clause_query,
                as_of_date,
                standard,
                resolved_inputs.get("pavement_type") if isinstance(resolved_inputs.get("pavement_type"), str) else None,
                str(resolved_inputs.get("highway_grade", "expressway")),
                limit,
                strict,
            )
        if not clauses:
            missing.append("给定范围内未检出条款")
    else:
        channels_skipped.append("standard_text")
    timings["standard_text"] = (perf_counter() - t0) * 1000

    # 3. Similar Case Channel
    need_cases = enable_cases and (
        case_id is not None
        or features is not None
        or (not adaptive and ("案例" in text or "相似" in text))
    )
    retrieved_cases: list[dict[str, Any]] = []
    skipped_cases: dict[str, int] = {}
    t0 = perf_counter()
    if need_cases and (case_id or features is not None):
        channels_invoked.append("case_retrieval")
        calls["cases"] += 1
        if not case_id:
            query_case = {
                "retrospective_pre_state_features": features,
                "decision_time_retrieval_features": features,
            }
        feat_field = "decision_time_retrieval_features" if strict else "retrospective_pre_state_features"
        phrase = semantic_text(query_case[feat_field])
        if phrase and phrase not in engine.index.semantic:
            engine.index.semantic[phrase] = engine.index.vector(phrase)

        if case_ranker == "E3-5":
            retrieved_cases, skipped_cases = search_cases(
                query_case,
                engine.cases.values(),
                engine.settings,
                engine.index.semantic,
                level,
                as_of_date,
                knowledge_time_mode,
                limit,
                cross_road,
            )
        else:
            profiles = task_profiles or {
                "default_general": engine.settings["case_weights"],
                "rutting_focused": {"condition": 0.20, "distress": 0.35, "structure": 0.20, "traffic": 0.10, "history": 0.10, "semantic": 0.05},
                "structural_distress": {"condition": 0.15, "distress": 0.25, "structure": 0.40, "traffic": 0.10, "history": 0.05, "semantic": 0.05},
                "preventive_experience": {"condition": 0.30, "distress": 0.20, "structure": 0.10, "traffic": 0.10, "history": 0.25, "semantic": 0.05},
            }
            retrieved_cases, skipped_cases, _ = run_case_ranker(
                case_ranker,
                query_case,
                list(engine.cases.values()),
                engine.settings,
                profiles,
                engine.index.semantic,
                query_text=text,
                level=level,
                cutoff=as_of_date,
                mode=knowledge_time_mode,
                limit=limit,
                cross_road=cross_road,
                mmr_lambda=mmr_lambda,
            )
        if not retrieved_cases:
            missing.append("在当前范围和可用性条件下无可比案例")
    else:
        channels_skipped.append("case_retrieval")
        if "similar_case" in intents and not (case_id or features is not None):
            missing.append("缺少能确定查询对象的案例标识或可比养护前状态")
    timings["case_retrieval"] = (perf_counter() - t0) * 1000

    # 4. Deterministic Applicability Rule Channel
    # In adaptive mode, do NOT blindly infer rules on historical case treatments unless applicability check was requested!
    if adaptive:
        proposals = treatments if ("applicability_check" in intents or inputs) else []
    else:
        proposals = treatments

    if (case_id or features is not None) and proposals and query_case:
        st_feat = query_case["decision_time_retrieval_features" if strict else "retrospective_pre_state_features"]
        for k in ("pci", "rqi", "rdi", "sri"):
            v = st_feat.get("pre_pci_standard" if k == "pci" else "pre_" + k)
            if v is not None:
                resolved_inputs.setdefault(k, {"value": v, "unit": "index_0_100"})
        if st_feat.get("pre_pavement_type") in ("asphalt", "cement"):
            resolved_inputs.setdefault("pavement_type", st_feat["pre_pavement_type"])
        if st_feat.get("route_id") in {r["route_id"] for r in engine.routes}:
            resolved_inputs.setdefault("highway_grade", "expressway")

    rule_trace: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    t0 = perf_counter()
    antecedent_status, antecedent_evidence = _antecedent(text, parsed["years"], resolved_inputs, input_evidence)
    if antecedent_status == "verified_false":
        missing.append("档案观测不满足问题前件，未执行该分支的适用性校核")
    # P4/P9 active rule IDs still need the same source, scope and cutoff gate as search.
    source_rules = [r for r in engine.rules if r["source_clause_id"] in engine.index.clauses
        and clause_allowed_at_query_scope(engine.index.clauses[r["source_clause_id"]], engine.index.standards,
            cutoff=as_of_date, standard=standard, strict=strict,
            pavement=resolved_inputs.get("pavement_type") if isinstance(resolved_inputs.get("pavement_type"), str) else None,
            scope=str(resolved_inputs.get("highway_grade", "expressway")))] if proposals or treatments else []
    if enable_rules and proposals and antecedent_status != "verified_false":
        channels_invoked.append("applicability_rules")
        calls["rules"] += len(proposals)
        for t in proposals:
            verdict = infer(
                t,
                resolved_inputs,
                source_rules,
                engine.fields,
                as_of_date,
                standard,
                strict,
                qualification=engine.settings["rule_qualification"],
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
                    for c in engine.conflicts
                    if t in c["treatment_ids"].split("|")
                ]

            # Quota protection: ensure supporting clauses of evaluated rules are included in retrieved_clauses!
            if deduplicate_and_quota_protect:
                existing_cls = {c["id"] for c in clauses}
                for rl in verdict["rules"]:
                    cid = rl["clause_id"]
                    if (cid in engine.index.clauses and cid not in existing_cls
                            and clause_allowed_at_query_scope(engine.index.clauses[cid], engine.index.standards,
                                cutoff=as_of_date, standard=standard, strict=strict)):
                        c_obj = engine.index.clauses[cid]
                        clauses.append(
                            {
                                "id": cid,
                                "rrf": None,
                                "mandatory_rule_evidence": True,
                                "platt_probability_applicable": False,
                                "ranks": {"mandatory_rule_quota": 1},
                                "standard": c_obj["standard_code"],
                                "locator": c_obj["page_or_location"],
                                "raw_text": c_obj["raw_text"],
                                "source_id": c_obj["source_id"],
                            }
                        )
                        existing_cls.add(cid)
    else:
        channels_skipped.append("applicability_rules")
    timings["applicability_rules"] = (perf_counter() - t0) * 1000

    # 5. Knowledge Graph / Equal-Info SQL Path Channel
    anchors = [("Segment", s["segment_id"]) for s in segments]
    anchors += [("Treatment", t) for t in treatments] + [("DistressType", d) for d in parsed["distresses"]]
    if not adaptive and not treatments and proposals:
        anchors.extend(("Treatment", t) for t in proposals)
    if not anchors and len(parsed["route_ids"]) == 1:
        anchors = [("Route", parsed["route_ids"][0])]

    need_kg = enable_kg and bool(anchors) and (
        not adaptive or bool(intents & {"multi_hop_relation"})
    )
    t0 = perf_counter()
    if need_kg:
        channels_invoked.append("knowledge_graph_sql" if use_sql_for_kg else "knowledge_graph")
        if strict:
            graph = {"status": "temporal_filter_deferred_to_facts_and_clauses", "paths": []}
        elif use_sql_for_kg:
            calls["duckdb"] += 1
            sql_paths = []
            for lbl, ident in anchors:
                if lbl == "Segment":
                    for tpl in ("CQ1_structure_material_3hop", "CQ2_traffic_2hop", "CQ3_inspection_distress_2hop"):
                        sr = execute_sql_competency(engine.db, tpl, ident, cutoff_year=year, limit=limit)
                        for tup in sr["tuples"]:
                            sql_paths.append({"nodes": tup, "edges": [f"SQL:{tpl}:{':'.join(tup)}"], "relations": [tpl], "confidence": ["sql_equivalent"], "evidence": [{"source_id": sid, "locator": None} for sid in sr["source_ids"][:1]]})
                elif lbl == "Treatment":
                    sr = execute_sql_competency(engine.db, "CQ5_treatment_rule_clause_indicator_3hop", ident, cutoff_year=year, limit=limit)
                    for tup in sr["tuples"]:
                        sql_paths.append({"nodes": tup, "edges": [f"SQL:CQ5:{':'.join(tup)}"], "relations": ["CQ5_rule_clause"], "confidence": ["sql_equivalent"], "evidence": [{"source_id": sid, "locator": None} for sid in sr["source_ids"][:1]]})
            graph = {"status": "ok", "paths": sql_paths[: limit * 2]}
        else:
            calls["neo4j"] += 1
            indicators = set(parsed["indicators"])
            pref_types = []
            if indicators & {"PQI", "RQI", "RDI", "SRI", "PBI", "PWI", "PSSI"}:
                pref_types.append("PQI")
            if indicators & {"PCI_STANDARD", "PCI_REPAIRED", "DR_STANDARD", "DR_REPAIRED"}:
                pref_types.extend(("asphalt_PCI", "cement_PCI"))
            if indicators & {"MQI", "SCI", "BCI", "TCI"}:
                pref_types.append("MQI")
            graph = graph_paths(
                engine.root,
                anchors,
                hops,
                limit,
                as_of_date,
                strict,
                inspection_years=parsed["years"],
                preferred_inspection_types=pref_types,
            )
            if graph["status"] == "service_error":
                missing.append("Neo4j 查询未执行成功")
    else:
        channels_skipped.append("knowledge_graph")
        graph = {"status": "not_routed", "paths": []}
    timings["knowledge_graph"] = (perf_counter() - t0) * 1000

    # 6. Derived Knowledge Channel (DK01-DK07)
    derived_assertions: list[dict[str, Any]] = []
    t0 = perf_counter()
    need_dk = reasoning_enabled and (
        not adaptive or bool(intents & {"temporal_state", "missing_or_conflict", "applicability_check", "compound_conditional"})
    )
    if need_dk and (segments or treatments):
        channels_invoked.append("derived_knowledge")
        calls["dk"] += 1
        derived_assertions = _compute_derived_assertions_for_context(
            engine.db,
            segments,
            data,
            treatments,
            resolved_inputs,
            source_rules if antecedent_status != "verified_false" else [],
            engine.fields,
            engine.settings["rule_qualification"],
            as_of_date=as_of_date,
            as_of_year=year,
            standard=standard,
            mode=knowledge_time_mode,
        )
        # Surface explicit DK06 data conflicts into top-level `conflicts` list without overwriting!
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
    else:
        channels_skipped.append("derived_knowledge")
    timings["derived_knowledge"] = (perf_counter() - t0) * 1000

    if not (segments or anchors or clauses or retrieved_cases or rule_trace or derived_assertions or missing):
        missing.append("未识别可查询的路段、工法、病害或案例，请补充名称或标识")

    # Unknown conditional antecedents cannot become unconditional confirmations.
    if antecedent_status == "unknown":
        missing.append("条件分支前件尚未独立核实；校核仅为条件性结果")
        for verdict in rule_trace:
            verdict["conditional_status"] = verdict["status"]
            verdict["status"] = "insufficient_information"

    # All candidate methods share output limits. Reserve rule citations before
    # optional retrieved text; an exhausted budget is an explicit missing item.
    required_ids = {r["clause_id"] for v in rule_trace for r in v["rules"]}
    if deduplicate_and_quota_protect:
        clauses.sort(key=lambda c: c["id"] not in required_ids)
    bounded, used, seen = [], 0, set()
    for clause in clauses:
        if deduplicate_and_quota_protect and clause["id"] in seen:
            continue
        size = len(clause.get("raw_text", ""))
        if len(bounded) < min(limit, quotas["max_clauses"]) and used + size <= quotas["max_char_budget"]:
            bounded.append(clause)
            seen.add(clause["id"])
            used += size
    clauses = bounded
    budget_missing = sorted(required_ids - {c["id"] for c in clauses})
    if budget_missing:
        missing.append("规则原文未全部进入证据预算：" + ",".join(budget_missing))
    graph["paths"] = graph["paths"][:quotas["max_graph_paths"]]
    retrieved_cases = retrieved_cases[:quotas["max_cases"]]

    # 7. Cross-Channel Evidence Deduplication, Grouping & Budget Accounting
    raw_evidence_entries: list[tuple[str, str, str | None, str | None]] = []
    for r in data["inspection_history"]:
        raw_evidence_entries.append(("empirical_fact", f"fact:{r['inspection_id']}", r.get("source_record_id"), r.get("source_locator")))
    for r in data["structures"]:
        raw_evidence_entries.append(("empirical_fact", f"fact:{r['structure_id']}", r.get("source_record_id"), r.get("source_locator")))
    for r in data["traffic"]:
        raw_evidence_entries.append(("empirical_fact", f"fact:{r['traffic_record_id']}", r.get("source_record_id"), r.get("source_locator")))
    for r in data["distress"]:
        raw_evidence_entries.append(("empirical_fact", f"fact:{r['distress_record_id']}", None, r.get("source_locator")))
    for r in data["maintenance_history"]:
        raw_evidence_entries.append(("archive_annotation", f"event:{r['event_id']}", None, r.get("sample_source_locator")))
    for c in clauses:
        raw_evidence_entries.append(("normative_clause", f"clause:{c['id']}", c.get("source_id"), c.get("locator")))
    for c in retrieved_cases:
        raw_evidence_entries.append(("historical_case", f"case:{c['case_id']}", c.get("source_id"), c.get("locator")))
    for t in rule_trace:
        for rl in t["rules"]:
            raw_evidence_entries.append(("rule_verdict", f"clause:{rl['clause_id']}", rl.get("source_id"), rl.get("locator")))
    for p in graph["paths"]:
        for n in p["nodes"]:
            if str(n).startswith("CLS_"):
                raw_evidence_entries.append(("graph_path", f"clause:{n}", None, None))
            elif str(n).startswith(("INSP_", "STR_", "TRF_", "MEVT_", "CASE_")):
                prefix = "case" if str(n).startswith("CASE_") else "event" if str(n).startswith("MEVT_") else "fact"
                raw_evidence_entries.append(("graph_path", f"{prefix}:{n}", None, None))
    for da in derived_assertions:
        for sid in da["source_ids"]:
            raw_evidence_entries.append(("derived_assertion", f"assertion:{da['assertion_id']}", sid, None))

    total_raw_items = len(raw_evidence_entries)
    if deduplicate_and_quota_protect:
        dedup_clauses: list[dict[str, Any]] = []
        seen_cids: set[str] = set()
        for c in clauses:
            if c["id"] not in seen_cids:
                seen_cids.add(c["id"])
                dedup_clauses.append(c)
        clauses = dedup_clauses[: max(limit, 8)]

        merged_keys: dict[str, dict[str, Any]] = {}
        for kind, ukey, sid, loc in raw_evidence_entries:
            entry = merged_keys.setdefault(
                ukey,
                {"evidence_key": ukey, "kinds": [], "source_id": sid, "locator": loc, "sources": []},
            )
            if kind not in entry["kinds"]:
                entry["kinds"].append(kind)
            if not entry["source_id"] and sid:
                entry["source_id"] = sid
            if not entry["locator"] and loc:
                entry["locator"] = loc
            source = {"id": sid, "locator": loc}
            if (sid or loc) and source not in entry["sources"]:
                entry["sources"].append(source)
        unique_evidence_count = len(merged_keys)
    else:
        unique_evidence_count = total_raw_items
        merged_keys = {
            f"{idx}:{ukey}": {"evidence_key": ukey, "kinds": [kind], "source_id": sid, "locator": loc}
            for idx, (kind, ukey, sid, loc) in enumerate(raw_evidence_entries)
        }

    # Build structured `evidence_groups` status summary (without accessing any gold labels!)
    evidence_groups = []
    for sq in route_plan["subqueries"]:
        role = sq["role"]
        if role == "engineering_facts_and_provenance":
            refs_ret = [r["inspection_id"] for r in data["inspection_history"][:5]] + [s["structure_id"] for s in data["structures"][:3]]
            sat = bool(refs_ret or data["traffic"] or data["maintenance_history"])
            unmet = None if sat else ("strict_availability_missing" if strict else "no_matching_road_facts")
        elif role == "multi_hop_relationship_paths":
            refs_ret = [":".join(p["nodes"]) for p in graph["paths"][:5]]
            sat = bool(refs_ret)
            unmet = None if sat else graph["status"]
        elif role == "deterministic_derived_assertions":
            refs_ret = [a["assertion_id"] for a in derived_assertions if a["derivation_status"] != "not_applicable"]
            sat = bool(derived_assertions)
            unmet = None if sat else "insufficient_premises_for_derivation"
        elif role == "normative_clauses_and_citations":
            refs_ret = [c["id"] for c in clauses]
            sat = bool(refs_ret)
            unmet = None if sat else "no_approved_clauses_in_scope"
        elif role == "pre_maintenance_similar_cases":
            refs_ret = [c["case_id"] for c in retrieved_cases]
            sat = bool(refs_ret)
            unmet = None if sat else "no_comparable_b_grade_cases"
        else:
            refs_ret = [r["treatment_id"] + ":" + r["status"] for r in rule_trace]
            sat = bool(rule_trace) and all(r["status"] != "insufficient_information" for r in rule_trace)
            unmet = None if sat else ("missing_required_rule_inputs" if rule_trace else "no_audited_rules")
        evidence_groups.append(
            {
                "subquery_id": sq["subquery_id"],
                "target_role": role,
                "conditional_on": sq["conditional_on"],
                "returned_ids": refs_ret,
                "satisfied": sat,
                "unsatisfied_reason": unmet,
            }
        )

    # Assemble backward-compatible evidence_sources & context
    route_ids = sorted(set(parsed["route_ids"]) | {s["route_id"] for s in segments})
    evidence_pairs = {
        (v["source_id"], v["locator"])
        for v in merged_keys.values()
        if v["source_id"] or v["locator"]
    }
    evidence_pairs.update((s["id"], s["locator"]) for v in merged_keys.values() for s in v.get("sources", []))
    context: dict[str, Any] = {
        "route_ids": route_ids,
        "segments": segments if not strict else [],
        "structures": data.pop("structures"),
        "traffic": data.pop("traffic"),
        "references": refs,
    }
    if as_of_date:
        for insp in data["inspection_history"]:
            insp.pop("maintenance_history_raw", None)
    if not strict:
        context["routes"] = [r for r in engine.routes if r["route_id"] in route_ids]
        evidence_pairs.update((r["source_record_id"], r["source_locator"]) for r in context["routes"])

    char_used = sum(len(c.get("raw_text", "")) for c in clauses)
    total_ms = (perf_counter() - t_start) * 1000

    route_trace = {
        "strategy": retrieval_strategy,
        "detected_intents": route_plan["intents"],
        "is_compound": route_plan["is_compound"],
        "channels_invoked": channels_invoked,
        "channels_skipped": channels_skipped,
        "fallback_triggered": route_plan["fallback_triggered"],
        "fallback_reason": route_plan["fallback_reason"],
        "backend_calls": calls,
        "total_backend_calls": sum(calls.values()),
        "raw_evidence_items": total_raw_items,
        "unique_evidence_items": unique_evidence_count,
        "duplicate_evidence_rate": (
            (total_raw_items - unique_evidence_count) / total_raw_items if total_raw_items > 0 else 0.0
        ),
        "char_budget_used": char_used,
        "char_budget_scope": "returned_normative_raw_text; structured facts and assertion metadata reported separately",
        "rule_evidence_omitted_by_budget": budget_missing,
        "conditional_antecedent_status": antecedent_status,
        "conditional_antecedent_inspection_id": antecedent_evidence,
        "channel_timings_ms": timings,
        "total_duration_ms": total_ms,
    }

    req_sig = [
        text,
        segment_id,
        as_of_date,
        knowledge_time_mode,
        case_id,
        features,
        level,
        cross_road,
        treatment_id,
        resolved_inputs,
        standard,
        hops,
        limit,
        retrieval_strategy,
        reasoning_enabled,
        case_ranker,
        clause_expansion_enabled,
    ]
    if clause_terms:
        req_sig.append(clause_terms)
    return {
        "query_id": hashlib.sha256(json.dumps(req_sig, sort_keys=True, default=str).encode()).hexdigest()[:20],
        "query": text,
        "parsed": parsed,
        "case_id": case_id,
        "case_level": level,
        "cross_road": cross_road,
        "segment_id": segment_id or (segments[0]["segment_id"] if len(matches) == 1 else None),
        "as_of_date": as_of_date,
        "knowledge_time_mode": knowledge_time_mode,
        "road_context": context,
        **data,
        "graph": graph,
        "retrieved_clauses": clauses,
        "retrieved_cases": retrieved_cases,
        "case_filter_counts": skipped_cases,
        "candidate_treatments": [r["treatment_id"] for r in rule_trace if r["status"] == "applicable"],
        "excluded_treatments": [r["treatment_id"] for r in rule_trace if r["status"] == "not_applicable"],
        "rule_inputs": resolved_inputs,
        "rule_input_inspections": input_evidence,
        "rule_trace": rule_trace,
        "missing_information": sorted(set(missing)),
        "conflicts": list({c["conflict_id"]: c for c in conflicts}.values()),
        "evidence_sources": [
            {"id": k, "locator": v} for k, v in sorted(evidence_pairs, key=str) if k or v
        ],
        # Incremental Route A fields (Section 2.4)
        "subqueries": route_plan["subqueries"],
        "derived_assertions": derived_assertions,
        "evidence_groups": evidence_groups,
        "unified_evidence": list(merged_keys.values()),
        "route_trace": route_trace,
    }
