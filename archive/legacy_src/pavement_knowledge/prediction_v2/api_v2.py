"""Run with uvicorn pavement_knowledge.prediction_v2.api_v2:create_v2_unified_app --factory."""
import duckdb
from fastapi import HTTPException
from pyarrow import ArrowException

from pavement_knowledge.knowledge_v3.api_v3 import create_app as knowledge_app
from pavement_knowledge.prediction.api import create_unified_app
from . import ROOT
from .interval_rules import TypedRuleInput, prescreen
from .service_v2 import ArtifactUnavailable, PredictionQuery, PredictionServiceV2


def create_v2_unified_app(root=ROOT):
    app = create_unified_app(root)
    app.include_router(knowledge_app(root).router)
    service = app.state.prediction_v2 = PredictionServiceV2(root)

    def respond(operation, *args):
        try:
            return operation(*args)
        except (ArtifactUnavailable, OSError, duckdb.Error, ArrowException) as exc:
            raise HTTPException(503, "所需的 v2 本地制品缺失或不可读，请检查服务健康状态") from exc

    @app.get("/api/v2/health")
    def health():
        return service.health()

    @app.post("/api/v2/prediction/query")
    def query(body: PredictionQuery):
        return respond(service.query, body)

    @app.post("/api/v2/normative/prescreen")
    def screen(body: TypedRuleInput, treatment_id: str | None = None):
        return respond(lambda: prescreen(body, service.registry, treatment_id))

    @app.get("/api/v2/envelope/2026_2030")
    def envelope(segment_id: str | None = None):
        return respond(service.envelope, segment_id)

    return app
