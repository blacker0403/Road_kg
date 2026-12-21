"""Operational receipts for one request. Only local labels and aggregate counts enter this stream."""
from __future__ import annotations

from time import monotonic


class RunTrace:
    def __init__(self, listener=None):
        self.listener = listener
        self.records = []
        self.started = None

    def _emit(self):
        if self.listener is not None:
            try:
                self.listener(self.records[-1].copy())
            except Exception:
                # A lost viewer must not undo, duplicate or block the user's computation.
                self.listener = None

    def begin(self, title):
        if self.started is not None:
            raise RuntimeError("上一步尚未结束。")
        self.started = monotonic()
        self.records.append(dict(seq=len(self.records)+1, title=title, state="running"))
        self._emit()

    def finish(self, detail="", state="done"):
        if self.started is None:
            raise RuntimeError("尚未开始执行。")
        elapsed = round((monotonic()-self.started)*1000)
        self.started = None
        self.records[-1].update(detail=detail, state=state, elapsed_ms=elapsed)
        self._emit()

    def failed(self):
        if self.started is not None:
            self.finish("此步骤未完成。", "error")
