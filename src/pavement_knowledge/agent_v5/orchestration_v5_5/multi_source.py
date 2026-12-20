"""Private upload tickets and immutable, versioned collections of confirmed worksheets."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from shutil import copyfile
from tempfile import TemporaryDirectory
from time import time
from uuid import uuid4

import portalocker

from pavement_knowledge.core.hashing import sha256 as file_hash
from .. import EMPTY, ROAD
from .. import data_onboarding as onboarding
from ..orchestration_v5_4.preflight import isolated
from ..project_management import ProjectConflict, available_name
from ..schemas import ProjectMetadata
from .history import encode
from .import_advice import analyze, propose
from .import_checks import TableSizeError, check_project_identity, excel_cells
from .private_qwen import database
from .project_assessment import assess
from .sheet_import import SheetImportError, check_sheet, inspect_file
from .source_union import combine_sources
from .sources import PROJECT_MIB, _file, _read_table

_UUID = re.compile("[a-f0-9]{32}")
_SHA = re.compile("[a-f0-9]{64}")
TTL = 24 * 3600
TRACE = ("原行号", "原文件", "工作表", "文件物理行号", "原表行号", "来源编号", "来源编号集",
         "来源定位", "来源数量", "冲突字段", "合并待核")


class StaleVersion(ValueError):
    """A newer import won the race. No modifications to the old session."""


def _child(root, name):
    path = root / name
    if not name or Path(name).name != name or path.is_symlink() or path.resolve().parent != root:
        raise ValueError("项目文件须位于独立目录。")
    return path


def _checked(path, digest):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1 or file_hash(path) != digest:
        raise ValueError("原件或联合视图与归档摘要不一致。")
    return path


def _write(path, records):
    with path.open("x", encoding="utf-8") as f:
        for record in records:
            f.write(encode(record) + "\n")
    path.chmod(0o400)
    return file_hash(path)


def _digest(manifest):
    raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def manifest(meta):
    if not meta.overrides.get("union_v1"):
        return None
    data = meta.history_coverage["source_union"]
    if ((data["project_id"], data["version"]) != (meta.project_id, meta.data_version)
            or _digest(data) != meta.source_sha256):
        raise ValueError("项目版本与来源清单不符。")
    return data


def public_sources(meta):
    data = manifest(meta)
    if data:
        return [{k: part[k] for k in ("source_id", "filename", "sheet_name", "years", "row_count",
                                      "stake_unit", "sha256")} | {"header_rows":part["overrides"].get(
                                          "survey_header_v1",{}).get("rows",1)} for part in data["sources"]]
    if not meta.source_file:
        return []
    return [dict(source_id="S001", filename=meta.source_file, sheet_name=meta.overrides.get("sheet_name"),
                 years=meta.history_coverage.get("raw_attached", {}).get("years",meta.years),
                 row_count=meta.history_coverage.get("observations",meta.unit_count)
                           + meta.import_issues.get("excluded_observations",0),
                 stake_unit=meta.overrides.get("stake_unit"), sha256=meta.source_sha256)]


class ImportStore:
    """Only the final directory rename or head replacement makes a version discoverable."""
    def __init__(self, owner):
        self.owner, self.manager = owner, owner.manager
        self.index = isolated(owner.root / "imports.sqlite3")
        self.lock = isolated(owner.root / "imports.lock")
        with database(self.index) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tickets(id TEXT PRIMARY KEY, filename TEXT,
                       sha TEXT, created REAL)""")

    @contextmanager
    def locked(self):
        try:
            with portalocker.Lock(isolated(self.lock), mode="a", timeout=30):
                yield
        except portalocker.exceptions.LockException:
            raise StaleVersion("当前有其他导入正在处理，请稍后刷新再试。") from None

    def _ticket(self, ticket):
        if not _UUID.fullmatch(ticket):
            raise SheetImportError("临时凭据无效，请重新选择文件。")
        with database(self.index) as db:
            row = db.execute("SELECT filename, sha, created FROM tickets WHERE id=?", (ticket,)).fetchone()
        if not row or row[2] < time() - TTL:
            raise SheetImportError("预览已过期或已提交，请重新选择文件。")
        folder = _child(_child(self.owner.root, "incoming"), ticket)
        try:
            return _checked(_child(folder, row[0]), row[1]), row[1]
        except (OSError, ValueError):
            raise SheetImportError("临时文件已变化，请重新选择原件。") from None

    def _discard(self, ids=()):
        # Never recursively delete an unregistered directory or follow an uploaded path.
        with database(self.index) as db:
            expired = {r[0] for r in db.execute("SELECT id FROM tickets WHERE created<?", (time()-TTL,))}
            for key in set(ids) | expired:
                if not _UUID.fullmatch(key):
                    raise SheetImportError("临时凭据无效。")
                item = db.execute("SELECT filename FROM tickets WHERE id=?", (key,)).fetchone()
                if not item:
                    continue
                folder = _child(_child(self.owner.root, "incoming"), key)
                _child(folder, item[0]).unlink(missing_ok=True)
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
                db.execute("DELETE FROM tickets WHERE id=?", (key,))

    def discard(self, ids):
        with self.locked():
            self._discard(ids)

    def stage(self, filename, content):
        _file(filename, content, {".csv", ".xlsx"}, PROJECT_MIB)
        uid, digest = uuid4().hex, sha256(content).hexdigest()
        incoming = _child(self.owner.root, "incoming")
        incoming.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(dir=incoming) as tmp:
            src = _child(Path(tmp), filename)
            src.write_bytes(content)
            src.chmod(0o400)
            result = inspect_file(src)
            with self.locked():
                self._discard()
                dest = _child(incoming, uid)
                # Commit the ticket before exposing a durable file. A failed
                # database write then leaves only the self-cleaning staging dir.
                with database(self.index) as db:
                    db.execute("INSERT INTO tickets VALUES(?,?,?,?)", (uid,filename,digest,time()))
                try:
                    Path(tmp).rename(dest)
                except OSError:
                    with database(self.index) as db:
                        db.execute("DELETE FROM tickets WHERE id=?", (uid,))
                    raise
        return dict(upload_id=uid, filename=filename, size_bytes=len(content), **result)

    def active(self, base):
        root = self.manager.project_dir(base.project_id)
        head = _child(root, "collection.json")
        if not head.exists():
            manifest(base)
            return base
        current = ProjectMetadata.model_validate_json(head.read_bytes())
        if current.project_id != base.project_id or not manifest(current):
            raise ValueError("联合项目绑定错误。")
        return current.model_copy(update={"display_name":base.display_name, "deleted_at":base.deleted_at})

    def _version(self, pid, vid):
        if not _UUID.fullmatch(vid):
            raise ValueError("版本无效。")
        return _child(_child(self.manager.project_dir(pid), "versions"), vid)

    def _source(self, pid, entry):
        sha = entry["sha256"]
        suffix = Path(entry["filename"]).suffix.lower()
        if not _SHA.fullmatch(sha) or suffix not in (".csv", ".xlsx"):
            raise ValueError("原件登记无效。")
        folder = self._version(pid,entry["storage_version"])
        return _child(folder, sha + suffix)

    def verify(self, meta):
        data = manifest(meta)
        if not data:
            if meta.source_sha256:
                _checked(self.owner.store.source_path(meta), meta.source_sha256)
            return
        seen = set()
        for part in data["sources"]:
            path = self._source(meta.project_id, part)
            if path not in seen:
                _checked(path,part["sha256"])
                seen.add(path)

    def cached(self, meta, key):
        data = manifest(meta)
        if key not in {"rows", "review"} or not data:
            raise ValueError("未登记的视图。")
        folder = self._version(meta.project_id, meta.data_version)
        path = _checked(_child(folder,key+".jsonl"),data[key+"_sha256"])
        with path.open(encoding="utf-8") as stream:
            return [json.loads(line) for line in stream]

    def _previous(self, base):
        if not base:
            return
        data = manifest(base)
        if data:
            for item in data["sources"]:
                yield item, self._source(base.project_id,item)
        else:
            path = self.owner.store.source_path(base)
            sheet = base.overrides.get("sheet_name")
            formulas = excel_cells(path,sheet) if sheet else set()
            identity = check_project_identity(onboarding._read(path,sheet)[0], formulas)
            item = public_sources(base)[0] | dict(mapping=base.mapping, overrides=base.overrides, identity=identity)
            yield item, path

    def advise(self, *, upload_id, sheet_name, columns=None):
        with self.locked():
            path, digest = self._ticket(upload_id)
            verified = inspect_file(path)["sheets"]
            sheet = next((x for x in verified if x["sheet_name"] == sheet_name and x["selectable"]), None)
            if not sheet or (columns is not None and (len(columns) != len(set(columns)) or
                    any(c not in sheet["candidates"] for c in columns))):
                raise SheetImportError("请选择原工作表中允许分析的未匹配列。")
            _checked(path, digest)
            selected = {c:sheet["candidates"][c] for c in columns or ()}
            bound = {v.partition("@")[0] for v in sheet["mapping"].values()}
            if sheet["year_from_data"]:
                bound.add("as_of_year")
        # Never hold the publication lock while waiting for the model.
        if columns is None:
            return analyze(self.owner.client,sheet,bound)
        return propose(self.owner.client, selected, bound)

    def commit(self, *, sources, display_name=None, project_id=None, expected_version=None, preview=False):
        if preview and not project_id and not display_name:
            display_name = "本机预检"
        if not sources or project_id in (ROAD, EMPTY) or bool(project_id) == bool(display_name):
            raise SheetImportError("请指定新项目名称，或选择要追加的项目。")
        with self.locked():
            if not preview:
                self._discard()
            base = self.owner.metadata(project_id) if project_id else None
            if base and base.data_version != expected_version:
                raise StaleVersion("项目已更新，请刷新后重新核对追加内容。")
            if not base and expected_version is not None:
                raise SheetImportError("新建项目不应指定旧版本。")
            if base:
                self.verify(base)
            try:
                name = base.display_name if base else display_name if preview else available_name(self.manager,display_name)
            except ProjectConflict:
                raise SheetImportError("项目名称已使用或已保留，请另取名称或选择追加。") from None
            pid, vid = project_id or "p_"+uuid4().hex, uuid4().hex
            parent = self.owner.root if preview else self.manager.projects_root
            parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            target = self.manager.project_dir(pid)
            with TemporaryDirectory(dir=parent,prefix=".batch-") as temp:
                draft = Path(temp)/pid
                folder = draft/"versions"/vid
                folder.mkdir(mode=0o700,parents=True)
                meta = self._build(folder,base,pid,vid,name,sources,preview=preview)
                if preview:
                    return meta
                self._publish(draft,folder,meta,base,target)
            # Publication has succeeded. A deferred cleanup must not cause a second submission.
            try:
                self._discard(s["upload_id"] for s in sources)
            except (OSError,ValueError,sqlite3.Error):
                pass
            return self.owner.describe(meta)

    def _build(self, folder, base, pid, vid, name, sources, *, preview=False):
        parts, identities, selected, files, tickets = [], set(), set(), {}, {}

        def append(item, path, checked=None):
            key = (item["sha256"], item["sheet_name"])
            if key in selected:
                raise SheetImportError("工作表重复，同一原件的同一张表只能导入一次。")
            selected.add(key)
            if item.get("identity"):
                identities.add(item["identity"])
            if len(identities) > 1:
                raise SheetImportError("项目标识不一致，请按项目拆分导入。")
            sha = item["sha256"]
            if sha not in files:
                if item.get("storage_version"):
                    files[sha] = path, item["storage_version"]
                else:
                    stored = folder/(sha+path.suffix.lower())
                    copyfile(path,stored)
                    stored.chmod(0o400)
                    files[sha] = _checked(stored,sha), vid
            stored, item["storage_version"] = files[sha]
            if stored.suffix.lower() != path.suffix.lower():
                raise SheetImportError("文件格式与原件不一致。")
            single = ProjectMetadata(project_id=pid,data_source="project_parquet",data_version=vid,
                         completeness_tier="no_history",mapping=item["mapping"],overrides=item["overrides"],
                         source_sha256=sha,source_file=item["filename"])
            rows = _read_table(self.owner.store,single,path=stored,checked=checked)
            item.update(row_count=len(rows),years=sorted({r["年份"] for r in rows}))
            parts.append(item)
            return item,rows

        def inputs():
            for item, path in self._previous(base):
                yield append(item.copy(),path)
            for i, spec in enumerate(sources,1):
                try:
                    uid = spec["upload_id"]
                    if uid not in tickets:
                        tickets[uid] = self._ticket(uid)
                    path,sha = tickets[uid]
                    checked = check_sheet(path,**{k:v for k,v in spec.items() if k!="upload_id"})
                    opts = checked.overrides
                    item = dict(source_id=f"S{len(parts)+1:03d}",filename=path.name,sha256=sha,
                                sheet_name=opts.get("sheet_name"),stake_unit=opts["stake_unit"],
                                mapping=checked.mapping,overrides=opts,identity=checked.identity)
                    yield append(item,path,checked)
                    del checked
                except (SheetImportError,TableSizeError) as exc:
                    raise SheetImportError(f"第 {i} 张表：{exc}") from None
                except (ValueError,TypeError,KeyError,IndexError,OverflowError) as exc:
                    if str(exc).startswith("单元编号与年份重复"):
                        raise SheetImportError(f"第 {i} 张表内单元与年份重复或跨路线。请核对管理段和车道，指定唯一单元编号或拆表。") from None
                    raise SheetImportError(f"第 {i} 张表未通过校验，请检查路线、桩号、重复单元、年份和指标值。") from None

        rows,quality,review = combine_sources(inputs(), compact=True)
        for original,sha in tickets.values():
            _checked(original,sha)
        for sha,(stored,_) in files.items():
            _checked(stored,sha)
        if preview:
            return _cleaning_report(rows,quality,len(parts),review)
        data = dict(schema="union_v1",project_id=pid,version=vid,sources=parts,quality=quality,
                    rows_sha256=_write(folder/"rows.jsonl",rows),review_sha256=_write(folder/"review.jsonl",review))
        return ProjectMetadata(project_id=pid,display_name=name,management_version=vid,
                   data_source="project_parquet",data_version=vid,completeness_tier="no_history",
                   source_sha256=_digest(data),overrides={"union_v1":True},
                   history_coverage={"source_union":data},unit_count=len(rows),
                   years=sorted({r["年份"] for r in rows}),
                   route_ids=sorted({str(r["路线"]) for r in rows if r.get("路线")}))

    def _publish(self, draft, folder, meta, base, target):
        body = meta.model_dump_json(indent=2)
        (folder/"metadata.json").write_text(body)
        if not base:
            (draft/"metadata.json").write_text(body)
            draft.rename(target)
        else:
            if self.owner.metadata(base.project_id).data_version != base.data_version:
                raise StaleVersion("项目已更新，请刷新后重新核对追加内容。")
            head = _child(target,"collection.json")
            versions = _child(target,"versions")
            versions.mkdir(mode=0o700,exist_ok=True)
            (draft/"collection.json").write_text(body)
            folder.rename(_child(versions,meta.data_version))
            (draft/"collection.json").replace(head)


def _cleaning_report(rows, quality, source_count, review):
    """Return aggregate checks only. Neither source rows nor a durable project are needed."""
    report = assess(rows,planning=False)
    scope = report["rows"][0]
    fields = {r["指标"]:{k:v for k,v in r.items() if k.endswith("数")}
              for r in report["rows"] if r["核查项"]=="指标覆盖"}
    examples = {}
    for entry in review:
        if entry["处理类型"] != "冲突":
            continue
        key = entry["行号"],entry["字段"]
        if len(examples)==5 and key not in examples:
            break
        locations = examples.setdefault(key,[])
        if len(locations)<5:
            locations.append([entry["来源编号"],entry["文件物理行号"]])
    return dict(quality=quality,source_count=source_count,matched=scope["检测记录数"],
                years=[int(y) for y in scope["检测年份"].split("、") if y.isdecimal()],
                comparisons=scope["相邻年可比PCI对数"],excluded=scope["排除预测或补值数"],
                unlocated=scope["定位或年份不足数"],formula_missing=sum(bool(r.get("_formula_missing")) for r in rows),
                fields=fields,warnings=report["warnings"],
                conflict_examples=[dict(field=k[1],locations=loc) for k,loc in examples.items()])


def add_trace(store, meta, rows, tables, result):
    """Join by a unique local observation label, never by row position or a shared site."""
    if not manifest(meta) or not tables:
        return
    index = {str(r["行号"]):r for r in rows}
    detected = public_sources(meta)
    for _, payload in tables:
        payload["detection_sources"] = detected
        for r in payload["rows"]:
            raw = index.get(str(r.get("行号","")))
            if raw and any(k in r for k in ("原表行号","年份","路线","方向","起点m","终点m")) and all(
                    r[k] == raw[k] or str(r[k]) == str(raw[k])
                    for k in ("原表行号","年份","路线","方向","车道","起点m","终点m")
                    if k in r and k in raw):
                for k in TRACE:
                    if k in raw:
                        r.setdefault(k, raw[k])
    def appendix(title, entries):
        key = f"E{len(result['evidence'])+1}"
        note = f"{title}，共 {len(entries)} 行。"
        revision = result["source_revision"]
        result["evidence"].append(dict(id=key,title=title,summary=note,source_revision=revision,
                                      source_sha256=meta.source_sha256,material_hashes=[]))
        tables.append((title,dict(title=title,rows=entries,project_id=meta.project_id,session_id=result["session_id"],
                     source_revision=revision,source_sha256=meta.source_sha256,sources=[],source_file=None,
                     sheet=None,evidence_id=key,detection_sources=detected)))
        result["steps"].append(note)
    if any("来源定位" not in row for _,payload in tables for row in payload["rows"]) and index:
        appendix("检测范围来源索引", [{k:r[k] for k in ("行号","年份","路线","管理段","方向","车道",
                 "起点m","终点m",*TRACE) if k in r} for r in index.values()])
    review = [r for r in store.cached(meta,"review") if r["行号"] in index]
    if review:
        appendix("多表归并复核",review)
        n = sum(bool(r.get("冲突字段")) for r in index.values())
        if n:
            result["warnings"].append(f"范围内 {n} 条记录存在跨表冲突。争议字段未参与计算，原值和出处见归并复核表。")
        pending = sum(bool(r.get("合并待核")) for r in index.values())
        if pending:
            result["warnings"].append(f"范围内 {pending} 条记录的归并依据待核，已保留原记录。")
