"""FastAPI boundary for the local knowledge service."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from pavement_knowledge.api.service import KnowledgeService, OPERATIONS
from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.artifact_paths import artifact_name
from pavement_knowledge.schemas.knowledge import KnowledgeRequest, KnowledgeResponse


def _error(message, code):
    payload = KnowledgeResponse(status="invalid_request", message=message)
    return JSONResponse(status_code=code, content=payload.model_dump(mode="json"))


def create_app(root: Path | None = None):
    service = KnowledgeService(root or find_project_root())
    configuration = service.config.project

    @asynccontextmanager
    async def lifespan(app):
        yield
        service.close()

    app = FastAPI(
        title="高速公路养护知识服务", version=configuration.version, lifespan=lifespan
    )
    app.state.knowledge = service

    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, exc: RequestValidationError):
        issues = [
            ".".join(map(str, error["loc"])) + " " + error["msg"]
            for error in exc.errors()
        ]
        return _error("；".join(issues), 422)

    def respond(operation, request):
        try:
            reply = service.invoke(operation, request)
        except (ValidationError, ValueError) as exc:
            return _error(str(exc), 422)
        if reply.status == "unavailable":
            return JSONResponse(status_code=503, content=reply.model_dump(mode="json"))
        return reply

    def action(operation):
        def post(body: KnowledgeRequest):
            return respond(operation, body)

        return post

    def read(operation):
        def get():
            return respond(operation, KnowledgeRequest())

        return get

    for operation in OPERATIONS:
        app.add_api_route(
            f"/api/v1/{operation}",
            action(operation),
            methods=["POST"],
            name=operation,
            response_model=KnowledgeResponse,
            responses={
                422: {"model": KnowledgeResponse},
                503: {"model": KnowledgeResponse},
            },
        )
    for operation in ("health", "catalog", "experiments", "rrf_calibration", "standard_graph_catalog"):
        app.add_api_route(
            f"/api/v1/{operation}",
            read(operation),
            methods=["GET"],
            name=operation,
            response_model=KnowledgeResponse,
            responses={503: {"model": KnowledgeResponse}},
        )
    research_figures = service.root / "results/evaluation/figures"
    if research_figures.is_dir():
        app.mount(
            "/research/figures",
            StaticFiles(directory=research_figures),
            name="research-figures",
        )
    schema_figure = service.root / "results/ontology/schema_paths.svg"
    if schema_figure.is_file():

        @app.get("/research/schema_paths.svg", include_in_schema=False)
        def research_schema():
            return FileResponse(schema_figure)

    @app.get("/research/artifacts/{name:path}", include_in_schema=False)
    def research_artifact(name: str):
        path = service.research_catalog[1].get(artifact_name(name))
        if path is None or not path.is_file():
            raise HTTPException(404)
        media_type = "text/plain; charset=utf-8" if path.suffix in {".md", ".jsonl"} else None
        return FileResponse(path, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})

    frontend = service.root / "app"
    if (frontend / "index.html").is_file():
        app.mount("/app", StaticFiles(directory=frontend), name="app")

        @app.get("/", include_in_schema=False)
        def dashboard():
            return FileResponse(frontend / "index.html")

    return app
