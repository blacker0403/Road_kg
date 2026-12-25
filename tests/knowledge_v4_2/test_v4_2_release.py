"""Knowledge v4.2 mainline manifest is additive over V6.3.1 and keeps all prior seals intact."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
BASE = "configs/thesis_evaluation_v3/mainline_sha256.json"
V6_3_1 = "configs/thesis_evaluation_v3/mainline_agent_v6_3_1_sha256.json"
V6_3_1_SHA256 = "5ade83ad8103bcc2a9e312aefaf86db7e7214281cc4237db39e0e217ff97894e"
K42_LOCK = "configs/thesis_evaluation_v3/mainline_knowledge_v4_2_sha256.json"
K42_ROOTS = (
    "configs/knowledge_v4_2/",
    "scripts/knowledge_v4_2/",
    "src/pavement_knowledge/knowledge_v4_2/",
    "tests/knowledge_v4_2/",
)
ALLOWED_AGENT_V6_CHANGES = {
    "src/pavement_knowledge/agent_v6/knowledge_index.py",
    "src/pavement_knowledge/agent_v6/transport.py",
    "src/pavement_knowledge/agent_v6/verifiers.py",
}


def test_v4_2_manifest_pins_v6_3_1_and_registers_only_scoped_changes():
    base = json.loads((ROOT / BASE).read_text(encoding="utf-8"))
    prev = json.loads((ROOT / V6_3_1).read_text(encoding="utf-8"))
    current = json.loads((ROOT / K42_LOCK).read_text(encoding="utf-8"))

    assert manifests.sha256(ROOT / V6_3_1) == V6_3_1_SHA256 == current["active"][V6_3_1]
    assert {k: v for k, v in prev.items() if k != "active"} == {
        k: v for k, v in current.items() if k != "active"
    }
    for name, digest in base["active"].items():
        if name not in ALLOWED_AGENT_V6_CHANGES:
            assert current["active"][name] == digest
    for name, digest in prev["active"].items():
        if name not in ALLOWED_AGENT_V6_CHANGES:
            assert current["active"][name] == digest

    added = current["active"].keys() - prev["active"].keys() - {V6_3_1}
    changed = {
        name for name in current["active"].keys() & prev["active"].keys()
        if current["active"][name] != prev["active"][name]
    }
    assert all(name.startswith(K42_ROOTS) for name in added)
    assert changed == ALLOWED_AGENT_V6_CHANGES
    assert {
        "configs/knowledge_v4_2/normative_extensions_v4_2.yaml",
        "configs/knowledge_v4_2/corpus_completeness_queries.json",
        "src/pavement_knowledge/knowledge_v4_2/normative_corpus.py",
        "src/pavement_knowledge/knowledge_v4_2/mechanism_screening.py",
        "src/pavement_knowledge/knowledge_v4_2/empirical_voi.py",
        "src/pavement_knowledge/knowledge_v4_2/blind_review_v4_2.py",
        "src/pavement_knowledge/knowledge_v4_2/corpus_retrieval_eval.py",
        "scripts/knowledge_v4_2/run_knowledge_v4_2.py",
        "tests/knowledge_v4_2/test_v4_2_release.py",
    } <= added
    if manifests.LOCK == K42_LOCK:
        active = manifests.mainline_lock(ROOT)
        assert active == current
        for name in added | changed:
            assert current["active"][name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize(
    "name",
    [
        V6_3_1,
        "configs/knowledge_v4_2/normative_extensions_v4_2.yaml",
        "src/pavement_knowledge/knowledge_v4_2/normative_corpus.py",
        "src/pavement_knowledge/knowledge_v4_2/mechanism_screening.py",
        "src/pavement_knowledge/knowledge_v4_2/empirical_voi.py",
        "src/pavement_knowledge/knowledge_v4_2/blind_review_v4_2.py",
        "src/pavement_knowledge/knowledge_v4_2/corpus_retrieval_eval.py",
        "scripts/knowledge_v4_2/run_knowledge_v4_2.py",
        "src/pavement_knowledge/agent_v6/knowledge_index.py",
        "src/pavement_knowledge/agent_v6/transport.py",
        "src/pavement_knowledge/agent_v6/verifiers.py",
    ],
)
def test_v4_2_manifest_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
