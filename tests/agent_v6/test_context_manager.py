"""L1 previews must fit the byte budget without advancing past unseen rows."""
from collections import Counter
import json

import pytest

from pavement_knowledge.agent_v5 import ROAD
from pavement_knowledge.agent_v6.artifact_store import ArtifactStore
from pavement_knowledge.agent_v6.context_manager import ContextManager, bounded_receipt
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.schemas import DecisionV4Metrics, SessionState, ToolReceipt
from pavement_knowledge.agent_v6.tools import ToolRegistry
from pavement_knowledge.agent_v6.transport import TOOL_CONTENT_BYTES, _check_egress, sanitize_receipt_for_egress
from test_aci_tools import make_s03


@pytest.mark.parametrize("years,budget", [(1, 5_000_000), (5, 20_000_000)])
def test_inspect_frozen_plan_pages_preserve_rows_reviews_and_option_drilldown(tmp_path, years, budget):
    adapter = DomainAdapter("workspace", tmp_path / "projects", ROAD, decision_version="v4")
    registry = ToolRegistry(adapter, ArtifactStore(tmp_path / "state"), "plan_pages")
    state = SessionState(session_id=registry.session_id, **registry.binding)
    plan = registry.call("generate_maintenance_plan", dict(library_years=years, budget_yuan=budget))
    assert plan.ok and plan.preview[0]["options"]
    original = registry.store.read(registry.session_id, plan.artifact_id)
    args = dict(artifact_id=plan.artifact_id, limit=15)
    offset = 0
    while offset < len(original):
        page = registry.call("inspect_artifact", args | dict(offset=offset))
        assert page.ok and len(page.preview) >= min(2, len(original) - offset)
        assert DecisionV4Metrics.model_validate(page.metrics) == DecisionV4Metrics.model_validate(plan.metrics)
        assert page == sanitize_receipt_for_egress(page)
        message, = ContextManager.observations([("call", page)], state, private=True)
        _check_egress([message])
        assert len(message["content"].encode()) <= TOOL_CONTENT_BYTES
        sent, _ = json.JSONDecoder().raw_decode(message["content"])
        assert ToolReceipt.model_validate(sent) == page
        for index, row in enumerate(page.preview, offset):
            assert row["artifact_row_index"] == index
            assert row.keys() == {"artifact_row_index", "section_index", "year", "method_id", "allocated_yuan",
                                  "pricing_level", "l2_verified", "l2_missing", "normative_review_status"}
            assert all(row[k] == original[index][k] for k in row if k != "artifact_row_index")
        offset += len(page.preview)
        assert page.pagination.next_args == (args | dict(offset=offset) if offset < len(original) else None)

    detail = registry.call("inspect_artifact", args | dict(offset=1, field_offset=0))
    assert detail.ok and detail.preview[0]["field_slice"]["items"] == original[1]["options"]
    assert registry.store.read(registry.session_id, plan.artifact_id) == original


def test_document_preview_keeps_availability_when_parent_repeats_chunk():
    rows = [dict(text="私有原文" * 60, parent_excerpt="私有原文" * 60, availability_status=status)
            for status in ("known", "unknown")]
    raw = ToolReceipt(ok=True, tool_name="search_project_documents", status="complete", summary="项目资料",
                      artifact_id="art_1111111111111111", artifact_kind="project_documents", preview=rows)
    assert len(raw.model_dump_json().encode()) > TOOL_CONTENT_BYTES
    page = bounded_receipt(raw, total=2)
    assert not page.pagination.truncated and raw.preview == rows
    public = sanitize_receipt_for_egress(page)
    assert [r["availability_status"] for r in public.preview] == ["known", "unknown"]
    assert "私有原文" not in public.model_dump_json()


def test_multibyte_trim_does_not_remove_citation_or_advance_past_unseen_rows():
    rows = [dict(standard_code="JTG 5210-2018", clause_id=f"CLS_CITATION_{i}", clause_number=f"7.4.{i}",
                 review_status="approved", anchor_verified=True, excerpt="路面技术状况指数" * 80) for i in (1, 2)]
    raw = ToolReceipt(ok=True, tool_name="lookup_normative_clauses", status="complete", summary="规范核验",
                      artifact_id="art_1111111111111111", artifact_kind="normative_refs", preview=rows)
    page = bounded_receipt(raw, total=2)
    assert len(page.model_dump_json().encode()) <= 2500
    assert page.preview[0]["anchor_verified"] is True and page.preview[0]["clause_id"] == "CLS_CITATION_1"
    shown = len(page.preview)
    assert [r["clause_id"] for r in page.preview] == [r["clause_id"] for r in rows[:shown]]
    assert (page.pagination.next_args or {}).get("offset", 2) == shown
    assert raw.preview == rows and raw.pagination is None


@pytest.mark.parametrize("key", ["CLS_JTGT_5142_01_2021_0086_5_2_5", "CLS_JTG_5142_2019_0291_9_1_5",
                                 "CLS_JTGT_5310_2026_0096_5_2_1"])
def test_approved_rules_and_expanded_citations_survive_real_pagination(tmp_path, key):
    source = tmp_path / "source"
    registry = ToolRegistry(DomainAdapter("s03", source, make_s03(source)), ArtifactStore(tmp_path / "state"),
                            "test", flags=FeatureFlags(default_corpus_version="v4_3", enable_dense_retrieval=False,
                                                       enable_reranker=False))
    page = registry.call("lookup_normative_clauses", {"query": key, "top_k": 1, "expand_neighbors": True})
    assert page.ok and page.preview
    original = registry.store.read("test", page.artifact_id)
    seen, rules, expanded = set(), [], {}
    for _ in range(30):
        public = sanitize_receipt_for_egress(page)
        assert page.ok and page.preview and public.preview
        sealed = registry.store.meta("test", page.artifact_id).key_metrics
        assert all(sealed[k] == v for k, v in page.metrics.items())
        assert max(len(r.model_dump_json().encode()) for r in (page, public)) <= 2500
        assert "data/standard" not in public.model_dump_json()
        for row in page.preview:
            assert row["anchor_verified"]
            seen.add(row["clause_id"])
            rules.extend(r["rule_id"] for r in row.get("matched_rules", []))
            if row.get("subgraph_role") == "expanded_edge":
                expanded[row["clause_id"]] = row["via_edge"]
        if not page.pagination.next_args:
            break
        page = registry.call("inspect_artifact", page.pagination.next_args)
    else:
        pytest.fail("normative pagination did not terminate")
    assert seen == {r["clause_id"] for r in original}
    assert Counter(rules) == Counter(rule["rule_id"] for r in original for rule in r.get("matched_rules", []))
    assert expanded == {r["clause_id"]: r["via_edge"] for r in original[1:]}


def test_three_direct_citations_take_priority_over_quoted_prose():
    rows = [dict(standard_code="JTG 5142-2019", clause_number=f"1.0.{i}", clause_id=f"CLS_REF_{i}",
                 review_status="approved", anchor_verified=True, excerpt="公路沥青路面养护技术规范" * 22)
            for i in (1, 2, 3)]
    raw = ToolReceipt(ok=True, tool_name="lookup_normative_clauses", status="complete", summary="三条已核验条款",
                      artifact_id="art_1111111111111111", artifact_kind="normative_refs", preview=rows)
    page = bounded_receipt(raw, total=3)
    assert [r["clause_id"] for r in page.preview] == ["CLS_REF_1", "CLS_REF_2", "CLS_REF_3"]
    assert page.pagination.next_args is None and len(page.model_dump_json().encode()) <= 2500


def test_public_expansion_is_distinguishable_from_a_direct_hit_without_private_prose():
    row = dict(standard_code="JTG 5110-2023", clause_id="CLS_JTG_5110_2023_0066_3_5_2", clause_number="表3.5.2",
               anchor_verified=True, review_status="approved", retrieval_channels=["pcst"],
               subgraph_role="expanded_edge", via_edge="CEDG_3fe769478803", text="保密内容")
    metrics = dict(evidence_subgraph=dict(node_count=3, edge_count=2, expanded_count=2, used_chars=1502,
                                         packed_by="pcst", edges=[{"source_locator": "保密内容"}]))
    receipt = ToolReceipt(ok=True, tool_name="inspect_artifact", status="complete", summary="规范",
                          artifact_kind="normative_refs", preview=[row], metrics=metrics)
    public = sanitize_receipt_for_egress(receipt)
    assert public.preview[0].get("subgraph_role") == "expanded_edge"
    assert public.preview[0]["via_edge"] == row["via_edge"] and public.preview[0]["retrieval_channels"] == ["pcst"]
    assert public.metrics["evidence_subgraph"]["packed_by"] == "pcst"
    assert "保密内容" not in public.model_dump_json()
    receipt.preview[0].update(via_edge="保密内容", subgraph_role="保密内容")
    receipt.metrics["evidence_subgraph"].update(packed_by="保密内容", node_count="保密内容")
    assert "保密内容" not in sanitize_receipt_for_egress(receipt).model_dump_json()
