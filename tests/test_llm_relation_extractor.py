"""Unit tests for offline LLM normative relation extraction verifier and quarantine rules."""

from __future__ import annotations

from pavement_knowledge.config import find_project_root
from pavement_knowledge.knowledge_extraction.llm_relation_extractor import (
    CandidateRelationItem,
    build_target_registry,
    is_substantive_clause,
    verify_and_ground_candidate,
)
from pavement_knowledge.retrieval.normative_index_v2 import load_v2_normative_corpus


def test_verbatim_verifier_accepts_grounded_and_rejects_hallucinations():
    root = find_project_root()
    _, clauses = load_v2_normative_corpus(root)
    # Quarantined rural JTG 5211-2024 must be excluded from corpus
    assert not any(c["standard_code"] == "JTG 5211-2024" for c in clauses)

    registry = build_target_registry(root, clauses)
    sample_clause = next(
        c
        for c in clauses
        if c["standard_code"] == "JTG 5142-2019" and c["clause_number"] == "8.2.1" and c["clause_type"] == "text_clause"
    )
    assert is_substantive_clause(sample_clause) is True

    # Valid grounded candidate
    good_item = CandidateRelationItem(
        relation_type="EXCLUDES",
        target_ref="TRT_FOG_SEAL",
        verbatim_quote="酸性岩石",
        condition_summary="含砂雾封层不适用于酸性岩石集料路面",
    )
    # Use a phrase guaranteed in 8.2.1 or pick a verbatim substring dynamically
    raw_lines = [ln.strip() for ln in sample_clause["raw_text"].splitlines() if len(ln.strip()) >= 12]
    good_item = CandidateRelationItem(
        relation_type="REQUIRES",
        target_ref="IND_PCI_STD",
        verbatim_quote=raw_lines[0][:24],
        condition_summary="核验原文逐字引用",
    )
    edge, err = verify_and_ground_candidate(good_item, sample_clause, registry, model_name="test-deepseek")
    assert err is None
    assert edge is not None
    assert edge["review_status"] == "pending_review"
    assert edge["reasoning_enabled"] is False
    assert edge["file_sha256"] == sample_clause["file_sha256"]

    # Hallucinated quote must be rejected
    bad_quote = CandidateRelationItem(
        relation_type="EXCLUDES",
        target_ref="IND_PCI_STD",
        verbatim_quote="这是一句规范原文中绝对不存在的编造文本",
        condition_summary="编造条件",
    )
    edge_bad, err_bad = verify_and_ground_candidate(bad_quote, sample_clause, registry, model_name="test-deepseek")
    assert edge_bad is None
    assert err_bad == "ungrounded_quote"

    # Unregistered target must be rejected
    bad_target = CandidateRelationItem(
        relation_type="REQUIRES",
        target_ref="NONEXISTENT_TRT_999",
        verbatim_quote=raw_lines[0][:24],
        condition_summary="不存在的目标",
    )
    edge_tgt, err_tgt = verify_and_ground_candidate(bad_target, sample_clause, registry, model_name="test-deepseek")
    assert edge_tgt is None
    assert err_tgt == "unresolved_target"
