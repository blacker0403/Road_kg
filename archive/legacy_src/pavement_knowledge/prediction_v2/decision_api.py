"""Unified serving entry point. Research-only factories remain reproducible."""
from datetime import date
from functools import lru_cache

import duckdb
from fastapi import HTTPException
from pyarrow import ArrowException

from pavement_knowledge.knowledge_v3.decision_context import DecisionKnowledge, DecisionKnowledgeRequest, TimeMode
from pavement_knowledge.prediction.api import create_unified_app
from . import ROOT
from .decision_service import DecisionQuery, DecisionService, ScreenQuery
from .service_v2 import ArtifactUnavailable


def create_decision_app(root=ROOT):
    app = create_unified_app(root)
    service = app.state.prediction_v2 = DecisionService(root)

    @lru_cache(maxsize=1)
    def knowledge():
        return DecisionKnowledge(root)

    def respond(operation, *args):
        try:
            return operation(*args)
        except (ArtifactUnavailable, OSError, duckdb.Error, ArrowException, KeyError) as exc:
            raise HTTPException(503, "本地制品或质量清单不可用") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/v2/health")
    def health():
        info = service.health()
        try:
            info["quarantined_segments"] = len(service.excluded)
            info["artifacts"]["quality_manifest"] = True
        except (OSError, ValueError, KeyError):
            info["artifacts"]["quality_manifest"] = False
            info["status"] = "degraded"
        info["decision_contract"] = "s1"
        return info

    @app.post("/api/v2/knowledge/query")
    @app.post("/api/v2/knowledge/rag_query")
    def query_knowledge(body: DecisionKnowledgeRequest):
        return respond(lambda: knowledge().execute(body))

    @app.post("/api/v2/prediction/query")
    def query(body: DecisionQuery):
        return respond(service.query, body)

    @app.post("/api/v2/normative/prescreen")
    def screen(body: ScreenQuery):
        return respond(service.screen, body)

    @app.get("/api/v2/envelope/2026_2030")
    def envelope(segment_id: str | None = None, knowledge_time_mode: TimeMode = "operational_forecast",
                 as_of_date: date | None = None):
        return respond(service.envelope, segment_id, knowledge_time_mode, as_of_date)

    return app
