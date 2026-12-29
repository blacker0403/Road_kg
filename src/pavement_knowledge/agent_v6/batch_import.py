"""Local, content-bound staging and one-shot publication of a multi-source project."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from shutil import rmtree
import stat
from tempfile import TemporaryDirectory
from threading import RLock
from time import time
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

import pandas as pd
from pydantic import BaseModel, Field, ValidationError

from ..agent_v5 import data_onboarding as onboarding, highway_grades, project_management, project_parameters
from ..agent_v5.schemas import ProjectParameters
from ..agent_v5.workspace_manager import WorkspaceManager
from . import supplemental_tables as tables

MAX_FILES = 500
MAX_FILE_BYTES = 100 * 1024**2
MAX_BATCH_BYTES = 250 * 1024**2
ROLES = {"inspection": "主检测表", **{k: v for k, v in tables.ROLES.items() if k != "inspection_append"}}
YEAR_FIELDS = {"inspection": "as_of_year", "traffic": "traffic_year", "structure": "effective_year",
               "section": "opening_year", **tables._TABLE_YEARS}
_LOCK = RLock()
_OTHER = "非表格文档（建项后可在「项目补充资料」中上传登记）"
_MISSING = "暂存批次不存在、已取消或已导入，请重新选择文件。"


class BatchImportError(ValueError):
    """Only controlled messages and validated display names may cross the HTTP boundary."""


def parse_multipart_batch(content_type, body):
    if "\r" in content_type or "\n" in content_type:
        raise BatchImportError("请使用文件选择框上传表格。")
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    try:
        message = BytesParser(policy=policy.default).parsebytes(header + body)
        if message.get_content_type() != "multipart/form-data" or message.defects:
            raise ValueError
        files, fields = [], {}
        for part in message.iter_parts():
            key = part.get_param("name", header="content-disposition")
            if key in {"file", "files"} and part.get_filename():
                files.append((part.get_filename(), part.get_payload(decode=True)))
            elif key in {"batch_token", "relative_paths"} and key not in fields:
                fields[key] = part.get_payload(decode=True).decode()
            else:
                raise ValueError
        paths = json.loads(fields["relative_paths"]) if "relative_paths" in fields else None
        if paths is not None and (not isinstance(paths, list) or len(paths) != len(files)
                                  or not all(isinstance(p, str) for p in paths)):
            raise ValueError
    except (ValueError, TypeError, AttributeError) as exc:
        raise BatchImportError("上传内容不完整，请重新选择文件和文件夹。") from exc
    if not 1 <= len(files) <= MAX_FILES:
        raise BatchImportError(f"每次请选择 1 至 {MAX_FILES} 个文件。")
    return files, fields.get("batch_token"), paths


def _relative(path):
    path = path.replace("\\", "/")
    if (not path or path.startswith("/") or ".." in path.split("/") or re.match(r"^[a-zA-Z]:", path)
            or re.search(r"[\x00-\x1f\x7f]", path) or len(path) > 1024):
        raise BatchImportError("文件名或压缩包路径不安全，请移除绝对路径、上级目录和特殊字符。")
    return path


def _junk(path):
    return any(p == "__MACOSX" or p.startswith((".", "~$")) for p in path.split("/"))


def _expand(files, paths, index, skipped):
    def include(path, size, read):
        if size > MAX_FILE_BYTES:
            raise BatchImportError("单个文件不能超过 100 MB。")
        if index["total"] + size > MAX_BATCH_BYTES:
            raise BatchImportError("整批文件解压后不能超过 250 MB。")
        suffix = Path(path).suffix.lower()
        if suffix not in tables._FORMATS:
            skipped.append(dict(filename=path, reason="不展开嵌套压缩包，请单独上传。" if suffix == ".zip" else _OTHER))
            return
        if index["count"] + 1 > MAX_FILES:
            raise BatchImportError(f"一个批次最多纳入 {MAX_FILES} 个表格文件。")
        name = Path(path).name
        if not size or len(name.encode()) > 220 or name.startswith("~"):
            skipped.append(dict(filename=path, reason="文件为空或文件名不合要求。"))
            return
        data = read()
        if len(data) != size:
            raise BatchImportError("压缩包内的文件长度不符，请重新压缩。")
        index["total"] += size
        index["count"] += 1
        digest = sha256(data).hexdigest()
        if digest in index["files"]:
            skipped.append(dict(filename=path, reason="文件内容重复，已保留先上传的一份。"))
            return
        index["files"][digest] = dict(filename=name, relative_path=path)
        yield digest, tables.Source(name, data)

    for i, (name, data) in enumerate(files):
        if _relative(name) != Path(name).name:
            raise BatchImportError("文件名不能包含目录。")
        path = _relative((paths[i] if paths else "") or name)
        if path.split("/")[-1] != name:
            raise BatchImportError("文件夹记录与所选文件名不符。")
        if _junk(path):
            continue
        if not name.lower().endswith(".zip"):
            yield from include(path, len(data), lambda: data)
            continue
        if len(data) > MAX_FILE_BYTES:
            raise BatchImportError("单个压缩包不能超过 100 MB。")
        try:
            with ZipFile(BytesIO(data), metadata_encoding="gb18030") as archive:
                for info in archive.infolist():
                    entry = _relative(info.orig_filename)
                    if stat.S_ISLNK(info.external_attr >> 16):
                        raise BatchImportError("压缩包包含符号链接，请移除后重试。")
                    if info.is_dir() or _junk(entry):
                        continue
                    yield from include(path + "/" + entry, info.file_size, lambda: archive.read(info))
        except BatchImportError:
            raise
        except (BadZipFile, CompressionError, RuntimeError, OSError, ValueError, EOFError) as exc:
            raise BatchImportError("压缩包损坏、已加密或文件名无法识别，请重新压缩。") from exc


def _folder(manager, token):
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token):
        raise BatchImportError("暂存批次编号无效，请重新选择文件。")
    try:
        return tables._local(manager.project_dir("_staging") / ("batch_" + token))
    except (OSError, ValueError) as exc:
        raise BatchImportError("暂存目录无效，请检查本地目录和符号链接。") from exc


def _index(folder):
    if not folder.is_dir():
        raise KeyError(_MISSING)
    try:
        return json.loads(tables._bytes(folder / "index.json"))
    except (KeyError, ValueError, OSError) as exc:
        raise BatchImportError("暂存文件清单异常，请重新选择文件。") from exc


def _verified(folder, index, file_id):
    if not isinstance(file_id, str) or not re.fullmatch("[0-9a-f]{64}", file_id) or file_id not in index["files"]:
        raise BatchImportError("所选文件不属于本批次，请重新核对。")
    try:
        content = tables._bytes(folder / file_id)
        if sha256(content).hexdigest() != file_id:
            raise ValueError
        return tables.Source(index["files"][file_id]["filename"], content)
    except (KeyError, OSError, ValueError) as exc:
        raise BatchImportError("暂存原件核验失败，请重新选择文件。") from exc


def _retire(folder):
    if not folder.is_dir():
        raise KeyError(_MISSING)
    retired = folder.with_name("retired_" + uuid4().hex)
    folder.rename(retired)
    return retired


def discard_batch(manager, batch_token):
    with _LOCK:
        retired = _retire(_folder(manager, batch_token))
    rmtree(retired, ignore_errors=True)
    return {"discarded": True}


def _years(frame, mapping, role, filename):
    column = next((k for k, v in mapping.items() if v == YEAR_FIELDS[role]), None)
    years = {int(v.split("@")[1]) for v in mapping.values() if re.fullmatch(r"\w+@(?:19|20)\d\d", v)}
    if column:
        for value in frame[column].dropna().astype(str).unique():
            if (year := onboarding._sheet_year(value)) is not None:
                years.add(year)
    suggested = None
    if len(years) == 1:
        suggested = next(iter(years))
    elif not column and not years:
        suggested = onboarding._sheet_year(frame.attrs["sheet_name"]) or onboarding._sheet_year(filename)
    return sorted(years), suggested


def _signature(role, columns):
    return sha256(json.dumps([role, list(columns)], ensure_ascii=False).encode()).hexdigest()


def _skip(name, reason, frame=None):
    return dict(sheet_name=name, role="skip", recommended=False, skip_reason=reason,
                layout_signature=_signature("skip", [] if frame is None else frame),
                row_count=0 if frame is None else len(frame), columns=[] if frame is None else list(frame),
                mapping={}, unit_hints={}, missing_fields=[], ambiguities=[], detected_years=[], suggested_year=None)


def _describe(source, frame, role=None, *, source_hint=None):
    name = frame.attrs["sheet_name"]
    grouped = frame.attrs.get("grouped_distress_header")
    if tables.direction_summary(frame) and role in (None, "inspection", "traffic"):
        return _skip(name, "方向级 MQI 汇总表，缺少分车道标准 PCI，已默认跳过。", frame)
    if grouped and role in (None, "distress_detail"):
        distress_map = tables._mapping(frame, "distress_detail")
        wide_cols = [col for col, target in distress_map.items() if target.startswith("measured_value@")]
        if not wide_cols:
            return _skip(name, "未识别到可关联的病害实测字段，请核对表头与单位。", frame)
        if not any(frame[col].map(tables._present).any() for col in wide_cols):
            return _skip(name, "本年度无非空实测病害记录，不能据此判断无病害，已默认跳过。", frame)
    detected = tables.detect_role(frame)
    if not role and detected == "section" and not set(tables._mapping(frame, detected).values()) - {"route_name"}:
        return _skip(name, "封面、说明页或未识别到工程表头。", frame)
    role = role or ("inspection" if detected == "inspection_append" else detected)
    if role == "inspection":
        if grouped:
            raise ValueError("病害明细不能作为主检测表。")
        mapping, hints, flags = onboarding._proposal(frame)
        mapping.update({k: v for k, v in tables._mapping(frame, "inspection_append").items() if v == "inspection_date"})
        fields = {v.partition("@")[0] for v in mapping.values()}
        if set(onboarding.LOCATION) <= fields:
            fields.add("segment_id")
        years, suggested = _years(frame, mapping, role, source.name)
        if years or suggested:
            fields.add("as_of_year")
        missing = sorted(set(onboarding.CORE) - fields)
    else:
        mapping, hints, flags, missing = tables._supplemental_fields(frame, role)
        years, suggested = _years(frame, mapping, role, source.name)
    # Equal column captions alone do not imply equal surface-specific codes.
    signature = _signature(role, [(c, mapping.get(c)) for c in frame] if role == "distress_detail" else frame)
    return dict(sheet_name=name, role=role, row_count=len(frame), columns=list(frame), mapping=mapping,
                highway_grades=highway_grades.proposed_grades(frame, mapping, source_hint or source.name, name)
                if role == "inspection" else [],
                unit_hints=hints, missing_fields=missing, ambiguities=flags, detected_years=years,
                suggested_year=suggested, layout_signature=signature, grouped_distress_header=bool(grouped),
                recommended=not missing and len(mapping) == len(set(mapping.values())))


def _inspect(pair, source_hint=None):
    file_id, source = pair
    items = []
    try:
        if source.name.lower().endswith(".xlsx"):
            with tables._workbook(source) as book:
                for name in book.sheetnames:
                    try:
                        items.append(_describe(source, tables._worksheet(book, name), source_hint=source_hint))
                    except Exception:
                        items.append(_skip(name, "工作表为空、仅有封面或表头无法读取。"))
        else:
            items.append(_describe(source, tables.read_table(source), source_hint=source_hint))
    except Exception:
        items.append(_skip(None, "文件无法读取，请检查格式、编码及文件是否加密。"))
    return [item | dict(file_id=file_id, filename=source.name) for item in items or [_skip(None, "工作簿为空。")]]


def _parallel(fn, files):
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(files)))) as pool:
        return list(pool.map(fn, files))


def stage_batch(manager, files, batch_token=None, relative_paths=None):
    """Return only newly inspected sheets, so later chunks cannot reset user edits."""
    if not 1 <= len(files) <= MAX_FILES or relative_paths is not None and len(relative_paths) != len(files):
        raise BatchImportError(f"请选择 1 至 {MAX_FILES} 个文件，并核对文件夹记录。")
    token = batch_token or uuid4().hex
    folder = _folder(manager, token)
    with _LOCK:
        folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for candidate in folder.parent.glob("batch_*"):
            if (re.fullmatch(r"batch_[0-9a-f]{32}", candidate.name) and not candidate.is_symlink()
                    and candidate.is_dir() and candidate.stat().st_mtime < time() - 86400):
                rmtree(_retire(candidate), ignore_errors=True)
        index = _index(folder) if batch_token else dict(files={}, total=0, count=0)
        revision = index.get("revision")
    skipped = []
    incoming = list(_expand(files, relative_paths, index, skipped))
    def inspect(pair):
        return _inspect(pair, index["files"][pair[0]]["relative_path"])

    items = [item | {"relative_path": index["files"][item["file_id"]]["relative_path"]}
             for group in _parallel(inspect, incoming) for item in group]
    with TemporaryDirectory(dir=folder.parent) as tmp:
        pending = Path(tmp)
        for key, source in incoming:
            path = pending / key
            path.write_bytes(source.content)
            path.chmod(0o444)
        index["revision"] = uuid4().hex
        (pending / "index.json").write_text(json.dumps(index))
        (pending / "index.json").chmod(0o444)
        with _LOCK:
            if batch_token:
                if _index(_folder(manager, token))["revision"] != revision:
                    raise BatchImportError("本批次正在添加其他文件，请稍后重试。")
            else:
                folder.mkdir(mode=0o700)
            for key, _ in incoming:
                (pending / key).replace(folder / key)
            (pending / "index.json").replace(folder / "index.json")
    options = {r: tables.role_field_options("inspection_append" if r == "inspection" else r) for r in ROLES}
    return dict(batch_token=token, items=items, skipped_files=skipped, roles=ROLES, role_field_options=options,
                staged_count=index["count"], staged_bytes=index["total"])


def _check_sheet(sheet):
    if sheet is not None and (not isinstance(sheet, str) or not 1 <= len(sheet) <= 128
                              or re.search(r"[/\\\x00-\x1f]", sheet)):
        raise BatchImportError("工作表名称无效。")


def preview_batch_item(manager, batch_token, file_id, sheet_name, role):
    _check_sheet(sheet_name)
    if not isinstance(role, str) or role not in ROLES:
        raise BatchImportError("请选择有效的表格类型。")
    folder = _folder(manager, batch_token)
    index = _index(folder)
    source = _verified(folder, index, file_id)
    with _table_error(source.name, sheet_name):
        frame = tables.read_table(source, sheet_name)
        info = index["files"][file_id]
        return _describe(source, frame, role, source_hint=info["relative_path"]) | info | dict(file_id=file_id)


class _Selection(BaseModel):
    file_id: str
    sheet_name: str | None = None
    role: str
    mapping: dict[str, str] | None = None
    unit_hints: dict[str, str] = Field(default_factory=dict)
    as_of_year: int | None = Field(None, ge=1900, le=2099)
    selected: bool = True


class _Batch(BaseModel):
    batch_token: str
    display_name: str
    purpose: str = "assessment"
    parameters: ProjectParameters | None = None
    items: list[dict]


def _label(filename, sheet):
    return filename + " / " + (sheet or "数据表")


def _reason(exc):
    # Never pass an arbitrary decoder exception, path or user-controlled column through.
    if isinstance(exc, ValidationError):
        return "请核对检测年份、表格类型和字段对应关系。"
    msg = str(exc)
    if "必填数据不完整" in msg:
        field = re.search(r"「([\u3400-\u9fff（） PCI]{1,32})」", msg)
        return (field[0] if field else "必填数据") + "缺失或无效，请核对原表和字段。"
    if msg.startswith("单元编号与年份重复"):
        return "单元编号与年份重复或跨路线冲突，请核对车道和单元编号。"
    if msg.startswith("「") and "目标字段" in msg:
        return "目标字段或指标年份无效，请重新选择。"
    if re.fullmatch(r"[\u3400-\u9fff，。！？、；：（）「」0-9 PCI-]{1,160}", msg):
        return msg
    return "无法读取或校验所选数据，请核对工作表、字段、年份和单位。"


@contextmanager
def _table_error(filename, sheet):
    try:
        yield
    except (BatchImportError, project_management.ProjectConflict):
        raise
    except Exception as exc:
        raise BatchImportError(f"{_label(filename, sheet)}：{_reason(exc)}") from exc


def _decode(folder, index, pair):
    file_id, specs = pair
    source = _verified(folder, index, file_id)
    frames = {}
    with _table_error(source.name, specs[0].sheet_name):
        if source.name.lower().endswith(".xlsx"):
            with tables._workbook(source) as book:
                for spec in specs:
                    with _table_error(source.name, spec.sheet_name):
                        frames[spec.sheet_name] = tables._worksheet(book, spec.sheet_name)
        else:
            frames[None] = tables.read_table(source, specs[0].sheet_name)
    first = 9999
    for spec in specs:
        with _table_error(source.name, spec.sheet_name):
            frame = frames[spec.sheet_name]
            if tables.direction_summary(frame) and spec.role in {"traffic", "inspection"}:
                raise ValueError("方向汇总表不能作为交通量表或分车道主检测表。")
            if spec.mapping is None:
                spec.mapping = _describe(source, frame, spec.role)["mapping"]
            if not spec.mapping or not spec.mapping.keys() <= set(frame):
                raise ValueError("请核对原表列名和字段对应关系。")
            if len(set(spec.mapping.values())) != len(spec.mapping):
                raise ValueError("多个原始列对应同一字段，请只保留一列。")
            if any(v not in {"m", "km", "K+m"} for v in spec.unit_hints.values()):
                raise ValueError("请核对桩号单位。")
            if spec.role == "inspection":
                if "高速" in index["files"][file_id]["relative_path"]:
                    frame.attrs["grade_context"] = "高速"
                if frame.attrs.get("grouped_distress_header"):
                    raise ValueError("病害明细或方向汇总不能作为分车道主检测表。")
                if not any(v.partition("@")[0] == "pci_standard_t" for v in spec.mapping.values()):
                    raise ValueError("主检测表缺少标准 PCI 列。")
                years, suggested = _years(frame, spec.mapping, spec.role, source.name)
                if years or "as_of_year" in spec.mapping.values():
                    spec.as_of_year = None
                else:
                    spec.as_of_year = spec.as_of_year or suggested
                first = min(first, min(years) if years else spec.as_of_year or 9999)
    return first, source, specs, frames


def _inspections(source, specs, frames, base):
    table_id = "tbl_" + uuid4().hex[:16]
    archive = source.name if base else table_id + "_" + source.name
    panels, confirmed, issues = [], [], []
    for spec in specs:
        with _table_error(source.name, spec.sheet_name):
            options = dict(unit_hints=spec.unit_hints)
            if spec.as_of_year:
                options["as_of_year"] = spec.as_of_year
            frame, sheets, audit = tables._normalize_inspections(
                source, archive, spec.mapping, frames[spec.sheet_name], (), options)
            if frames[spec.sheet_name].attrs.get("grade_context") == "高速":
                frame["grade_context"] = "高速"
            panels.append(frame)
            confirmed.extend(sheets)
            issues.extend(audit)
    panel = panels[0] if len(panels) == 1 else pd.concat(panels, ignore_index=True)
    panel.attrs.clear()
    item = dict(table_id=table_id, source_id=table_id, role="inspection_append", active=True,
                source_file=archive, source_sha256=sha256(source.content).hexdigest(), filename=source.name,
                sheet_name=specs[0].sheet_name if len(specs) == 1 else None, sheets=confirmed,
                mapping=confirmed[0]["mapping"] if len(specs) == 1 else {},
                row_count=len(panel), years=sorted(panel.as_of_year.unique().tolist()))
    return tables._Addition(item, panel, source, issues)


def _base(manager, batch, project_id, addition):
    item, source = addition.item, addition.source
    sheets = [onboarding.SheetMapping(**{k: s[k] for k in ("sheet_name", "mapping", "unit_hints", "as_of_year")})
              for s in item["sheets"] if s["sheet_name"] is not None]
    opts = {} if sheets else {k: v for k, v in item["sheets"][0].items()
                              if k in ("as_of_year", "unit_hints") and v is not None}
    with TemporaryDirectory() as tmp:
        original = Path(tmp) / source.name
        original.write_bytes(source.content)
        original.chmod(0o444)
        meta = onboarding.confirm_and_ingest(
            project_id, original, {} if sheets else item["mapping"], opts, manager.projects_root,
            purpose=batch.purpose, display_name=batch.display_name, parameters=batch.parameters,
            _normalized=(addition.frame, sheets, addition.issues))
        if meta.source_sha256 != item["source_sha256"] or meta.source_file != source.name:
            raise BatchImportError("主检测原件核验失败，请重新选择文件。")
    originals = manager.project_dir(project_id) / "originals"
    originals.mkdir(mode=0o700)
    saved = originals / source.name
    saved.write_bytes(source.content)
    saved.chmod(0o444)
    if sha256(tables._bytes(saved)).hexdigest() != meta.source_sha256:
        raise BatchImportError("主检测原件归档核验失败。")
    return manager.get_project(project_id)


def _build(manager, batch, folder, index):
    by_file = defaultdict(list)
    seen = set()
    for raw in batch.items:
        if raw.get("selected") is False:
            continue
        file_id = raw.get("file_id")
        if not isinstance(file_id, str) or file_id not in index["files"]:
            raise BatchImportError("所选文件不属于本批次，请重新核对。")
        sheet = raw.get("sheet_name")
        _check_sheet(sheet)
        with _table_error(index["files"][file_id]["filename"], sheet):
            spec = _Selection.model_validate(raw)
            if spec.role not in ROLES or (file_id, sheet) in seen:
                raise ValueError("请选择有效的表格类型，同一张工作表只能选择一次。")
            seen.add((file_id, sheet))
            by_file[file_id].append(spec)
    if not any(s.role == "inspection" for group in by_file.values() for s in group):
        raise BatchImportError("请至少勾选一张主检测表。")
    decoded = _parallel(lambda pair: _decode(folder, index, pair), by_file.items())
    inspections, extras = [], []
    for _, source, specs, frames in sorted(decoded, key=lambda x: x[0]):
        main = [s for s in specs if s.role == "inspection"]
        if main:
            inspections.append(_inspections(source, main, frames, not inspections))
        for spec in specs:
            if spec.role != "inspection":
                with _table_error(source.name, spec.sheet_name):
                    extras.append(tables._prepare(source, spec.role, spec.mapping, sheet_name=spec.sheet_name,
                                                  raw_frame=frames[spec.sheet_name], unit_hints=spec.unit_hints))
        frames.clear()
    project_id = "p_" + uuid4().hex
    base, *appends = inspections
    try:
        meta = _base(manager, batch, project_id, base)
        result = tables.rebuild_project_panel(manager, meta, additions=[*appends, *extras], initial_import=True)
    except project_management.ProjectConflict:
        raise
    except ValueError as exc:
        labels = [_label(a.source.name, s["sheet_name"]) for a in inspections for s in a.item["sheets"]
                  if a.item["source_file"] in str(exc) and
                  (not s["sheet_name"] or f'#sheet={s["sheet_name"]}!' in str(exc))]
        if not labels:
            labels = [_label(a.source.name, s["sheet_name"]) for a in inspections for s in a.item["sheets"]]
        raise BatchImportError("、".join(labels) + "：" + _reason(exc)) from exc
    project = result["project"]
    grade_rows = project_parameters.grade_candidates(manager, manager.get_project(project_id))
    rows = result["panel_rows"]
    summaries = []
    for a in inspections:
        for sheet in a.item["sheets"]:
            count = int(a.frame.source_sheet.eq(sheet["sheet_name"]).sum()) if sheet["sheet_name"] else len(a.frame)
            summaries.append(dict(filename=a.source.name, sheet_name=sheet["sheet_name"], role="inspection",
                                  row_count=count, matched_rows=count, panel_rows=rows))
    count = len(summaries)
    summaries.extend(r for r in result.get("table_results", []) if r["role"] != "inspection_append")
    warnings = []
    if any(g["grade_source"] == "route_inferred_l1" for g in grade_rows):
        warnings.append("部分公路技术等级仅按路线或来源暂定为高速公路，供 L1 初筛，待 L2 核认。")
    if any(g["highway_grade"] is None for g in grade_rows):
        warnings.append("部分路线缺少公路技术等级，可在项目参数中按路线或桩号补录。")
    for r in summaries:
        r["match_rate"] = r["matched_rows"] / rows
        if not r["matched_rows"]:
            warnings.append(_label(r["filename"], r["sheet_name"]) + " 未匹配到检测记录，请核对范围和单位。")
    return dict(project_id=project_id, project=project, years=project["years"], routes=project["route_ids"],
                unit_count=project["unit_count"], panel_rows=rows, inspection_count=count, supplemental_count=len(extras),
                table_results=summaries, warnings=warnings, highway_grades=grade_rows, summary=result["summary"],
                audit_counts=result["audit_counts"], audit_preview=result["audit_preview"])


def _run(manager, body, publish_lock_ctx=None):
    try:
        batch = _Batch.model_validate(body)
    except ValidationError as exc:
        raise BatchImportError("请填写项目名称，并核对已勾选的工作表。") from exc
    if batch.purpose not in {"assessment", "portfolio"}:
        raise BatchImportError("请选择路况分析或项目库。")
    folder = _folder(manager, batch.batch_token)
    index = _index(folder)
    publish = publish_lock_ctx is not None
    try:
        if publish:
            batch.display_name = project_management.available_name(manager, batch.display_name)
        else:
            batch.display_name = batch.display_name.strip()
            if not batch.display_name or len(batch.display_name) > 96:
                raise ValueError
    except project_management.ProjectConflict:
        raise
    except ValueError as exc:
        raise BatchImportError("请填写 1 至 96 个可见字符作为项目名称。") from exc
    if publish:
        manager.projects_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=manager.projects_root if publish else None) as tmp:
        isolated = WorkspaceManager(Path(tmp) / "projects")
        result = _build(isolated, batch, folder, index)
        if not publish:
            result.pop("project_id")
            result.pop("project")
            return result
        project_id = result["project_id"]
        with publish_lock_ctx(), _LOCK:
            project_management.available_name(manager, batch.display_name)
            if _index(_folder(manager, batch.batch_token))["revision"] != index["revision"]:
                raise BatchImportError("文件清单已变化，请重新预检。")
            target = manager.project_dir(project_id)
            if target.exists():
                raise project_management.ProjectConflict("项目编号已存在，请重试。")
            built = isolated.project_dir(project_id)
            built.rename(target)
            try:
                retired = _retire(folder)
            except BaseException:
                target.rename(built)
                raise
    rmtree(retired, ignore_errors=True)
    return result


def precheck_batch(manager, body):
    return _run(manager, body)


def commit_batch(manager, body, *, publish_lock_ctx):
    return _run(manager, body, publish_lock_ctx)
