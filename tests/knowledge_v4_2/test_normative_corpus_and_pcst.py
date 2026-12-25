"""Local-only version, source and paired-evidence checks. No model is loaded."""
from collections import Counter
import csv
from itertools import combinations, groupby, product
import json
import os

import numpy as np
import pytest

from pavement_knowledge.agent_v6.context_manager import ContextManager
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from pavement_knowledge.agent_v6.knowledge_index import KnowledgeIndex, _standards
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.io import read_jsonl
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import check_span
from pavement_knowledge.knowledge_v4_2 import CONFIG, ROOT
from pavement_knowledge.knowledge_v4_2.normative_corpus import (
    ASSESS, BASIS, LEGACY, RECYCLE, V3, audit_corpus, build_normative_corpus,
)
from pavement_knowledge.knowledge_v4_2.pcst_ablation import (
    METHODS, STEM, _exact_p, write_results,
)


SPARSE = FeatureFlags(enable_dense_retrieval=False, enable_reranker=False)
QUERIES = json.loads(CONFIG.with_name("corpus_completeness_queries.json").read_text())


def test_verbatim_corpus_rebuild_and_joins(corpus_path, corpus_audit):
    audit = corpus_audit
    assert sha256(corpus_path) == audit["sha256"]
    assert (audit["total"], audit["approved"], audit["verbatim_matched"]) == (3298, 2816, 3091)
    assert audit["by_status"] == {"approved": 2816, "pending_review": 340, "conflict": 142}
    assert audit["by_retrieval_tier"] == dict(approved_normative=2816,
        verbatim_verified_pending_human_signoff=275, quarantined=207)
    assert (audit["rules"], audit["edges"], audit["anchors"], audit["mismatches"]) == (37, 44, 16, 0)
    assert len(audit["anchor_clause_ids"]) == 16 and all(audit["anchor_clause_ids"].values())
    frozen = {c["id"]: (c["raw_text"], c["review_status"]) for c in read_jsonl(ROOT / V3)}
    assert len(frozen) == 3128
    rows = read_jsonl(corpus_path)
    assert {r["id"]: (r["raw_text"], r["review_status"]) for r in rows if r["id"] in frozen} == frozen
    assert Counter(r["retrieval_tier"] for r in rows) == audit["by_retrieval_tier"]
    pending = [r for r in rows if r["standard_code"] in {ASSESS, RECYCLE}]
    assert Counter(r["standard_code"] for r in pending) == {ASSESS: 256, RECYCLE: 19}
    for row in pending:
        assert row["review_status"] == "pending_review" and row["verification_basis"] == BASIS
        assert row["retrieval_tier"] == "verbatim_verified_pending_human_signoff"
        assert row["verbatim_check_status"] == "matched"
        assert check_span(row["source_locator"], row["raw_text"])
    assert sum(r["clause_type"] == "table" for r in pending if r["standard_code"] == RECYCLE) == 10
    assert sum(r["standard_code"] == "JTG 5220-2020" for r in rows) == 908
    cost = [r for r in rows if r["standard_code"] == "GD-APPENDIX-A-COST"]
    assert Counter(r["review_status"] for r in cost) == {"pending_review": 9, "conflict": 1}
    assert all(r["retrieval_tier"] == "quarantined" and r["quarantine_source"] == str(LEGACY) for r in cost)
    assert {r["id"] for r in cost} == {r["id"] for r in read_jsonl(ROOT / LEGACY)
                                        if r["standard_code"] == "GD-APPENDIX-A-COST"}


def test_corruption_and_unreviewed_promotion_are_rejected(corpus_path):
    rows = read_jsonl(corpus_path)
    target = next(r for r in rows if r["standard_code"] == ASSESS)
    for update in (dict(raw_text=target["raw_text"] + " "), dict(review_status="approved"),
                   dict(retrieval_tier="approved_normative")):
        with pytest.raises(ValueError, match=target["id"]):
            audit_corpus([target | update])


def test_reject_controlled_paths_and_aliases_before_writing_either_destination(tmp_path):
    for name in ("data/raw", "data/standard", "data/processed", "data/operational_inputs", "databases",
                 "ontology", "configs/thesis_evaluation_v3", "results/research/thesis_evaluation_v3/blind_pack"):
        blocked = tmp_path / name
        blocked.mkdir(parents=True)
        direct = blocked / "new.json"
        alias = tmp_path / (name.replace("/", "-") + ".link")
        alias.symlink_to(blocked, target_is_directory=True)
        for dest in (direct, alias / direct.name):
            other = tmp_path / "safe" / "other.json"
            for first, second in ((dest, other), (other, dest)):
                with pytest.raises(ValueError, match="frozen corpus destination"):
                    build_normative_corpus(root=tmp_path, corpus_path=first, audit_path=second)
                assert not other.parent.exists() and not direct.exists()
    original = tmp_path / "data/standard/source.md"
    original.write_text("source")
    linked = tmp_path / "linked"
    os.link(original, linked)
    with pytest.raises(ValueError, match="frozen corpus destination"):
        build_normative_corpus(root=tmp_path, corpus_path=linked)
    assert original.read_text() == "source"


def test_default_inventory_prefix_and_opt_in_queries(corpus_path):
    default = KnowledgeIndex(flags=SPARSE)
    old = KnowledgeIndex(flags=SPARSE, corpus_version="v4_1")
    new = KnowledgeIndex(flags=SPARSE, corpus_version="v4_2", corpus_path=corpus_path,
                         include_verbatim_verified_pending=True)
    assert default.inventory == old.inventory == dict(approved=2468, conflict=142, pending_review=65, rules=37, edges=44)
    assert len(_standards().corpus.texts) == 2468
    assert ContextManager().prefix_sha256 == "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"
    assert new.inventory["approved"] == 2816 and len(new.standards.rows) == 3091
    assert new.inventory["rules"] == 37 and new.inventory["edges"] == 44
    assert len(QUERIES["queries"]) == 24 and len(QUERIES["quarantine_probes"]) == 4
    assert len({q["query_id"] for group in QUERIES.values() for q in group}) == 28
    for query in QUERIES["queries"]:
        key, = query["expected_clause_ids"]
        card = new.standards._anchor(key)
        assert (card["standard"], card["clause_number"], card["source_locator"]) == (
            query["standard_code"], query["expected_clause_number"], query["source_locator"])
        if query["standard_code"] == "JTG 5220-2020":
            assert not any(r["standard_code"] == card["standard"] and r["clause_number"] == card["clause_number"]
                           for r in _standards().rows)
    for q in ("JTG 5210-2018 7.4.8", "JTG/T 5521-2019 表4.2.3"):
        assert new.lookup_normative_clauses(q).rows and not old.lookup_normative_clauses(q).rows
    key = QUERIES["queries"][0]["expected_clause_ids"][0]
    assert new.lookup_normative_clauses("核对 " + key).rows[0]["clause_id"] == key
    result = new.lookup_normative_clauses("CLS_JTGT_5142_01_2021_0075_5_1_5", expand_edges=True)
    assert {"CLS_JTGT_5521_2019_4_2_3", "CLS_JTGT_5521_2019_4_2_3_TABLE"} <= {
        e["to_id"] for e in result.rows[0]["related_edges"]}
    with pytest.raises(ValueError, match="version"):
        KnowledgeIndex(corpus_version="unknown")


def test_quarantine_cannot_escape_by_id_or_flat_lookup(corpus_path):
    for contextual in (True, False):
        flags = SPARSE.model_copy(update={"enable_contextual_normative": contextual})
        index = KnowledgeIndex(flags=flags, corpus_version="v4_2", corpus_path=corpus_path,
                               include_verbatim_verified_pending=True)
        quarantined = index.standards.quarantine
        assert not quarantined.keys() & index.standards.by_id.keys()
        for text in [q["query"] for q in QUERIES["quarantine_probes"]] + [
                "GD-ADMIN-MEASURES", "请查 GD-APPENDIX-A-COST 微表处的费用", *(
            next(k for k, v in quarantined.items() if v == std) for std in set(quarantined.values()))]:
            result = index.lookup_normative_clauses(text, expand_neighbors=True)
            assert not result.rows and result.issues[0]["code"] == "standard_quarantined"
        assert index.lookup_normative_clauses("JTG/T 5521-2019 表5.8.2").rows


def test_explicit_legacy_path_uses_only_its_own_cards(tmp_path):
    source = read_jsonl(ROOT / LEGACY)
    subset = [source[0], next(r for r in source if r["id"] == "CLS_JTG_5142_2019_0275_8_6_8")]
    mounted = tmp_path / "legacy.jsonl"
    mounted.write_text("".join(json.dumps(r) + "\n" for r in subset))
    index = KnowledgeIndex(flags=SPARSE, corpus_path=mounted)
    assert index.inventory["approved"] == 2
    for row in subset:
        result, = index.lookup_normative_clauses(row["id"]).rows
        assert result["anchor_verified"] and result["clause_id"] == row["id"]
    assert not index.lookup_normative_clauses("JTG 5142-2019 12.1.4").rows


def test_dense_cache_binds_version_and_exact_file_bytes(tmp_path, monkeypatch, corpus_path):
    class LocalStub:
        fingerprint = "test-only"

        def encode(self, texts):
            return np.ones((len(texts), 2), dtype=np.float32)

    monkeypatch.setenv("PK_V6_EMBED_CACHE_DIR", str(tmp_path))
    opts = dict(dense_provider=LocalStub(), flags=FeatureFlags(enable_reranker=False))
    for version, pending in (("v4_1", False), ("v4_2", False), ("v4_2", True)):
        index = KnowledgeIndex(corpus_version=version, corpus_path=corpus_path if version == "v4_2" else None,
                               include_verbatim_verified_pending=pending, **opts)
        result = index.lookup_normative_clauses("JTG 5142-2019 12.1.4")
        assert result.rows and not result.issues and "dense" in result.rows[0]["retrieval_channels"]
    assert sorted(len(np.load(p)) for p in tmp_path.glob("*.npy")) == [2468, 2816, 3091]
    # Identical rendered text but distinct raw JSONL bytes must also invalidate the cache.
    path = tmp_path / "mounted.jsonl"
    clause = next(r for r in read_jsonl(corpus_path) if r["retrieval_tier"] == "approved_normative")
    for indent in ("", " "):
        path.write_text(indent + json.dumps(clause, ensure_ascii=False) + "\n")
        index = KnowledgeIndex(corpus_path=path, corpus_version="v4_2", **opts)
        assert index.standards.corpus_sha256 == sha256(path)
        assert index.lookup_normative_clauses(clause["id"]).rows
    assert len(list(tmp_path.glob("*.npy"))) == 5
    # The tier flag is part of the key even if this one-card corpus has no pending rows.
    expanded = KnowledgeIndex(corpus_path=path, corpus_version="v4_2", include_verbatim_verified_pending=True, **opts)
    assert expanded.standards.corpus.texts == index.standards.corpus.texts
    assert expanded.lookup_normative_clauses(clause["id"]).rows
    assert len(list(tmp_path.glob("*.npy"))) == 6


def test_pcst_paired_packing_replay_and_whole_question_inference(tmp_path):
    report = write_results(tmp_path)
    assert report == json.loads((tmp_path / f"{STEM}.json").read_text())
    assert report["csv_sha256"] == sha256(tmp_path / f"{STEM}.csv")
    assert (report["char_budget"], report["permutations"], report["bootstraps"], report["seed"]) == (6000, 10000, 2000, 42)
    with (tmp_path / f"{STEM}.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 4*(96+19)
    for _, group in groupby(rows, key=lambda r: (r["split"], r["query_id"])):
        direct, greedy, free, protected = arm = list(group)
        assert tuple(r["method"] for r in arm) == METHODS
        assert len({r["candidate_pool_sha256"] for r in [greedy, free, protected]}) == 1
        assert all(0 < int(r["used_chars"]) <= 6000 for r in arm)
        assert all(int(r["case_chars"]) <= .25 * int(r["used_chars"]) for r in (free, protected))
        assert set(json.loads(direct["delivered_required"])) <= set(json.loads(protected["delivered_required"]))
    for split, n, total, counts in (("regression", 96, 240, (174, 164, 180, 178)),
                                    ("knowledge_v4_unexposed", 19, 61, (33, 47, 50, 56))):
        result = report["splits"][split]
        assert (result["questions"], result["required_count"]) == (n, total)
        assert tuple(result["methods"][m]["hits"] for m in METHODS) == counts
        assert {(c["reference"], c["method"]) for c in result["contrasts"]} == set(combinations(METHODS, 2))
        for c in result["contrasts"]:
            assert 0 < c["exact_p_value"] <= 1 and 0 < c["paired_p_value"] <= 1
            assert len(c["delta_recall_ci95"]) == len(c["delta_hits_ci95"]) == 2
    d = [3, -1, 2, 0]
    sums = [sum(a*b for a, b in zip(d, signs)) for signs in product((-1, 1), repeat=len(d))]
    assert _exact_p(d) == sum(abs(s) >= abs(sum(d)) for s in sums)/len(sums)
