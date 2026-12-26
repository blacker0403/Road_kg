"""Step 1. Independently reconcile the signed corpus, local graph and live retrieval."""
from collections import Counter
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

import pytest

from pavement_knowledge.agent_v5 import ROOT, domain_search
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.knowledge_index import KnowledgeIndex, _standards

V42 = ROOT / "data/knowledge_v4_2/normative_corpus_v4_2.jsonl"
CORPUS = ROOT / "data/knowledge_v4_3/normative_corpus_v4_3.jsonl"
SIGNOFF = ROOT / "ontology/normative_signoff_v4_3.jsonl"
AUDIT = ROOT / "results/research/knowledge_v4_3/normative_v4_3_audit.json"
PENDING = AUDIT.with_name("pending_clause_edges_v4_3.csv")
EDGES = ROOT / "ontology/clause_edge_reviews_v4.jsonl"
BLOCKED = {"JTG 5211-2024": 141, "GD-ADMIN-MEASURES": 56, "GD-APPENDIX-A-COST": 10}
OWNER = "project_owner_hut"
PRIOR = "verbatim_verified_pending_human_signoff"
BASIS = "verbatim_markdown_audit_v4_2"
SPARSE = FeatureFlags(enable_dense_retrieval=False, enable_reranker=False)
TABLE = "CLS_JTGT_5142_01_2021_0086_5_2_5"
EARLY = "CLS_JTG_5142_2019_0221_8_4_1"
CHAIN = "CLS_JTGT_5310_2026_0096_5_2_1"


def records(path):
    return list(map(json.loads, path.read_bytes().splitlines()))


def test_signoff_is_bound_to_exact_pending_set_and_original_quotes():
    assert SIGNOFF.is_file() and CORPUS.is_file()
    prior = {r["id"]: r for r in records(V42) if r["retrieval_tier"] == PRIOR}
    signed = records(SIGNOFF)
    assert len(signed) == len(prior) == 275
    assert Counter(s["standard_code"] for s in signed) == {"JTG 5210-2018": 256, "JTG/T 5521-2019": 19}
    assert {s["clause_id"] for s in signed} == set(prior)
    promoted = {r["id"]: r for r in records(CORPUS) if r.get("signed_off_by") == OWNER}
    assert promoted.keys() == prior.keys()
    for s in signed:
        key = s["clause_id"]
        assert s["reviewer"] == OWNER and s["decision"] == "approved"
        assert datetime.fromisoformat(s["reviewed_at_utc"]).tzinfo == timezone.utc
        assert s["verification_basis"] == promoted[key]["verification_basis"] == BASIS
        assert promoted[key]["prior_retrieval_tier"] == PRIOR
        assert s["clause_content_sha256"] == sha256(promoted[key]["raw_text"].encode()).hexdigest()
        for field in ("clause_number", "standard_code", "source_locator", "clause_content_sha256"):
            assert s[field] == prior[key][field] == promoted[key][field]


def test_corpus_audit_and_byte_exact_anchors_including_markdown_hard_breaks():
    assert CORPUS.is_file() and AUDIT.is_file()
    report = json.loads(AUDIT.read_bytes())
    rows = records(CORPUS)
    assert len(rows) == len({r["id"] for r in rows}) == report["total"] == 3298
    assert report["approved_normative"] == report["verbatim_matched"] == 3091
    assert report["quarantined"] == 207 and report["mismatches"] == 0
    assert report["signed_off_count"] == 275 and report["signed_off_by"] == OWNER
    for path, field in ((V42, "input_sha256"), (SIGNOFF, "signoff_sha256"), (CORPUS, "output_sha256"),
                        (PENDING, "pending_edges_sha256")):
        assert sha256(path.read_bytes()).hexdigest() == report[field]
    assert Counter(r["standard_code"] for r in rows if r["retrieval_tier"] == "quarantined") == BLOCKED
    assert {k: v["total"] for k, v in report["by_standard"].items()} == Counter(r["standard_code"] for r in rows)
    for old, r in zip(records(V42), rows, strict=True):
        assert old["id"] == r["id"]
        if r["standard_code"] in BLOCKED:
            assert r == old
            continue
        assert (r["review_status"], r["retrieval_tier"], r["verbatim_check_status"]) == (
            "approved", "approved_normative", "matched")
        assert domain_search.check_span(r["source_locator"], r.get("verbatim_text", r["raw_text"]), ROOT)


def test_pending_references_are_grounded_distinct_and_never_approved():
    assert PENDING.is_file()
    approved = {(e["from_clause_id"], e["to_id"]) for e in records(EDGES) if e["review_status"] == "approved"}
    with PENDING.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    pairs = {(e["from_clause_id"], e["to_id"]) for e in rows}
    assert rows and len(rows) == len(pairs) == len({e["edge_id"] for e in rows})
    assert len(approved) == 44 and not approved & pairs
    assert all(e["review_status"] == "pending_review" for e in rows)
    assert {e["from_standard_code"] for e in rows} == {
        "JTG/T 5310-2026", "JTG 5210-2018", "JTG 5142-2019", "JTG 5421-2018"}
    assert ("CLS_JTGT_5310_2026_0099_5_2_2", "CLS_JTG_5110_2023_0066_3_5_2") in pairs
    assert any(e["indicator"] == "PCI" and e["to_clause_number"] == "7.4.5" for e in rows)
    assert all(e["from_standard_code"] != e["to_standard_code"] and e["to_standard_code"] not in BLOCKED
               for e in rows)
    assert len(rows) == json.loads(AUDIT.read_bytes())["pending_edge_count"]


def test_builder_refuses_changed_source_before_publishing(tmp_path):
    from scripts.agent_v6.build_normative_corpus_v4_3 import build_normative_corpus
    for path in (V42, EDGES):
        mounted = tmp_path / path.relative_to(ROOT)
        mounted.parent.mkdir(parents=True)
        mounted.write_bytes(path.read_bytes())
    source = Path(records(V42)[0]["relative_path"])
    (tmp_path / source).parent.mkdir(parents=True)
    (tmp_path / source).write_text("changed source", encoding="utf-8")
    with pytest.raises(ValueError, match="source|anchor"):
        build_normative_corpus(tmp_path)
    assert not any((tmp_path / p.relative_to(ROOT)).exists() for p in (CORPUS, SIGNOFF, AUDIT, PENDING))


def test_rebuild_in_an_empty_tree_is_byte_identical_and_preserves_literal_references(tmp_path):
    from scripts.agent_v6.build_normative_corpus_v4_3 import build_normative_corpus
    for path in (V42, EDGES):
        mounted = tmp_path / path.relative_to(ROOT)
        mounted.parent.mkdir(parents=True)
        mounted.write_bytes(path.read_bytes())
    (tmp_path / "data/standard").symlink_to(ROOT / "data/standard", target_is_directory=True)
    build_normative_corpus(tmp_path)
    for path in (SIGNOFF, CORPUS, AUDIT, PENDING):
        assert (tmp_path / path.relative_to(ROOT)).read_bytes() == path.read_bytes()
    with PENDING.open(encoding="utf-8", newline="") as stream:
        review = list(csv.DictReader(stream))
    assert any(e["reference"] == "JTGH20一2007" and e["to_id"] == "STD_REF:JTG H20-2007" for e in review)


def test_legacy_prefix_and_session_binding_survive_serialized_flags():
    from pydantic import ValidationError
    from pavement_knowledge.agent_v6.context_manager import ContextManager

    flags = FeatureFlags()
    assert flags.model_dump().get("default_corpus_version") == "v4_1"
    assert flags.enable_pcst_subgraph is True
    assert flags.flags_sha256 == "bdd2971a7a8a77408f8c18c38cf29ab33e57ea73b968c84a6180bd2608cd0047"
    prefix = ContextManager().prefix_sha256
    assert prefix == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"
    opt_in = FeatureFlags.parse('{"default_corpus_version":"v4_3"}')
    assert flags.flags_sha256 != opt_in.flags_sha256 != flags.ablate("enable_pcst_subgraph").flags_sha256
    assert ContextManager(flags=opt_in).prefix_sha256 == prefix
    with pytest.raises(ValidationError):
        flags.enable_pcst_subgraph = False
    with pytest.raises(ValidationError):
        FeatureFlags(default_corpus_version="v4_4")
    with pytest.raises(ValueError):
        flags.ablate("default_corpus_version")


def test_v43_only_approved_matched_rows_and_explicit_lookup():
    index = KnowledgeIndex(flags=SPARSE, corpus_version="v4_3")
    corpus = index.standards
    assert index.inventory["approved"] == index.inventory["searchable"] == 3091
    assert index.inventory["rules"] == 37 and index.inventory["edges"] == 44
    assert Counter(corpus.quarantine.values()) == BLOCKED
    assert not corpus.by_id.keys() & corpus.quarantine.keys()
    assert not corpus.cards.keys() & corpus.quarantine.keys()
    for code, number in (("JTG 5210-2018", "式(7.4.5-2)"), ("JTG/T 5521-2019", "表4.2.3")):
        result = index.lookup_normative_clauses(f"{code} {number}", expand_neighbors=True)
        row, = result.rows
        assert row["standard_code"] == code and row["clause_number"] == number
        assert row["anchor_verified"] is row["verbatim_verified"] is True
        assert row["retrieval_tier"] == "approved_normative" and row["review_status"] == "approved"
        assert all(n["review_status"] == "approved" and n["verbatim_verified"] for n in row["neighbors"])
        assert not index.lookup_normative_clauses(row["clause_id"], as_of_year=2018).rows
    for code in BLOCKED:
        key = next(k for k, v in corpus.quarantine.items() if v == code)
        for query in (key, code, f"请核对 {code} 的规定"):
            blocked = index.lookup_normative_clauses(query)
            assert not blocked.rows and blocked.issues[0]["code"] == "standard_quarantined"
    assert KnowledgeIndex(flags=SPARSE).inventory["approved"] == 2468
    flags = SPARSE.model_copy(update={"default_corpus_version": "v4_3"})
    assert KnowledgeIndex(flags=flags).inventory == index.inventory
    with pytest.raises(ValueError):
        KnowledgeIndex(corpus_version="v4_3", include_verbatim_verified_pending=True)


def test_mounted_v43_does_not_trust_a_single_status_or_a_forged_edition(tmp_path):
    original = records(CORPUS)
    clean = original[0]
    invalid = [original[1] | {"verbatim_check_status": "mismatch"},
               original[2] | {"review_status": "pending_review"}, original[3] | {"retrieval_tier": PRIOR}]
    for code in BLOCKED:
        blocked = next(r for r in original if r["standard_code"] == code)
        invalid.append(blocked | dict(review_status="approved", retrieval_tier="approved_normative",
                                     verbatim_check_status="matched"))
    mounted = tmp_path / "mounted.jsonl"
    mounted.write_text("".join(json.dumps(r) + "\n" for r in [clean, *invalid]))
    index = KnowledgeIndex(flags=SPARSE, corpus_path=mounted, corpus_version="v4_3")
    assert set(index.standards.by_id) == {clean["id"]}
    assert index.lookup_normative_clauses(clean["id"]).rows
    assert all(not index.lookup_normative_clauses(r["id"]).rows for r in invalid)


def test_fully_quarantined_mount_remains_empty_and_queryable(tmp_path):
    blocked = [r for r in records(CORPUS) if r["standard_code"] in BLOCKED]
    mounted = tmp_path / "quarantined.jsonl"
    mounted.write_text("".join(json.dumps(r) + "\n" for r in blocked))
    index = KnowledgeIndex(flags=SPARSE, corpus_path=mounted, corpus_version="v4_3")
    assert index.inventory["searchable"] == 0 and not index.standards.cards
    assert not index.lookup_normative_clauses("PCI").rows
    assert index.lookup_normative_clauses(blocked[0]["id"]).issues[0]["code"] == "standard_quarantined"


@pytest.mark.parametrize("version", ["v4_1", "v4_2", "v4_3"])
def test_graph_separates_approved_edges_chapters_rules_and_entity_bridges(version):
    from pavement_knowledge.agent_v6.evidence_graph import EmbeddedKnowledgeGraph
    corpus = _standards(version, False)
    graph = EmbeddedKnowledgeGraph(corpus)
    assert not graph.nodes.keys() & corpus.quarantine.keys()
    assert graph.nodes[TABLE]["kind"] == "normative_clause"
    assert EARLY in graph.neighbors(TABLE, "CONFLICTS_WITH")
    for name in ("parent", "prev", "next"):
        assert corpus.by_id[TABLE][name + "_clause_id"] in graph.neighbors(TABLE, name.upper())
    rule = "RULE_JTGT5142_2021_MICRO_EXP_COND"
    assert rule in graph.neighbors(TABLE, "SUPPORTS_RULE")
    assert "TRT_MICRO_SURFACING" in graph.neighbors(rule)
    assert "普通微表" in graph.nodes["TRT_MICRO_SURFACING"]["aliases"]
    assert {"PCI", "RQI", "RDI"} <= set(graph.neighbors(TABLE))
    assert {k for k, v in graph.nodes.items() if v["kind"] == "rule"} == {
        r["rule_id"] for group in corpus.rules.values() for r in group}
    for tag in ("alligator_crack", "longitudinal_crack", "transverse_crack", "block_crack", "pothole",
                "raveling", "bridge", "tunnel", "subgrade", "freeze_thaw", "high_rainfall", "soft_subgrade",
                "PCI", "PQI", "RQI", "RDI", "SRI", "PBI", "PWI", "PSSI"):
        assert tag in graph.nodes
        assert any(e["to_id"] == tag for e in graph.edges)
    approved = {e["edge_id"] for e in records(EDGES)}
    assert {e["edge_id"] for e in graph.approved_edges} <= approved
    if version == "v4_3":
        assert len(graph.approved_edges) == len(approved) == 44


def test_query_citations_are_private_and_cannot_authorize_traversal():
    from pavement_knowledge.agent_v6.evidence_graph import EmbeddedKnowledgeGraph, pack_normative_subgraph
    corpus = _standards("v4_3", False)
    public_digest = corpus.corpus.digest
    graph = EmbeddedKnowledgeGraph(corpus, project_docs=[dict(doc_id="report42", clause_ids=[TABLE], text="内部备注")],
                                   local_cases=[dict(case_id="case42", treatment_id="TRT_MICRO_SURFACING",
                                                     clause_id=EARLY, pre_structure_category="bridge")])
    assert TABLE in graph.neighbors("doc:report42", "CITES")
    assert {EARLY, "bridge", "TRT_MICRO_SURFACING"} <= set(graph.neighbors("case:case42"))
    assert not pack_normative_subgraph(["doc:report42", "case:case42"], graph)["nodes"]
    assert "内部备注" not in str(graph.nodes["doc:report42"])
    shared = EmbeddedKnowledgeGraph(corpus)
    assert not {"doc:report42", "case:case42"} & shared.nodes.keys()
    assert corpus.corpus.digest == public_digest and not any("report42" in s for s in corpus.corpus.texts)


def test_local_document_mentions_resolve_only_public_ids_and_never_cache_the_prose():
    from pavement_knowledge.agent_v6.evidence_graph import EmbeddedKnowledgeGraph
    from pavement_knowledge.agent_v6.guardrails import untrusted_source
    corpus = _standards("v4_3", False)
    blocked = next(iter(corpus.quarantine))
    text = untrusted_source(f"本地备忘 {CHAIN}、{blocked}、PCI 和桥面微表处", "internal", "project_document")
    graph = EmbeddedKnowledgeGraph(corpus, project_docs=[dict(doc_id="internal", text=text)])
    assert graph.neighbors("doc:internal", "CITES") == (CHAIN,)
    assert {"PCI", "bridge", "TRT_MICRO_SURFACING"} <= set(graph.neighbors("doc:internal", "MENTIONS"))
    assert "本地备忘" not in str(graph._citations) and not any("本地备忘" in t for t in corpus.corpus.texts)


def test_pcst_real_two_hop_tree_charges_complete_cards_and_obeys_budget():
    from pavement_knowledge.agent_v6.evidence_graph import pack_normative_subgraph
    corpus = _standards("v4_3", False)
    expected = [CHAIN, "CLS_JTGT_5310_2026_0185_A_0_1", "CLS_JTG_5110_2023_0066_3_5_2"]
    budget = sum(len(corpus.cards[k]["text"]) for k in expected)
    for limit, size, count in ((1, budget, 2), (2, budget - 1, 2), (2, budget, 3)):
        packed = pack_normative_subgraph([CHAIN, CHAIN], corpus, max_hops=limit, char_budget=size)
        nodes, edges = packed["nodes"], packed["edges"]
        assert [n["clause_id"] for n in nodes] == expected[:count]
        assert [n["role"] for n in nodes] == ["seed"] + ["expanded_edge"] * (count - 1)
        assert packed["used_chars"] == sum(len(corpus.cards[k]["text"]) for k in expected[:count]) <= size
        assert packed["objective"] > 0 and packed["packed_by"] == "pcst" and packed["hop_limit"] == limit
        assert len(edges) == count - 1
        assert [e["edge_id"] for e in edges] == [n["via_edge"] for n in nodes[1:]]
        assert [(e["from_id"], e["to_id"]) for e in edges] == list(zip(expected, expected[1:count]))
    for tiny in (0, 1):
        packed = pack_normative_subgraph([CHAIN], corpus, char_budget=tiny)
        seed, = packed["nodes"]
        assert seed["clause_id"] == CHAIN and seed["role"] == "seed" and seed["metadata_only"]
        assert packed["used_chars"] == 0 and not packed["edges"]
    for kwargs in ({"max_hops": 3}, {"max_hops": 0}, {"char_budget": -1}):
        with pytest.raises(ValueError):
            pack_normative_subgraph([CHAIN], corpus, **kwargs)


def test_pcst_cutoff_quarantine_and_reverified_intermediate_anchors():
    from copy import copy
    from pavement_knowledge.agent_v6.evidence_graph import pack_normative_subgraph
    corpus = copy(_standards("v4_3", False))
    bad = next(iter(corpus.quarantine))
    assert not pack_normative_subgraph([CHAIN, TABLE, bad], corpus, as_of_year=2020)["nodes"]
    past = pack_normative_subgraph([EARLY], corpus, as_of_year=2020)
    assert past["edges"] and all(n["effective_year"] <= 2020 for n in past["nodes"])
    assert TABLE not in {n["clause_id"] for n in past["nodes"]}
    assert TABLE in {n["clause_id"] for n in pack_normative_subgraph([EARLY], corpus, as_of_year=2021)["nodes"]}
    corpus.edges = dict(corpus.edges)
    original, = corpus.edges[CHAIN]
    corpus.edges[CHAIN] = [original, dict(original, to_id=bad), dict(original, to_id=TABLE, review_status="pending_review")]
    middle = original["to_id"]
    corpus.cards = corpus.cards | {middle: dict(corpus.cards[middle], text="wrong quote")}
    packed = pack_normative_subgraph([CHAIN], corpus)
    assert [n["clause_id"] for n in packed["nodes"]] == [CHAIN] and packed["edges"] == []
    opted_in = _standards("v4_2", True)
    assert not pack_normative_subgraph(["CLS_JTGT_5521_2019_4_2_3"], opted_in)["nodes"]


def test_online_pcst_expands_only_selected_verified_links_and_can_be_disabled():
    result = KnowledgeIndex(flags=SPARSE, corpus_version="v4_3").lookup_normative_clauses(CHAIN, top_k=1)
    assert "evidence_subgraph" in result.metrics
    summary = result.metrics["evidence_subgraph"]
    assert summary["node_count"] == result.metrics["verified_anchors"] == len(result.rows) == 3
    assert summary["edge_count"] == summary["expanded_count"] == 2
    assert summary["used_chars"] <= 3200 and summary["packed_by"] == "pcst"
    assert 0 < len(summary["edges"]) <= 3
    assert all(r["subgraph_role"] == "expanded_edge" and r["via_edge"] and r["anchor_verified"]
               for r in result.rows[1:])
    for flags, expand in ((SPARSE.ablate("enable_pcst_subgraph"), True), (SPARSE, False)):
        index = KnowledgeIndex(flags=flags, corpus_version="v4_3")
        single = index.lookup_normative_clauses(CHAIN, expand_edges=expand)
        assert len(single.rows) == 1 and "evidence_subgraph" not in single.metrics
    legacy = KnowledgeIndex(flags=SPARSE).lookup_normative_clauses(TABLE)
    assert len(legacy.rows) == 1 and legacy.metrics["evidence_subgraph"]["expanded_count"] > 0


def test_bounded_normative_receipt_retains_graph_counts_in_2500_utf8_bytes():
    from pavement_knowledge.agent_v6.context_manager import bounded_receipt
    from pavement_knowledge.agent_v6.schemas import ToolReceipt

    result = KnowledgeIndex(flags=SPARSE, corpus_version="v4_3").lookup_normative_clauses(CHAIN, top_k=1)
    receipt = ToolReceipt(ok=True, status="complete", artifact_id="art_1111111111111111",
                          tool_name="lookup_normative_clauses", artifact_kind="normative_refs", summary="规范检索结果",
                          preview=result.rows, metrics=result.metrics)
    page = bounded_receipt(receipt, total=len(result.rows))
    assert len(page.model_dump_json().encode()) <= 2500
    assert page.metrics["evidence_subgraph"]["expanded_count"] == 2
    assert page.preview[0]["anchor_verified"] and page.preview[0]["clause_id"] == CHAIN
    assert receipt.pagination is None and len(receipt.preview) == 3
