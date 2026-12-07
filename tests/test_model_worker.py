"""Tests for persistent MPS/CPU BGE-M3 + BGE-Reranker-v2-m3 worker and LangChain adapters."""

from __future__ import annotations

import time

from langchain_core.documents import Document
import numpy as np

from pavement_knowledge.config import find_project_root, load_retrieval_settings
from pavement_knowledge.retrieval.model_client import (
    LocalBGEM3Embeddings,
    LocalBGEReranker,
    close_all_model_clients,
    get_model_client,
)
from pavement_knowledge.retrieval.text import encode


def test_persistent_worker_parity_rerank_and_langchain_adapters():
    root = find_project_root()
    settings = load_retrieval_settings(root)
    client = get_model_client(settings["embedding"], settings["reranker"])
    try:
        ping = client.ping()
        assert ping["ok"] is True
        assert ping["embedding_loaded"] is True

        texts = ["水泥混凝土路面行驶质量指数RQI优等标准", "沥青路面普通微表处施工技术要求"]
        vec_persistent = client.encode(texts, max_tokens=256)
        assert vec_persistent.shape == (2, 1024)
        norms = np.linalg.norm(vec_persistent, axis=1)
        assert np.allclose(norms, 1.0, atol=1e-3)

        vec_oneshot = encode(texts, settings["embedding"] | {"persistent": False})
        assert float(np.max(np.abs(vec_persistent - vec_oneshot))) < 1e-3

        t0 = time.perf_counter()
        _ = client.encode(["微表处"], max_tokens=256)
        warm_ms = (time.perf_counter() - t0) * 1000
        assert warm_ms < 2500

        emb_adapter = LocalBGEM3Embeddings(client, max_tokens=256)
        q_vec = emb_adapter.embed_query("水泥混凝土RQI等级")
        assert len(q_vec) == 1024

        reranker = LocalBGEReranker(client=client, top_n=2, max_tokens=256)
        docs = [
            Document(page_content="普通微表处采用改性乳化沥青混合料摊铺。", metadata={"id": "D_IRR"}),
            Document(page_content="表4.0.2 水泥混凝土路面RQI优等大于等于90，良大于等于80。", metadata={"id": "D_REL"}),
        ]
        compressed = reranker.compress_documents(docs, "水泥混凝土路面RQI等级划分标准")
        assert compressed[0].metadata["id"] == "D_REL"
        assert compressed[0].metadata["rerank_score"] > compressed[1].metadata["rerank_score"]
    finally:
        close_all_model_clients()
