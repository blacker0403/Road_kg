"""Append-only artifact manifests. A page is always read from the sealed full result."""
from contextlib import closing, contextmanager, nullcontext
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import Literal
from uuid import uuid4

from ..agent_v5.orchestration_v5_4.privacy import private_payload
from .schemas import ArtifactMeta, ScopeBinding, canonical


def new_reference(prefix: Literal["job", "hitl", "mem"]) -> str:
    """Handles re-enter strict privacy checks on reads, evidence attachment and judging.

    Resample accidental phone-like UUIDs at creation. Never exempt incoming identifiers.
    """
    while True:
        reference = prefix + "_" + uuid4().hex
        if not private_payload(reference):
            return reference


def session_key(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", value):
        raise ValueError("无效会话标识")
    return value


def state_path(directory, name):
    root = Path(directory).expanduser().resolve()
    if root.is_relative_to(Path(__file__).resolve().parents[3]):
        raise ValueError("会话状态请选择仓库外的独立目录")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / name
    if any(Path(str(path) + suffix).is_symlink() for suffix in ("", "-journal", "-shm", "-wal")):
        raise ValueError("禁止重定向状态文件")
    return path


@contextmanager
def connect(path, *, read_only=False):
    uri = path.as_uri() + ("?mode=ro" if read_only else "?mode=rwc")
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, db:
        yield db


class ArtifactStore:
    def __init__(self, state_dir):
        self.path = state_path(state_dir, "v6_artifacts.sqlite3")
        with connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS artifacts (
                session TEXT, id TEXT, turn INTEGER, position INTEGER, meta TEXT,
                PRIMARY KEY(session,id))""")

    def put(self, session_id, *, turn, tool_name, artifact_kind, status, knowledge_kind,
            project_id, data_version, parameter_version, scope: ScopeBinding, rows, metrics, position=0, backend=None, _db=None):
        folder = self.path.parent / "artifacts" / session_key(session_id)
        if folder.is_symlink() or folder.parent.is_symlink():
            raise ValueError("禁止重定向成果目录")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        blob = canonical(rows).encode()
        digest = sha256(blob).hexdigest()
        seed = canonical([session_id, backend, project_id, data_version, parameter_version, turn, position,
                          tool_name, scope.digest, metrics, digest])
        # Background jobs attach this manifest to their terminal transition transaction.
        with (connect(self.path) if _db is None else nullcontext(_db)) as db:
            if _db is None:
                db.execute("BEGIN IMMEDIATE")
            attempt = 0
            while True:
                aid = "art_" + sha256(f"{seed}/{attempt}".encode()).hexdigest()[:16]
                path = folder / (aid + ".json")
                if not private_payload(aid) and not path.exists() and not db.execute(
                        "SELECT 1 FROM artifacts WHERE session=? AND id=?", (session_id, aid)).fetchone():
                    break
                attempt += 1
            meta = ArtifactMeta(artifact_id=aid, backend=backend, session_id=session_id, created_turn=turn,
                                tool_name=tool_name, artifact_kind=artifact_kind, status=status,
                                knowledge_kind=knowledge_kind, project_id=project_id,
                                data_version=data_version, parameter_version=parameter_version,
                                scope_digest=scope.digest, scope_summary=scope.summary(),
                                row_count=len(rows), key_metrics=metrics,
                                storage_path=str(path.relative_to(self.path.parent)), content_sha256=digest)
            with path.open("xb") as stream:
                stream.write(blob)
            db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?)",
                       (session_id, aid, turn, position, meta.model_dump_json()))
        return meta

    def list(self, session_id):
        with connect(self.path, read_only=True) as db:
            return [ArtifactMeta.model_validate_json(s) for s, in db.execute(
                "SELECT meta FROM artifacts WHERE session=? ORDER BY turn,position,rowid",
                (session_key(session_id),))]

    def committed(self, session_id, interrupted):
        """A background completion has its own atomic commit even if its submitting turn crashed."""
        metas = self.list(session_id)
        if not interrupted:
            return metas
        completed = set()
        path = state_path(self.path.parent, "v6_events.sqlite3")
        if path.is_file():
            with connect(path, read_only=True) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='jobs' AND type='table'").fetchone():
                    completed.update(db.execute("""SELECT job_id,artifact_id,backend,project_id,data_version,
                        parameter_version,scope_digest,turn FROM jobs WHERE status='completed'
                        AND thread=backend || ':' || project_id || ':' || ?""", (session_key(session_id),)))
        return [m for m in metas if m.created_turn not in interrupted or m.tool_name == "submit_background_job"
                and (m.key_metrics.get("job_id"), m.artifact_id, m.backend, m.project_id, m.data_version,
                     m.parameter_version, m.scope_digest, m.created_turn) in completed]

    def meta(self, session_id, artifact_id):
        with connect(self.path, read_only=True) as db:
            record = db.execute("SELECT meta FROM artifacts WHERE session=? AND id=?",
                                (session_key(session_id), artifact_id)).fetchone()
        if record is None:
            raise ValueError("当前会话不存在该成果")
        meta = ArtifactMeta.model_validate_json(record[0])
        if (meta.session_id, meta.artifact_id) != (session_id, artifact_id):
            raise ValueError("成果归属不符")
        return meta

    def read(self, session_id, artifact_id):
        meta = self.meta(session_id, artifact_id)
        path = self.path.parent / "artifacts" / session_id / (artifact_id + ".json")
        if path != path.resolve() or path != self.path.parent / meta.storage_path:
            raise ValueError("成果位置不符")
        blob = path.read_bytes()
        if sha256(blob).hexdigest() != meta.content_sha256:
            raise ValueError("成果 SHA-256 校验失败")
        return json.loads(blob)

    def page(self, session_id, artifact_id, *, offset=0, limit=15,
             filters=None, sort_by=None, descending=False, indexed=False):
        rows = self.read(session_id, artifact_id)
        if indexed:
            for index, row in enumerate(rows):
                row["artifact_row_index"] = index
        if filters:
            rows = [r for r in rows if all(k in r and r[k] == v for k, v in filters.items())]
        if sort_by:
            if rows and not any(sort_by in r for r in rows):
                raise ValueError("不存在该排序列")
            present = [r for r in rows if r.get(sort_by) is not None]
            def key(r):
                value = r[sort_by]
                return (0, value) if type(value) in (float, int) else (1, str(value))
            rows = sorted(present, key=key, reverse=descending) + [r for r in rows if r.get(sort_by) is None]
        return rows[offset:offset + limit], len(rows)
