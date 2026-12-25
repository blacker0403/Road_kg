"""V4.2 recognition, trust boundaries and privacy on a freshly built snapshot."""
from types import SimpleNamespace

import pytest

from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.knowledge_index import KnowledgeIndex
from pavement_knowledge.agent_v6.schemas import ToolReceipt
from pavement_knowledge.agent_v6.transport import public_knowledge_value, sanitize_receipt_for_egress
from pavement_knowledge.agent_v6.verifiers import ArtifactEvidenceVerifier, VerificationContext


SPARSE = FeatureFlags(enable_dense_retrieval=False, enable_reranker=False)
FORMULA = "JTG 5210-2018 式(7.4.5-2)"
CLAUSE_ID = "NORM_4a41426a578ed15d_CLS_JTG_5210_2018_0118_7_4_5_2"


@pytest.fixture(scope="module")
def indexes(corpus_path):
    args = dict(flags=SPARSE, corpus_path=corpus_path, corpus_version="v4_2")
    return KnowledgeIndex(**args), KnowledgeIndex(**args, include_verbatim_verified_pending=True)


def test_pending_is_an_explicit_retrieval_only_opt_in(indexes):
    restricted, expanded = indexes
    assert [i.inventory["searchable"] for i in indexes] == [2816, 3091]
    assert all(i.inventory["approved"] == 2816 and i.inventory["rules"] == 37 for i in indexes)
    assert restricted.standards.corpus_sha256 == expanded.standards.corpus_sha256
    assert restricted.standards.corpus.digest != expanded.standards.corpus.digest
    assert all(r["review_status"] == "approved" for r in restricted.standards.rows)
    for query in (FORMULA, CLAUSE_ID, "JTG/T 5521-2019 表4.2.3"):
        result = restricted.lookup_normative_clauses(query)
        assert not result.rows and result.issues[0]["code"] == "standard_quarantined"
    row, = expanded.lookup_normative_clauses(FORMULA, top_k=1, expand_neighbors=True).rows
    assert row["clause_id"] == CLAUSE_ID and row["clause_number"] == "式(7.4.5-2)"
    assert row["review_status"] == "pending_review" and row["verbatim_verified"] is True
    assert row["retrieval_tier"] == "verbatim_verified_pending_human_signoff"
    assert not row["matched_rules"] and row["neighbors"]
    assert all(n["verbatim_verified"] and n["review_status"] == "pending_review" for n in row["neighbors"])
    with pytest.raises(ValueError, match="include_verbatim_verified_pending"):
        KnowledgeIndex(include_verbatim_verified_pending=True)
    with pytest.raises(ValueError, match="include_verbatim_verified_pending"):
        KnowledgeIndex(corpus_version="v4_2", include_verbatim_verified_pending="False")


def test_explicit_formula_and_table_subnumbers_are_distinct(indexes):
    for query, expected in [
        ("JTG 5220-2020 式D.0.3-1", "式(D.0.3-1)"),
        ("JTG 5220-2020 表D.0.3-1", "表D.0.3-1"),
        ("JTG/T 5310-2026 表5.3.2-1", "表5.3.2-1"),
        ("JTG 5210-2018 式（7.4.5–2）", "式(7.4.5-2)"),
        ("JTG 5210-2018 表7.4.5-2", "表7.4.5-2"),
    ]:
        result = indexes[1].lookup_normative_clauses(query, top_k=10)
        assert [r["clause_number"] for r in result.rows] == [expected]
    assert not indexes[1].lookup_normative_clauses("JTG 5210-2018 式(7.4.5-99)").rows


def test_public_formula_projection_keeps_ids_and_review_scope_but_no_raw_text(indexes):
    result = indexes[1].lookup_normative_clauses(FORMULA, top_k=1)
    assert public_knowledge_value("clause_id", CLAUSE_ID)
    assert public_knowledge_value("clause_number", "式(7.4.5-2)")
    assert not public_knowledge_value("clause_number", "式(7.4.5-2) 敏感内容")
    assert not public_knowledge_value("clause_id", "NORM_nothex_CLS_SEC")
    receipt = ToolReceipt(ok=True, status="complete", summary="规范", tool_name="lookup_normative_clauses",
                          artifact_kind="normative_refs", preview=result.rows, metrics=result.metrics)
    public = sanitize_receipt_for_egress(receipt)
    row, = public.preview
    assert row["clause_id"] == CLAUSE_ID and row["clause_number"] == "式(7.4.5-2)"
    assert row["verbatim_verified"] is True and row["review_status"] == "pending_review"
    assert row["retrieval_tier"] == "verbatim_verified_pending_human_signoff"
    assert not {"text", "excerpt", "raw_text", "source_locator", "contextual_prefix"} & row.keys()


def test_verifier_uses_only_host_selected_snapshot(indexes, tmp_path):
    restricted, expanded = indexes
    row, = expanded.lookup_normative_clauses(FORMULA, top_k=1).rows
    meta = SimpleNamespace(artifact_id="a", artifact_kind="normative_refs", key_metrics={"verified_anchors": 1},
                           knowledge_kind="normative_evidence", row_count=1, scope_digest="scope", created_turn=1)
    store = SimpleNamespace(committed=lambda *_: [meta], read=lambda *_: [row])
    ctx = VerificationContext(store, dict(session_id="s", turns=[], wire=[]), {}, tmp_path, {}, {})
    ctx.scope = lambda _: SimpleNamespace(digest="scope")
    verify = ArtifactEvidenceVerifier().verify
    assert verify(ctx)
    ctx.standards = restricted.standards
    assert verify(ctx)
    ctx.standards = expanded.standards
    assert not verify(ctx)
    for key, forged in (("review_status", "approved"), ("verbatim_verified", False), ("text", "changed"),
                        ("retrieval_tier", "approved_normative"), ("matched_rules", [{"rule_id": "invented"}])):
        original, row[key] = row[key], forged
        assert verify(ctx)[0].code == "artifact_integrity"
        row[key] = original
    row, = restricted.lookup_normative_clauses("JTG 5220-2020 式D.0.3-1", top_k=1).rows
    assert not verify(ctx)
