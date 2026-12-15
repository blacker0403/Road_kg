"""Extend the original knowledge application with the Pred-S4 endpoints."""

import logging
from pathlib import Path

import duckdb
from fastapi import HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pyarrow import ArrowException

from pavement_knowledge.api.main import _error, create_app
from pavement_knowledge.schemas.knowledge import KnowledgeResponse

from .service import PredictionService, PredictionServiceRequest, PredictionUnavailable

LOG = logging.getLogger(__name__)


def create_unified_app(root: Path | None = None):
    app = create_app(root)
    knowledge = app.state.knowledge
    prediction = app.state.prediction = PredictionService(knowledge.root, knowledge_service=knowledge)

    def respond(operation, *args):
        try:
            return operation(*args)
        except (PredictionUnavailable, OSError, ArrowException, duckdb.Error) as exc:
            LOG.warning("Prediction artifact unavailable: %s", exc)
            message = str(exc) if isinstance(exc, PredictionUnavailable) else "预测数据或模型制品暂不可用"
            body = KnowledgeResponse(status="unavailable", message=message)
            return JSONResponse(status_code=503, content=body.model_dump(mode="json"))
        except ValueError as exc:
            return _error(str(exc), 422)

    @app.get("/api/v1/prediction_catalog", response_model=KnowledgeResponse, responses={503: {"model": KnowledgeResponse}})
    def prediction_catalog():
        return respond(prediction.catalog)

    @app.post("/api/v1/predict_performance", response_model=KnowledgeResponse,
              responses={422: {"model": KnowledgeResponse}, 503: {"model": KnowledgeResponse}})
    def predict_performance(body: PredictionServiceRequest):
        return respond(prediction.predict, body)

    @app.get("/prediction/figures/{name:path}", include_in_schema=False)
    def prediction_figure(name: str):
        def serve_figure():
            path = prediction.figure_path(name)
            if path is None:
                raise HTTPException(status_code=404)
            return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})

        return respond(serve_figure)

    return app
