"""Local corpus for retrieval tests, independent of any ignored release artifacts."""
import json

import pytest

from pavement_knowledge.knowledge_v4_2.normative_corpus import build_normative_corpus


@pytest.fixture(scope="session")
def corpus_path(tmp_path_factory):
    folder = tmp_path_factory.mktemp("normative_v4_2")
    path, receipt = folder / "corpus.jsonl", folder / "audit.json"
    audit = build_normative_corpus(corpus_path=path, audit_path=receipt)
    assert audit == json.loads(receipt.read_text(encoding="utf-8"))
    return path


@pytest.fixture(scope="session")
def corpus_audit(corpus_path):
    return json.loads(corpus_path.with_name("audit.json").read_text(encoding="utf-8"))
