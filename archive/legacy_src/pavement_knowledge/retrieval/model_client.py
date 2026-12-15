"""Thread-safe persistent client for local BGE-M3 embedding & BGE-Reranker-v2-m3 worker."""

from __future__ import annotations

import atexit
import json
from pathlib import Path
import subprocess
from threading import RLock
from typing import Any, Sequence

from langchain_core.callbacks import Callbacks
from langchain_core.documents import BaseDocumentCompressor, Document
from langchain_core.embeddings import Embeddings
import numpy as np


_CLIENTS_LOCK = RLock()
_CLIENTS: dict[tuple[str, str, str, str], "LocalModelClient"] = {}


class ModelWorkerError(RuntimeError):
    pass


class LocalModelClient:
    """Manages a persistent stdio JSON-line subprocess running model_worker.py."""

    def __init__(
        self,
        python_executable: str,
        embedding_model: str,
        reranker_model: str | None = None,
        device: str = "auto",
    ) -> None:
        self.python_executable = python_executable
        self.embedding_model = embedding_model
        self.reranker_model = reranker_model or ""
        self.device = device or "auto"
        self._lock = RLock()
        self._proc: subprocess.Popen[str] | None = None
        self.active_device: str | None = None

    def _worker_script(self) -> str:
        return str(Path(__file__).with_name("model_worker.py"))

    def _start_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        cmd = [
            self.python_executable,
            "-u",
            self._worker_script(),
            self.embedding_model,
            self.reranker_model,
            self.device,
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        assert self._proc.stdout is not None
        ready_line = self._proc.stdout.readline()
        if not ready_line:
            err = self._proc.stderr.read() if self._proc.stderr else ""
            self._kill_locked()
            raise ModelWorkerError(f"Model worker exited during startup: {err.strip()}")
        try:
            banner = json.loads(ready_line)
        except json.JSONDecodeError as exc:
            self._kill_locked()
            raise ModelWorkerError(f"Invalid worker startup banner: {ready_line!r}") from exc
        if not banner.get("ok"):
            self._kill_locked()
            raise ModelWorkerError(f"Worker startup error: {banner.get('error')}")
        self.active_device = banner.get("device")

    def _kill_locked(self) -> None:
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass

    def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            for attempt in range(2):
                self._start_locked()
                assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                try:
                    self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    self._proc.stdin.flush()
                    resp_line = self._proc.stdout.readline()
                    if not resp_line:
                        raise BrokenPipeError("Empty response from model worker")
                    resp = json.loads(resp_line)
                except (BrokenPipeError, OSError, json.JSONDecodeError) as exc:
                    self._kill_locked()
                    if attempt == 0:
                        continue
                    raise ModelWorkerError(f"Model worker communication failed: {exc}") from exc
                if not resp.get("ok"):
                    raise ModelWorkerError(resp.get("error", "unknown_worker_error"))
                return resp
        raise ModelWorkerError("Unreachable")

    def ping(self) -> dict[str, Any]:
        return self._request({"cmd": "ping"})

    def encode(
        self,
        texts: Sequence[str],
        *,
        batch_size: int = 16,
        max_tokens: int = 512,
    ) -> np.ndarray:
        text_list = list(texts)
        if not text_list:
            return np.empty((0, 0), dtype=np.float32)
        resp = self._request(
            {
                "cmd": "encode",
                "texts": text_list,
                "batch_size": int(batch_size),
                "max_tokens": int(max_tokens),
            }
        )
        return np.asarray(resp["vectors"], dtype=np.float32)

    def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        batch_size: int = 16,
        max_tokens: int = 512,
    ) -> list[float]:
        doc_list = list(documents)
        if not doc_list:
            return []
        resp = self._request(
            {
                "cmd": "rerank",
                "query": query,
                "documents": doc_list,
                "batch_size": int(batch_size),
                "max_tokens": int(max_tokens),
            }
        )
        return [float(x) for x in resp["scores"]]

    def close(self) -> None:
        with self._lock:
            if self._proc is None:
                return
            try:
                if self._proc.poll() is None and self._proc.stdin is not None:
                    self._proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
            finally:
                self._kill_locked()


def get_model_client(
    embedding_cfg: Mapping[str, Any],
    reranker_cfg: Mapping[str, Any] | None = None,
) -> LocalModelClient:
    py = str(embedding_cfg["python"])
    emb_model = str(embedding_cfg["model"])
    rerank_model = str((reranker_cfg or {}).get("model") or "")
    device = str((reranker_cfg or {}).get("device") or embedding_cfg.get("device") or "auto")
    key = (py, emb_model, rerank_model, device)
    with _CLIENTS_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            client = LocalModelClient(py, emb_model, rerank_model or None, device)
            _CLIENTS[key] = client
        return client


def close_all_model_clients() -> None:
    with _CLIENTS_LOCK:
        clients = list(_CLIENTS.values())
        _CLIENTS.clear()
    for client in clients:
        client.close()


atexit.register(close_all_model_clients)


class LocalBGEM3Embeddings(Embeddings):
    """LangChain Embeddings adapter backed by persistent LocalModelClient."""

    def __init__(
        self,
        client: LocalModelClient,
        *,
        batch_size: int = 16,
        max_tokens: int = 512,
    ) -> None:
        self.client = client
        self.batch_size = batch_size
        self.max_tokens = max_tokens

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        arr = self.client.encode(texts, batch_size=self.batch_size, max_tokens=self.max_tokens)
        return arr.tolist()

    def embed_query(self, text: str) -> list[float]:
        arr = self.client.encode([text], batch_size=1, max_tokens=self.max_tokens)
        return arr[0].tolist()


class LocalBGEReranker(BaseDocumentCompressor):
    """LangChain DocumentCompressor backed by local BGE-Reranker-v2-m3."""

    client: Any
    top_n: int = 8
    batch_size: int = 16
    max_tokens: int = 512

    model_config = {"arbitrary_types_allowed": True}

    def compress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,
    ) -> Sequence[Document]:
        docs = list(documents)
        if not docs:
            return []
        scores = self.client.rerank(
            query,
            [doc.page_content for doc in docs],
            batch_size=self.batch_size,
            max_tokens=self.max_tokens,
        )
        ranked = sorted(
            zip(docs, scores, strict=True),
            key=lambda item: item[1],
            reverse=True,
        )
        out: list[Document] = []
        for doc, score in ranked[: self.top_n]:
            meta = dict(doc.metadata)
            meta["rerank_score"] = round(float(score), 6)
            out.append(Document(page_content=doc.page_content, metadata=meta))
        return out
