"""S03 loopback workbench API. Optional UI files are independent of the service."""

from pathlib import Path
from typing import Annotated
from secrets import token_urlsafe
import sqlite3

from fastapi import APIRouter, Body, Depends, FastAPI, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from ..agent_s02 import planner
from ..agent_s02.journal import Problem
from ..agent_s02.server import TRIAL
from ..agent_v5 import ROOT
from ..agent_v5.orchestration_v5_5.server import problem
from . import FIELDS
from .boundary import API, Boundary
from .facts import Queries
from .fields import PROTECTED_FIELDS
from .store import Store

STATE = Path.home() / "Library/Application Support/RoadAgent/S03"
ASSETS = ROOT / "app/agent_s03"


def build_agent(state_dir=STATE, mode="offline"):
    if mode not in {"offline", "qwen"}:
        raise ValueError("请选择 offline 或 qwen。")
    model = None
    if mode == "qwen":
        try:
            model = planner.make_model(TRIAL)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            pass
    return Store(state_dir, model)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class New(Strict):
    name: str = Field(min_length=1, max_length=120)


class Existing(Strict):
    project_id: str = Field(pattern="^[a-f0-9]{32}$")
    restore_version: int | None = Field(None, ge=1, le=2**31 - 1)


class Revision(Strict):
    revision: int = Field(ge=0)


class Edit(Revision):
    sheet_id: str = Field(min_length=1, max_length=128)
    edits: dict
    batch: bool = False


class Confirm(Strict):
    project_id: str = Field(pattern="^[a-f0-9]{32}$")
    request_id: str = Field(pattern="^[a-zA-Z0-9_-]{1,128}$")
    confirmation: str = Field(min_length=1, max_length=128)


class Read(Strict):
    run_id: str | None = Field(None, pattern="^[a-f0-9]{32}$")
    question: str = Field("查 PCI", min_length=1, max_length=1000)
    year: int | None = Field(None, ge=1900, le=2099)
    route: str | None = Field(None, min_length=1, max_length=250)
    section: str | None = Field(None, min_length=1, max_length=250)
    direction: str | None = Field(None, min_length=1, max_length=250)
    lane: str | None = Field(None, min_length=1, max_length=250)
    fact_id: str | None = Field(None, pattern="^[a-f0-9]{64}$")


Version = Annotated[int, PathParam(ge=1, le=2**31 - 1)]
Page = Annotated[int, Query(ge=1, le=2**31 - 1)]
Size = Annotated[int, Query(ge=1, le=100)]
VERSION = "/projects/{project_id}/versions/{version}"


def checked_params(request: Request):
    keys = {field.alias for field in request.scope["route"].dependant.query_params}
    if any(k not in keys or len(request.query_params.getlist(k)) != 1 for k in request.query_params):
        raise Problem(422, "查询条件重复或未知。")


def create_app(agent):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    token = token_urlsafe(32)
    app.add_middleware(Boundary, token=token)

    @app.exception_handler(Problem)
    async def rejected(request, exc):
        return problem(exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return problem(422, "请核对项目、版本、数据类型及必填项。")

    @app.exception_handler(ValueError)
    async def invalid_data(request, exc):
        return problem(422, "请检查文件格式、选表、映射、单位及行决定。")

    @app.get("/")
    def home():
        return RedirectResponse("/agent_s03/")

    api = APIRouter(prefix=API, dependencies=[Depends(checked_params)])

    @api.get("/bootstrap")
    def bootstrap():
        return dict(
            token=token,
            fields=FIELDS,
            protected_fields=sorted(PROTECTED_FIELDS),
            mode="qwen" if agent.model else "offline",
            version="S03",
            **agent.catalog(),
        )

    @api.post("/drafts")
    def create(body: New | Existing):
        return agent.create(**body.model_dump())

    @api.get("/drafts/{draft_id}")
    def draft(draft_id: str, page: Page = 1, size: Size = 50):
        return agent.read(draft_id, page, size)

    @api.post("/drafts/{draft_id}/files")
    def upload(
        draft_id: str,
        revision: Annotated[int, Query(ge=0)],
        name: Annotated[str, Query(min_length=1, max_length=250)],
        data: Annotated[bytes, Body(media_type="application/octet-stream")],
    ):
        return agent.upload(draft_id, revision, name, data)

    @api.post("/drafts/{draft_id}/analyze")
    def analyze(draft_id: str, body: Revision):
        return agent.analyze(draft_id, body.revision)

    @api.post("/drafts/{draft_id}/edit")
    def edit(draft_id: str, body: Edit):
        return agent.edit(draft_id, **body.model_dump())

    @api.post("/drafts/{draft_id}/preview")
    def preflight(draft_id: str, body: Revision):
        return agent.preflight(draft_id, body.revision)

    @api.post("/drafts/{draft_id}/cancel")
    def cancel(draft_id: str, body: Revision):
        return agent.cancel(draft_id, body.revision)

    @api.post("/drafts/{draft_id}/confirm")
    def confirm(draft_id: str, body: Confirm):
        return agent.confirm(draft_id, **body.model_dump())

    @api.get("/drafts/{draft_id}/receipt")
    def receipt(draft_id: str):
        return agent.receipt(draft_id)

    @api.get("/projects/{project_id}/versions")
    def versions(project_id: str):
        return agent.versions(project_id)

    @api.get(VERSION)
    def version(project_id: str, version: Version, page: Page = 1, size: Size = 50):
        return agent.version(project_id, version, page, size)

    queries = Queries(agent)

    @api.post(VERSION + "/query")
    def query(project_id: str, version: Version, body: Read):
        return queries.query(project_id, version, **body.model_dump(exclude_none=True))

    @api.get(VERSION + "/sources/{source_id}")
    def source(project_id: str, version: Version, source_id: str):
        return queries.source(project_id, version, source_id)

    @api.get(VERSION + "/history")
    def history(project_id: str, version: Version, page: Page = 1, size: Size = 50):
        return queries.history(project_id, version, page, size)

    @api.get(VERSION + "/history/{run_id}")
    def replay(project_id: str, version: Version, run_id: str, page: Page = 1, size: Size = 50):
        return queries.replay(project_id, version, run_id, page, size)

    app.include_router(api)
    if ASSETS.is_dir():
        app.mount("/agent_s03", StaticFiles(directory=ASSETS, html=True))
    return app
