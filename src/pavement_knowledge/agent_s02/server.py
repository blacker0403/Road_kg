"""Loopback S02 JSON API. The active user is the owner of this local process."""

from __future__ import annotations

from pathlib import Path
from secrets import compare_digest, token_urlsafe
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from ..agent_v5 import ROOT
from ..agent_v5.orchestration_v5_5.server import LocalBoundary
from .journal import Problem
from .planner import make_model
from .runtime import RunRequest, Workbench

API = "/api/s02"
ASSETS = ROOT / "app/agent_s02"
STATE = Path.home() / "Library/Application Support/RoadAgent/S02"
TRIAL = STATE.parent / "V5.5-trial/v55-workbench-qwen.sqlite3"


def build_agent(state_dir=STATE, mode="offline"):
    if mode not in {"offline", "qwen"}:
        raise ValueError("不支持该运行模式。")
    model = None
    if mode == "qwen":
        try:
            model = make_model(TRIAL)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            # The explicitly displayed offline mode remains usable without DNS, GPU or a trial ledger.
            model = None
    return Workbench(state_dir, model=model)


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str = Field(min_length=1, max_length=64)


def create_app(agent: Workbench):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    # Reuse V5.5 loopback host/origin/peer checks, bounded JSON body and no-store CSP.
    app.add_middleware(LocalBoundary)
    token = token_urlsafe(32)

    @app.exception_handler(Problem)
    async def rejected(request, exc):
        return JSONResponse({"detail": exc.detail}, status_code=exc.code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "请核对问题、项目、年份、路段和请求格式。"}, status_code=422)

    def authenticated(request: Request):
        values = request.headers.getlist("x-s02-token")
        if len(values) != 1 or not compare_digest(values[0].encode(), token.encode()):
            raise Problem(403, "会话已失效，请刷新本页。")
        keys = list(request.query_params.keys())
        if any(len(request.query_params.getlist(k)) != 1 for k in keys):
            raise Problem(422, "查询条件不能重复。")

    @app.get("/")
    def home():
        return RedirectResponse("/agent_s02/")

    @app.get(API + "/bootstrap")
    def bootstrap():
        return dict(
            token=token, projects=agent.projects(), mode="qwen" if agent.model else "offline", version="S02"
        )

    api = APIRouter(prefix=API, dependencies=[Depends(authenticated)])

    @api.get("/history")
    def history(project_id: str):
        return {"runs": agent.history(project_id)}

    @api.post("/runs")
    def submit(body: RunRequest):
        return agent.submit(body)

    @api.get("/runs/{run_id}")
    def snapshot(run_id: str, project_id: str, after: int = Query(0, ge=0, le=2**31 - 1)):
        return agent.read(project_id, run_id, after)

    @api.post("/runs/{run_id}/{action}")
    def control(run_id: str, action: Literal["pause", "resume", "cancel"], body: Control):
        return {"status": agent.control(body.project_id, run_id, action)}

    @api.get("/artifacts/{aid}")
    def result(
        aid: str,
        project_id: str,
        page: int = 1,
        size: int = 20,
        sort: str = "station",
        direction: str = "全部",
    ):
        return agent.artifact(project_id, aid, page=page, size=size, sort=sort, direction=direction)

    @api.get("/artifacts/{aid}/sources/{source_id}")
    def source(aid: str, source_id: str, project_id: str):
        return {"source": agent.source(project_id, aid, source_id)}

    app.include_router(api)
    app.mount("/agent_s02", StaticFiles(directory=ASSETS, html=True))
    return app
