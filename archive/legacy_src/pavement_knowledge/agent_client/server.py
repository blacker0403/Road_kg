"""Same-origin, loopback-only interface. No filesystem or generic tool endpoint."""

import json
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .context import redact
from .conversation import Assistant, Turn
from .exports import csv_bytes, markdown
from .model import DeepSeek, Pause
from .scenarios import delta, scenario_from
from .session_runtime import open_runtime
from .session_turn import HISTORY_NOTICE, URGENT_NOTICE, strict_history, urgent
from .specialists.delivery import annual_bundle, annual_page
from .specialists.intake import HEADERS
from .task_state import (
    CommandBase,
    Preference,
    Problem,
    Reply,
    ScenarioEdit,
    ScenarioRequest,
    TaskTurn,
    from_page,
)
from .tool_catalog import Catalog
from .workspace import TOOLS, Workspace


def create_app(root, series=None, model=None, *, storage_dir=None, workspace=None, local_only=False):
    ws = workspace or Workspace(root, series)
    agent = Assistant(ws, DeepSeek(root, local_only=local_only) if local_only or model is None else model)
    web = root / "app/maintenance"
    # Keep the browser bundle paired with the server protocol until the next restart.
    page, css, javascript = [(web / name).read_bytes() for name in ("index.html", "client.css", "client.js")]
    token = secrets.token_urlsafe()

    @asynccontextmanager
    async def lifespan(app):
        async with open_runtime(ws, agent.model, storage_dir or root / "databases/agent_client") as runtime:
            app.state.runtime = runtime
            yield

    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @api.middleware("http")
    async def local_only(request, call_next):
        protected = request.url.path.startswith("/api/") and request.url.path != "/api/workspace"
        if (protected or request.method not in ("GET", "HEAD")) and (
            request.headers.get("x-workspace") != token
            or request.headers.get("origin") not in (None, "http://" + request.headers["host"])
        ):
            return Response(status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'"
            + (" 'unsafe-inline'" if request.url.path == "/annual" else "")
            + "; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @api.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"message": "任务参数不符合当前工作区要求。"}, status_code=422)

    @api.exception_handler(Problem)
    async def unavailable(request, exc):
        return JSONResponse({"message": exc.message}, status_code=exc.status)

    @api.get("/")
    async def home():
        return Response(page, media_type="text/html")

    @api.get("/client.css")
    async def style():
        return Response(css, media_type="text/css")

    @api.get("/client.js")
    async def code():
        return Response(javascript, media_type="text/javascript")

    @api.get("/annual")
    async def annual():
        from getpass import getuser

        from pavement_knowledge.agent.h4_store import open_plan

        folder, _, _ = open_plan(root, ws.folder.name, getuser())
        return FileResponse(folder / "workbench.html")

    @api.get("/api/workspace")
    async def workspace():
        runtime = getattr(api.state, "runtime", None)
        catalog = runtime.catalog if runtime else Catalog(root)
        return dict(
            **ws.meta(),
            token=token,
            tools=TOOLS,
            provider=agent.model.status(),
            session_version=1,
            capabilities={
                k: {"role": t.role, "unit": t.needs_unit, "version": t.version}
                for k, t in catalog.tools.items()
            },
            intake_headers=HEADERS,
        )

    @api.get("/api/threads")
    async def threads():
        return {"threads": api.state.runtime.store.threads()}

    @api.post("/api/tasks")
    async def create(cmd: TaskTurn):
        return api.state.runtime.submit(None, "turns", cmd)

    @api.post("/api/scenarios")
    async def scenario(cmd: ScenarioRequest):
        edit = ScenarioEdit(**cmd.model_dump(include=set(ScenarioEdit.model_fields)))
        turn = TaskTurn(
            **cmd.model_dump(include=set(CommandBase.model_fields)),
            route=cmd.route,
            action="scenario",
            scenario=edit,
        )
        return api.state.runtime.submit(cmd.task_id, "turns", turn)

    @api.get("/api/scenarios/{scenario_id}")
    async def get_scenario(scenario_id: str):
        return scenario_from(api.state.runtime.store.artifact(artifact_id=scenario_id))

    @api.get("/api/scenarios/{scenario_id}/diff")
    async def compare_scenario(scenario_id: str, against: str):
        store = api.state.runtime.store
        key = store.artifact_task(scenario_id)
        return delta(
            scenario_from(store.artifact(key=key, artifact_id=scenario_id)),
            scenario_from(store.artifact(key=key, artifact_id=against)),
        )

    @api.post("/api/tasks/{key}/turns")
    async def append(key: str, cmd: TaskTurn):
        return api.state.runtime.submit(key, "turns", cmd)

    @api.post("/api/tasks/{key}/amend")
    async def amend(key: str, cmd: TaskTurn):
        return api.state.runtime.submit(key, "amend", cmd)

    @api.post("/api/tasks/{key}/resume")
    async def resume(key: str, cmd: Reply):
        return api.state.runtime.submit(key, "resume", cmd)

    @api.post("/api/tasks/{key}/cancel")
    async def cancel(key: str, cmd: CommandBase):
        return api.state.runtime.submit(key, "cancel", cmd)

    @api.get("/api/tasks/{key}")
    async def task(key: str):
        return api.state.runtime.store.snapshot(key)

    @api.get("/api/tasks/{key}/events")
    async def events(key: str, after: int = 0):
        return api.state.runtime.store.snapshot(key, after)

    @api.get("/api/artifacts/{artifact_id}")
    async def table(artifact_id: str, view_id: str, page: int = 1, full: bool = False):
        if page < 1 or (full and page != 1):
            raise Problem("页码无效。", 422)
        data = api.state.runtime.store.artifact(artifact_id=artifact_id, view_id=view_id)
        return data if full else from_page(data, page)

    @api.delete("/api/threads/{thread_id}")
    async def remove(thread_id: str):
        await api.state.runtime.delete(thread_id)
        return {"deleted": True}

    @api.get("/api/artifacts/{artifact_id}/csv")
    async def csv_download(artifact_id: str, view_id: str):
        value = api.state.runtime.store.artifact(artifact_id=artifact_id, view_id=view_id)
        return Response(csv_bytes(value), media_type="text/csv")

    @api.get("/api/artifacts/{artifact_id}/annual")
    def annual_detail(
        artifact_id: str,
        view_id: str,
        route: str = "",
        sheet: str = "coverage",
        page: int = 1,
        month: int = 0,
    ):
        value = api.state.runtime.store.artifact(artifact_id=artifact_id, view_id=view_id)
        return annual_page(value, route, sheet, page, month)

    @api.get("/api/artifacts/{artifact_id}/bundle")
    def annual_export(artifact_id: str, view_id: str, route: str = ""):
        value = api.state.runtime.store.artifact(artifact_id=artifact_id, view_id=view_id)
        return Response(
            annual_bundle(value, route),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="maintenance-{value["year"]}.zip"'},
        )

    @api.get("/api/tasks/{key}/markdown")
    async def report_download(key: str, revision: int | None = None):
        return Response(markdown(api.state.runtime.store, key, revision), media_type="text/markdown")

    @api.get("/api/preferences")
    async def preferences():
        return {"report": await api.state.runtime.preference()}

    @api.put("/api/preferences/report")
    async def remember(pref: Preference):
        return {"report": await api.state.runtime.preference(pref.style)}

    @api.delete("/api/preferences/report")
    async def forget():
        return {"report": await api.state.runtime.preference("delete")}

    @api.post("/api/preview")
    async def preview(t: Turn):
        try:
            if urgent(t.question):
                return {"text": "请立即联系现场责任人，本系统未派工。", "local": True}
            if strict_history(t.question):
                return {"text": "先核对历史资料可用日期。", "local": True}
            return {"text": redact(ws, t.question)}
        except Pause as exc:
            return {"message": str(exc)}

    @api.post("/api/turn")
    async def turn(t: Turn):
        async def stream():
            try:
                if urgent(t.question) or strict_history(t.question):
                    message = URGENT_NOTICE if urgent(t.question) else HISTORY_NOTICE
                    yield json.dumps({"type": "pause", "message": message}, ensure_ascii=False) + "\n"
                    yield json.dumps({"type": "status", "provider": agent.model.status()}) + "\n"
                    return
                async for e in agent.events(t):
                    yield json.dumps(e, ensure_ascii=False) + "\n"
            except Exception as exc:  # noqa: BLE001 - never forward raw provider or engineering errors.
                print("本地任务停止", type(exc).__name__, flush=True)
                yield (
                    json.dumps({"type": "pause", "message": "本地核查未完成，已停止。请检查版本与任务范围。"})
                    + "\n"
                )
            yield json.dumps({"type": "status", "provider": agent.model.status()}) + "\n"

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    return api
