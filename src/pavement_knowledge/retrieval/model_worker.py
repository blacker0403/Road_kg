"""Persistent stdio JSON-line model worker running in the torch/transformers venv.

Loads BAAI/bge-m3 once at startup and lazily loads BAAI/bge-reranker-v2-m3 on first rerank call.
All protocol messages use single-line JSON on stdin/stdout; diagnostics go strictly to stderr.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import numpy as np
import torch
from transformers import AutoModel, AutoModelForSequenceClassification, AutoTokenizer


def _select_device(requested: str) -> str:
    req = (requested or "auto").strip().lower()
    if req != "auto":
        return req
    if torch.cuda.is_available():
        return "cuda"
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


class PersistentModelServer:
    def __init__(
        self,
        embedding_model_path: str,
        reranker_model_path: str | None = None,
        device_pref: str = "auto",
    ) -> None:
        self.embedding_model_path = embedding_model_path
        self.reranker_model_path = reranker_model_path or None
        self.device = _select_device(device_pref)
        self.dtype = torch.float16 if self.device in {"cuda", "mps"} else torch.float32

        self.emb_tokenizer = AutoTokenizer.from_pretrained(
            self.embedding_model_path, local_files_only=True
        )
        self.emb_model = AutoModel.from_pretrained(
            self.embedding_model_path,
            local_files_only=True,
            dtype=self.dtype,
        )
        self.emb_model.to(self.device).eval()

        self.rerank_tokenizer = None
        self.rerank_model = None

    def _ensure_reranker(self) -> None:
        if self.rerank_model is not None:
            return
        if not self.reranker_model_path:
            raise RuntimeError("Reranker model path not configured")
        self.rerank_tokenizer = AutoTokenizer.from_pretrained(
            self.reranker_model_path, local_files_only=True
        )
        self.rerank_model = AutoModelForSequenceClassification.from_pretrained(
            self.reranker_model_path,
            local_files_only=True,
            dtype=self.dtype,
        )
        self.rerank_model.to(self.device).eval()

    def _fallback_float32_emb(self) -> None:
        if self.dtype != torch.float32:
            print("[model_worker] NaN detected in float16 embedding; switching to float32", file=sys.stderr, flush=True)
            self.dtype = torch.float32
            self.emb_model = self.emb_model.float()
            if self.rerank_model is not None:
                self.rerank_model = self.rerank_model.float()

    def encode(self, texts: list[str], batch_size: int = 16, max_tokens: int = 512) -> list[list[float]]:
        if not texts:
            return []
        dim = int(self.emb_model.config.hidden_size)
        result = np.empty((len(texts), dim), dtype=np.float32)
        order = sorted(range(len(texts)), key=lambda idx: len(texts[idx]))
        with torch.inference_mode():
            for start in range(0, len(order), max(1, int(batch_size))):
                ids = order[start : start + max(1, int(batch_size))]
                batch_texts = [texts[idx] for idx in ids]
                inputs = self.emb_tokenizer(
                    batch_texts,
                    padding=True,
                    truncation=True,
                    max_length=int(max_tokens),
                    return_tensors="pt",
                ).to(self.device)
                vec = self.emb_model(**inputs).last_hidden_state[:, 0].float()
                if torch.isnan(vec).any():
                    self._fallback_float32_emb()
                    vec = self.emb_model(**inputs).last_hidden_state[:, 0].float()
                normed = torch.nn.functional.normalize(vec, p=2, dim=-1).cpu().numpy()
                result[ids] = normed
        return result.tolist()

    def rerank(
        self,
        query: str,
        documents: list[str],
        batch_size: int = 16,
        max_tokens: int = 512,
    ) -> list[float]:
        if not documents:
            return []
        self._ensure_reranker()
        assert self.rerank_tokenizer is not None and self.rerank_model is not None
        scores: list[float] = [0.0] * len(documents)
        order = sorted(range(len(documents)), key=lambda idx: len(documents[idx]))
        with torch.inference_mode():
            for start in range(0, len(order), max(1, int(batch_size))):
                ids = order[start : start + max(1, int(batch_size))]
                pairs = [[query, documents[idx]] for idx in ids]
                inputs = self.rerank_tokenizer(
                    pairs,
                    padding=True,
                    truncation=True,
                    max_length=int(max_tokens),
                    return_tensors="pt",
                ).to(self.device)
                logits = self.rerank_model(**inputs, return_dict=True).logits.view(-1).float()
                if torch.isnan(logits).any():
                    self._fallback_float32_emb()
                    logits = self.rerank_model(**inputs, return_dict=True).logits.view(-1).float()
                probs = torch.sigmoid(logits).cpu().tolist()
                for idx, val in zip(ids, probs, strict=True):
                    scores[idx] = float(val)
        return scores

    def handle(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = req.get("cmd")
        if cmd == "ping":
            return {
                "ok": True,
                "device": self.device,
                "dtype": str(self.dtype),
                "embedding_loaded": True,
                "reranker_loaded": self.rerank_model is not None,
            }
        if cmd == "encode":
            vecs = self.encode(
                list(req.get("texts") or []),
                batch_size=int(req.get("batch_size", 16)),
                max_tokens=int(req.get("max_tokens", 512)),
            )
            return {"ok": True, "vectors": vecs}
        if cmd == "rerank":
            scores = self.rerank(
                str(req.get("query") or ""),
                list(req.get("documents") or []),
                batch_size=int(req.get("batch_size", 16)),
                max_tokens=int(req.get("max_tokens", 512)),
            )
            return {"ok": True, "scores": scores}
        if cmd == "shutdown":
            return {"ok": True, "shutdown": True}
        return {"ok": False, "error": f"unknown_command:{cmd}"}


def main() -> None:
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "missing_embedding_model_path"}), flush=True)
        sys.exit(2)
    emb_path = sys.argv[1]
    rerank_path = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
    device_pref = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else "auto"

    try:
        server = PersistentModelServer(emb_path, rerank_path, device_pref)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"startup_failed:{type(exc).__name__}:{exc}"}), flush=True)
        sys.exit(1)

    # Ready banner
    print(json.dumps({"ok": True, "ready": True, "device": server.device}), flush=True)

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = server.handle(req)
        except Exception as exc:
            resp = {"ok": False, "error": f"{type(exc).__name__}:{exc}"}
        print(json.dumps(resp), flush=True)
        if resp.get("shutdown"):
            break


if __name__ == "__main__":
    main()
