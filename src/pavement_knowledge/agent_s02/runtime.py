"""S02 request binding, single-owner execution and durable step checkpoints."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from pathlib import Path
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..agent_v5.orchestration_v5_4.privacy import private_payload
from . import VERSION, delivery, planner
from .facts import FactStore
from .journal import Journal, Problem, TERMINAL, digest, encode, new_id, now


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    project_id: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=64)
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")
    question: str = Field(min_length=1, max_length=1200)
    unit_id: str = Field(min_length=1, max_length=64)
    year: int = Field(ge=1900, le=2200)
    intent: Literal["ask", "open", "trace", "steps", "forecast", "assessment", "fact"] = "ask"
    reference_run_id: str | None = Field(None, min_length=1, max_length=80)
    artifact_id: str | None = Field(None, min_length=1, max_length=80)
    source_id: str | None = Field(None, min_length=1, max_length=80)

    @model_validator(mode="after")
    def checked(self):
        if private_payload(self.question) or "\x00" in self.question:
            raise ValueError("问题包含不适合保存的内容。")
        if self.source_id and self.intent != "trace":
            raise ValueError("请通过原行入口指定来源。")
        if self.artifact_id and self.intent not in {"trace", "open"}:
            raise ValueError("请通过成果入口查看指定版本。")
        return self


@dataclass(frozen=True)
class Action:
    title: str
    actor: str
    tool: str = ""


ACTIONS = {
    "plan": Action("识别本轮委托", "主 Agent"),
    "B1": Action("查询 PCI 实测记录", "本地 DuckDB", "B1"),
    "check": Action("独立核验范围与原值", "原表核验器"),
    "B4": Action("定位检测原表", "原表追溯工具", "B4"),
    "F1": Action("查找已有成果", "成果检索工具", "F1"),
    "steps": Action("回看工作步骤", "事件记录库", "F1"),
}
TOOLS = ("B1", "B4", "F1")
DIRECT = {"fact": "B1", "trace": "B4", "open": "F1", "steps": "F1", "forecast": "F1", "assessment": "F1"}


class Workbench:
    """One service owns its journal. Blocking model and data reads never hold its transaction."""

    def __init__(self, state_dir: Path, *, model=None, facts=None, grants=None):
        self.facts = facts or FactStore(state_dir)
        self.model = model
        self.catalog = {p["id"]: p for p in self.facts.projects()}
        self.grants = grants if grants is not None else {key: TOOLS for key in self.catalog}
        self.db = Journal(state_dir)
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="s02-read")
        # The trial transport is serial. Waiting for it must not occupy read workers.
        self.proposals = ThreadPoolExecutor(max_workers=1, thread_name_prefix="s02-model")
        try:
            self._recover()
        except BaseException:
            self.close()
            raise

    def _schedule(self, job):
        model_turn = self.model and job["todo"][:1] == ["plan"] and job["prepared"].get("catalog")
        executor = self.proposals if model_turn else self.pool
        executor.submit(self._drive, job["run"]["project_id"], job["run"]["run_id"])

    def close(self):
        self.proposals.shutdown(wait=True)
        self.pool.shutdown(wait=True)
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def projects(self):
        return [p for pid, p in self.catalog.items() if self.grants.get(pid)]

    def authorize(self, pid, version=None, tools=()):
        project = self.catalog.get(pid)
        rights = self.grants.get(pid, ())
        if not project or not rights or not set(tools).issubset(rights):
            raise Problem(403, "没有访问该项目或操作的权限。")
        if version is not None and project["version"] != version:
            raise Problem(409, "资料版本已变化，请重新选择项目。")
        return project

    def _recover(self):
        with self.db.tx() as db:
            for p in self.projects():
                db.execute(
                    "INSERT OR IGNORE INTO sessions(project,session) VALUES (?,?)", (p["id"], new_id())
                )
            item = delivery.assessment_example()
            if (
                "west" in self.catalog
                and not db.execute("SELECT 1 FROM artifacts WHERE id=?", (item["id"],)).fetchone()
            ):
                self.db.publish(db, item, "all", 2025, archived=True)
            # An unknown in-flight outcome must never be replayed automatically, especially a billed call.
            for row in db.execute(
                "SELECT doc FROM runs WHERE status IN "
                "('running','queued','pause_requested','cancel_requested')"
            ).fetchall():
                job = json.loads(row[0])
                run = job["run"]
                uncertain = (
                    job.get("inflight") == "plan"
                    and run["mode"] == "qwen"
                    and bool(job["prepared"].get("catalog"))
                )
                if uncertain:
                    run["requests"] = None
                if run["status"] == "cancel_requested":
                    self._stop(db, job, "cancelled")
                elif job.get("inflight"):
                    note = "模型请求数请以试用账本为准。" if uncertain else "请核对记录后重新提交。"
                    self._fail(db, job, "上次运行意外中断，未自动重试。" + note)
                else:
                    self._pause(db, job)

    def _reference(self, db, req):
        """Preserve the conversational parent and the last explicitly referenced result separately."""
        parent = reference = None
        if req.reference_run_id:
            parent = self.db.load(db, req.project_id, req.reference_run_id)["run"]
            self.authorize(req.project_id, parent["version"], parent["tools"])
            reference = parent
            # A steps-only turn creates a receipt, not a new fact. Never walk past a
            # failed lookup, an explicit scope change or a request for another product.
            if parent.get("context_run_id"):
                reference = self.db.load(db, req.project_id, parent["context_run_id"])["run"]
                self.authorize(req.project_id, reference["version"], reference["tools"])
                if any(
                    reference[k] != parent[k]
                    for k in ("task_id", "session_id", "unit_id", "year", "revision")
                ):
                    raise Problem(409, "回看记录与所指任务不一致。")
        if req.artifact_id:
            obj = self.db.get_artifact(db, req.project_id, req.version, req.artifact_id)
            if reference and reference["artifact_id"] != req.artifact_id:
                raise Problem(409, "指定成果与引用轮次不符。")
            if req.source_id and not any(
                r["source_id"] == req.source_id for r in obj["payload"].get("rows", ())
            ):
                raise Problem(404, "该来源不属于指定成果。")
            if not parent and obj["kind"] == "fact":
                parent = reference = self.db.load(db, req.project_id, obj["run_id"])["run"]
        elif req.source_id and not parent:
            raise Problem(422, "查看原行须指定成果或轮次。")
        return parent, reference

    def _prepare(self, req, project, reference, authority):
        unit, year = req.unit_id, req.year
        if reference and req.intent in ("open", "trace", "steps"):
            unit, year = reference["unit_id"], reference["year"]
        if req.intent != "ask":
            kind = req.intent if req.intent in {"steps", "forecast", "assessment"} else "fact"
            return dict(
                actions=[DIRECT[req.intent]],
                kind=kind,
                origin="local",
                calls=0,
                year=year,
                unit_id=unit,
                clarification="",
            )
        focus = reference and reference.get("focus_unit_id")
        same = reference and (unit, year) == (reference["unit_id"], reference["year"])
        has_fact = bool(reference and reference.get("artifact_kind") == "fact" and same)
        context = dict(
            as_of_year=project["as_of_year"],
            unit_id=focus if same and focus else unit,
            year=year,
            has_fact=has_fact,
            has_history=reference is not None,
            target_kind=reference.get("target_kind") if reference else None,
            units=project["units"],
            project_name=project["name"],
            route=project["route"],
            years=project["years"],
            other_projects=[p["name"] for p in self.projects() if p != project],
        )
        p = planner.prepare(req.question, context=context, allowed=authority)
        if p["kind"] == "steps" and same:
            p.update(unit_id=unit, year=year)
        # A row selection narrows a new fact query. Reopening keeps the signed
        # table intact, and B4 retrieves the exact selected physical source.
        if same and focus and p["actions"] and "B1" not in p["actions"] and p["unit_id"] == focus:
            p.update(unit_id=unit)
        return p

    @staticmethod
    def _activate(db, run):
        # A late planner must never reclaim a more recent revision of the same task.
        db.execute(
            "INSERT INTO tasks VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "head=excluded.head,revision=excluded.revision,ordinal=excluded.ordinal "
            "WHERE tasks.ordinal < excluded.ordinal",
            (run["task_id"], run["run_id"], run["revision"], run["ordinal"]),
        )

    @staticmethod
    def _scope(project, unit, year):
        if year not in project["years"] or unit not in {"all", *(u["id"] for u in project["units"])}:
            raise Problem(422, "所选路段或年份不属于当前确认版本。")

    def submit(self, req: RunRequest):
        pid, version = req.project_id, req.version
        project = self.authorize(pid, version, [DIRECT[req.intent]] if req.intent in DIRECT else ())
        self._scope(project, req.unit_id, req.year)
        request = req.model_dump()
        fingerprint = digest(request)
        with self.db.tx() as db:
            prior = db.execute(
                "SELECT id,fingerprint FROM runs WHERE request=?", (req.request_id,)
            ).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise Problem(409, "请求号已用于其他内容。")
                return dict(run_id=prior["id"], created=False)
            parent, reference = self._reference(db, req)
            session = db.execute("SELECT session FROM sessions WHERE project=?", (pid,)).fetchone()
            if not session:
                raise Problem(403, "没有可用的项目会话。")
            authority = tuple(t for t in TOOLS if t in self.grants[pid])
            prepared = self._prepare(req, project, reference, authority)
            unit, year = prepared["unit_id"] or req.unit_id, prepared["year"] or req.year
            revision = parent["revision"] if parent else 1
            if parent and "B1" in prepared.get("catalog", prepared["actions"]):
                head = db.execute("SELECT revision FROM tasks WHERE id=?", (parent["task_id"],)).fetchone()
                changed = (unit, year) != (reference["unit_id"], reference["year"])
                if changed or reference["status"] not in TERMINAL or (head and head[0] > revision):
                    revision = max(revision, head[0] if head else 0) + 1
            rid = new_id()
            run = dict(
                project_id=pid,
                version=version,
                session_id=session["session"],
                turn_id=new_id(),
                task_id=parent["task_id"] if parent else new_id(),
                revision=revision,
                run_id=rid,
                parent_run_id=parent["run_id"] if parent else None,
                question=req.question,
                status="queued",
                turn_status="pending",
                task_status="pending",
                created_at=now(),
                answer="",
                artifact_id=None,
                source_id=None,
                requests=0,
                seq=0,
                unit_id=unit,
                year=year,
                program_version=VERSION,
                mode="qwen" if self.model else "offline",
                origin="local",
                tools=[],
                tool_count=0,
                request_limit=2,
            )
            job = dict(
                run=run,
                request=request,
                work={},
                todo=["plan"],
                inflight=None,
                authority=list(authority),
                prepared=prepared,
                reference=reference["run_id"] if reference else None,
                has_fact=bool(
                    reference
                    and reference.get("artifact_kind") == "fact"
                    and (req.unit_id, req.year) == (reference["unit_id"], reference["year"])
                ),
                producing="B1" in prepared["actions"],
            )
            cursor = db.execute(
                "INSERT INTO runs(id,project,request,fingerprint,status,doc) VALUES(?,?,?,?,?,?)",
                (rid, pid, req.request_id, fingerprint, "queued", encode(job)),
            )
            run["ordinal"] = cursor.lastrowid
            if job["producing"]:
                self._activate(db, run)
            self.db.event(
                db,
                job,
                "bind",
                "绑定项目与资料版本",
                f"{project['name']} · {version} · 只读",
                actor="授权服务",
            )
        self._schedule(job)
        return dict(run_id=rid, created=True)

    def history(self, pid):
        project = self.authorize(pid)
        with self.db.tx(write=False) as db:
            data = db.execute("SELECT doc FROM runs WHERE project=? ORDER BY ordinal DESC", (pid,))
            history = []
            for entry in data:
                run = json.loads(entry[0])["run"]
                if run["version"] != project["version"] or not set(run["tools"]).issubset(self.grants[pid]):
                    continue
                if run["artifact_id"]:
                    try:
                        self.db.get_artifact(db, pid, run["version"], run["artifact_id"])
                    except Problem:
                        # A broken reference must never surface cached claims as a checked answer.
                        run = run | dict(
                            answer="历史成果核验失败。",
                            status="failed",
                            turn_status="failed",
                            task_status="blocked",
                            artifact_id=None,
                            source_id=None,
                        )
                history.append(run)
            return history

    def read(self, pid, rid, after=0):
        self.authorize(pid)
        with self.db.tx(write=False) as db:
            run = self.db.load(db, pid, rid)["run"]
            self.authorize(pid, run["version"], run["tools"])
            obj = (
                self.db.get_artifact(db, pid, run["version"], run["artifact_id"])
                if run["artifact_id"]
                else None
            )
            source = delivery.source_in(self.facts, obj, run["source_id"]) if run["source_id"] else None
            return dict(run=run, events=self.db.events(db, rid, after), artifact=obj, source=source)

    def artifact(self, pid, aid, **filters):
        project = self.authorize(pid, tools=("F1",))
        with self.db.tx(write=False) as db:
            obj = self.db.get_artifact(db, pid, project["version"], aid)
        return delivery.view(obj, **filters)

    def source(self, pid, aid, source_id):
        project = self.authorize(pid, tools=("B4",))
        with self.db.tx(write=False) as db:
            obj = self.db.get_artifact(db, pid, project["version"], aid)
        return delivery.source_in(self.facts, obj, source_id)

    def control(self, pid, rid, action):
        self.authorize(pid)
        schedule = False
        with self.db.tx() as db:
            job = self.db.load(db, pid, rid)
            run = job["run"]
            self.authorize(pid, run["version"], run["tools"])
            status = run["status"]
            if status in TERMINAL:
                return status
            if action == "pause" and status in ("queued", "running"):
                run["status"] = "pause_requested"
                self.db.event(
                    db, job, "pause", "已请求暂停", "等待当前步骤返回。", state="running", actor="用户"
                )
            elif action == "cancel" and status != "cancel_requested":
                run.update(status="cancel_requested", task_status="cancel_requested")
                self.db.event(
                    db, job, "cancel", "已请求取消", "等待执行端确认。", state="running", actor="用户"
                )
                if not job["inflight"]:
                    self._stop(db, job, "cancelled")
            elif action == "resume" and status == "paused":
                run.update(status="queued", task_status="pending")
                self.db.event(
                    db, job, f"resume-{run['seq']}", "继续上次工作", "从已保存的回执开始。", actor="用户"
                )
                schedule = True
            elif action not in {"pause", "cancel", "resume"}:
                raise Problem(422, "未知的控制动作。")
            result = run["status"]
        if schedule:
            self._schedule(job)
        return result

    def _pause(self, db, job):
        job["run"].update(status="paused", task_status="paused")
        job["checkpoint"] = self._receipt(job)
        self.db.event(db, job, "pause", "已暂停", "保留已完成的步骤，尚未发布。", state="paused")

    @staticmethod
    def _receipt(job):
        run = job["run"]
        return digest(
            [
                run[key]
                for key in (
                    "project_id",
                    "version",
                    "session_id",
                    "task_id",
                    "revision",
                    "run_id",
                    "unit_id",
                    "year",
                    "tools",
                    "requests",
                )
            ]
            + [job[key] for key in ("work", "todo", "request", "authority", "prepared", "reference")]
        )

    def _close_pending(self, db, job, except_key):
        last = {e["step_id"]: e for e in self.db.events(db, job["run"]["run_id"])}
        for key, event in last.items():
            if event["state"] == "running" and key != except_key:
                self.db.event(
                    db,
                    job,
                    key,
                    event["title"],
                    "已中止，未采纳该步骤的返回内容。",
                    state="cancelled",
                    actor=event["actor"],
                    tool=event["tool"],
                )

    def _stop(self, db, job, status):
        cancelled = status == "cancelled"
        title = "已取消" if cancelled else "已被新任务替代"
        self._close_pending(db, job, "cancel" if cancelled else None)
        job["run"].update(
            status=status, turn_status=status, task_status=status, answer=title + "，未发布成果。"
        )
        job.update(work={}, todo=[], inflight=None)
        self.db.event(
            db,
            job,
            "cancel" if cancelled else "supersede",
            title,
            "已停止后续工作，旧成果保持不变。",
            state="cancelled",
        )

    def _fail(self, db, job, reason):
        run = job["run"]
        key = job["inflight"] or "delivery"
        action = ACTIONS.get(key, Action("核对交付", "编排程序"))
        self._close_pending(db, job, key)
        run.update(status="failed", turn_status="failed", task_status="blocked", answer=reason)
        job.update(work={}, todo=[], inflight=None)
        self.db.event(
            db, job, key, action.title, reason, state="failed", actor=action.actor, tool=action.tool
        )

    def _gate(self, db, job, *, after=False):
        run = job["run"]
        if run["status"] in TERMINAL or run["status"] == "paused" or (job["inflight"] and not after):
            return False
        if run["status"] == "cancel_requested":
            self._stop(db, job, "cancelled")
            return False
        pid = run["project_id"]
        self.authorize(pid, run["version"], run["tools"])
        if job["producing"]:
            head = db.execute("SELECT head FROM tasks WHERE id=?", (run["task_id"],)).fetchone()
            if not head or head[0] != run["run_id"]:
                self._stop(db, job, "superseded")
                return False
        if "checkpoint" in job and job.pop("checkpoint") != self._receipt(job):
            raise Problem(409, "暂停记录核验失败，未继续执行。")
        if not after and run["status"] == "pause_requested":
            self._pause(db, job)
            return False
        return True

    def _drive(self, pid, rid):
        while True:
            job = None
            try:
                with self.db.tx() as db:
                    job = self.db.load(db, pid, rid)
                    if not self._gate(db, job):
                        return
                    if not job["todo"]:
                        self._finish(db, job)
                        return
                    key = job["todo"][0]
                    action = ACTIONS[key]
                    if action.tool:
                        self.authorize(pid, job["run"]["version"], (action.tool,))
                        job["run"]["tool_count"] += 1
                    job["inflight"] = key
                    job["run"].update(status="running", task_status="running")
                    self.db.event(
                        db,
                        job,
                        key,
                        action.title,
                        "处理中",
                        actor=action.actor,
                        tool=action.tool,
                        state="running",
                    )
                t = time.monotonic()
                note, refs, state = self._execute(key, job)
                elapsed = round(1000 * (time.monotonic() - t))
                # Reload the durable control state. Never overwrite it with the worker's stale copy.
                with self.db.tx() as db:
                    current = self.db.load(db, pid, rid)
                    run = current["run"]
                    if key == "plan":
                        run.update(
                            requests=job["work"]["plan"]["calls"], origin=job["work"]["plan"]["origin"]
                        )
                        if (
                            run["status"] != "cancel_requested"
                            and not current["producing"]
                            and "B1" in job["work"]["plan"]["actions"]
                        ):
                            current["producing"] = True
                            self._activate(db, run)
                    if not self._gate(db, current, after=True):
                        return
                    if key == "plan":
                        proposal = job["work"]["plan"]
                        run.update(
                            tools=proposal["actions"],
                            target_kind=proposal["kind"],
                            unit_id=proposal["unit_id"] or run["unit_id"],
                            year=proposal["year"] or run["year"],
                        )
                    current.update(work=job["work"], todo=job["todo"][1:], inflight=None)
                    self.db.event(
                        db,
                        current,
                        key,
                        action.title,
                        note,
                        actor=action.actor,
                        tool=action.tool,
                        state=state,
                        refs=refs,
                        duration=elapsed,
                    )
                    if run["status"] == "pause_requested":
                        self._pause(db, current)
                        return
            except Exception as exc:
                # Keep physical request costs even when publication loses its authorization.
                receipt = job and job["work"].get("plan")
                with self.db.tx() as db:
                    job = self.db.load(db, pid, rid)
                    if job["run"]["status"] in TERMINAL:
                        return
                    if receipt:
                        job["run"].update(requests=receipt["calls"], origin=receipt["origin"])
                    if job["run"]["status"] == "cancel_requested":
                        self._stop(db, job, "cancelled")
                    else:
                        reason = (
                            exc.detail if isinstance(exc, Problem) else "本轮执行或核验失败，未发布新成果。"
                        )
                        self._fail(db, job, reason)
                return

    def _finish(self, db, job):
        # This is the publication transaction. The gate above has rechecked the head,
        # data version, rights and cancellation under the same SQLite write lock.
        run, work = job["run"], job["work"]
        turn_status, task_status, answer = delivery.compose(work)
        obj = work.get("artifact")
        if obj:
            if "B1" in run["tools"]:
                if (
                    work.get("checked") != digest(obj)
                    or obj["run_id"] != run["run_id"]
                    or not obj["verified"]
                ):
                    raise Problem(409, "未通过成果核验。")
                self.db.publish(db, obj, run["unit_id"], run["year"])
            else:
                original = self.db.get_artifact(db, run["project_id"], run["version"], obj["id"])
                if original != obj:
                    raise Problem(409, "历史成果已经变化，已停止交付。")
            run.update(artifact_id=obj["id"], artifact_kind=obj["kind"])
        if work.get("source"):
            run.update(source_id=work["source"]["source_id"], focus_unit_id=work["source"]["unit_id"])
        if work["plan"]["kind"] == "steps" and work.get("steps") and job["reference"]:
            ref = self.db.load(db, run["project_id"], job["reference"])["run"]
            if all(ref[k] == run[k] for k in ("version", "task_id", "revision", "unit_id", "year")):
                run["context_run_id"] = ref["run_id"]
        run.update(status="completed", turn_status=turn_status, task_status=task_status, answer=answer)
        job.update(work={}, todo=[], inflight=None)
        title = {
            "answered": "交付核验结果",
            "displayed": "展示已有记录",
            "not_found": "未找到目标成果",
            "clarify": "需要补充条件",
        }[turn_status]
        self.db.event(
            db,
            job,
            "delivery",
            title,
            f"工具 {run['tool_count']} 次 · 模型请求 {run['requests']} 次",
            state="warning" if turn_status in ("not_found", "clarify") else "done",
            refs=[x for x in (run["artifact_id"], run["source_id"]) if x],
        )

    def _proposal(self, job):
        run = job["run"]
        self.authorize(run["project_id"], run["version"], job["prepared"]["actions"])
        allowed = tuple(t for t in job["authority"] if t in self.grants[run["project_id"]])
        context = dict(
            has_fact=job["has_fact"],
            has_history=bool(job["reference"]),
            session_id=run["session_id"],
            turn_idx=run["ordinal"],
        )
        return planner.resolve(
            job["request"]["question"], job["prepared"], context=context, allowed=allowed, model=self.model
        )

    def _plan(self, job):
        run = job["run"]
        p = self._proposal(job)
        actions = p["actions"]
        job["work"]["plan"] = p
        if (
            tuple(actions)
            not in (
                (),
                ("B1",),
                ("B4",),
                ("F1",),
                ("B1", "B4"),
                ("B1", "F1"),
                ("B4", "F1"),
                ("B1", "B4", "F1"),
            )
            or not set(actions).issubset(job["authority"])
            or not 0 <= p["calls"] <= 2
            or p["kind"] not in ("fact", "assessment", "steps", "forecast")
            or p["kind"] != "fact"
            and actions != ["F1"]
        ):
            raise Problem(403, "无法执行未授权的动作。")
        if actions:
            project = self.authorize(run["project_id"], run["version"], actions)
            self._scope(project, p["unit_id"], p["year"])
        for code in actions:
            if code == "F1" and (p["kind"] == "steps" or len(actions) > 1):
                job["todo"].append("steps")
            else:
                job["todo"].append(code)
            if code == "B1":
                job["todo"].append("check")
        mode = {"local": "本地解析", "qwen": "Qwen 原生工具选择", "fallback": "模型未完成选取，已转本地"}[
            p["origin"]
        ]
        note = " → ".join(actions) if actions else "目标或范围待明确"
        return (
            f"{mode} · {note} · 模型请求 {p['calls']} 次",
            [],
            ("warning" if not actions or p["origin"] == "fallback" else "done"),
        )

    def _lookup(self, job):
        run, req, work = job["run"], job["request"], job["work"]
        pid, version, year = run["project_id"], run["version"], run["year"]
        kind = work["plan"]["kind"]
        with self.db.tx(write=False) as db:
            if kind in ("forecast", "assessment"):
                entry = db.execute(
                    "SELECT id FROM artifacts WHERE project=? AND version=? AND year=? "
                    "AND kind='assessment' ORDER BY rowid DESC LIMIT 1",
                    (pid, version, year),
                ).fetchone()
                if kind == "forecast":
                    if entry:
                        self.db.get_artifact(db, pid, version, entry[0])
                    work["miss"] = (
                        "只找到资料评估，未生成五年预测表。"
                        if entry
                        else "当前项目和资料版本没有对应记录，未生成五年预测表。"
                    )
                    return
                if not entry:
                    work["miss"] = "没有找到该年度的资料评估，未生成新评估。"
                    return
                aid = entry[0]
            else:
                aid = req["artifact_id"]
                if not aid and job["reference"]:
                    parent = self.db.load(db, pid, job["reference"])["run"]
                    self.authorize(pid, parent["version"], parent["tools"])
                    aid = parent["artifact_id"]
                    if parent.get("focus_unit_id") and not req["source_id"]:
                        work["focus_source"] = parent["source_id"]
                if not aid and not job["reference"]:
                    entry = db.execute(
                        "SELECT a.id FROM artifacts a JOIN runs r ON a.run=r.id "
                        "WHERE a.project=? AND a.version=? AND a.unit=? AND a.year=? "
                        "AND a.kind='fact' ORDER BY r.ordinal DESC LIMIT 1",
                        (pid, version, run["unit_id"], year),
                    ).fetchone()
                    aid = entry[0] if entry else None
                if not aid:
                    work["miss"] = "尚未找到这次查询的成果。请先查询对应路段的 PCI。"
                    return
            obj = self.db.get_artifact(db, pid, version, aid)
            data = obj["payload"]
            if data["year"] != year or (obj["kind"] == "fact" and data["unit_id"] != run["unit_id"]):
                work["miss"] = "引用结果与当前路段或年份不一致，请选择原记录或重新查询。"
                return
            if obj["kind"] != kind and not (req["intent"] == "open" and req["artifact_id"]):
                work["miss"] = "这条记录只有资料评估，没有对应的 PCI 查询成果。"
                return
            if obj["kind"] != "fact" and "B4" in run["tools"]:
                work["miss"] = "这条记录只有评估，没有可定位的检测原行。"
                return
            work["artifact"] = obj
            if req["intent"] == "ask" and work.get("focus_source") and run["tools"] == ["F1"]:
                work["focused_row"] = next(r for r in data["rows"] if r["source_id"] == work["focus_source"])

    def _execute(self, key, job):
        if key == "plan":
            return self._plan(job)
        run, work = job["run"], job["work"]
        pid = run["project_id"]
        scope = pid, run["version"], run["unit_id"], run["year"]
        if key == "B1":
            work["candidate"] = self.facts.query(*scope)
            return f"{run['year']} 年 · 已读取选定范围，待核验", [], "done"
        if key == "check":
            data = work.pop("candidate")
            self.facts.verify(*scope, data)
            work["artifact"] = delivery.fact_artifact(run, data)
            work["checked"] = digest(work["artifact"])
            return (
                f"核对 {data['total']} 个单元 · {data['valid']} 个实测值",
                [],
                "done" if data["valid"] == data["total"] else "warning",
            )
        if key == "steps":
            own = len(run["tools"]) > 1
            target = run["run_id"] if own else run["parent_run_id"]
            if not target:
                work["miss"] = "当前没有可回看的工作记录。"
                return work["miss"], [], "warning"
            with self.db.tx(write=False) as db:
                prior = self.db.load(db, pid, target)["run"]
                self.authorize(pid, prior["version"], prior["tools"])
                events = self.db.events(db, target)
            work["prior_status"] = prior["task_status"]
            work["steps"], count = delivery.step_summary(events)
            return f"读取了 {count} 项步骤回执", [target], "done"
        if "artifact" not in work:
            self._lookup(job)
        if "miss" in work:
            return work["miss"], [], "warning"
        obj = work["artifact"]
        if key == "B4":
            rows = obj["payload"]["rows"]
            source_id = job["request"]["source_id"] or work.get("focus_source")
            if not source_id and len(rows) != 1:
                return "多条原行，可按单元分别查看。", [], "warning"
            src = delivery.source_in(self.facts, obj, source_id or rows[0]["source_id"])
            work["source"] = src
            return "已核对工作表、行与列。", [src["source_id"]], "done"
        return f"已读取{obj['title']}，未重新计算。", [obj["id"]], "done"
