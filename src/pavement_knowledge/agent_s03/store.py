"""Local, restartable review state and atomic, immutable project releases."""

from contextlib import closing, contextmanager
from hashlib import file_digest
import json
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
import sqlite3
from time import time

from ..agent_s02.journal import Problem, digest, encode, new_id, now
from ..agent_v5.orchestration_v5_4.preflight import isolated
from . import apply_edits, inspect_file
from .advice import analyze
from .review import dictionary, public, review

_SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts(
 id TEXT PRIMARY KEY, status TEXT NOT NULL, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, head INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS versions(
 project TEXT NOT NULL, version INTEGER NOT NULL, draft TEXT UNIQUE NOT NULL,
 request TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL, receipt TEXT NOT NULL,
 manifest TEXT NOT NULL, PRIMARY KEY(project,version));
CREATE TABLE IF NOT EXISTS queries(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, version INTEGER NOT NULL, doc TEXT NOT NULL,
 FOREIGN KEY(project,version) REFERENCES versions(project,version));
CREATE INDEX IF NOT EXISTS queries_by_version ON queries(project,version);
CREATE TABLE IF NOT EXISTS facts(
 project TEXT NOT NULL, version INTEGER NOT NULL, id TEXT NOT NULL, doc TEXT NOT NULL,
 PRIMARY KEY(project,version,id), FOREIGN KEY(project,version) REFERENCES versions(project,version));
"""


def event(d, stage, actor="本机", status="completed", target=None):
    d["events"].append(
        dict(
            seq=len(d["events"]) + 1,
            time=now(),
            stage=stage,
            actor=actor,
            status=status,
            object_id=target or d["draft_id"],
        )
    )


def _seal(d):
    return digest({k: v for k, v in d.items() if k != "seal"})


def _load(db, draft_id, revision=None, *, interrupt=False):
    row = db.execute("SELECT doc FROM drafts WHERE id=?", (draft_id,)).fetchone()
    if not row:
        raise Problem(404, "未找到本机草稿。")
    d = json.loads(row[0])
    if interrupt and d.get("analysis_pending", {}).get("revision") == revision:
        revision = d["revision"]
    if revision is not None and (d["status"] != "active" or d["revision"] != revision):
        raise Problem(409, "草稿已变化或已结束，请重读草稿。")
    return d


def _save(db, d):
    db.execute(
        """INSERT INTO drafts VALUES (?,?,?) ON CONFLICT(id) DO UPDATE
                  SET doc=excluded.doc,status=excluded.status""",
        (d["draft_id"], d["status"], encode(d)),
    )


def _head(db, project):
    row = db.execute("SELECT head FROM projects WHERE id=?", (project,)).fetchone()
    return row[0] if row else 0


def _receipt(db, draft_id):
    result = db.execute("SELECT receipt FROM versions WHERE draft=?", (draft_id,)).fetchone()
    if not result:
        raise Problem(404, "该草稿尚无入库回执。")
    return json.loads(result[0])


def snapshot(db, project, version):
    if version == 0:
        return dict(facts=[], files=[], sheets=[], dictionary={})
    result = db.execute(
        "SELECT manifest FROM versions WHERE project=? AND version=?", (project, version)
    ).fetchone()
    if not result:
        raise Problem(404, "项目或版本不存在。")
    manifest = json.loads(result[0])
    facts = [
        json.loads(row[0])
        for row in db.execute(
            "SELECT doc FROM facts WHERE project=? AND version=? ORDER BY rowid", (project, version)
        )
    ]
    if digest(facts) != manifest["facts_digest"]:
        raise Problem(409, "已发布资料校验失败，请检查版本。")
    return manifest | {"facts": facts}


def _advance(d, stage, actor="本机", **kwargs):
    for field in ("secret", "seal", "expires_at", "analysis_pending"):
        d.pop(field, None)
    d.update(revision=d["revision"] + 1, preview=None)
    event(d, stage, actor, **kwargs)


def _summary(view):
    # Version lists and receipts never embed original cells, row lists, or complete ranges.
    return {k: v for k, v in view["summary"].items() if k not in {"coverage", "corrections"}}


class Store:
    def __init__(self, directory, model=None):
        self.root = isolated(directory)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.originals = isolated(self.root / "originals")
        self.originals.mkdir(mode=0o700, exist_ok=True)
        self.path = self.root / "s03.sqlite3"
        for suffix in ("", "-wal", "-shm", "-journal"):
            isolated(Path(str(self.path) + suffix))
        self.model = model
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(_SCHEMA)

    def close(self):
        """Connections are scoped to each transaction."""

    @contextmanager
    def transaction(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def catalog(self):
        with self.transaction() as db:
            projects = [dict(row) for row in db.execute("SELECT id AS project_id,name,head FROM projects")]
            drafts = [
                dict(row)
                for row in db.execute("""
                SELECT id AS draft_id,json_extract(doc,'$.name') AS name,
                       json_extract(doc,'$.project_id') AS project_id,status
                FROM drafts WHERE status='active' ORDER BY rowid DESC""")
            ]
            return dict(projects=projects, drafts=drafts)

    def create(self, name=None, project_id=None, restore_version=None):
        with self.transaction(True) as db:
            if project_id:
                row = db.execute("SELECT name,head FROM projects WHERE id=?", (project_id,)).fetchone()
                if not row:
                    raise Problem(404, "未找到正式项目。")
                name, head = row
                if restore_version and restore_version >= head:
                    raise Problem(409, "请选择早于当前版本的资料。")
            else:
                if not name.strip():
                    raise Problem(422, "请填写项目名。")
                head, project_id = 0, new_id()
            d = dict(
                draft_id=new_id(),
                project_id=project_id,
                name=name.strip(),
                base_version=head,
                restore_version=restore_version,
                revision=0,
                files=[],
                sheets=[],
                status="active",
                preview=None,
                analysis=None,
                events=[],
            )
            event(d, "创建恢复草稿" if restore_version else "创建导入草稿", "用户")
            _save(db, d)
            return public(d)

    def read(self, draft_id, page, size):
        with self.transaction() as db:
            return public(_load(db, draft_id), page, size)

    def _path(self, file_id, name):
        suffix = Path(name).suffix.lower()
        if (
            not re.fullmatch("[0-9a-f]{32}", file_id)
            or suffix not in {".csv", ".xlsx"}
            or re.search(r"[/\\:\x00-\x1f]", name)
            or self.originals.resolve() != self.originals
        ):
            raise Problem(422, "请上传单个 XLSX 或 UTF-8 CSV 原件，不要附带路径。")
        return self.originals / (file_id + suffix)

    def verify(self, files):
        paths = {}
        for meta in files:
            path = self._path(meta["file_id"], meta["name"])
            try:
                if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                    raise ValueError
                with path.open("rb") as stream:
                    if file_digest(stream, "sha256").hexdigest() != meta["sha256"]:
                        raise ValueError
            except (OSError, ValueError):
                raise Problem(409, "原件缺失或摘要变化，请核对本机原件。") from None
            paths[meta["file_id"]] = path
        return paths

    def upload(self, draft_id, revision, name, data):
        file_id = new_id()
        path = self._path(file_id, name)
        with self.transaction(True) as db:
            d = _load(db, draft_id, revision)
            if d["restore_version"]:
                raise Problem(409, "恢复草稿不接收新原件。")
            base = snapshot(db, d["project_id"], d["base_version"])
            with path.open("xb") as stream:
                stream.write(data)
            try:
                path.chmod(0o400)
                inventory = inspect_file(path, file_id, name, base["dictionary"])
                d["sheets"].extend(inventory.pop("sheets"))
                d["files"].append(inventory)
                d["analysis"] = None
                _advance(d, "A1 盘点", target=file_id)
                _save(db, d)
            except Exception:
                path.unlink(missing_ok=True)
                raise
            return public(d)

    def analyze(self, draft_id, revision):
        # Claim this revision durably before the first physical call. Lost HTTP
        # responses, concurrent clients and restarts cannot replay that claim.
        with self.transaction(True) as db:
            d = _load(db, draft_id, revision)
            if not d["sheets"] or d["restore_version"]:
                raise Problem(422, "请先盘点原件。")
            if d.get("analysis_pending", {}).get("expires_at", 0) > time():
                raise Problem(409, "此轮分析正在进行，可重读进度或继续手动核对。")
            self.verify(d["files"])
            _advance(d, "A2 字段分析", status="running")
            d["analysis_pending"] = dict(revision=revision, expires_at=int(time()) + 300)
            d["analysis"] = None
            _save(db, d)
            claimed = d["revision"]

        def check_current():
            with self.transaction() as db:
                _load(db, draft_id, claimed)

        # The network call holds no database lock. Editing or cancelling also
        # invalidates the claim before subsequent calls and before persistence.
        result = analyze(self.model, d["sheets"], check_current)
        with self.transaction(True) as db:
            d = _load(db, draft_id, claimed)
            d["analysis"] = result
            _advance(
                d,
                "A2 字段分析",
                "内网 Qwen" if result["model_calls"] else "本机",
                status="fallback" if result["failures"] else "completed",
            )
            _save(db, d)
            return public(d)

    def edit(self, draft_id, revision, sheet_id, edits, batch):
        with self.transaction(True) as db:
            d = _load(db, draft_id, revision, interrupt=True)
            d["sheets"] = apply_edits(d["sheets"], sheet_id, edits, batch=batch)
            _advance(d, "修改字段与行决定", "用户", target=sheet_id)
            _save(db, d)
            return public(d)

    def cancel(self, draft_id, revision):
        with self.transaction(True) as db:
            d = _load(db, draft_id, revision, interrupt=True)
            d["status"] = "cancelled"
            _advance(d, "取消草稿", "用户", status="cancelled")
            _save(db, d)
            return public(d)

    def preflight(self, draft_id, revision):
        with self.transaction(True) as db:
            d = _load(db, draft_id, revision)
            project = d["project_id"]
            d["base_version"] = _head(db, project)
            base = snapshot(db, project, d["base_version"])
            restored = snapshot(db, project, d["restore_version"]) if d["restore_version"] else None
            self.verify((restored or base)["files"])
            paths = self.verify(d["files"])
            _advance(d, "A3 恢复预检" if restored else "A3 全量预检")
            d["preview"] = review(d, paths, base, restored)
            key = None
            if d["preview"]["can_confirm"]:
                key = token_urlsafe(32)
                d.update(secret=digest(key), expires_at=int(time()) + 900)
                d["seal"] = _seal(d)
            _save(db, d)
            return public(d) | {"confirmation": key}

    def confirm(self, draft_id, project_id, confirmation, request_id):
        fingerprint = digest([draft_id, project_id, confirmation, "confirm"])
        with self.transaction(True) as db:
            prior = db.execute(
                "SELECT fingerprint,receipt FROM versions WHERE request=?", (request_id,)
            ).fetchone()
            if prior:
                if not compare_digest(fingerprint, prior[0]):
                    raise Problem(409, "该请求编号已用于其他确认。")
                return json.loads(prior[1])
            d = _load(db, draft_id)
            if (
                d["status"] != "active"
                or d["project_id"] != project_id
                or not d.get("secret")
                or not compare_digest(d["secret"], digest(confirmation))
                or time() >= d["expires_at"]
                or _head(db, project_id) != d["base_version"]
                or d["seal"] != _seal(d)
            ):
                raise Problem(409, "草稿、项目基版或确认凭据已失效，请重新预检。")
            view = d["preview"]
            base = snapshot(db, project_id, d["restore_version"] or d["base_version"])
            files = base["files"] + d["files"]
            self.verify(files)
            version = d["base_version"] + 1
            receipt = dict(
                draft_id=draft_id,
                project_id=project_id,
                name=d["name"],
                version=version,
                base_version=d["base_version"],
                restore_version=d["restore_version"],
                time=now(),
                summary=_summary(view),
                changes=view["changes"],
            )
            manifest = dict(
                files=files,
                sheets=base["sheets"] + d["sheets"],
                facts_digest=digest(view["facts"]),
                dictionary=dictionary(base["dictionary"], d["sheets"]),
                issues=view["issues"],
                summary=view["summary"],
            )
            db.execute(
                """INSERT INTO projects VALUES(?,?,?) ON CONFLICT(id)
                          DO UPDATE SET head=excluded.head""",
                (project_id, d["name"], version),
            )
            db.execute(
                "INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
                (project_id, version, draft_id, request_id, fingerprint, encode(receipt), encode(manifest)),
            )
            db.executemany(
                "INSERT INTO facts VALUES(?,?,?,?)",
                ((project_id, version, f["id"], encode(f)) for f in view["facts"]),
            )
            d["status"] = "published"
            _advance(d, "确认并发布版本", "用户", target=project_id)
            _save(db, d)
            return receipt

    def receipt(self, draft_id):
        with self.transaction() as db:
            return _receipt(db, draft_id)

    def versions(self, project):
        with self.transaction() as db:
            rows = db.execute(
                "SELECT receipt FROM versions WHERE project=? ORDER BY version DESC", (project,)
            )
            result = [json.loads(row[0]) for row in rows]
            if not result:
                raise Problem(404, "没有对应的已发布项目。")
            return dict(versions=result)

    def version(self, project, version, page, size):
        with self.transaction() as db:
            data = snapshot(db, project, version)
            self.verify(data["files"])
            view = {key: data[key] for key in ("facts", "issues", "summary", "files")}
            return dict(
                project_id=project, version=version, **public({"preview": view}, page, size)["preview"]
            )
