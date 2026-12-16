"""Same-origin HTTP adapter for the isolated Agent V4 workbench."""
from contextlib import asynccontextmanager, closing
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Literal
from urllib.parse import quote

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from langsmith import tracing_context
from pydantic import AliasChoices, Field
from starlette.concurrency import run_in_threadpool

from . import EMPTY, ROAD, ROOT, llm_client, mounted_database
from .decision_inputs import settings
from .delivery import export_report
from .llm_client import INTERACTIVE_MAX_CALLS, LLMBudgetExceeded, interactive_ledger_path
from .model_bundle import CACHE
from .orchestrator import AgentV4
from .planner import (ARCHIVE, COMPARE, INSPECT, LCCA, PREDICT, SCREEN, SEARCH, SMAA, SOLVE, VOI,
                      _mounted_aliases, bind_call, call, is_identity_question, treatment_names)
from .schemas import Contract, ToolReceiptV4
from .server_uploads import Confirmation, confirm, multipart_file, stage
from .session_state import SessionStateV4, session_lock, thread_config
from .workbench import Workbench
from .workbench_plans import PlanViews

API = "/api/v4"
PROJECT = API + "/projects/{project_id}"
SESSION = API + "/sessions/{session_id}"
Mode = Literal["offline", "live"]


class NewSession(Contract):
    project_id: str = EMPTY


class Chat(Contract):
    message: str = Field(min_length=1)
    mode: Mode | None = None


class Solve(Contract):
    budget_yuan: float | None = Field(None, gt=0, strict=True)
    route_ids: list[str] | None = None
    segment_ids: list[str] | None = None
    allowed_treatments: list[str] | None = None
    excluded_treatments: list[str] | None = None
    route_equity_cap: float = 1.
    safety_policy: Literal["mandatory_preempt", "unconstrained_tradeoff"] = "mandatory_preempt"
    safety_budget_cap_ratio: float = .35
    skid_priority_tilt: float = 0.
    gap_mode: Literal["allow_gap_bridging", "pure_candidates"] = "allow_gap_bridging"
    min_length_override_m: float | None = Field(None, validation_alias=AliasChoices("min_length_override_m", "min_length_m"))
    cost_basis: Literal["lo", "mid", "hi"] = "hi"
    bel_eff_threshold: float = 0.
    scenario: Literal["Scenario-Full", "Scenario-Block-Clean"] = "Scenario-Full"
    boundary: Literal["strict_upper_open", "inclusive_boundary"] = "strict_upper_open"
    voi_budget_yuan: float | None = None
    weight_regime: Literal["W_ordinal", "W_uniform", "W_interval"] = "W_ordinal"


def _turn(turn):
    tools = {call.tool for call in turn.tool_calls}
    if turn.intent == "delivery" or turn.delivery or INSPECT in tools:
        hint = "ledgers"
    elif COMPARE in tools:
        hint = "compare"
    elif tools & {SOLVE, SMAA, LCCA}:
        hint = "optimization"
    elif tools & {SCREEN, VOI, SEARCH} and tools.isdisjoint({ARCHIVE, PREDICT}):
        hint = "knowledge"
    else:
        hint = "forecast" if tools else None
    return dict(**turn.model_dump(mode="json"), active_tab_hint=hint)


def _apply_plan(agent, state, plan):
    # Make a form solve available to subsequent conversation turns without
    # inventing a user message or replaying the solver through natural language.
    state.plan_registry[plan.plan_id] = plan
    state.previous_plan_id, state.latest_plan_id = state.latest_plan_id, plan.plan_id
    with tracing_context(enabled=False):
        agent.graph.update_state(thread_config(state.session_id), {"session": state}, as_node="persist_turn")


def create_agent_v4_app(*, db_dir=None, projects_root=None, ledger_path=None, mode="live") -> FastAPI:
    if mode not in ("offline", "live"):
        raise ValueError("请选择 offline 或 live。")
    ledger = interactive_ledger_path(db_dir, ledger_path)
    runtimes = {}
    lock = RLock()

    def runtime(selected):
        # Separate clients, shared V4 checkpoints and one reservation ledger. Never flip a shared client flag.
        with lock:
            if selected not in runtimes:
                runtimes[selected] = AgentV4(db_dir=db_dir, projects_root=projects_root,
                                             ledger_path=ledger, mode=selected)
            return runtimes[selected]

    agent = runtime(mode)
    manager = agent.manager
    research = Workbench(manager)

    @asynccontextmanager
    async def lifespan(_):
        try:
            yield
        finally:
            for instance in runtimes.values():
                instance.close()

    app = FastAPI(title="公路养护通用决策智能体 V4", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.agent = agent

    @app.middleware("http")
    async def same_origin(request, call_next):
        origin = request.headers.get("origin")
        if request.method == "POST" and origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            return JSONResponse({"detail": "请从当前工作台提交。"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                       "object-src 'none'; base-uri 'none'; frame-ancestors 'self'")
        return response

    @app.exception_handler(ValueError)
    @app.exception_handler(KeyError)
    @app.exception_handler(LLMBudgetExceeded)
    async def error(_, exc):
        status = 429 if isinstance(exc, LLMBudgetExceeded) else 404 if isinstance(exc, KeyError) else 422
        return JSONResponse({"detail": str(exc.args[0]) if isinstance(exc, KeyError) else str(exc)}, status_code=status)

    def inventory():
        # Ingest publishes metadata and Parquet together by renaming a temporary directory.
        with lock:
            custom = sorted(p.parent.name for p in manager.projects_root.glob("*/metadata.json")
                            if p.parent.name not in (ROAD, EMPTY, "_staging") and not p.parent.is_symlink()
                            and p.is_file() and not p.is_symlink())
        projects = [manager.get_project(EMPTY)]
        if default := manager.available_default():
            projects.append(default)
        return projects + [manager.get_project(pid) for pid in custom]

    def usage():
        if not ledger.is_file():
            return 0
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='calls'").fetchone():
                return 0
            return db.execute("SELECT count(*) FROM calls").fetchone()[0]

    def session_project(sid):
        project = agent.store.project_id(sid)
        if project is None:
            raise KeyError("会话不存在。")
        return project

    def session_state(sid):
        project = session_project(sid)
        meta = manager.get_project(project)
        state = agent.get_session(sid)
        if state is None:
            return SessionStateV4(session_id=sid, project_id=project, input_data_version=meta.data_version,
                                  as_of_year=max(meta.years, default=None))
        if state.project_id != project or state.input_data_version != meta.data_version:
            raise ValueError("会话绑定的项目或数据版本不符。")
        return state

    @app.get("/")
    def home():
        return RedirectResponse("/agent_v4/")

    @app.get(API + "/health")
    def health():
        config = llm_client.load_llm_settings(ROOT)
        return dict(status="ok", project_count=len(inventory()), forecast_bundle_available=CACHE.is_file(),
                    llm=dict(used=usage(), max_calls=INTERACTIVE_MAX_CALLS, default_mode=mode,
                             ready=all(config.get(k) for k in ("model", "api_key", "base_url"))))

    @app.get(API + "/projects")
    def projects():
        return dict(projects=inventory())

    @app.post(API + "/projects/upload")
    async def upload(request: Request):
        mime = request.headers.get("content-type", "")
        if mime.partition(";")[0].lower() == "application/json":
            data = await request.json()
            if not isinstance(data, dict) or not isinstance(data.get("file_path"), str):
                raise ValueError("请指定本地 file_path。")
            return await run_in_threadpool(stage, manager, data["file_path"])
        if not mime.lower().startswith("multipart/form-data"):
            raise ValueError("请以 multipart 或 JSON 上传。")
        name, content = await run_in_threadpool(multipart_file, mime, await request.body())
        return await run_in_threadpool(stage, manager, name, content)

    @app.post(PROJECT + "/confirm_mapping")
    def confirm_mapping(project_id: str, body: Confirmation):
        with lock:
            return confirm(manager, project_id, body)

    @app.get(API + "/sessions")
    def sessions(project_id: str | None = None):
        return dict(sessions=[s for s in agent.list_sessions() if project_id is None or s["project_id"] == project_id])

    @app.post(API + "/sessions")
    def create_session(body: NewSession):
        sid = agent.create_session(body.project_id)
        return dict(session_id=sid, project_id=body.project_id)

    @app.get(SESSION)
    def session(session_id: str):
        with session_lock(agent.store.path, session_id):
            state = session_state(session_id)
            return dict(session_id=session_id, project_id=state.project_id, constraints=state.constraints(),
                        latest_plan_id=state.latest_plan_id, previous_plan_id=state.previous_plan_id,
                        turns=[_turn(t) for t in agent.get_session_history(session_id)])

    @app.post(SESSION + "/chat")
    def chat(session_id: str, body: Chat):
        selected = body.mode or mode
        with session_lock(agent.store.path, session_id):
            session_project(session_id)
            if selected == "live" and not is_identity_question(body.message) and usage() >= INTERACTIVE_MAX_CALLS:
                raise LLMBudgetExceeded("DeepSeek 交互调用额度已用完。")
            turn = runtime(selected).chat(body.message, session_id=session_id)
            return dict(**_turn(turn), constraints=session_state(session_id).constraints())

    @app.post(PROJECT + "/solve_portfolio")
    def solve(project_id: str, body: Solve, session_id: str | None = None) -> ToolReceiptV4:
        if not session_id:
            return agent.registry.execute(SOLVE, dict(project_id=project_id, **body.model_dump()))
        with session_lock(agent.store.path, session_id):
            state = session_state(session_id)
            if state.project_id != project_id:
                raise ValueError("会话与项目不匹配。")
            if state.as_of_year != max(manager.get_project(project_id).years, default=None):
                raise ValueError("试排只支持项目当前年，请先切换起报年份。")
            edits = body.model_dump(exclude_unset=True)
            for name in ("route_ids", "segment_ids", "excluded_treatments"):
                if name in edits and edits[name] is None:
                    edits[name] = []
            # Use the same scope/constraint binder as chat. Only a saved plan commits the edited state.
            state.update_context(edits)
            receipt = agent.registry.execute(SOLVE, bind_call(call(SOLVE), state, agent.registry).params)
            if pid := receipt.result.get("plan_id"):
                _, plan = PlanViews(manager, manager.get_project(project_id)).snapshot(pid)
                _apply_plan(agent, state, plan)
            return receipt

    @app.post(SESSION + "/solve")
    def solve_session(session_id: str, body: Solve) -> ToolReceiptV4:
        return solve(session_project(session_id), body, session_id)

    @app.get(PROJECT + "/strip_map")
    def strip_map(project_id: str, route_id: str | None = None, direction: str | None = None,
                  lane: str | None = None, plan_id: str | None = None):
        return research.strip(manager.get_project(project_id), route_id, direction, lane, plan_id)

    @app.get(PROJECT + "/unit/{segment_id:path}")
    def unit(project_id: str, segment_id: str, plan_id: str | None = None):
        return research.unit(manager.get_project(project_id), segment_id, plan_id)

    @app.get(PROJECT + "/forecast")
    def forecast(project_id: str, route_id: str | None = None, segment_id: str | None = None,
                 mode: Literal["auto", "archived", "archived_query", "live", "live_inference"] = "auto",
                 target_year: int | None = Query(None, gt=0)):
        return research.forecast(manager.get_project(project_id), route_id, segment_id, mode, target_year)

    @app.get(PROJECT + "/forecast_v3_2")
    def forecast_v3_2(
        project_id: str,
        segment_id: str | None = None,
        scenario: Literal["baseline", "low", "medium", "high"] = "medium",
        treatment_id: str | None = None,
        treatment_year: int | None = Query(None, ge=2026, le=2030),
        timing: Literal["pre_inspection", "post_inspection"] = "pre_inspection",
    ):
        return research.forecast_v3_2(
            manager.get_project(project_id),
            segment_id=segment_id,
            scenario=scenario,
            treatment_id=treatment_id,
            treatment_year=treatment_year,
            timing=timing,
        )

    @app.get(PROJECT + "/smaa")
    def smaa(project_id: str, route_id: str | None = None, weight_regime: str = "W_ordinal",
             top_k: int = Query(50, ge=1)):
        return research.smaa(manager.get_project(project_id), route_id, weight_regime, top_k)

    @app.get(PROJECT + "/pareto")
    def pareto(project_id: str, plan_id: str | None = None, route_id: str | None = None):
        return PlanViews(manager, manager.get_project(project_id)).pareto(plan_id, route_id)

    @app.get(PROJECT + "/voi")
    def voi(project_id: str, budget_yuan: float = Query(500000., gt=0, allow_inf_nan=False),
            route_ids: list[str] | None = Query(None), refresh: bool = False):
        routes = [r.strip() for item in route_ids or [] for r in item.split(",")]
        return research.voi(manager.get_project(project_id), budget_yuan, routes, refresh)

    @app.get(API + "/workbench/overview")
    @app.get(PROJECT + "/plans")
    def plans(project_id: str):
        meta = manager.get_project(project_id)
        _, catalog = settings(meta)
        priced = catalog["treatments"]
        methods = treatment_names() | {tid: spec.get("name", tid) for tid, spec in priced.items()}
        routes = {r: f"{name} · {code}" for r, code, name in _mounted_aliases(mounted_database())} if project_id == ROAD else {}
        return dict(**PlanViews(manager, meta).listing(), treatments=methods,
                    priced_treatments=list(priced), route_names=routes)

    @app.get(PROJECT + "/plans/compare")
    def compare(project_id: str, plan_a: str, plan_b: str):
        return PlanViews(manager, manager.get_project(project_id)).compare(plan_a, plan_b)

    @app.get(API + "/workbench/ledgers")
    @app.get(PROJECT + "/ledgers")
    def ledgers(project_id: str, plan_id: str | None = None):
        return PlanViews(manager, manager.get_project(project_id)).ledgers(plan_id)

    @app.get(API + "/workbench/ledgers/{ledger_id}")
    @app.get(PROJECT + "/ledgers/{ledger_id}")
    def ledger_file(project_id: str, ledger_id: str, plan_id: str | None = None,
                    download: Literal["0", "1"] = "0", sheet: str | None = None,
                    limit: int = Query(25, ge=1, le=1000)):
        view = PlanViews(manager, manager.get_project(project_id))
        result = view.ledger(plan_id, ledger_id, sheet, limit, download == "1")
        if download == "1":
            return FileResponse(result, filename=result.name)
        return result

    @app.get(SESSION + "/export_report")
    def report(session_id: str, format: Literal["md", "html"] = "md", plan_id: str | None = None,
               download: Literal["0", "1"] = "0"):
        with session_lock(agent.store.path, session_id):
            state = session_state(session_id)
            if plan_id:
                _, plan = PlanViews(manager, manager.get_project(state.project_id)).snapshot(plan_id)
                if not plan:
                    raise ValueError("请先求解本项目方案，再生成年度建议。")
                state.plan_registry[plan_id] = plan
                state.latest_plan_id = plan_id
            files = export_report(state, manager, agent.reports)
            path = Path(files["markdown" if format == "md" else "html"])
            mime = "text/markdown" if format == "md" else "text/html"
            if download == "1":
                return FileResponse(path, filename=path.name, media_type=mime)
            body = path.read_text()
            base = f"{API}/projects/{quote(state.project_id)}/ledgers/"
            for file in files["ledgers"]:
                name = Path(file).name
                link = f"{base}{name[:2]}?plan_id={files['plan_id']}&download=1"
                body = body.replace("ledgers/" + name, link.replace("&", "&amp;") if format == "html" else link)
            return Response(body, media_type=mime)

    app.mount("/agent_v4", StaticFiles(directory=ROOT / "app/agent_v4", html=True), name="agent_v4")
    return app
