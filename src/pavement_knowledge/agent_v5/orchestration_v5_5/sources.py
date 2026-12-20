"""Project import, immutable input verification, and a local-only, row-preserving view."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from pavement_knowledge.core.hashing import sha256 as file_hash
from .. import EMPTY, ROAD
from .. import data_onboarding as onboarding
from ..orchestration_v5_4.preflight import isolated
from ..orchestration_v5_4.sql_artifact import ArtifactStore, ingest_attached
from ..regional_materials import MaterialScope, add_material, material_file, materials
from ..workspace_manager import WorkspaceManager, records
from .tabular import NAMES, SCORES, _key
from .private_qwen import database
from .survey_headers import LAYOUT, apply_layout, damage_details, normalize_survey
from .review import BUSINESS_FIELDS
from .dossiers import DOSSIER_FIELDS
from .anchors import EXCERPT_FIELDS
from .review_actions import FIELDS as REVIEW_FIELDS
from .investigation import CONSTRAINT_FIELDS
from .observation_coverage import CONDITION_FIELDS
from .baseline_review import EXTERNAL_FIELDS
from .criteria import EXTRA_FIELDS as CRITERIA_FIELDS
from .defect_costs import FIELDS as DEFECT_QUANTITIES
from .import_checks import (TableSizeError, check_project_identity, check_table_size, csv_lines,
                            excel_cells, metric_aliases, unit_hints)

MIB = 1024**2
PROJECT_MIB = 100
MATERIAL_MIB = 10
# XLSX stores XML in a ZIP. Keep a separate finite bound for expanded workbooks.
XLSX_EXPANDED_MIB = 500

# The imported view is canonical for validated numbers and metre conversion. The raw side
# preserves source labels, original blanks, domain columns, and additional measured fields.
_NAMES = {"source_record_id": "行号", "as_of_year": "年份", "raw_section": "管理段", "route_id": "路线",
          "direction_code": "方向", "lane_code": "车道", "start_m": "起点m", "end_m": "终点m",
          "segment_length_m": "长度m", "region_name": "地区", "pavement_type": "路面",
          "highway_grade": "技术等级", "structure_category": "构造物", "pci_standard_t": "PCI",
          "pssi": "PSSI", **{f + "_t": f.upper() for f in ("pqi", "rqi", "rdi", "pbi", "mqi", "sri", "pwi")}}
_EXTRA = {"管理段": "raw_section", "行号": "source_record_id", "地区": "region_name", "路面": "pavement_type",
          "检测年": "as_of_year", "长度": "segment_length_m"}
_INDICATOR_NAMES = {field:_NAMES[field] for field in onboarding.INDICATORS if field in _NAMES}
_SCORE_FIELDS = {name:field for field,name in _INDICATOR_NAMES.items()}
_COMPARISON = {"评分版本","检测机构","检测单位","检测方法","弯沉单位",*(f+"口径" for f in SCORES),
               "knowledge_kind","病害编号","事件ID","事件编号","病害类型","损坏类型","部位","病害位置m","发生单元数",
               "调查单元数","发生率阈值%","处治完成日期","检测日期","年度计划纳入状态",
               *(f+"状态" for f in SCORES), *("设计"+f for f in SCORES), *("设计"+f+"单位" for f in SCORES)}
_PLANNING = {"预算", "年度预算", "年度预算元", "年度预算万元", "五年总预算", "五年总预算万元", "预算元",
             "预算万元", "单价", "单价元", "参考单价", "工法单价", "单价元/㎡", "单价（元/㎡）", "养护单价",
             "养护措施", "工法", "养护年份", "二级单位", "结构层类型", "PCI（修补）", "评定等级"}
_PHYSICAL = {"start_m", "end_m", "segment_length_m", "as_of_year"}


def _file(name, data, extensions, mb):
    if (not isinstance(name, str) or not name or len(name) > 192 or re.search(r"[/\\:\x00-\x1f]", name)
            or Path(name).suffix.lower() not in extensions or not 0 < len(data) <= mb * MIB):
        raise ValueError("请检查上传格式、文件名和大小。")
    if Path(name).suffix.lower() in {".xlsx", ".docx"}:
        try:
            with ZipFile(BytesIO(data)) as bundle:
                entries = bundle.infolist()
                if len(entries) > 4096 or any(
                    i.flag_bits & 1 or ".." in Path(i.filename).parts or i.filename.startswith("/")
                    or i.filename.casefold().endswith("vbaproject.bin") for i in entries
                ):
                    raise ValueError("压缩文档异常。")
                expanded = XLSX_EXPANDED_MIB if Path(name).suffix.lower() == ".xlsx" else 100
                if sum(i.file_size for i in entries) > expanded * MIB:
                    raise TableSizeError(f"Office 文件展开后超过 {expanded} MiB，请拆分后导入。")
        except BadZipFile:
            raise ValueError("请上传完整、未加密的 Office 文件。") from None


def _read_table(store, meta, *, path=None, checked=None):
    if meta.project_id == EMPTY:
        return []
    path = path or store.source_path(meta)
    if meta.sheets or file_hash(path) != meta.source_sha256:
        raise ValueError("请核对原件摘要和工作表绑定。")
    sheet = meta.overrides.get("sheet_name")
    layout = meta.overrides.get(LAYOUT)
    if checked is None:
        lines = csv_lines(path) if path.suffix.lower() == ".csv" else None
        formulas = excel_cells(path, sheet, layout=layout) if path.suffix.lower() == ".xlsx" else set()
        frame = apply_layout(onboarding._read(path,sheet)[0],layout)
    else:
        frame, formulas, lines = checked.frame, checked.formulas, checked.lines
    if lines is not None and len(frame) != len(lines):
        raise ValueError("无法核对 CSV 记录与原文件行号。")
    # Normalize the exact frame whose headers, formulas and project ID were checked.
    # Only numeric bindings and physical coordinates are taken from this view.
    normalized, repeated = normalize_survey(frame, meta.mapping, meta.overrides, sheet, path, formulas)
    wanted = {"source_row", *_PHYSICAL, *onboarding.INDICATORS}
    view = records(normalized[[k for k in normalized if k in wanted]])
    del normalized
    raw = records(frame)
    if file_hash(path) != meta.source_sha256:
        raise ValueError("读取时原表已变化。")
    check_project_identity(frame, formulas)
    cols = dict(meta.mapping)
    from .sheet_import import READ_NAMES, finalize_record, read_bindings
    groups, excluded = read_bindings(frame, meta.mapping, meta.overrides, formulas, lines)
    # Legacy projects retain their original mapping. Expose the declared engineering
    # columns for assessment without re-proposing any indicator or changing its basis.
    read_names = READ_NAMES if "sheet_mapping_v1" in meta.overrides else {
        **_NAMES, **{k:READ_NAMES[k] for k in ("natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day",
            "traffic_year", "maintenance_records", "distress_items", "width_m", "area_m2", "segment_id")}}
    if "sheet_mapping_v1" not in meta.overrides and "路段名称" in frame and "raw_section" not in cols.values():
        cols["路段名称"] = "raw_section"
    aliases={col for names in groups.values() for col in names}
    latest=max((year for _,year in groups if year),default=None)
    result = []
    for normalized in view:
        index = normalized["source_row"]
        original = raw[index - (1 if path.suffix.lower() == ".parquet" else 2)]
        record = {k: v for k, v in original.items() if k not in excluded and k not in aliases and (
            k in BUSINESS_FIELDS or k in CONSTRAINT_FIELDS or k in CRITERIA_FIELDS or k in REVIEW_FIELDS or k in DOSSIER_FIELDS or k in EXCERPT_FIELDS
            or k in EXTERNAL_FIELDS or k in DEFECT_QUANTITIES or k in CONDITION_FIELDS or k in _PLANNING or k in _COMPARISON or (k not in cols and _key(k) in NAMES))}
        for col, dest in cols.items():
            field, _, year = dest.partition("@")
            if year and str(normalized["as_of_year"]) != year:
                continue
            if not year and field in _INDICATOR_NAMES and latest and str(normalized["as_of_year"])!=latest:
                continue
            key = read_names.get(field)
            if not key:
                if _key(col) in NAMES:
                    record[col] = original[col]
                continue
            val = original[col]
            if field in _PHYSICAL or field in onboarding.INDICATORS:
                number = normalized.get(field)
                if number is not None or field in _PHYSICAL or val is None:
                    val = number
                elif str(val).strip() not in ("未检测", "未提供", "缺测", "未测", "未知", "无数据",
                        "缺失", "-", "--", "—", "–", "－", "短横线", "空白", ""):
                    val = "原值不可用"
            if (index, col) in formulas and val is None:
                val = "公式结果不可用"
                record["_formula_missing"] = True
            record[key] = val
        for (name,year),names in groups.items():
            if year and year!=str(normalized["as_of_year"]):
                continue
            if not year and name!="原表行号" and latest and str(normalized["as_of_year"])!=latest:
                continue
            # A validated primary cell is authoritative. Fall back only when it is empty.
            chosen=next((k for k in names if (index,k) in formulas or
                         (original[k] is not None and str(original[k]).strip())),names[0])
            if chosen in cols and cols[chosen].partition("@")[0] in _INDICATOR_NAMES:
                continue
            value=original[chosen]
            if (index,chosen) in formulas and value is None:
                value="公式结果不可用"
                record["_formula_missing"]=True
            elif name in _SCORE_FIELDS and value is not None:
                try:
                    number=float(value)
                except (TypeError,ValueError):
                    pass
                else:
                    if not 0<=number<=100:
                        raise ValueError("别名列指标值不在有效范围内。")
                    value=number
            record[name]=value
        record.setdefault("年份", normalized["as_of_year"])
        file_line = lines[index - 2] if lines is not None else index + (layout["rows"]-1 if layout else 0)
        record["文件物理行号"]=file_line
        record.setdefault("原表行号", file_line)
        record["行号"] = record.get("行号") or str(file_line)
        finalize_record(record, original, meta.overrides, latest, normalized["as_of_year"])
        record.pop("_repeat_verified",None)
        if index in repeated:
            record["_repeat_verified"] = True
        if layout:
            damage_details(record, original, meta.overrides)
        result.append(record)
    return result


def _materials(manager, meta):
    if meta.project_id == EMPTY:
        return []
    return [m for m in materials(manager, meta) if m["active"]]


def _documents(manager, meta, index):
    source, text, entries = [], [], []
    for m in _materials(manager, meta):
        item, path = material_file(manager, meta, m["id"])
        if file_hash(path) != item["sha256"]:
            raise ValueError("随件与登记摘要不符。")
        source.append((m["id"], item["sha256"]))
        # Read the signed source, not editable extracted text, for plain text and worksheets.
        if path.suffix in (".md", ".txt"):
            try:
                body = path.read_text(encoding="utf-8-sig")
            except UnicodeError:
                body = path.read_text(encoding="gb18030")
        else:
            cache = path.parent/"text.json"
            if cache.is_symlink() or not cache.is_file():
                raise ValueError("附件文本不可读。")
            data = cache.read_bytes()
            with database(index) as db:
                seal = db.execute("SELECT body_sha FROM material_seals WHERE pid=? AND id=? AND source_sha=?",
                                  (meta.project_id, item["id"], item["sha256"])).fetchone()
            if not seal or seal[0] != sha256(data).hexdigest():
                raise ValueError("附件提取文本与登记摘要不符。")
            source.append((m["id"], seal[0]))
            body = "\n".join(x["text"] for x in json.loads(data))
        if sum(len(t) for t in text) + len(body) > 2_000_000:
            raise ValueError("本次资料文字过多，请按任务拆分后再核对。")
        entries.append({"filename": item["filename"], "sha256": item["sha256"], "kind": item["kind"]})
        text.append(body)
    # A following file must never supply rows to a previous file's final table or excerpt.
    return sorted(source), "\n\n〔独立随件分隔〕\n\n".join(text), entries


class Sources:
    def __init__(self, db_dir, projects_root=None):
        self.root = isolated(db_dir)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.manager = WorkspaceManager(isolated(projects_root or self.root/"projects"))
        self.store = ArtifactStore(self.root/"attachments")
        from .multi_source import ImportStore
        self.imports = ImportStore(self)
        self.index = isolated(self.root/"materials.sqlite3")
        with database(self.index) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS material_seals(pid TEXT, id TEXT, source_sha TEXT,
                       body_sha TEXT, PRIMARY KEY(pid, id))""")

    def metadata(self, pid):
        if pid == ROAD:
            raise ValueError("此入口只读取本工作区已导入的项目。")
        if pid == EMPTY:
            return self.manager.get_project(pid)
        base = self.manager.imported_metadata(pid)
        if base.deleted_at:
            raise KeyError("项目已移至回收站。")
        return self.imports.active(base)

    def describe(self, meta):
        from .multi_source import manifest, public_sources
        extra = meta.history_coverage.get("raw_attached", {})
        data = manifest(meta)
        sources = public_sources(meta)
        quality = data["quality"] if data else dict(input_rows=sum(s["row_count"] for s in sources),
                                                    duplicates=0,conflicts=0,merged_rows=0,pending=0)
        return dict(project_id=meta.project_id, display_name=meta.display_name or "无项目咨询",
                    data_version=meta.data_version, sources=sources, quality=quality,
                    years=extra.get("years", meta.years), sheet_name=meta.overrides.get("sheet_name"),
                    unit_count=meta.history_coverage.get("observations", meta.unit_count)
                               + meta.import_issues.get("excluded_observations", 0),
                    materials=[{"filename": m["filename"], "kind": m["kind"]} for m in _materials(self.manager, meta)])

    def projects(self):
        items = [self.describe(self.metadata(EMPTY))]
        for path in sorted(self.manager.projects_root.glob("*/metadata.json")):
            if path.is_symlink() or path.parent.is_symlink() or path.parent.name.startswith("."):
                continue
            meta = self.manager.imported_metadata(path.parent.name)
            if not meta.deleted_at:
                items.append(self.describe(self.imports.active(meta)))
        return items

    def import_project(self, filename, content, display_name, stake_unit, sheet_name=None):
        _file(filename, content, {".csv", ".xlsx"}, PROJECT_MIB)
        if stake_unit not in ("m", "km"):
            raise ValueError("请选择米或公里。")
        with TemporaryDirectory(dir=self.root) as tmp:
            path = Path(tmp)/filename
            path.write_bytes(content)
            lines=None
            formulas=set()
            if path.suffix.lower() == ".xlsx":
                formulas=excel_cells(path,sheet_name)
            else:
                lines=csv_lines(path)
            raw, sheet, _ = onboarding._read(path, sheet_name or None)
            check_table_size(*raw.shape)
            if lines is not None and len(raw)!=len(lines):
                raise ValueError("无法核对 CSV 记录与原文件行号。")
            check_project_identity(raw, formulas)
            mapping = onboarding._proposal(raw)[0]
            groups=metric_aliases(raw,mapping,_INDICATOR_NAMES,formulas,lines)
            for (name,year),names in groups.items():
                if name not in _SCORE_FIELDS:
                    continue
                for col in names:
                    mapping.pop(col,None)
                mapping[names[0]]=_SCORE_FIELDS[name]+("@"+year if year else "")
            for col in raw:
                key = _key(col)
                field = _EXTRA.get(col)
                if key in NAMES and NAMES[key][0] in ("起点m", "终点m", "长度m"):
                    field = {"起点m": "start_m", "终点m": "end_m", "长度m": "segment_length_m"}[NAMES[key][0]]
                if field:
                    mapping.setdefault(col, field)
            hints = unit_hints(raw, mapping, stake_unit)
            opts = dict(stake_unit=stake_unit, unit_hints=hints)
            if sheet:
                opts["sheet_name"] = sheet
            meta = ingest_attached(self.manager, self.store, "p_"+uuid4().hex, path, mapping,
                                   overrides=opts, parameters={"width_m": None},
                                   display_name=display_name.strip() or Path(filename).stem)
            return self.describe(meta)

    def add_material(self, pid, filename, content):
        _file(filename, content, {".txt", ".md", ".docx", ".pdf"}, MATERIAL_MIB)
        meta = self.metadata(pid)
        item = add_material(self.manager, meta, filename, content, MaterialScope(kind="other"))
        body = self.manager.project_dir(pid)/"materials"/item["id"]/"text.json"
        if body.is_symlink():
            raise ValueError("禁止使用链接附件。")
        with database(self.index) as db:
            db.execute("INSERT INTO material_seals VALUES(?,?,?,?)",
                       (pid, item["id"], item["sha256"], file_hash(body)))
        return self.describe(meta)

    def snapshot(self, pid):
        meta = self.metadata(pid)
        hashes, document, sources = _documents(self.manager, meta, self.index)
        version = [meta.project_id, meta.data_version, meta.source_sha256, meta.mapping, meta.overrides, hashes]
        revision = sha256(json.dumps(version, sort_keys=True).encode()).hexdigest()
        return meta, revision, document, sources

    def read_rows(self, meta):
        if meta.overrides.get("union_v1"):
            self.imports.verify(meta)
            return self.imports.cached(meta, "rows")
        return _read_table(self.store, meta)
