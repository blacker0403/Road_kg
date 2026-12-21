"""Single-writer local journal. A snapshot, its cursor and a publication commit together."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

import portalocker

from ..agent_v5.orchestration_v5_4.preflight import isolated


class Problem(Exception):
    """Only explicit, public-safe error messages cross the HTTP boundary."""

    def __init__(self, code, detail):
        super().__init__(detail)
        self.code, self.detail = code, detail


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id():
    return uuid4().hex


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(data):
    return sha256(encode(data).encode("utf-8")).hexdigest()


TERMINAL = frozenset(("completed", "failed", "cancelled", "superseded"))
BINDING = ("project_id", "version", "session_id", "task_id", "revision", "turn_id", "run_id")
CHECK_VERSION = "s02-source-1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
 project TEXT PRIMARY KEY, session TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, head TEXT NOT NULL, revision INTEGER NOT NULL, ordinal INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
 ordinal INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, project TEXT NOT NULL,
 request TEXT NOT NULL UNIQUE, fingerprint TEXT NOT NULL, status TEXT NOT NULL, doc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS recent ON runs(project, ordinal);
CREATE TABLE IF NOT EXISTS events(
 run TEXT REFERENCES runs(id), seq INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(run, seq));
CREATE TABLE IF NOT EXISTS artifacts(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, version TEXT NOT NULL, run TEXT REFERENCES runs(id),
 kind TEXT NOT NULL, unit TEXT NOT NULL, year INTEGER NOT NULL, digest TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS lookup ON artifacts(project,version,kind,unit,year);
"""


class Journal:
    def __init__(self, directory: Path):
        base = isolated(directory)
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = base / "s02-runs.sqlite3"
        lock = base / "s02-runtime.lock"
        for file in (lock, self.path, *(Path(str(self.path) + s) for s in ("-wal", "-shm", "-journal"))):
            if isolated(file) != file:
                raise ValueError("本机工作目录不能使用链接文件。")
        # Prevent a second process from recovering jobs that are still in flight.
        self.lease = portalocker.Lock(str(lock), mode="a", timeout=0)
        self.lease.acquire()
        try:
            with self.tx() as db:
                db.executescript(_SCHEMA)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.lease.release()

    @contextmanager
    def tx(self, *, write=True):
        db = sqlite3.connect(self.path, timeout=6, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def load(db, project, rid):
        entry = db.execute("SELECT doc FROM runs WHERE project=? AND id=?", (project, rid)).fetchone()
        if entry is None:
            raise Problem(404, "当前项目下没有这次运行。")
        return json.loads(entry["doc"])

    @staticmethod
    def save(db, job):
        run = job["run"]
        db.execute(
            "UPDATE runs SET status=?,doc=? WHERE id=? AND project=?",
            (run["status"], encode(job), run["run_id"], run["project_id"]),
        )

    def event(
        self, db, job, step, title, note, *, state="done", actor="编排程序", tool="", refs=(), duration=None
    ):
        run = job["run"]
        run["seq"] += 1
        event = {k: run[k] for k in BINDING}
        event.update(
            seq=run["seq"],
            step_id=step,
            at=now(),
            actor=actor,
            title=title,
            note=note,
            state=state,
            tool=tool,
            refs=list(refs),
            duration_ms=duration,
        )
        db.execute("INSERT INTO events VALUES (?,?,?)", (run["run_id"], run["seq"], encode(event)))
        self.save(db, job)

    @staticmethod
    def events(db, rid, after=0):
        rows = db.execute("SELECT body FROM events WHERE run=? AND seq>? ORDER BY seq", (rid, after))
        return [json.loads(row[0]) for row in rows]

    @staticmethod
    def publish(db, artifact, unit, year, *, archived=False):
        db.execute(
            "INSERT INTO artifacts VALUES (?,?,?,?,?,?,?,?,?)",
            (
                artifact["id"],
                artifact["project_id"],
                artifact["version"],
                None if archived else artifact["run_id"],
                artifact["kind"],
                unit,
                year,
                digest(artifact),
                encode(artifact),
            ),
        )

    @staticmethod
    def get_artifact(db, project, version, aid):
        row = db.execute(
            "SELECT * FROM artifacts WHERE project=? AND version=? AND id=?", (project, version, aid)
        ).fetchone()
        if row is None:
            raise Problem(404, "当前项目和资料版本下未找到该成果。")
        try:
            obj = json.loads(row["body"])
            valid = (
                obj["verified"] is True
                and obj["check_version"] == CHECK_VERSION
                and obj["project_id"] == project
                and obj["version"] == version
                and obj["payload"]["year"] == row["year"]
                and obj["payload"]["unit_id"] == row["unit"]
                and obj["id"] == aid
                and obj["kind"] == row["kind"]
                and digest(obj) == row["digest"]
                and obj["run_id"] == (row["run"] or "reviewed-example")
            )
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise Problem(409, "历史成果核验失败，已停止展示。")
        return obj
