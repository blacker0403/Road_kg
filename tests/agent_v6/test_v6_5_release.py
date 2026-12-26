"""Agent V6.5 chains strictly over agent_benchmark v3 with scoped V6/workbench changes and v4.3 knowledge artifacts."""

import json
from pathlib import Path

import pytest

from pavement_knowledge.core import manifests

ROOT = Path(__file__).resolve().parents[2]
PARENT_LOCK = "configs/thesis_evaluation_v3/mainline_agent_benchmark_v3_sha256.json"
PARENT_SHA256 = "2bc0911692d13e0486c325c1aa9bcef8ebba174b71630ba4ed3c8cc009cdb8b1"
V6_5_LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_5_sha256.json"
V6_WORKBENCH_ROOTS = (
    "src/pavement_knowledge/agent_v6/",
    "configs/agent_v6/",
    "scripts/agent_v6/",
    "tests/agent_v6/",
    "app/agent_v6/",
)
RELEASE_ADDITIONS = {
    "scripts/agent_v6/build_normative_corpus_v4_3.py",
    "src/pavement_knowledge/agent_v6/document_pipeline.py",
    "src/pavement_knowledge/agent_v6/evidence_graph.py",
    "src/pavement_knowledge/agent_v6/unified_knowledge_store.py",
    "src/pavement_knowledge/agent_v6/unified_project.py",
    "src/pavement_knowledge/agent_v6/vision_summarizer.py",
    "tests/agent_v6/test_case_timing_and_identity.py",
    "tests/agent_v6/test_context_manager.py",
    "tests/agent_v6/test_document_pipeline_and_vision.py",
    "tests/agent_v6/test_normative_v4_3_and_pcst.py",
    "tests/agent_v6/test_overlay_model_safety.py",
    "tests/agent_v6/test_project_document_readonly.py",
    "tests/agent_v6/test_unified_5310_tables.py",
    "tests/agent_v6/test_unified_project_and_workbench.py",
    "tests/agent_v6/test_v6_5_release.py",
}
ALLOWED_CHANGED = {
    "app/agent_v6/app.js",
    "app/agent_v6/artifact_views.js",
    "app/agent_v6/index.html",
    "app/agent_v6/project_dialogs.js",
    "app/agent_v6/styles.css",
    "src/pavement_knowledge/agent_v6/case_prototypes.py",
    "src/pavement_knowledge/agent_v6/context_manager.py",
    "src/pavement_knowledge/agent_v6/domain_adapter.py",
    "src/pavement_knowledge/agent_v6/feature_flags.py",
    "src/pavement_knowledge/agent_v6/knowledge_index.py",
    "src/pavement_knowledge/agent_v6/loop.py",
    "src/pavement_knowledge/agent_v6/schemas.py",
    "src/pavement_knowledge/agent_v6/server_v6.py",
    "src/pavement_knowledge/agent_v6/subagents.py",
    "src/pavement_knowledge/agent_v6/supplemental_tables.py",
    "src/pavement_knowledge/agent_v6/tools.py",
    "src/pavement_knowledge/agent_v6/transport.py",
    "tests/agent_v6/test_five_year_planning_integration.py",
    "tests/agent_v6/test_server_v6.py",
}
V4_3_ARTIFACTS = {
    "ontology/normative_signoff_v4_3.jsonl": "1a68e31e054c8842c2e101d96ee73feb48689ac95144da1b6a13aa6035b5b98b",
    "data/knowledge_v4_3/normative_corpus_v4_3.jsonl": "bf92d3f987fcb113a0d0578e13ff2a10f9362a686366ccf34ad6ae821396f3b6",
    "results/research/knowledge_v4_3/normative_v4_3_audit.json": "38c0c8bfe00230ede1a9e974e02648bf2044b199cc14e0003d1d8d0f48793405",
    "results/research/knowledge_v4_3/pending_clause_edges_v4_3.csv": "8c9f93c8b63ff3f5a3bf65e373d52be25d51689d609c6ebc8ef840b6c589463c",
}


def test_v6_5_chains_cleanly_over_agent_benchmark_v3():
    previous = json.loads((ROOT / PARENT_LOCK).read_text(encoding="utf-8"))
    current = json.loads((ROOT / V6_5_LOCK).read_text(encoding="utf-8"))
    before, after = previous["active"], current["active"]

    assert len(before) == 792
    assert manifests.sha256(ROOT / PARENT_LOCK) == PARENT_SHA256 == after[PARENT_LOCK]
    assert {k: v for k, v in current.items() if k not in ("active", "artifacts")} == {
        k: v for k, v in previous.items() if k not in ("active", "artifacts")
    }
    assert not {V6_5_LOCK, "src/pavement_knowledge/core/manifests.py"} & after.keys()
    assert before.keys() <= after.keys()

    added = after.keys() - before.keys()
    changed = {name for name, digest in before.items() if after[name] != digest}
    assert added == RELEASE_ADDITIONS | {PARENT_LOCK}
    assert changed == ALLOWED_CHANGED
    assert all(name.startswith(V6_WORKBENCH_ROOTS) for name in RELEASE_ADDITIONS | changed)

    # All prior artifacts remain byte-for-byte identical; only the 4 v4.3 artifacts are added.
    prev_artifacts = previous["artifacts"]
    cur_artifacts = current["artifacts"]
    assert prev_artifacts.items() <= cur_artifacts.items()
    assert cur_artifacts.keys() - prev_artifacts.keys() == V4_3_ARTIFACTS.keys()
    for name, expected in V4_3_ARTIFACTS.items():
        assert cur_artifacts[name] == expected == manifests.sha256(ROOT / name)

    if manifests.LOCK == V6_5_LOCK:
        assert manifests.mainline_lock(ROOT) == current
        for name in RELEASE_ADDITIONS | ALLOWED_CHANGED:
            assert after[name] == manifests.sha256(ROOT / name)


@pytest.mark.parametrize("name", [PARENT_LOCK, *sorted(RELEASE_ADDITIONS), *sorted(V4_3_ARTIFACTS)])
def test_v6_5_rejects_single_asset_drift(monkeypatch, name):
    original = manifests.sha256
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == ROOT / name else original(path))
    with pytest.raises(RuntimeError, match=Path(name).name):
        manifests.verify_mainline(ROOT)
