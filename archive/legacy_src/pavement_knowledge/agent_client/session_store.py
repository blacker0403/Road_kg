"""Transactional task log. One local task per thread, with immutable submitted revisions."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from getpass import getuser
from hashlib import sha256

from pavement_knowledge.agent import h4_store

from .task_state import Problem, TaskTurn, digest, encode, header, uid


def now():
    return datetime.now(UTC).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY, thread_id TEXT UNIQUE NOT NULL,
    owner TEXT NOT NULL, series TEXT NOT NULL, plan TEXT NOT NULL, binding TEXT NOT NULL,
    title TEXT NOT NULL, revision INTEGER NOT NULL, seq INTEGER NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revisions (
    task_id TEXT REFERENCES tasks ON DELETE CASCADE, revision INTEGER NOT NULL,
    turn_id TEXT UNIQUE NOT NULL, execution_id TEXT UNIQUE NOT NULL,
    state TEXT NOT NULL, command TEXT NOT NULL, context TEXT NOT NULL, memory TEXT NOT NULL,
    pending TEXT, response TEXT, PRIMARY KEY(task_id, revision)
);
CREATE TABLE IF NOT EXISTS requests (
    owner TEXT, series TEXT, namespace TEXT, request_id TEXT, payload_hash TEXT NOT NULL,
    task_id TEXT REFERENCES tasks ON DELETE CASCADE, receipt TEXT NOT NULL,
    PRIMARY KEY(owner, series, namespace, request_id)
);
CREATE TABLE IF NOT EXISTS events (
    task_id TEXT REFERENCES tasks ON DELETE CASCADE, seq INTEGER, revision INTEGER,
    event_id TEXT UNIQUE NOT NULL, occurred_at TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(task_id, seq)
);
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY, view_id TEXT UNIQUE NOT NULL, task_id TEXT REFERENCES tasks ON DELETE CASCADE,
    revision INTEGER, scope TEXT, size INTEGER, sha TEXT NOT NULL, body BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS by_task ON artifacts(task_id,revision);
CREATE TABLE IF NOT EXISTS operations (
    task_id TEXT REFERENCES tasks ON DELETE CASCADE, revision INTEGER, action_id TEXT,
    action_hash TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT,
    PRIMARY KEY(task_id, revision, action_id)
);
PRAGMA user_version=1;
"""


class SessionStore:
    def __init__(self, ws, directory):
        self.ws = ws
        self.owner, self.series = getuser(), ws.series
        self.path = directory / "sessions.sqlite3"
        version = ws.folder.name
        self.binding = {
            "plan": version,
            "cutoff": ws.s["fact_cutoff"],
            "decision": ws.s["decision_date"],
            "year": ws.year,
            "scope_hash": digest(sorted(ws.routes)),
            "manifest_hash": sha256((ws.folder / "manifest.json").read_bytes()).hexdigest(),
        }
        with closing(sqlite3.connect(self.path)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                raise ValueError("不支持的会话库版本，已停止写入。")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def transaction(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _check_owner(self):
        if getuser() != self.owner or self.ws.series != self.series:
            raise Problem()

    def _task(self, db, task_id, *, writable=False):
        self._check_owner()
        row = db.execute(
            """SELECT t.*,r.state,r.turn_id,r.execution_id,r.command,r.context,r.memory,r.pending
            FROM tasks t JOIN revisions r USING(task_id,revision)
            WHERE task_id=? AND owner=? AND series=?""",
            (task_id, self.owner, self.series),
        ).fetchone()
        if not row:
            raise Problem()
        if writable:
            self.check_plan(row["plan"])
            if json.loads(row["binding"]) != self.binding:
                raise Problem("计划绑定发生变化。请新建对话并重新选取范围。", 409)
        return row

    def check_plan(self, plan):
        self._check_owner()
        if plan != self.binding["plan"] or not self.ws.current():
            raise Problem("原计划已变更。请重启服务，在当前版本新建对话并重新选择范围。", 409)
        if (
            sha256((self.ws.folder / "manifest.json").read_bytes()).hexdigest()
            != self.binding["manifest_hash"]
        ):
            raise Problem("计划摘要已变化，请重新核对。", 409)

    def _verify_read(self, row):
        binding = json.loads(row["binding"])
        try:
            _, chain = h4_store._journal(self.ws.root, self.series)
            if not any(
                v["principal"] == self.owner
                and v["plan_id"] == row["plan"]
                and v["manifest_hash"] == binding["manifest_hash"]
                for v in chain
            ):
                raise Problem()
            if binding != self.binding or not self.ws.current():
                # Historical access is independent of the current plan head.
                h4_store.open_plan(self.ws.root, row["plan"], self.owner)
        except (ValueError, OSError, KeyError, h4_store.Rejected):
            raise Problem("原登记版无法验证，已停止读取。", 409) from None

    def threads(self):
        self._check_owner()
        with self.transaction() as db:
            rows = db.execute(
                """SELECT task_id,thread_id,title,plan,revision,state,updated
                FROM tasks JOIN revisions USING(task_id,revision)
                WHERE owner=? AND series=? ORDER BY updated DESC""",
                (self.owner, self.series),
            )
            return [dict(row) for row in rows]

    def _event(self, db, key, rev, payload):
        seq = db.execute(
            "UPDATE tasks SET seq=seq+1,updated=? WHERE task_id=? RETURNING seq", (now(), key)
        ).fetchone()[0]
        db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)", (key, seq, rev, uid(), now(), encode(payload)))
        return seq

    def snapshot(self, key, after=0):
        with self.transaction() as db:
            task = self._task(db, key)
            self._verify_read(task)
            if after < 0 or after > task["seq"]:
                raise Problem("会话进度已变化，请重新载入。", 409)
            events = [
                dict(
                    **json.loads(r["payload"]),
                    seq=r["seq"],
                    event_id=r["event_id"],
                    occurred_at=r["occurred_at"],
                    revision=r["revision"],
                    turn_id=r["turn_id"],
                )
                for r in db.execute(
                    """SELECT e.*,r.turn_id FROM events e JOIN revisions r USING(task_id,revision)
                            WHERE task_id=? AND seq>? ORDER BY seq""",
                    (key, after),
                )
            ]
            return {
                "schema_version": 1,
                "task_id": key,
                "thread_id": task["thread_id"],
                "title": task["title"],
                "revision": task["revision"],
                "latest_seq": task["seq"],
                "state": task["state"],
                "binding": json.loads(task["binding"]),
                "context": json.loads(task["context"]),
                "pending": json.loads(task["pending"]) if task["pending"] else None,
                "events": events,
                "read_only": json.loads(task["binding"]) != self.binding or not self.ws.current(),
            }

    def submit(self, task_id, verb, cmd):
        self._check_owner()
        namespace = task_id or "create"
        fingerprint = digest([verb, cmd.model_dump()])
        unique = (self.owner, self.series, namespace, cmd.request_id)
        with self.transaction(True) as db:
            seen = db.execute(
                """SELECT * FROM requests WHERE owner=? AND series=? AND namespace=?
                              AND request_id=?""",
                unique,
            ).fetchone()
            if seen:
                if seen["payload_hash"] != fingerprint:
                    raise Problem("同一请求号的内容不同，请重新核对。", 409)
                return json.loads(seen["receipt"]), False
            self.check_plan(cmd.plan)
            if task_id:
                task = self._task(db, task_id, writable=True)
                rev, thread = task["revision"], task["thread_id"]
                if rev != cmd.expected_revision:
                    raise Problem(f"对话已更新至第 {rev} 轮，已保留另一窗口的结果。请刷新后再提交。", 409)
                state = task["state"]
                context, memory = json.loads(task["context"]), json.loads(task["memory"])
            else:
                if cmd.expected_revision or verb != "turns":
                    raise Problem("新会话的初始修订号应为 0。", 409)
                task_id, thread, rev, state = uid(), uid(), 0, None
                context, memory = {"route": "", "ref": "", "recent": [], "budget": None}, []
                db.execute(
                    "INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        task_id,
                        thread,
                        self.owner,
                        self.series,
                        cmd.plan,
                        encode(self.binding),
                        cmd.label()[:36],
                        0,
                        0,
                        now(),
                    ),
                )
            if verb == "cancel":
                if state not in ("running", "accepted", "waiting_input"):
                    raise Problem("本轮已结束，无需再次取消。", 409)
                db.execute(
                    "UPDATE revisions SET state='cancelled',pending=NULL WHERE task_id=? AND revision=?",
                    (task_id, rev),
                )
                seq = self._event(
                    db,
                    task_id,
                    rev,
                    {
                        "type": "pause",
                        "state": "cancelled",
                        "message": "已取消，已保存的成果可查看。已发出的请求仍可能计费。",
                    },
                )
            else:
                response = None
                if verb == "resume":
                    pending = json.loads(task["pending"] or "{}")
                    choices = {x["id"]: x["name"] for x in pending.get("choices", [])}
                    if (
                        state != "waiting_input"
                        or pending.get("question_id") != cmd.question_id
                        or cmd.choice not in choices
                    ):
                        raise Problem("待选问题已变化或该选项无效。", 409)
                    command = json.loads(task["command"])
                    response = {
                        "question_id": cmd.question_id,
                        "choice": cmd.choice,
                        "kind": pending["kind"],
                        "label": choices[cmd.choice],
                        "execution_id": task["execution_id"],
                    }
                    db.execute(
                        "UPDATE revisions SET state='completed',pending=NULL WHERE task_id=? AND revision=?",
                        (task_id, rev),
                    )
                    self._event(db, task_id, rev, {"type": "resolved", "name": choices[cmd.choice]})
                    label = "继续 · " + choices[cmd.choice]
                else:
                    if verb == "amend":
                        if state not in ("accepted", "running", "waiting_input"):
                            raise Problem("本轮已结束，请作为下一条要求发送。", 409)
                        db.execute(
                            "UPDATE revisions SET state='cancelled',pending=NULL WHERE task_id=? AND revision=?",
                            (task_id, rev),
                        )
                        self._event(
                            db,
                            task_id,
                            rev,
                            {
                                "type": "pause",
                                "event": "cancelled",
                                "message": "已按补充要求结束本轮。已核结果仅归原范围。",
                            },
                        )
                        context["amended_from"] = rev
                    elif state in ("accepted", "running", "waiting_input"):
                        raise Problem("本轮尚未结束。请先完成选择或取消。", 409)
                    command, label = cmd.model_dump(), cmd.label()
                turn = TaskTurn.model_validate(command)
                if turn.route is not None:
                    try:
                        self.ws.scope(turn.route)
                    except ValueError:
                        raise Problem("范围不在当前底册中。", 422) from None
                    if turn.route != context["route"]:
                        context, memory = {"route": turn.route, "ref": "", "recent": [], "budget": None}, []
                if turn.ref is not None:
                    context["ref"] = turn.ref
                if context["ref"] and self.ws.units.get(context["ref"], {}).get(
                    "route_id"
                ) not in self.ws.scope(context["route"]):
                    raise Problem("选中的单元不在本次范围内。", 422)
                if turn.selection:
                    v = self._artifact(db, task_id, turn.selection.artifact_id, turn.selection.view_id)
                    if v["scope"] != context["route"] or v["plan"] != cmd.plan:
                        raise Problem("原表与本次范围或版本不同，请重新选择。", 409)
                    if turn.selection.annual_filter:
                        from .specialists.delivery import annual_page

                        annual_page(v, page=turn.selection.page, **turn.selection.annual_filter.model_dump())
                    elif (turn.selection.page - 1) * v["page_size"] >= max(v["row_count"], 1):
                        raise Problem("页码超出原表范围。", 422)
                if turn.register_edit:
                    edit = turn.register_edit
                    parent = self._artifact(db, task_id, edit.parent)
                    if (
                        parent["tool"] != "check_register"
                        or parent["scope"] != context["route"]
                        or parent["plan"] != cmd.plan
                        or parent.get("register_meta", {}).get("version") != edit.version
                    ):
                        raise Problem("项目库版本或范围不一致。请打开原成果再操作。", 409)
                if turn.scenario and turn.scenario.parent_scenario_ref:
                    parent = self._artifact(db, task_id, turn.scenario.parent_scenario_ref)
                    if (
                        parent["tool"] != "scenario"
                        or parent["scope"] != context["route"]
                        or parent["plan"] != cmd.plan
                    ):
                        raise Problem("父情景与当前范围或计划不同，不能沿用。", 409)
                rev += 1
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?,NULL,?)",
                    (
                        task_id,
                        rev,
                        uid(),
                        uid(),
                        "accepted",
                        encode(command),
                        encode(context),
                        encode(memory),
                        encode(response) if response else None,
                    ),
                )
                db.execute("UPDATE tasks SET revision=? WHERE task_id=?", (rev, task_id))
                seq = self._event(
                    db, task_id, rev, {"type": "accepted", "question": label, "local": bool(turn.action)}
                )
            receipt = {"task_id": task_id, "thread_id": thread, "revision": rev, "first_seq": seq}
            db.execute(
                "INSERT INTO requests VALUES(?,?,?,?,?,?,?)", (*unique, fingerprint, task_id, encode(receipt))
            )
            return receipt, True

    def _artifact(self, db, key, artifact_id=None, view_id=None):
        row = db.execute(
            """SELECT * FROM artifacts WHERE task_id=? AND
            (artifact_id=? OR ? IS NULL) AND (view_id=? OR ? IS NULL)""",
            (key, artifact_id, artifact_id, view_id, view_id),
        ).fetchone()
        if not row:
            raise Problem()
        if sha256(row["body"]).hexdigest() != row["sha"]:
            raise Problem("原表内容摘要不符，无法恢复。", 409)
        value = json.loads(row["body"])
        if (value["view_id"], value["artifact_id"], value["revision"], value["scope"]) != (
            row["view_id"],
            row["artifact_id"],
            row["revision"],
            row["scope"],
        ):
            raise Problem("成果绑定已变化。", 409)
        return value

    def artifact_task(self, artifact_id):
        with self.transaction() as db:
            row = db.execute("SELECT task_id FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()
            if not row:
                raise Problem()
            self._task(db, row[0])
            return row[0]

    def artifact(self, *, key=None, artifact_id=None, view_id=None):
        with self.transaction() as db:
            if not key:
                owner = db.execute(
                    "SELECT task_id FROM artifacts WHERE artifact_id=?", (artifact_id,)
                ).fetchone()
                if not owner:
                    raise Problem()
                key = owner[0]
            task = self._task(db, key)
            self._verify_read(task)
            value = self._artifact(db, key, artifact_id, view_id)
            if value["plan"] != task["plan"]:
                raise Problem("成果与原计划不匹配。", 409)
            return value

    def views(self, key, route):
        with self.transaction() as db:
            self._task(db, key)
            return [
                r[0]
                for r in db.execute(
                    """SELECT view_id FROM artifacts WHERE task_id=? AND scope=? AND size>0
                                             ORDER BY rowid DESC""",
                    (key, route),
                )
            ]

    def revision(self, key, rev):
        with self.transaction() as db:
            self._task(db, key)
            r = db.execute("SELECT * FROM revisions WHERE task_id=? AND revision=?", (key, rev)).fetchone()
            if not r:
                raise Problem()
            return dict(r)

    def _running(self, db, key, rev, *, writable=True):
        task = self._task(db, key, writable=writable)
        if task["revision"] != rev or task["state"] not in ("accepted", "running"):
            raise Problem("本轮已结束或已取消。", 409)
        return task

    def emit(
        self, key, rev, event, *, state="running", context=None, memory=None, artifact=None, recovery=False
    ):
        """The event and its referenced table become visible together, before the next model step."""
        payload = encode(artifact).encode() if artifact else None
        with self.transaction(True) as db:
            task = self._running(db, key, rev, writable=not recovery)
            if artifact:
                db.execute(
                    "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?)",
                    (
                        artifact["artifact_id"],
                        artifact["view_id"],
                        key,
                        rev,
                        artifact["scope"],
                        artifact["row_count"],
                        sha256(payload).hexdigest(),
                        payload,
                    ),
                )
                db.execute(
                    "INSERT INTO operations VALUES(?,?,?,?,?,?)",
                    (
                        key,
                        rev,
                        "tool:" + str(event["number"]),
                        digest([artifact["operation"], context]),
                        "ok",
                        artifact["artifact_id"],
                    ),
                )
                event = dict(**event, result=header(artifact))
            db.execute(
                """UPDATE revisions SET state=?, context=?,memory=?,pending=?
                    WHERE task_id=? AND revision=?""",
                (
                    state,
                    encode(context) if context is not None else task["context"],
                    encode(memory) if memory is not None else task["memory"],
                    encode(event) if state == "waiting_input" else None,
                    key,
                    rev,
                ),
            )
            self._event(db, key, rev, dict(**event, state=state))

    def model_call(self, key, rev, n, status, card=None, receipt=None):
        with self.transaction(True) as db:
            self._running(db, key, rev)
            action_id = "model:" + str(n)
            if status == "reserved":
                db.execute(
                    "INSERT INTO operations VALUES(?,?,?,?,?,NULL)",
                    (key, rev, action_id, digest(card), status),
                )
            else:
                db.execute(
                    """UPDATE operations SET status=?, receipt=COALESCE(?,receipt) WHERE task_id=? AND revision=?
                    AND action_id=? AND status='reserved'""",
                    (("reserved" if status == "billed" else status), receipt, key, rev, action_id),
                )

    def recovery(self):
        with self.transaction() as db:
            return [
                dict(r)
                for r in db.execute(
                    """SELECT r.* FROM revisions r JOIN tasks t USING(task_id,revision)
                WHERE owner=? AND series=? AND state IN ('accepted','running','waiting_input')""",
                    (self.owner, self.series),
                )
            ]

    def operations(self, key, rev):
        with self.transaction() as db:
            self._task(db, key)
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM operations WHERE task_id=? AND revision=? ORDER BY rowid", (key, rev)
                )
            ]

    def thread(self, thread_id):
        self._check_owner()
        with self.transaction() as db:
            row = db.execute(
                "SELECT task_id FROM tasks WHERE owner=? AND series=? AND thread_id=?",
                (self.owner, self.series, thread_id),
            ).fetchone()
            if not row:
                raise Problem()
            return row[0]

    def delete(self, key):
        with self.transaction(True) as db:
            self._task(db, key)
            ids = [r[0] for r in db.execute("SELECT execution_id FROM revisions WHERE task_id=?", (key,))]
            db.execute("DELETE FROM tasks WHERE task_id=?", (key,))
            return ids
