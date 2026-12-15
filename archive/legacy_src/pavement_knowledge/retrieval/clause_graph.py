"""Normative Clause Relation Graph Construction, Audit, Migration/Rollback,
and Budget-Controlled Expansion Retrieval (E4-0 to E4-5) for Stage P14 (RQ4).

Reuses `TextIndex` (`BM25` + `Qdrant` + `RRF`) without altering raw standard documents or P7 index signatures.
"""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from pavement_knowledge.graph.neo4j_connector import Neo4jGraphClient
from pavement_knowledge.retrieval.text import TextIndex, read_lines

CURATED_SEMANTIC_CLAUSE_EDGES: list[dict[str, str]] = [
    # Micro-surfacing compositional bundle (thresholds + pre-treatment + rut depth V-box & >30mm exclusion + edition conflict)
    {
        "from_id": "CLS_JTGT_5142_01_2021_0086_5_2_5",
        "to_id": "CLS_JTGT_5142_01_2021_0066_4_4_3",
        "relation_type": "REQUIRES",
        "basis": "JTG/T 5142-01-2021 表5.2.5微表处实施前须按表4.4.3对原路面病害预处理",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0086_5_2_5",
        "to_id": "CLS_JTG_5142_2019_0237_8_4_11",
        "relation_type": "REQUIRES",
        "basis": "表5.2.5注a车辙填充与JTG 5142-2019第8.4.11条15~30mm车辙专用V形摊铺箱两层摊铺配套",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0086_5_2_5",
        "to_id": "CLS_JTG_5142_2019_0137_6_4_6",
        "relation_type": "EXCLUDES",
        "basis": "JTG 5142-2019表6.4.6明确RD>30mm直接车辙填充为×（不推荐）",
    },
    {
        "from_id": "CLS_JTG_5142_2019_0221_8_4_1",
        "to_id": "CLS_JTG_5142_2019_0184_8_1_5",
        "relation_type": "REQUIRES",
        "basis": "JTG 5142-2019表8.4.1微表处施工前须满足第8.1.5条原路面清洁与病害处治要求",
    },
    {
        "from_id": "CLS_JTG_5142_2019_0221_8_4_1",
        "to_id": "CLS_JTG_5142_2019_0137_6_4_6",
        "relation_type": "EXCLUDES",
        "basis": "微表处车辙处治受表6.4.6车辙深度上限RD>30mm限制",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0086_5_2_5",
        "to_id": "CLS_JTG_5142_2019_0221_8_4_1",
        "relation_type": "CONFLICTS_WITH",
        "basis": "CONF_002：高速公路微表处PCI/RQI阈值预防养护表5.2.5(≥90)与一般养护表8.4.1(≥85)跨标准差异",
    },
    # Ultra-thin overlay compositional bundle (definition <25mm + structural strength + >10mm deformation pre-treatment + conflict)
    {
        "from_id": "CLS_JTGT_5142_01_2021_0092_5_3_2",
        "to_id": "CLS_JTGT_5142_01_2021_0017_2_1_6",
        "relation_type": "DEFINES",
        "basis": "表5.3.2超薄罩面适用指标依赖第2.1.6条超薄罩面厚度小于25mm定义",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0091_5_3_2",
        "to_id": "CLS_JTGT_5142_01_2021_0017_2_1_6",
        "relation_type": "DEFINES",
        "basis": "第5.3.2条超薄罩面术语由第2.1.6条定义（厚度<25mm）",
    },
    {
        "from_id": "CLS_JTG_5142_2019_0295_9_2_1",
        "to_id": "CLS_JTG_5142_2019_0288_9_1_2",
        "relation_type": "DEFINES",
        "basis": "表9.2.1超薄罩面厚度分级由第9.1.2条定义（<25mm超薄、25~40mm薄层）",
    },
    {
        "from_id": "CLS_JTG_5142_2019_0295_9_2_1",
        "to_id": "CLS_JTG_5142_2019_0287_9_1_1",
        "relation_type": "REQUIRES",
        "basis": "第9.1.1条规定功能性罩面原路面结构强度应满足使用要求",
    },
    {
        "from_id": "CLS_JTG_5142_2019_0295_9_2_1",
        "to_id": "CLS_JTG_5142_2019_0291_9_1_5",
        "relation_type": "EXCLUDES",
        "basis": "第9.1.5条排除未经处治的超过轻度裂缝及高差>10mm严重变形直接加铺功能性罩面",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0092_5_3_2",
        "to_id": "CLS_JTG_5142_2019_0291_9_1_5",
        "relation_type": "EXCLUDES",
        "basis": "超薄功能性罩面实施前须排除未处理的重度裂缝与>10mm变形（JTG 5142-2019第9.1.5条）",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0092_5_3_2",
        "to_id": "CLS_JTG_5142_2019_0295_9_2_1",
        "relation_type": "CONFLICTS_WITH",
        "basis": "CONF_003：高速公路超薄罩面PCI/RQI/RDI阈值表5.3.2(88/88/85)与表9.2.1(85/85/80)跨标准差异",
    },
    # Fog seal compositional bundle (thresholds + acidic rock/pebble exclusion + traffic scope + conflict)
    {
        "from_id": "CLS_JTGT_5142_01_2021_0080_5_2_2",
        "to_id": "CLS_JTG_5142_2019_0186_8_2_1",
        "relation_type": "EXCLUDES",
        "basis": "JTG 5142-2019第8.2.1条明确含砂雾封层不适用于酸性岩石、鹅卵石破碎集料沥青面层",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0079_5_2_2",
        "to_id": "CLS_JTGT_5142_01_2021_0062_4_4_1",
        "relation_type": "REQUIRES",
        "basis": "雾封层适用的公路技术等级与交通荷载等级须符合表4.4.1规定",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0080_5_2_2",
        "to_id": "CLS_JTG_5142_2019_0187_8_2_1",
        "relation_type": "CONFLICTS_WITH",
        "basis": "CONF_001：含砂雾封层高速公路PCI/RQI/RDI/SRI阈值表5.2.2(93/80)与表8.2.1(90/75)差异",
    },
    # Hot in-place recycling compositional bundle (thresholds + structural strength principle)
    {
        "from_id": "CLS_JTGT_5142_01_2021_0098_5_4_2",
        "to_id": "CLS_JTGT_5142_01_2021_0045_4_1_2",
        "relation_type": "REQUIRES",
        "basis": "表5.4.2就地热再生作为预防养护技术须满足第4.1.2条路面整体结构强度要求",
    },
    {
        "from_id": "CLS_JTGT_5142_01_2021_0097_5_4_2",
        "to_id": "CLS_JTGT_5142_01_2021_0045_4_1_2",
        "relation_type": "REQUIRES",
        "basis": "第5.4.2条就地热再生适用前提包含第4.1.2条原路面结构强度满足要求",
    },
    # Direct overlay & Structural rehabilitation compositional links
    {
        "from_id": "CLS_JTG_5142_2019_0329_9_4_1",
        "to_id": "CLS_JTG_5142_2019_0287_9_1_1",
        "relation_type": "REQUIRES",
        "basis": "第9.4.1条普通罩面属第9章功能性罩面，须满足第9.1.1条原结构强度要求",
    },
    {
        "from_id": "CLS_JTG_5142_2019_0329_9_4_1",
        "to_id": "CLS_JTG_5421_2018_0113_5_6_2",
        "relation_type": "REQUIRES",
        "basis": "直接加铺罩面须核对JTG 5421-2018表5.6.2病害未贯穿表面层且基层完好条件",
    },
    {
        "from_id": "CLS_JTG_5142_2019_0340_10_1_1",
        "to_id": "CLS_JTG_5142_2019_0341_10_1_2",
        "relation_type": "REQUIRES",
        "basis": "第10.1.1条结构性补强实施须同时满足第10.1.2条结构验算及不小于6cm双层铺筑要求",
    },
    {
        "from_id": "CLS_JTG_5142_2019_0341_10_1_2",
        "to_id": "CLS_JTG_5421_2018_0032_3_3_2",
        "relation_type": "REQUIRES",
        "basis": "沥青路面结构性修复补强设计年限参照JTG 5421-2018表3.3.2选用",
    },
    # JTG 5110-2023 & JTG/T 5310-2026 cross-clause chains
    {
        "from_id": "CLS_JTGT_5310_2026_0096_5_2_1",
        "to_id": "CLS_JTGT_5310_2026_0185_A_0_1",
        "relation_type": "REFERENCES",
        "basis": "JTG/T 5310-2026第5.2.1条养护决策目标值可按附录表A.0.1取值",
    },
    {
        "from_id": "CLS_JTGT_5310_2026_0185_A_0_1",
        "to_id": "CLS_JTG_5110_2023_0066_3_5_2",
        "relation_type": "REQUIRES",
        "basis": "表A.0.1条文说明明确高速公路养护决策目标须满足JTG 5110-2023表3.5.2养护质量底线",
    },
    {
        "from_id": "CLS_JTG_5110_2023_0065_3_5_2",
        "to_id": "CLS_JTG_5110_2023_0023_2_0_9",
        "relation_type": "DEFINES",
        "basis": "JTG 5110-2023第2.0.9条给出预防养护工程法定术语定义",
    },
]


def _clause_role(clause: Mapping[str, Any]) -> str:
    ctype = clause.get("clause_type", "text_clause")
    cnum = str(clause.get("clause_number", ""))
    if ctype == "table":
        return "table_threshold"
    if ctype == "commentary":
        return "commentary"
    if cnum.startswith("2."):
        return "definition"
    txt = clause.get("raw_text", "")
    if any(k in txt for k in ("不适用", "不得", "严禁", "不宜", "预处理", "先进行")):
        return "precondition_or_exclusion"
    return "main_clause"


def build_and_audit_clause_edges(root: Path) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Extract and line-audit intra-standard REFERENCES, commentary SUPPLEMENTS, curated semantic edges,
    and isolate unverified external-standard mentions as `pending`."""
    processed = root / "data/processed"
    clauses = {c["id"]: c for c in read_lines(processed / "clauses.jsonl")}
    standards = {s["id"]: s for s in read_lines(processed / "standards.jsonl")}

    # Map (standard_id, clause_number) -> list of approved clauses
    by_std_num: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for c in clauses.values():
        s = standards.get(c["standard_id"], {})
        if c["review_status"] == "approved" and s.get("review_status") == "approved":
            by_std_num[c["standard_id"], c["clause_number"]].append(c)

    edges: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str, str]] = set()

    def _add_edge(
        from_id: str,
        to_id: str,
        rel_type: str,
        locator: str,
        excerpt: str,
        review_status: str,
        audit_method: str,
    ) -> None:
        if from_id == to_id or (from_id, to_id, rel_type) in seen_pairs:
            return
        seen_pairs.add((from_id, to_id, rel_type))
        c_from = clauses[from_id]
        c_to = clauses.get(to_id)
        eid = "CEDG_" + hashlib.sha256(f"{from_id}|{rel_type}|{to_id}".encode()).hexdigest()[:12]
        edges.append(
            {
                "edge_id": eid,
                "from_clause_id": from_id,
                "to_clause_id": to_id,
                "relation_type": rel_type,
                "from_standard": c_from["standard_code"],
                "to_standard": c_to["standard_code"] if c_to else "EXTERNAL_MISSING",
                "from_clause_number": c_from["clause_number"],
                "to_clause_number": c_to["clause_number"] if c_to else to_id,
                "to_role": _clause_role(c_to) if c_to else "external",
                "evidence_locator": locator,
                "matched_excerpt": excerpt[:120].replace("\n", " "),
                "scope": c_from.get("applicable_scope", ""),
                "valid_from": c_from.get("valid_from"),
                "review_status": review_status,  # approved | pending | conflict_blocked
                "audit_method": audit_method,
            }
        )

    # 1. Verified explicit intra-standard REFERENCES (bidirectional for host clause <-> table)
    ref_pattern = re.compile(r"(表\s*[A-Z]?\d+\.\d+\.\d+(?:-\d+)?|第\s*(\d+\.\d+\.\d+)\s*条|附录\s*([A-Z]))")
    for cid, c in sorted(clauses.items()):
        s = standards.get(c["standard_id"], {})
        if c["review_status"] != "approved" or s.get("review_status") != "approved":
            continue
        if c["clause_type"] not in ("text_clause", "table"):
            continue
        raw = c["raw_text"]
        for m in ref_pattern.finditer(raw):
            full_tok = re.sub(r"\s+", "", m.group(1))
            key = m.group(2) or m.group(3) or full_tok
            targets = [t for t in by_std_num.get((c["standard_id"], key), []) if t["id"] != cid]
            if targets:
                for tgt in targets:
                    _add_edge(
                        cid,
                        tgt["id"],
                        "REFERENCES",
                        c["page_or_location"],
                        raw,
                        "approved",
                        "exact_intra_standard_number_and_line_verified",
                    )
                    # If text clause 8.4.1 references 表8.4.1, also add reverse REFERENCES so table seed reaches host text
                    if tgt["clause_type"] == "table" and c["clause_type"] == "text_clause":
                        _add_edge(
                            tgt["id"],
                            cid,
                            "REFERENCES",
                            tgt["page_or_location"],
                            tgt["raw_text"],
                            "approved",
                            "paired_table_to_host_clause_verified",
                        )

        # Detect external uncollected standard references -> keep strictly `pending`!
        for ext_m in re.finditer(r"《[^》]+》\s*[（(]\s*(JTG\s*(?:D50|5210|H10|H20)[^）)]*)[）)]", raw):
            ext_code = re.sub(r"\s+", "_", ext_m.group(1))
            _add_edge(
                cid,
                f"EXT_STD_{ext_code}",
                "REFERENCES",
                c["page_or_location"],
                ext_m.group(0),
                "pending",
                "external_standard_not_in_approved_local_corpus",
            )

    # 2. Commentary SUPPLEMENTS parent text/table (strictly preserved as commentary role)
    for cid, c in sorted(clauses.items()):
        s = standards.get(c["standard_id"], {})
        if c["review_status"] != "approved" or s.get("review_status") != "approved":
            continue
        pid = c.get("parent_clause_id")
        if c["clause_type"] == "commentary" and pid and pid in clauses and clauses[pid]["review_status"] == "approved":
            _add_edge(
                pid,
                cid,
                "SUPPLEMENTS",
                c["page_or_location"],
                c["raw_text"],
                "approved",
                "verified_parent_commentary_section",
            )

    # 3. Curated semantic edges verified against P4 rules & conflict table (bidirectional where symmetric)
    for item in CURATED_SEMANTIC_CLAUSE_EDGES:
        f_id, t_id, r_type = item["from_id"], item["to_id"], item["relation_type"]
        if f_id in clauses and t_id in clauses:
            c_f = clauses[f_id]
            _add_edge(
                f_id,
                t_id,
                r_type,
                c_f["page_or_location"],
                item["basis"],
                "approved",
                "line_verified_normative_rule_and_conflict_curation",
            )
            if r_type == "CONFLICTS_WITH":
                c_t = clauses[t_id]
                _add_edge(
                    t_id,
                    f_id,
                    r_type,
                    c_t["page_or_location"],
                    item["basis"],
                    "approved",
                    "line_verified_normative_rule_and_conflict_curation",
                )

    # Extraction and source matching are not human approval. Only a separately
    # supplied, evidence-bound review receipt may enable an edge.
    review_file = root / "ontology/clause_edge_reviews.jsonl"
    reviews = {
        r["edge_id"]: r for r in read_lines(review_file)
    } if review_file.exists() else {}
    for edge in edges:
        evidence = [clauses[edge["from_clause_id"]]["raw_text"],
                    clauses.get(edge["to_clause_id"], {}).get("raw_text"),
                    edge["relation_type"], edge["matched_excerpt"]]
        edge["evidence_sha256"] = hashlib.sha256(
            json.dumps(evidence, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        edge["candidate_audit_status"] = edge["review_status"]
        review = reviews.get(edge["edge_id"], {})
        approved = (edge["review_status"] == "approved"
                    and review.get("review_status") == "approved"
                    and review.get("reviewer_kind") == "human"
                    and bool(review.get("reviewer_id"))
                    and bool(review.get("reviewed_at"))
                    and review.get("evidence_sha256") == edge["evidence_sha256"])
        edge["review_status"] = "approved" if approved else "pending"
        edge["reviewer_id"] = review.get("reviewer_id") if approved else None

    # Build fast adjacency list of ONLY approved edges targeting local clauses
    adj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in edges:
        if e["review_status"] == "approved" and e["to_clause_id"] in clauses:
            adj[e["from_clause_id"]].append(e)

    return edges, dict(adj)


def clause_allowed_at_query_scope(
    clause: Mapping[str, Any],
    standards: Mapping[str, Mapping[str, Any]],
    *,
    cutoff: str | None = None,
    standard: str | None = None,
    pavement: str | None = None,
    scope: str = "expressway",
    strict: bool = False,
) -> bool:
    """Identical scope, review_status, edition, and strict publish_date check as `TextIndex.search`,
    re-verified at EVERY expansion hop so no unapproved/future/rural clause ever enters results."""
    s = standards.get(clause["standard_id"], {})
    if (
        clause.get("review_status") != "approved"
        or s.get("review_status") != "approved"
        or scope not in (s.get("highway_grades_applicable") or [])
    ):
        return False
    if standard and standard not in (s["id"], s["standard_code"]):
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


def search_with_clause_expansion(
    index: TextIndex,
    adj: Mapping[str, Sequence[Mapping[str, Any]]],
    query: str,
    *,
    method_id: str = "E4-2",
    cutoff: str | None = None,
    standard: str | None = None,
    pavement: str | None = None,
    scope: str = "expressway",
    limit: int = 10,
    strict: bool = False,
    seed_m: int = 6,
    max_hops: int = 1,
    max_per_seed: int = 4,
    max_total_expanded: int = 24,
    char_budget: int = 6000,
) -> list[dict[str, Any]]:
    """Run E4-0 (BM25), E4-1 (Dense), E4-2 (Hybrid), E4-3 (+Explicit REFERENCES),
    E4-4 (+Verified Semantic Relations), or E4-5 (+Evidence-Role Diversity Reranking)."""
    base_map = {"E4-0": "bm25", "E4-1": "dense", "E4-2": "hybrid"}
    if method_id in base_map:
        raw_hits = index.search(
            query,
            cutoff=cutoff,
            standard=standard,
            pavement=pavement,
            scope=scope,
            limit=limit * 2,
            strict=strict,
            method=base_map[method_id],
        )
        # Apply identical character budget cap & attach metadata
        out = []
        used_chars = 0
        for item in raw_hits:
            txt_len = len(item["raw_text"])
            if out and len(out) >= limit:
                break
            if used_chars + txt_len > char_budget:
                continue
            c = index.clauses[item["id"]]
            out.append(
                {
                    **item,
                    "clause_role": _clause_role(c),
                    "is_commentary": c.get("clause_type") == "commentary",
                    "expansion_trace": None,
                    "platt_probability_applicable": method_id == "E4-2" and not cutoff and not standard and not strict,
                }
            )
            used_chars += txt_len
            if len(out) >= limit:
                break
        return out

    # E4-3, E4-4, E4-5: Start from identical Hybrid retrieval pool
    base_pool = index.search(
        query,
        cutoff=cutoff,
        standard=standard,
        pavement=pavement,
        scope=scope,
        limit=max(limit * 2, seed_m),
        strict=strict,
        method="hybrid",
    )
    if not base_pool:
        return []

    allowed_rels = (
        {"REFERENCES"}
        if method_id in ("E4-3", "E4-3_2hop")
        else {"REFERENCES", "DEFINES", "REQUIRES", "EXCLUDES", "SUPPLEMENTS", "CONFLICTS_WITH"}
    )
    rrf_k = index.cfg["text"]["rrf_k"]

    # Track base rank (1-based) and best expansion rank + citation path
    base_rank_map = {item["id"]: rk for rk, item in enumerate(base_pool, 1)}
    exp_support: dict[str, dict[str, Any]] = {}

    frontier = [(item["id"], rk, [item["id"]]) for rk, item in enumerate(base_pool[:seed_m], 1)]
    total_exp = 0

    for hop_idx in range(1, max_hops + 1):
        next_frontier = []
        for seed_cid, seed_rk, chain in frontier:
            per_seed_added = 0
            for edge in adj.get(seed_cid, ()):
                if edge.get("review_status") != "approved":
                    continue
                if edge["relation_type"] not in allowed_rels:
                    continue
                tgt_id = edge["to_clause_id"]
                if tgt_id in chain:
                    continue
                tgt_clause = index.clauses.get(tgt_id)
                if not tgt_clause:
                    continue
                # CRITICAL: Re-verify scope, edition, review_status, and strict publish_date at every hop!
                if not clause_allowed_at_query_scope(
                    tgt_clause,
                    index.standards,
                    cutoff=cutoff,
                    standard=standard,
                    pavement=pavement,
                    scope=scope,
                    strict=strict,
                ):
                    continue

                rel_priority = {
                    "REFERENCES": 0,
                    "REQUIRES": 1,
                    "EXCLUDES": 1,
                    "DEFINES": 2,
                    "CONFLICTS_WITH": 3,
                    "SUPPLEMENTS": 4,
                }.get(edge["relation_type"], 5)
                pseudo_rank = seed_rk + hop_idx * 2 + rel_priority
                new_chain = [*chain, f"--{edge['relation_type']}-->", tgt_id]
                prev = exp_support.get(tgt_id)
                if prev is None or pseudo_rank < prev["pseudo_rank"]:
                    exp_support[tgt_id] = {
                        "pseudo_rank": pseudo_rank,
                        "relation_type": edge["relation_type"],
                        "from_seed": seed_cid,
                        "chain": new_chain,
                        "edge_id": edge["edge_id"],
                    }
                per_seed_added += 1
                total_exp += 1
                next_frontier.append((tgt_id, pseudo_rank, [*chain, tgt_id]))
                if per_seed_added >= max_per_seed or total_exp >= max_total_expanded:
                    break
            if total_exp >= max_total_expanded:
                break
        frontier = next_frontier
        if not frontier or total_exp >= max_total_expanded:
            break

    # Fuse base Hybrid rank and graph-expansion support rank via RRF (never adding unnormalized raw scores!)
    all_candidate_ids = sorted(set(base_rank_map) | set(exp_support))
    fused_candidates: list[dict[str, Any]] = []
    for cid in all_candidate_ids:
        c = index.clauses[cid]
        score = 0.0
        if cid in base_rank_map:
            # Base Hybrid RRF already fused BM25+Dense; preserve its primary rank weight
            score += 1.0 / (rrf_k + base_rank_map[cid])
        if cid in exp_support:
            # Graph relation support contributes a secondary RRF rank signal
            w_exp = 0.75 if exp_support[cid]["relation_type"] != "SUPPLEMENTS" else 0.45
            score += w_exp / (rrf_k + exp_support[cid]["pseudo_rank"])

        fused_candidates.append(
            {
                "id": cid,
                "rrf": round(score, 8),
                "ranks": {
                    **(next((x["ranks"] for x in base_pool if x["id"] == cid), {})),
                    **(
                        {"graph_expansion": exp_support[cid]["pseudo_rank"]}
                        if cid in exp_support
                        else {}
                    ),
                },
                "standard": c["standard_code"],
                "locator": c["page_or_location"],
                "raw_text": c["raw_text"],
                "source_id": c["source_id"],
                "clause_role": _clause_role(c),
                "is_commentary": c.get("clause_type") == "commentary",
                "expansion_trace": exp_support.get(cid),
                # Expanded ranking changes score distribution -> disable legacy Platt curve!
                "platt_probability_applicable": False,
            }
        )

    fused_candidates.sort(key=lambda x: (-x["rrf"], x["id"]))

    if method_id != "E4-5":
        return _within_budget(fused_candidates, limit, char_budget)

    # E4-5: Evidence-role coverage reranking & commentary cap (ensures Top-K covers distinct roles
    # such as main_clause + table_threshold + precondition_or_exclusion + definition without commentary flooding)
    selected: list[dict[str, Any]] = []
    role_counts: dict[str, int] = defaultdict(int)
    remaining = list(fused_candidates[: max(limit * 3, 24)])

    while remaining and len(selected) < limit:
        best_i = 0
        best_adj = -1e9
        for idx, cand in enumerate(remaining):
            role = cand["clause_role"]
            bonus = 0.0
            if role in ("table_threshold", "precondition_or_exclusion", "definition") and role_counts[role] == 0:
                bonus = 0.0022
            if role == "commentary" and role_counts["commentary"] >= 1:
                bonus -= 0.0040
            adj_score = cand["rrf"] + bonus
            if adj_score > best_adj + 1e-12:
                best_adj = adj_score
                best_i = idx
        picked = remaining.pop(best_i)
        role_counts[picked["clause_role"]] += 1
        selected.append(picked)

    return _within_budget(selected, limit, char_budget)


def _within_budget(candidates, limit, char_budget):
    selected, used = [], 0
    for candidate in candidates:
        size = len(candidate.get("raw_text", ""))
        if used + size <= char_budget:
            selected.append(candidate)
            used += size
        if len(selected) == limit:
            break
    return selected


def import_clause_edges_to_neo4j(
    client: Neo4jGraphClient,
    edges: Sequence[Mapping[str, Any]],
    build_tag: str = "1.0.0-p14",
) -> int:
    """Idempotently project approved local clause edges into Neo4j under dedicated `CLAUSE_RELATION` edges
    with `p14_build_tag`, leaving all P5/P6 edges untouched."""
    approved = [
        dict(e)
        for e in edges
        if e["review_status"] == "approved" and not str(e["to_clause_id"]).startswith("EXT_")
    ]
    cypher = (
        "UNWIND $rows AS row "
        "MATCH (a:Clause {id: row.from_clause_id}) "
        "MATCH (b:Clause {id: row.to_clause_id}) "
        "MERGE (a)-[r:CLAUSE_RELATION {edge_key: row.edge_id}]->(b) "
        "SET r.relation_subtype = row.relation_type, "
        "    r.evidence_locator = row.evidence_locator, "
        "    r.review_status = row.review_status, "
        "    r.p14_build_tag = $tag "
        "RETURN count(r) AS cnt"
    )
    res = client.run_cypher_query(cypher, {"rows": approved, "tag": build_tag})
    return int(res[0]["cnt"]) if res else 0


def rollback_clause_edges_from_neo4j(
    client: Neo4jGraphClient,
    build_tag: str = "1.0.0-p14",
) -> int:
    """Cleanly retract all P14 incremental clause relation edges without touching P5/P6 graph."""
    res = client.run_cypher_query(
        "MATCH ()-[r:CLAUSE_RELATION {p14_build_tag: $tag}]->() DELETE r RETURN count(r) AS deleted",
        {"tag": build_tag},
    )
    return int(res[0]["deleted"]) if res else 0
