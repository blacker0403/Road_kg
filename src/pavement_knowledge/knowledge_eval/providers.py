"""Injected local providers. Fast rankings are fixtures, never GPU measurements."""

import itertools
import os
from zlib import crc32

import numpy as np

from ..agent_v6.feature_flags import FeatureFlags
from ..agent_v6.knowledge_index import KnowledgeIndex, _model, _standards


class Stub:
    fingerprint = "knowledge-eval-char-bigram-v1"

    def encode(self, texts):
        vectors = np.zeros((len(texts), 256), np.float32)
        for v, t in zip(vectors, texts, strict=True):
            indices = [crc32(t[i : i + 2].encode()) % len(v) for i in range(max(1, len(t)))]
            v[:] = np.bincount(indices, minlength=len(v))
        return vectors

    def score(self, query, texts):
        terms = set(itertools.pairwise(query))
        return [len(terms.intersection(itertools.pairwise(t))) for t in texts]


class Providers:
    def __init__(self, mode):
        self.mode = mode
        if mode == "fast-no-mps":
            self.encoder = self.reranker = Stub()
        elif mode == "full-mps":
            import torch

            if os.getenv("PYTORCH_ENABLE_MPS_FALLBACK") != "0" or not torch.backends.mps.is_available():
                raise RuntimeError("MPS unavailable or fallback not explicitly disabled")
            self.encoder, self.reranker = _model(), _model(True)
            self.telemetry()
            self.encoder.encode(["公路养护"])
            self.reranker.score("公路养护", ["沥青路面"])
            self.telemetry()
        else:
            raise ValueError(mode)

    def telemetry(self):
        if self.mode == "fast-no-mps":
            return {"provider": "offline_stub", "fingerprint": self.encoder.fingerprint}
        import torch

        from ..knowledge_v4_2.corpus_retrieval_eval import _telemetry

        torch.mps.synchronize()
        return {
            "torch_version": str(torch.__version__),
            "mps_available": torch.backends.mps.is_available(),
            "mps_fallback": os.getenv("PYTORCH_ENABLE_MPS_FALLBACK"),
            "encoder": _telemetry(self.encoder),
            "reranker": _telemetry(self.reranker),
        }

    def index(self, version=None, *, dense=True, rerank=True, pcst=False):
        flags = FeatureFlags(enable_dense_retrieval=dense, enable_reranker=rerank, enable_pcst_subgraph=pcst)
        return KnowledgeIndex(
            flags=flags,
            standards=_standards(version) if version else None,
            dense_provider=self.encoder,
            reranker_provider=self.reranker,
        )
