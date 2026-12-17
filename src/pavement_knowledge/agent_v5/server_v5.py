"""Same-origin V5 workbench. Only the selected chat runtime may contact a model."""
from collections import Counter
from contextlib import asynccontextmanager, closing
from pathlib import Path
import re
import sqlite3
from threading import RLock
from typing import Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, Field
from starlette.concurrency import run_in_threadpool

from . import (history_interpolation, library_store, project_management, project_parameters, quality_targets,
               regional_materials, server_uploads)
from .regional_assessment import assessment
from .regional_forecast import hindcast, regional_projection
from .decision_inputs import settings
from .decision_loop_v1 import REVIEW
from .decision_loop_v1.goal import Goal
from .decision_loop_v1.runtime import Run, active
from .agentic_v5_3 import LIMITS
from .agentic_v5_3.candidate_store import CandidateCache
from .agentic_v5_3.loop import validate_resume
from .agentic_v5_3.schemas import DecisionMode, Resume
from .delivery import STYLE
from .planning_inputs import (ARCHIVE, COMPARE, INSPECT, LCCA, LIBRARY, PREDICT, SCREEN, SEARCH, SMAA, SOLVE, VOI,
                              _mounted_aliases, treatment_names)
from .schemas import Contract, DecayModel, ToolReceipt
from .engineering_state import session_lock
from .import_fields import LABELS
from .workbench import Workbench
from .workbench_plans import PlanViews
from . import llm_client_v5
from .config_v5 import CONFIG, EMPTY, ROAD, ROOT, WORKSPACE, Profile, RuntimeCapabilities, mounted_database
from .llm_client_v5 import LLMBudgetExceeded, interactive_ledger_path
from .orchestrator_v5 import AgentV5
from .delivery import export_report

API = "/api/v5"
PROJECT = API + "/projects/{project_id}"
SESSION = API + "/sessions/{session_id}"
MAX_CALLS = CONFIG["llm_usage"]["max_calls"]
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'self'")


class NewSession(Contract):
    project_id: str = EMPTY


class Chat(Contract):
    message: str = Field(min_length=1)
    mode: Literal["offline", "live"] | None = None
    profile: Profile | None = None
    review_goal: Goal | None = None
    expected_version: str | None = None
    decision_mode: DecisionMode | None = None
    skip_hitl_if_confirmed: bool = Field(LIMITS["skip_hitl_if_confirmed"], strict=True)


class ResumeChat(Resume):
    mode: Literal["offline", "live"] | None = None
    profile: Profile | None = None


class CandidatePreview(Contract):
    expected_version: str | None = None
    selection_digest: str | None = None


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


def _public_turn(turn):
    tools = {call.tool for call in turn.tool_calls}
    if turn.route_kind == "agentic_v5_3":
        hint = "library" if turn.recommendation else None
    elif not turn.receipts and not turn.delivery or any(r.params.get("readiness") for r in turn.receipts):
        hint = None
    elif LIBRARY in tools or REVIEW in tools:
        hint = "library"
    elif turn.intent == "delivery" or turn.delivery or INSPECT in tools:
        hint = "ledgers"
    elif COMPARE in tools:
        hint = "compare"
    elif tools & {SOLVE, SMAA, LCCA}:
        hint = "optimization"
    elif any(r.params.get("assessment") or r.result.get("model_source") in ("regional_markov", "regional_curves") for r in turn.receipts):
        hint = "region"
    elif tools & {SCREEN, VOI, SEARCH} and tools.isdisjoint({ARCHIVE, PREDICT}):
        hint = "knowledge"
    else:
        hint = "forecast" if tools else None
    return dict(**turn.model_dump(mode="json"), active_tab_hint=hint, has_engineering_receipts=bool(turn.receipts))


def _mission_state(state):
    """The committed session may differ from the attempted turn after a rollback."""
    return dict(hitl=state.v5_3_mission.checkpoint if state.v5_3_mission else None,
                candidates=state.v5_3_candidates)


def _usage(path):
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA query_only=ON")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='calls'").fetchone():
            return 0
        return db.execute("SELECT count(*) FROM calls").fetchone()[0]


def create_agent_v5_app(*, db_dir=None, projects_root=None, ledger_path=None, mode="live",
                        default_profile="pro", enable_tracing=None, trace_tags=()) -> FastAPI:
    if mode not in ("offline", "live"):
        raise ValueError("请选择 offline 或 live。")
    RuntimeCapabilities(default_profile)
    defaults = RuntimeCapabilities("offline" if mode == "offline" else default_profile)
    ledger = interactive_ledger_path(db_dir, ledger_path)
    runtimes = {}
    candidates = CandidateCache()
    lock = RLock()

    def runtime(profile):
        selected = RuntimeCapabilities(profile).mode
        key = selected, profile
        with lock:
            if key not in runtimes:
                trace = selected == "live" and db_dir is None if enable_tracing is None else enable_tracing
                runtimes[key] = AgentV5(db_dir=db_dir, projects_root=projects_root, ledger_path=ledger,
                                        mode=selected, profile=profile, enable_tracing=trace,
                                        trace_tags=("workbench", *trace_tags), candidate_cache=candidates)
            return runtimes[key]

    agent = runtime(defaults.profile)
    manager = agent.manager
    research = Workbench(manager)
    libraries = library_store.Libraries(manager)
    current_runs = {}

    @asynccontextmanager
    async def lifespan(_):
        try:
            yield
        finally:
            for instance in runtimes.values():
                instance.close()

    app = FastAPI(title="公路养护决策助手 V5.3", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.agent = agent
    app.state.runtimes = runtimes

    @app.middleware("http")
    async def same_origin(request, call_next):
        origin = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if request.method == "POST" and (
                origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}"
                or site not in (None, "same-origin", "none")):
            response = JSONResponse({"detail": "请从当前工作台提交。"}, status_code=403)
        else:
            response = await call_next(request)
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "no-referrer", "Content-Security-Policy": CSP})
        return response

    @app.exception_handler(ValueError)
    @app.exception_handler(KeyError)
    @app.exception_handler(LLMBudgetExceeded)
    async def error(_, exc):
        if isinstance(exc, project_management.ProjectConflict):
            return JSONResponse({"detail": str(exc)}, status_code=409)
        if isinstance(exc, LLMBudgetExceeded):
            return JSONResponse({"detail": "对话调用额度已用完，可切换到 Offline。"}, status_code=429)
        missing = isinstance(exc, KeyError) or str(exc).startswith("Unknown project:")
        detail = str(exc.args[0]) if isinstance(exc, KeyError) else str(exc)
        return JSONResponse({"detail": detail}, status_code=404 if missing else 422)

    def inventory():
        projects = [manager.get_project(EMPTY)]
        if default := manager.available_default():
            projects.append(default)
        trash = []
        with lock:
            for meta in project_management.imported(manager):
                if meta.deleted_at:
                    trash.append(meta.model_dump(include={"project_id", "display_name", "management_version",
                                                          "deleted_at", "years", "unit_count", "source_file"}))
                else:
                    projects.append(project_parameters.effective_metadata(manager.project_dir(meta.project_id), meta))
        return dict(projects=projects, trash=trash)

    def session_project(sid):
        if not (project := agent.store.project_id(sid)):
            raise KeyError("会话不存在。")
        return project

    @app.get("/")
    def home():
        return RedirectResponse("/agent_v5/")

    @app.get(API + "/health")
    def health():
        config = llm_client_v5.load_llm_settings(ROOT)
        return dict(status="ok", agent_version="5.3", agentic_v5_3=True,
                    project_count=len(inventory()["projects"]), capabilities=defaults.public(),
                    regional_workbench=True, planning_workbench=True, decision_review=True,
                    forecast_bundle_available=WORKSPACE["forecast_bundle"].is_file(),
                    llm=dict(used=_usage(ledger), max_calls=MAX_CALLS, default_mode=defaults.mode,
                             default_profile=defaults.profile, ready=bool(config.get("api_key") and config.get("base_url"))))

    @app.get(API + "/projects")
    def projects():
        return inventory()

    @app.post(API + "/projects/upload")
    async def upload(request: Request):
        mime = request.headers.get("content-type", "")
        kind = mime.partition(";")[0].strip().lower()
        if kind == "application/json":
            data = await request.json()
            name = data.get("file_path") if isinstance(data, dict) else None
            if not isinstance(name, str) or ".." in Path(name).parts or "\x00" in name or "\\" in name:
                raise ValueError("请指定有效的本地 file_path。")
            try:
                source = Path(name).expanduser()
                if source.is_symlink() or not source.is_file():
                    raise ValueError("请选择有效的本地文件。")
            except (OSError, RuntimeError) as exc:
                raise ValueError("无法读取指定的本地路径。") from exc
            return await run_in_threadpool(server_uploads.stage, manager, source)
        if kind != "multipart/form-data":
            raise ValueError("请以 multipart 或 JSON 上传。")
        name, content = await run_in_threadpool(server_uploads.multipart_file, mime, await request.body())
        if not name or name.startswith("~") or any(c in name for c in "/\\\x00\r\n") or not content:
            raise ValueError("请上传非空文件，文件名不可包含路径。")
        return await run_in_threadpool(server_uploads.stage, manager, name, content)

    @app.post(API + "/projects/preview_sheet")
    def preview_sheet(body: server_uploads.SheetPreview):
        return server_uploads.preview_sheet(manager, body)

    @app.post(PROJECT + "/confirm_mapping")
    def confirm_mapping(project_id: str, body: server_uploads.Confirmation):
        with lock:
            return server_uploads.confirm(manager, project_id, body)

    @app.post(API + "/projects/confirm_mapping")
    def import_named(body: server_uploads.NamedImport):
        with lock:
            return server_uploads.confirm(manager, "p_" + uuid4().hex, body)

    @app.post(PROJECT + "/rename")
    def rename_project(project_id: str, body: project_management.Rename):
        with lock:
            return project_management.change(manager, project_id, "rename", body)

    @app.post(PROJECT + "/delete")
    def delete_project(project_id: str, body: project_management.Change):
        with lock:
            return project_management.change(manager, project_id, "delete", body)

    @app.post(PROJECT + "/restore")
    def restore_project(project_id: str, body: project_management.Rename):
        with lock:
            return project_management.change(manager, project_id, "restore", body)

    @app.get(API + "/project_parameters")
    def parameter_catalog():
        return dict(catalog=project_parameters.catalogue(), planning_defaults=quality_targets.defaults())

    @app.get(PROJECT + "/parameters")
    def project_settings(project_id: str):
        meta = manager.get_project(project_id)
        if meta.data_source != "project_parquet":
            raise ValueError("请选择已导入的地区项目。")
        return dict(catalog=project_parameters.catalogue(meta), parameters=meta.parameters,
                    planning_defaults=quality_targets.defaults(),
                    expected_version=meta.parameter_version)

    @app.post(PROJECT + "/parameters")
    def update_parameters(project_id: str, body: project_parameters.ParameterChange):
        with lock:
            return project_parameters.save_parameters(manager, manager.get_project(project_id), body)

    @app.get(PROJECT + "/interpolations")
    def interpolations(project_id: str, through: int | None = None, route_id: str | None = None,
                       segment_id: str | None = None, download: bool = False):
        meta = manager.get_project(project_id)
        filters = dict(through=through, route_id=route_id, segment_id=segment_id)
        if download:
            return Response(history_interpolation.export(manager, meta, **filters), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="linear_interpolations.csv"'})
        return history_interpolation.report(manager, meta, **filters)

    @app.get(PROJECT + "/libraries")
    def library_list(project_id: str):
        return dict(libraries=libraries.index(project_id))

    @app.post(PROJECT + "/libraries/preview")
    def preview_library(project_id: str, body: library_store.Preview):
        return libraries.preview(project_id, body)

    @app.get(PROJECT + "/libraries/{library_id}")
    def library_page(project_id: str, library_id: str, year: int | None = None,
                     status: Literal["待核", "储备", "拟安排"] | None = None,
                     offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
        return libraries.page(project_id, library_id, year=year, status=status, offset=offset, limit=limit)

    @app.post(PROJECT + "/libraries/{library_id}/save")
    def save_library(project_id: str, library_id: str):
        with lock:
            return libraries.save(project_id, library_id)

    @app.get(PROJECT + "/libraries/{library_id}/download")
    def library_file(project_id: str, library_id: str):
        data, rows = libraries.read(project_id, library_id)
        name = f"maintenance_{data['origin']+1}_{data['origin']+data['horizon']}_{data['metric']}.csv"
        return Response(library_store.export(data, rows), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get(PROJECT + "/materials")
    def materials(project_id: str, q: str = ""):
        meta = manager.get_project(project_id)
        items = regional_materials.materials(manager, meta, q)
        _, choices = manager.imported_names(meta)
        return dict(items=items, regions=choices.get("region_name", []), directions=choices.get("direction_code", []),
                    topics={k: v[0] for k, v in regional_materials.TOPICS.items()})

    @app.post(PROJECT + "/materials")
    async def add_material(project_id: str, request: Request):
        meta = manager.get_project(project_id)
        mime = request.headers.get("content-type", "")
        if mime.partition(";")[0].lower() != "multipart/form-data":
            raise ValueError("请选择需要上传的地区资料。")
        fields = await run_in_threadpool(server_uploads.multipart_file, mime, await request.body(), with_scope=True)
        return await run_in_threadpool(regional_materials.add_material, manager, meta, *fields)

    @app.get(PROJECT + "/materials/{key}")
    def material_file(project_id: str, key: str):
        info, source = regional_materials.material_file(manager, manager.get_project(project_id), key)
        return FileResponse(source, filename=info["filename"], media_type="application/octet-stream")

    @app.post(PROJECT + "/materials/{key}/active")
    def set_material_active(project_id: str, key: str, active: bool):
        _, source = regional_materials.material_file(manager, manager.get_project(project_id), key)
        flag = source.parent / "withdrawn"
        if active:
            flag.unlink(missing_ok=True)
        elif not flag.exists():
            flag.touch(exist_ok=False)
        return dict(active=active)

    @app.get(PROJECT + "/assessment")
    def condition(project_id: str, route_id: str | None = None, segment_id: str | None = None,
                  as_of_year: int | None = None, region: str | None = None, direction_code: str | None = None,
                  current_review: bool = False):
        return assessment(manager, manager.get_project(project_id), route_id=route_id, segment_id=segment_id,
                          as_of_year=as_of_year, region=region, direction_code=direction_code,
                          source_detail=True, current_review=current_review)

    @app.get(PROJECT + "/countermeasures")
    def countermeasures(project_id: str):
        from .portfolio_v2.knowledge import countermeasure_book
        return countermeasure_book(manager.get_project(project_id))

    @app.get(PROJECT + "/distress")
    def distress_locations(project_id: str, key: str, as_of_year: int,
                           route_id: str | None = None, region: str | None = None,
                           segment_id: str | None = None, direction_code: str | None = None,
                           offset: int = Query(0,ge=0), limit: int = Query(30,ge=1,le=100)):
        return assessment(manager, manager.get_project(project_id), as_of_year=as_of_year, route_id=route_id,
                          direction_code=direction_code, region=region, segment_id=segment_id,
                          distress_key=key, offset=offset, limit=limit)

    @app.get(PROJECT + "/interventions")
    def interventions(project_id: str, segment_id: str, year: int | None = None,
                      decay_model: DecayModel | None = None,
                      scenario: Literal["baseline", "low", "medium", "high"] = "medium"):
        from .portfolio_v2.preview import compare
        meta = manager.get_project(project_id)
        if meta.data_source != "project_parquet":
            raise ValueError("请在已导入的地区项目中选择评定单元。")
        return compare(manager, meta, segment_id, year=year, decay_model=decay_model, traffic_scenario=scenario)

    @app.get(PROJECT + "/projection")
    def projection(project_id: str, decay_model: DecayModel | None = None, route_id: str | None = None, segment_id: str | None = None,
                   as_of_year: int | None = None, region: str | None = None, direction_code: str | None = None,
                   scenario: Literal["baseline", "low", "medium", "high"] = "medium"):
        meta = manager.get_project(project_id)
        return regional_projection(manager, meta, as_of_year or max(meta.years, default=None),
                                   route_ids=[route_id] if route_id else None, segment_ids=[segment_id] if segment_id else None,
                                   region=region, direction_code=direction_code, scenario=scenario, decay_model=decay_model)

    @app.get(PROJECT + "/hindcast")
    def prior_year_check(project_id: str, through: int, decay_model: DecayModel | None = None,
                         compare_models: bool = False):
        return hindcast(manager, manager.get_project(project_id), through, decay_model, compare_models=compare_models)

    @app.get(API + "/sessions")
    def sessions(project_id: str | None = None):
        with lock:
            deleted = {p.project_id for p in project_management.imported(manager) if p.deleted_at}
        return dict(sessions=[s for s in agent.list_sessions() if s["project_id"] not in deleted
                              and (project_id is None or s["project_id"] == project_id)])

    @app.post(API + "/sessions")
    def create_session(body: NewSession):
        return dict(session_id=agent.create_session(body.project_id), project_id=body.project_id)

    @app.get(SESSION)
    def session(session_id: str):
        with session_lock(agent.store.path, session_id):
            state = agent.session_snapshot(session_id)
            return dict(session_id=session_id, project_id=state.project_id, constraints=state.constraints(),
                        latest_plan_id=state.latest_plan_id, previous_plan_id=state.previous_plan_id,
                        **_mission_state(state),
                        turns=[_public_turn(t) for t in agent.get_session_history(session_id)])

    @app.post(SESSION + "/chat")
    def chat(session_id: str, body: Chat):
        return run_chat(session_id, body)

    def run_chat(session_id, body):
        # An explicit offline request always wins. A profile alone selects its configured mode.
        profile = body.profile or (default_profile if body.mode == "live" else defaults.profile)
        selected = runtime("offline" if body.mode == "offline" else profile)
        with session_lock(agent.store.path, session_id):
            session_project(session_id)
            # The shared ledger reserves each paid call atomically. Local tools
            # and privacy clarifications need no quota, including under Pro.
            run = Run()
            current_runs[session_id] = run
            token = active.set(run)
            try:
                if isinstance(body, ResumeChat):
                    turn = selected.resume_hitl(session_id, body, raise_on_budget=True)
                else:
                    turn = selected.chat(body.message, session_id=session_id, raise_on_budget=True,
                                         review_goal=body.review_goal, expected_version=body.expected_version,
                                         decision_mode=body.decision_mode, skip_hitl_if_confirmed=body.skip_hitl_if_confirmed)
                if run.preview and turn.verification.ok:
                    libraries.remember_review(*run.preview)
            finally:
                active.reset(token)
                current_runs.pop(session_id, None)
            state = selected.get_session(session_id)
            return _public_turn(turn) | dict(constraints=state.constraints(), **_mission_state(state))

    @app.get(SESSION + "/decision-status")
    def decision_status(session_id: str):
        state = agent.session_snapshot(session_id)
        run = current_runs.get(session_id)
        if run:
            return dict(stage=run.stage, steps=run.steps, active_skills=run.active_skills,
                        hitl=run.hitl, candidates=run.candidates)
        m = state.v5_3_mission
        turn = agent.store.latest_turn(session_id)
        return dict(stage=m.checkpoint.hitl_id if m and m.checkpoint else "",
                    steps=turn.thinking_trace if turn else [], active_skills=m.active_skills if m else [],
                    **_mission_state(state))

    @app.post(SESSION + "/hitl/resume")
    def resume_hitl(session_id: str, body: ResumeChat):
        with session_lock(agent.store.path, session_id):
            state = agent.session_snapshot(session_id)
            cp = validate_resume(state, manager.get_project(state.project_id), body)
            if body.choice in ("adopt", "preview"):
                return candidate_preview(session_id, body.candidate_id or cp.candidate_id,
                                         CandidatePreview(expected_version=body.expected_version))
            origin = next(agent.store.mission_turns(state.v5_3_mission), None)
            if not origin or origin.hitl_checkpoint != cp:
                raise ValueError("找不到原确认轮次，请重新规划。")
            # A user can opt out of model requests. Continuing cannot authorize a paid upgrade.
            profile = origin.profile
            if body.mode == "offline" or body.profile == "offline":
                profile = "offline"
            elif body.profile not in (None, profile) or (profile == "offline" and body.mode == "live"):
                raise ValueError("继续规划须沿用原确认轮次的模型，或明确选择离线模式。")
            return run_chat(session_id, body.model_copy(update={"profile": profile}))

    @app.post(SESSION + "/candidates/{candidate_id}/preview")
    def candidate_preview(session_id: str, candidate_id: str, body: CandidatePreview | None = None):
        with session_lock(agent.store.path, session_id):
            state = agent.session_snapshot(session_id)
            if body and body.expected_version is not None and state.parameter_version != body.expected_version:
                raise ValueError("参数已更新，请重新规划。")
            store = candidates.open(state, manager)
            item = store.get(candidate_id)
            if body and body.selection_digest is not None and body.selection_digest != item.card.selection_digest:
                raise ValueError("当前任务已更新，请在最新建议中打开候选。")
            candidates.remember(store)
            return libraries.open_candidate(state.project_id, item)

    @app.post(SESSION + "/reviews/{turn_idx}/preview")
    def decision_preview(session_id: str, turn_idx: int):
        with session_lock(agent.store.path,session_id):
            project = session_project(session_id)
            for turn in agent.get_session_history(session_id):
                if turn.turn_idx == turn_idx and turn.review_goal and not turn.review_plan and turn.verification.ok:
                    if turn.recommendation:
                        cid = turn.recommendation.recommended_candidate_id
                        card = next(c for c in turn.candidate_summaries if c.candidate_id == cid)
                        return candidate_preview(session_id, cid, CandidatePreview(
                            expected_version=card.parameter_version, selection_digest=card.selection_digest))
                    for receipt in turn.receipts:
                        if receipt.tool_name == REVIEW:
                            return libraries.open_review(project, receipt)
            raise KeyError("该会话本轮没有已核验的自主决策建议。")

    @app.post(PROJECT + "/solve_portfolio")
    def solve(project_id: str, body: Solve, session_id: str | None = Query(None, min_length=1)) -> ToolReceipt:
        edits = body.model_dump(exclude_unset=True)
        for name in ("route_ids", "segment_ids", "excluded_treatments"):
            if name in edits and edits[name] is None:
                edits[name] = []
        return agent.solve_portfolio(project_id, edits, session_id=session_id)

    @app.post(SESSION + "/solve")
    def solve_session(session_id: str, body: Solve) -> ToolReceipt:
        return solve(session_project(session_id), body, session_id)

    @app.get(PROJECT + "/strip_map")
    def strip_map(project_id: str, route_id: str | None = None, direction: str | None = None,
                  lane: str | None = None, plan_id: str | None = None):
        return research.strip(manager.get_project(project_id), route_id, direction, lane, plan_id)

    @app.get(PROJECT + "/unit/{segment_id:path}")
    def unit(project_id: str, segment_id: str, plan_id: str | None = None):
        return research.unit(manager.get_project(project_id), segment_id, plan_id)

    @app.get(PROJECT + "/forecast")
    def forecast(project_id: str, decay_model: DecayModel | None = None, route_id: str | None = None, segment_id: str | None = None,
                 mode: Literal["auto", "archived", "archived_query", "live", "live_inference"] = "auto",
                 target_year: int | None = Query(None, gt=0),
                 scenario: Literal["baseline", "low", "medium", "high"] = "medium"):
        if project_id == ROAD and mode in ("live", "live_inference") and not WORKSPACE["forecast_bundle"].is_file():
            raise ValueError("当前缺少冻结模型，可改用本项目的归档预测。")
        return research.forecast(manager.get_project(project_id), route_id, segment_id, mode, target_year, scenario, decay_model)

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
    def voi(project_id: str, budget_yuan: float = Query(500000., ge=0, allow_inf_nan=False),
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
        if meta.data_source == "project_parquet" and "route_name" in meta.columns:
            pairs, _ = manager.imported_names(meta)
            counts = Counter(r for r, _, _ in pairs)
            routes = {r: f"{name} · {r}" for r, _, name in pairs if counts[r] == 1}
        return dict(**PlanViews(manager, meta).listing(), treatments=methods,
                    priced_treatments=list(priced), route_names=routes,
                    import_labels={k: LABELS[k] for k in meta.columns if k in LABELS})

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

    @app.get(API + "/report.css")
    def report_style():
        return Response(STYLE + "progress{width:100%;accent-color:#147264}", media_type="text/css")

    @app.get(SESSION + "/export_report")
    def report(session_id: str, format: Literal["md", "html"] = "md", plan_id: str | None = None,
               download: Literal["0", "1"] = "0"):
        with session_lock(agent.store.path, session_id):
            # Choosing a comparison snapshot for export must not change the active chat plan.
            state = agent.session_snapshot(session_id).engineering_state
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
            if format == "html":
                body = body.replace(f"<style>{STYLE}</style>", f'<link rel="stylesheet" href="{API}/report.css">')
                body = re.sub(r'<div class="bar"><b style="width:([\d.]+)%"></b></div>',
                              r'<progress aria-label="预算使用率" max="100" value="\1"></progress>', body)
                body = re.sub(r' style="[^"]*"', "", body)
            base = f"{API}/projects/{quote(state.project_id)}/ledgers/"
            for file in files["ledgers"]:
                name = Path(file).name
                link = f"{base}{name[:2]}?plan_id={files['plan_id']}&download=1"
                body = body.replace("ledgers/" + name, link.replace("&", "&amp;") if format == "html" else link)
            return Response(body, media_type=mime)

    app.mount("/agent_v5", StaticFiles(directory=ROOT / "app/agent_v5", html=True), name="agent_v5")
    return app
