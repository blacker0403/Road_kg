from types import SimpleNamespace

from pavement_knowledge.config import find_project_root
from pavement_knowledge.retrieval.clause_graph import build_and_audit_clause_edges, search_with_clause_expansion
from pavement_knowledge.schemas.knowledge import KnowledgeRequest
from pavement_knowledge.retrieval.adaptive_fusion import _antecedent


def test_generated_edges_need_separate_human_review():
    edges, adj = build_and_audit_clause_edges(find_project_root())
    assert edges
    assert all(e["evidence_sha256"] for e in edges)
    assert all(e.get("reviewer_id") for es in adj.values() for e in es)
    assert all(e["review_status"] == "pending" for e in edges if not e.get("reviewer_id"))


def test_clause_budget_is_real_and_pending_edges_are_never_traversed():
    clauses = {str(i): dict(id=str(i), standard_id="S", raw_text="x" * 4000,
                            clause_type="text_clause", standard_code="S", page_or_location="L1",
                            source_id="SRC", review_status="approved", pavement_type="asphalt") for i in range(3)}
    index = SimpleNamespace(clauses=clauses, standards={"S": dict(id="S", standard_code="S",
        review_status="approved", highway_grades_applicable=["expressway"])}, cfg={"text": {"rrf_k": 60}})
    index.search = lambda *args, **kwargs: [dict(id=str(i), raw_text="x" * 4000, ranks={}, rrf=0.1) for i in range(2)]
    adj = {"0": [dict(edge_id="E", relation_type="REFERENCES", review_status="pending", to_clause_id="2")]}
    for method in ("E4-0", "E4-1", "E4-2", "E4-3", "E4-4", "E4-5"):
        hits = search_with_clause_expansion(index, adj, "q", method_id=method, char_budget=6000)
        assert sum(len(h["raw_text"]) for h in hits) <= 6000
        assert "2" not in {h["id"] for h in hits}


def test_old_request_defaults_to_legacy_and_expansion_is_opt_in():
    request = KnowledgeRequest(text="旧请求")
    assert request.retrieval_strategy == "legacy"
    assert request.clause_expansion_enabled is False


def test_condition_requires_observed_evidence_and_selects_one_branch():
    text = "若2023年 RDI ≥ 90，则校核微表处适用条件"
    inputs = {"rdi": {"value": 95, "unit": "index_0_100"}}
    assert _antecedent(text, [2023], inputs, {}) == ("unknown", None)
    assert _antecedent(text, [2023], inputs, {"rdi": "INSP_1"}) == ("verified_true", "INSP_1")
    assert _antecedent(text.replace("90", "98"), [2023], inputs, {"rdi": "INSP_1"}) == ("verified_false", "INSP_1")
    chained = "若2023年 RDI ≥ 90，且现场有车辙，校核微表处适用条件"
    assert _antecedent(chained, [2023], inputs, {"rdi": "INSP_1"}) == ("unknown", None)
