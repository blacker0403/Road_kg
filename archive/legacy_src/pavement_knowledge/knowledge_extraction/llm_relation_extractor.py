"""Offline schema-constrained DeepSeek relation extraction with verbatim grounding verification."""

from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import hashlib
import json
from pathlib import Path
import re
from time import perf_counter
from typing import Any, Literal, Mapping, Sequence
import unicodedata

from pydantic import BaseModel, Field
import yaml

from pavement_knowledge.llm.deepseek_client import (
    LLMUnavailableError,
    build_deepseek_chat_model,
    invoke_structured,
)
from pavement_knowledge.retrieval.chunking import _plain_text
from pavement_knowledge.retrieval.normative_index_v2 import load_v2_normative_corpus

CORE_FOUR_STANDARDS = (
    "JTG 5142-2019",
    "JTG/T 5142-01-2021",
    "JTG 5421-2018",
    "JTG 5210-2018",
)

_CONDITIONAL_SIGNAL_RE = re.compile(
    r"不得|不应|不宜|严禁|不适用|必须|应符合|前提|预先|先进行|≥|≤|>|<|表\s*[A-Z]?\d+\.\d+|第\s*\d+\.\d+\.\d+\s*条"
)


class CandidateRelationItem(BaseModel):
    relation_type: Literal[
        "REQUIRES",
        "EXCLUDES",
        "HAS_THRESHOLD",
        "CONFLICTS_WITH",
        "APPLIES_TO_DISTRESS",
    ]
    target_ref: str = Field(min_length=1, max_length=120)
    verbatim_quote: str = Field(min_length=4, max_length=300)
    condition_summary: str = Field(min_length=2, max_length=240)
    confidence_note: str = Field(default="", max_length=160)


class ExtractedRelations(BaseModel):
    relations: list[CandidateRelationItem] = Field(default_factory=list)


def _norm_text(text: str) -> str:
    return re.sub(r"[\s`*_#|]+", "", unicodedata.normalize("NFKC", text or "")).lower()


def _clause_num_key(num: str) -> str:
    cleaned = unicodedata.normalize("NFKC", num or "")
    cleaned = re.sub(r"\s+", "", cleaned)
    cleaned = cleaned.removeprefix("第").removesuffix("条")
    return cleaned.upper()


def build_target_registry(
    root: Path,
    clauses: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build controlled lookup tables for ontology IDs, names, and clause numbers."""
    concepts = yaml.safe_load((root / "ontology/concept_dictionary.yaml").read_text("utf-8"))
    taxonomy = yaml.safe_load((root / "ontology/treatment_taxonomy.yaml").read_text("utf-8"))

    ontology_ids: set[str] = set()
    ontology_by_name: dict[str, str] = {}

    for item in concepts.get("performance_indicators", []):
        oid = item["id"]
        ontology_ids.add(oid)
        for cand in (
            oid,
            item.get("indicator_code", ""),
            str(item.get("name_cn", "")).split("(")[0],
            item.get("name_cn", ""),
        ):
            if cand and len(str(cand)) >= 2:
                ontology_by_name[str(cand).strip().upper()] = oid

    for item in concepts.get("distress_types", []):
        oid = item["id"]
        ontology_ids.add(oid)
        for cand in [oid, item.get("name_cn", ""), *(item.get("aliases") or [])]:
            if cand and len(str(cand)) >= 2:
                ontology_by_name[str(cand).strip().upper()] = oid

    for item in taxonomy.get("treatments", []):
        oid = item["id"]
        ontology_ids.add(oid)
        for cand in [oid, item.get("standard_name", ""), *(item.get("aliases") or [])]:
            if cand and len(str(cand)) >= 2:
                ontology_by_name[str(cand).strip().upper()] = oid

    by_std_num: dict[tuple[str, str], list[str]] = defaultdict(list)
    by_code_num: dict[tuple[str, str], list[str]] = defaultdict(list)
    clause_by_id: dict[str, Mapping[str, Any]] = {}
    for c in clauses:
        if c.get("review_status") == "conflict":
            continue
        cid = c["id"]
        clause_by_id[cid] = c
        key = _clause_num_key(c["clause_number"])
        by_std_num[(c["standard_id"], key)].append(cid)
        by_code_num[(c["standard_code"].upper(), key)].append(cid)

    return {
        "ontology_ids": ontology_ids,
        "ontology_by_name": ontology_by_name,
        "by_std_num": by_std_num,
        "by_code_num": by_code_num,
        "clause_by_id": clause_by_id,
    }


def resolve_target_ref(
    target_ref: str,
    source_clause: Mapping[str, Any],
    registry: Mapping[str, Any],
) -> tuple[str | None, str]:
    """Resolve an extracted target_ref strictly against registered ontology or clause IDs."""
    ref = unicodedata.normalize("NFKC", target_ref or "").strip()
    if not ref:
        return None, "empty"

    if ref in registry["ontology_ids"]:
        return ref, "ontology_id"
    if ref in registry["clause_by_id"]:
        return ref, "clause_id"

    upper_ref = ref.upper()
    if upper_ref in registry["ontology_by_name"]:
        return registry["ontology_by_name"][upper_ref], "ontology_name"

    # Check explicit standard code + clause/table number, e.g. "JTG 5142-2019 表8.4.1"
    std_m = re.search(r"(JTG(?:/T)?\s*\d+(?:-\d+){1,2})", upper_ref)
    num_m = re.search(r"(表\s*[A-Z]?\d+(?:\.\d+)*(?:-\d+)?|[A-Z]?\d+\.\d+\.\d+(?:-\d+)?)", upper_ref)
    if std_m and num_m:
        std_key = re.sub(r"\s+", "", std_m.group(1)).replace("JTG/T", "JTG/T ")
        # normalize JTG/T 5142-01-2021 vs JTG 5142-2019
        num_key = _clause_num_key(num_m.group(1))
        for (scode, cnum), cids in registry["by_code_num"].items():
            if re.sub(r"\s+", "", scode) == re.sub(r"\s+", "", std_m.group(1)) and cnum == num_key:
                if len(cids) == 1:
                    return cids[0], "cross_standard_clause"

    if num_m:
        num_key = _clause_num_key(num_m.group(1))
        same_std = registry["by_std_num"].get((source_clause["standard_id"], num_key), [])
        if len(same_std) == 1:
            return same_std[0], "intra_standard_clause"

    plain_key = _clause_num_key(ref)
    same_std = registry["by_std_num"].get((source_clause["standard_id"], plain_key), [])
    if len(same_std) == 1:
        return same_std[0], "intra_standard_clause"

    return None, "unresolved"


def verify_and_ground_candidate(
    item: CandidateRelationItem,
    source_clause: Mapping[str, Any],
    registry: Mapping[str, Any],
    *,
    model_name: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Deterministically verify verbatim quote grounding and target registration."""
    norm_quote = _norm_text(item.verbatim_quote)
    if len(norm_quote) < 6:
        return None, "quote_too_short"

    raw_text = str(source_clause.get("raw_text") or "")
    clean_text = str(source_clause.get("clean_text") or "")
    plain_text = _plain_text(clean_text or raw_text)
    if (
        norm_quote not in _norm_text(raw_text)
        and norm_quote not in _norm_text(clean_text)
        and norm_quote not in _norm_text(plain_text)
    ):
        return None, "ungrounded_quote"

    target_id, target_kind = resolve_target_ref(item.target_ref, source_clause, registry)
    if not target_id or target_id == source_clause["id"]:
        return None, "unresolved_target"

    # Locate exact line offset within clause if single-line match exists
    base_start = int(source_clause.get("start_line") or 1)
    base_end = int(source_clause.get("end_line") or base_start)
    rel_path = str(source_clause.get("relative_path") or "")
    matched_start, matched_end = base_start, base_end
    matched_excerpt = item.verbatim_quote
    for idx, raw_ln in enumerate(raw_text.splitlines()):
        if norm_quote in _norm_text(raw_ln):
            matched_start = base_start + idx
            matched_end = matched_start
            matched_excerpt = raw_ln.strip()
            break

    locator = f"{rel_path}#L{matched_start}-L{matched_end}" if rel_path else str(source_clause.get("page_or_location") or "")
    edge_id = "LLMEDGE_" + hashlib.sha256(
        f"{source_clause['id']}|{item.relation_type}|{target_id}".encode("utf-8")
    ).hexdigest()[:16]
    target_clause = registry["clause_by_id"].get(target_id)
    evidence_sha256 = hashlib.sha256(
        json.dumps(
            [
                raw_text,
                target_clause.get("raw_text") if target_clause else target_id,
                item.relation_type,
                matched_excerpt,
            ],
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()

    edge = {
        "edge_id": edge_id,
        "from_clause_id": source_clause["id"],
        "to_id": target_id,
        "to_kind": target_kind,
        "relation_type": item.relation_type,
        "from_standard": source_clause["standard_code"],
        "from_clause_number": source_clause["clause_number"],
        "to_standard": target_clause["standard_code"] if target_clause else "ONTOLOGY",
        "to_clause_number": target_clause["clause_number"] if target_clause else target_id,
        "verbatim_quote": item.verbatim_quote,
        "condition_summary": item.condition_summary,
        "confidence_note": item.confidence_note,
        "evidence_locator": locator,
        "start_line": matched_start,
        "end_line": matched_end,
        "source_id": source_clause["source_id"],
        "file_sha256": source_clause["file_sha256"],
        "evidence_excerpt": matched_excerpt[:400],
        "evidence_sha256": evidence_sha256,
        "review_status": "pending_review",
        "reasoning_enabled": False,
        "method": "deepseek_structured_extraction",
        "model": model_name,
    }
    return edge, None


def is_substantive_clause(clause: Mapping[str, Any]) -> bool:
    if clause.get("clause_type") not in {"text_clause", "table"}:
        return False
    if clause.get("review_status") in {"conflict", "quarantined"}:
        return False
    plain = _plain_text(str(clause.get("clean_text") or clause.get("raw_text") or ""))
    if len(plain) < 18:
        return False
    return bool(_CONDITIONAL_SIGNAL_RE.search(plain) or clause.get("referenced_indicators"))


def run_offline_relation_extraction(
    root: Path,
    *,
    target_standards: Sequence[str] = CORE_FOUR_STANDARDS,
    max_clauses: int | None = None,
    resume: bool = True,
    output_dir: Path | None = None,
    llm_client: Any = None,
    workers: int = 6,
) -> dict[str, Any]:
    """Extract schema-constrained candidate relations from public JTG standards with verbatim grounding."""
    t0 = perf_counter()
    out_dir = (output_dir or (root / "results/standard_graph")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    edges_path = out_dir / "llm_candidate_edges.jsonl"
    ckpt_path = out_dir / "llm_extraction_checkpoints.jsonl"
    csv_path = out_dir / "llm_candidate_edges_review.csv"
    report_path = out_dir / "llm_extraction_report.json"

    _, clauses = load_v2_normative_corpus(root)
    registry = build_target_registry(root, clauses)

    std_filter = None if (len(target_standards) == 1 and target_standards[0].lower() == "all") else set(target_standards)
    eligible = [
        c
        for c in clauses
        if is_substantive_clause(c)
        and (std_filter is None or c["standard_code"] in std_filter)
    ]
    if max_clauses is not None:
        eligible = eligible[: max_clauses]

    completed_keys: set[tuple[str, str]] = set()
    existing_edges: dict[str, dict[str, Any]] = {}
    if resume:
        if ckpt_path.is_file():
            for ln in ckpt_path.read_text("utf-8").splitlines():
                if ln.strip():
                    rec = json.loads(ln)
                    completed_keys.add((rec["clause_id"], rec["file_sha256"]))
        if edges_path.is_file():
            for ln in edges_path.read_text("utf-8").splitlines():
                if ln.strip():
                    e = json.loads(ln)
                    existing_edges[e["edge_id"]] = e

    llm = llm_client or build_deepseek_chat_model(root, temperature=0.0, timeout=30.0, max_tokens=1200)
    if llm is None:
        raise LLMUnavailableError("DeepSeek LLM is not configured in .env")
    model_name = str(getattr(llm, "model_name", None) or getattr(llm, "model", "deepseek"))

    vocab_hint = sorted(
        k for k in registry["ontology_ids"] if k.startswith(("TRT_", "IND_", "DST_"))
    )
    sys_prompt = (
        "你是公路养护规范知识图谱抽取专家。请从给定规范条款或表格中抽取明确存在的规范逻辑关系：\n"
        "- REQUIRES: 实施某工法/条款必须满足的前置条款、前提条件或配套条款（例如引用表4.4.3、第8.1.5条）\n"
        "- EXCLUDES: 明确不适用、严禁、不得或排除的情形/条款/病害\n"
        "- HAS_THRESHOLD: 条款明确给出的某性能指标或工法阈值关联（目标填 IND_* 或 TRT_*）\n"
        "- CONFLICTS_WITH: 明确指出与另一条款存在差异/替代关系\n"
        "- APPLIES_TO_DISTRESS: 明确针对某种路面病害（目标填 DST_*）\n\n"
        "严格要求：\n"
        "1. verbatim_quote 必须是从条款原文中逐字摘录的连续片段（至少 6 个字符），严禁改写或概括；\n"
        "2. target_ref 优先填写受控本体 ID（如 TRT_MICRO_SURFACING、IND_PCI_STD、DST_ASPHALT_RUTTING）或标准内条款/表格编号（如 表4.4.3、8.1.5、JTG 5142-2019 表8.4.1）；\n"
        "3. 无明确逻辑关系时返回空列表 relations: []，严禁猜测。"
    )

    stats = Counter()
    rejection_reasons = Counter()
    new_ckpts: list[dict[str, Any]] = []
    pending_clauses: list[Mapping[str, Any]] = []
    for clause in eligible:
        ck_key = (clause["id"], clause["file_sha256"])
        if ck_key in completed_keys:
            stats["skipped_checkpoint"] += 1
        else:
            pending_clauses.append(clause)

    def _extract_one(clause: Mapping[str, Any]) -> tuple[Mapping[str, Any], ExtractedRelations | None, str | None]:
        plain_body = _plain_text(str(clause.get("clean_text") or clause.get("raw_text") or ""))
        payload = {
            "standard_code": clause["standard_code"],
            "clause_number": clause["clause_number"],
            "section_title": clause.get("section_title"),
            "clause_type": clause["clause_type"],
            "clause_text": plain_body[:2400],
            "controlled_ontology_ids": vocab_hint,
        }
        try:
            extracted = invoke_structured(llm, ExtractedRelations, sys_prompt, payload)
            return clause, extracted, None
        except LLMUnavailableError as exc:
            return clause, None, f"llm_error:{type(exc).__name__}"

    n_workers = max(1, int(workers))
    if n_workers == 1 or len(pending_clauses) <= 1:
        results_iter = [_extract_one(c) for c in pending_clauses]
    else:
        results_iter = []
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            futs = [pool.submit(_extract_one, c) for c in pending_clauses]
            for fut in as_completed(futs):
                results_iter.append(fut.result())

    for clause, extracted, err_msg in results_iter:
        if extracted is None:
            stats["llm_errors"] += 1
            rejection_reasons[err_msg or "llm_error"] += 1
            continue

        stats["clauses_processed"] += 1
        stats["raw_candidates"] += len(extracted.relations)
        for item in extracted.relations:
            edge, err = verify_and_ground_candidate(item, clause, registry, model_name=model_name)
            if edge is None:
                stats["rejected_candidates"] += 1
                rejection_reasons[err or "unknown"] += 1
            else:
                stats["verified_candidates"] += 1
                existing_edges[edge["edge_id"]] = edge

        ck_key = (clause["id"], clause["file_sha256"])
        completed_keys.add(ck_key)
        new_ckpts.append({"clause_id": clause["id"], "file_sha256": clause["file_sha256"]})

    if new_ckpts:
        with ckpt_path.open("a", encoding="utf-8") as f:
            for row in new_ckpts:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    ordered_edges = sorted(
        existing_edges.values(),
        key=lambda e: (e["from_standard"], e["from_clause_number"], e["relation_type"], e["edge_id"]),
    )
    edges_path.write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in ordered_edges),
        encoding="utf-8",
    )

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "edge_id",
                "from_standard",
                "from_clause_number",
                "relation_type",
                "to_id",
                "to_standard",
                "to_clause_number",
                "verbatim_quote",
                "condition_summary",
                "evidence_locator",
                "review_status",
                "decision",
            ],
        )
        writer.writeheader()
        for e in ordered_edges:
            writer.writerow(
                {
                    "edge_id": e["edge_id"],
                    "from_standard": e["from_standard"],
                    "from_clause_number": e["from_clause_number"],
                    "relation_type": e["relation_type"],
                    "to_id": e["to_id"],
                    "to_standard": e["to_standard"],
                    "to_clause_number": e["to_clause_number"],
                    "verbatim_quote": e["verbatim_quote"],
                    "condition_summary": e["condition_summary"],
                    "evidence_locator": e["evidence_locator"],
                    "review_status": e["review_status"],
                    "decision": "",
                }
            )

    report = {
        "target_standards": list(target_standards),
        "eligible_clauses": len(eligible),
        "model": model_name,
        "stats": dict(stats),
        "rejection_reasons": dict(rejection_reasons),
        "total_verified_pending_edges": len(ordered_edges),
        "edges_by_type": dict(Counter(e["relation_type"] for e in ordered_edges)),
        "edges_by_standard": dict(Counter(e["from_standard"] for e in ordered_edges)),
        "elapsed_seconds": round(perf_counter() - t0, 2),
        "artifacts": {
            "jsonl": str(edges_path),
            "review_csv": str(csv_path),
            "checkpoints": str(ckpt_path),
        },
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report
