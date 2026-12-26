"""Project document queries must leave the material tree and derived index untouched."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import numpy as np
import pytest

from pavement_knowledge.agent_v6 import document_pipeline as pipeline, knowledge_index as knowledge
from pavement_knowledge.agent_v6.feature_flags import FeatureFlags
from test_knowledge_index import material, sparse


def snapshot(root):
    result = {}
    for path in [root, *root.rglob("*")]:
        st = path.stat()
        result[path.relative_to(root)] = (
            st.st_ino, st.st_mode, st.st_mtime_ns, st.st_ctime_ns,
            sha256(path.read_bytes()).hexdigest() if path.is_file() else None)
    return result


class Dense:
    fingerprint = "test-readonly"

    def __init__(self):
        self.calls = []

    def encode(self, texts):
        self.calls.extend(texts)
        return np.asarray([[1., float("车辙" in t)] for t in texts], dtype=np.float32)


@pytest.mark.parametrize("state", ["missing", "stale", "live", "wal"])
def test_search_never_publishes_or_repairs_index(tmp_path, monkeypatch, state):
    folder = material(tmp_path, "现场记录")
    model = Dense()
    path = tmp_path / "materials_index/vec_store.sqlite3"
    monkeypatch.setenv("PK_V6_EMBED_CACHE_DIR", str(tmp_path / "cache"))
    if state != "missing":
        pipeline.sync_project_document_index(tmp_path, model)
        if state == "wal":
            with closing(sqlite3.connect(path)) as db:
                assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        if state == "stale":
            (folder / "chunks_v2.json").write_text(json.dumps([dict(text="更新车辙观测")]))
        path.chmod(0o640)
        path.parent.chmod(0o750)
    model.calls.clear()
    before = snapshot(tmp_path)
    monkeypatch.setattr(pipeline, "_sync", lambda *a: pytest.fail("read attempted to publish"))
    connect = sqlite3.connect
    opened = []

    def read_only(database, *args, **kwargs):
        if database != ":memory:":
            assert kwargs["uri"] and str(database).startswith(path.as_uri() + "?mode=ro")
            opened.append(database)
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", read_only)
    ranks = pipeline.search_index(tmp_path, "车辙", [(folder.name, 0)], model)
    index = knowledge.KnowledgeIndex(flags=FeatureFlags(enable_reranker=False), dense_provider=model)
    row, = index.search_project_documents(tmp_path, "车辙", as_of_year=2024).rows
    assert row["doc_id"] == folder.name and "车辙" in row["text"]
    if state in ("live", "wal"):
        assert ranks == {"fts5": [0], "dense": [0]}
        assert model.calls == ["车辙", "车辙"] and len(opened) == 2
    else:
        assert ranks is None and ("更新" in row["text"]) == (state == "stale")
        assert "fts5" in row["retrieval_channels"]
    assert snapshot(tmp_path) == before


def test_stale_scope_or_withdrawal_invalidates_existing_snapshot(tmp_path):
    doc = material(tmp_path, "案件")
    pipeline.sync_project_document_index(tmp_path)
    item = doc / "item.json"
    item.write_text(json.dumps(json.loads(item.read_text()) | {"route_id": "G2"}))
    assert pipeline.search_index(tmp_path, "车辙", [(doc.name, 0)]) is None
    assert not sparse().search_project_documents(tmp_path, "车辙", route="G1").rows
    pipeline.sync_project_document_index(tmp_path)
    (doc / "withdrawn").touch()
    assert pipeline.search_index(tmp_path, "车辙", [(doc.name, 0)]) is None
    assert not sparse().search_project_documents(tmp_path, "车辙").rows


@pytest.mark.parametrize("excluded", [dict(available=2026), dict(route="G2"), dict(region="西区"),
                                     dict(segment_id="B02"), dict(available=None)])
def test_fts_document_frequencies_use_only_eligible_chunks(tmp_path, excluded):
    # In scope, alpha is rare. Counting the extra documents makes beta rarer and reverses the top hit.
    local = material(tmp_path, "当前", region="东区", segment_id="A01")
    parts = ["alpha", "beta", "beta", "gamma"]
    (local / "text.json").write_text(json.dumps([dict(text=t, locator=f"第 {i} 页") for i, t in enumerate(parts, 1)]))
    eligible = [(local.name, i) for i in range(len(parts))]

    def search():
        rows = sparse().search_project_documents(tmp_path, "alpha beta", as_of_year=2024, route="G1",
                                                  region="东区", segment_id="A01").rows
        return [(r["locator"], r["retrieval_channels"]) for r in rows]

    pipeline.sync_project_document_index(tmp_path)
    baseline = pipeline.search_index(tmp_path, "alpha beta", eligible)
    assert baseline == {"fts5": [0, 1, 2]}
    before = search()
    assert before[0][0] == "第 1 页"
    extra = material(tmp_path, "不得影响历史排序", **excluded)
    (extra / "text.json").write_text(json.dumps([dict(text="alpha")] * 20))
    assert search() == before  # stale, in-memory path
    pipeline.sync_project_document_index(tmp_path)
    assert pipeline.search_index(tmp_path, "alpha beta", eligible) == baseline
    assert search() == before


@pytest.mark.parametrize("length", [498, 499, 500, 620])
def test_wide_table_header_leaves_space_for_data(tmp_path, length):
    header = "|" + "列" * (length - 2) + "|"
    data = [f"|K{i:03d} " + "纵向裂缝" * 20 + "|" for i in range(23)]
    data.insert(12, "|K012a " + "桥面接缝" * 300 + "|")
    chunks = pipeline.chunk_document(tmp_path / "inspection.md", source_bytes="\n".join([header, "|---|", *data]).encode())
    assert 1 <= len(chunks) <= len(data)
    assert all(c["chunk_kind"] == "table" and c["text"].startswith(header + "\n") for c in chunks)
    assert [line for c in chunks for line in c["text"].splitlines()[1:]] == data
    assert chunks[0]["locator"].startswith("第 3") and chunks[-1]["locator"].endswith("26 行")
    assert all(len(c["parent_excerpt"]) <= 1500 for c in chunks)


def test_fallback_and_live_index_use_same_fts_and_vector_inputs(tmp_path):
    doc = material(tmp_path, "历史报告")
    parts = [dict(text=t, section_path=["第一章", "巡查"]) for t in ("alpha", "beta", "gamma", "beta")]
    (doc / "chunks_v2.json").write_text(json.dumps(parts))
    model = Dense()
    pipeline.sync_project_document_index(tmp_path, model)
    indexed_texts = model.calls.copy()

    def search():
        rows = sparse().search_project_documents(tmp_path, "alpha G1", as_of_year=2024).rows
        return [(r["locator"], r["retrieval_channels"]) for r in rows]

    before = search()
    assert len(before) == 1
    material(tmp_path, "后续报告", 2025)
    assert search() == before  # G1 belongs to the contextual prefix, not the FTS body.
    model.calls.clear()
    index = knowledge.KnowledgeIndex(flags=FeatureFlags(enable_reranker=False), dense_provider=model)
    index.search_project_documents(tmp_path, "alpha", as_of_year=2024)
    assert model.calls == ["alpha", *indexed_texts]
