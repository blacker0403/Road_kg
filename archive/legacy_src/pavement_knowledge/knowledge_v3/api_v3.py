"""Standalone FastAPI entry point with no legacy service startup."""

from functools import lru_cache

from fastapi import FastAPI, HTTPException

from . import ROOT
from .unified_core_v3 import KnowledgeCoreV3, KnowledgeRequestV3


def create_app(root=ROOT):
    app = FastAPI(title="Road knowledge v3")

    @lru_cache(maxsize=1)
    def core():
        return KnowledgeCoreV3(root)

    @app.post("/api/v2/knowledge/query")
    @app.post("/api/v2/knowledge/rag_query")
    def query(request: KnowledgeRequestV3):
        engine = core()
        try:
            return engine.execute(request)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return app


app = create_app()
