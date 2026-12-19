"""Immutable result tables and a deliberately small, typed, parameterized aggregation language."""
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

import duckdb
import pandas as pd
from pydantic import Field, model_validator

from pavement_knowledge.core.hashing import sha256 as file_hash
from .. import ROAD, mounted_database
from .. import data_onboarding as onboarding
from ..library_store import csv_cell
from .context_builder import encode
from .preflight import isolated
from .schemas import ArtifactHandle, Closed
from .tracing import digest
from .verifier import verify_table

Group = Literal["route_id", "route_code", "route_name", "direction_code", "region_name", "lane_code",
                "segment_id", "as_of_year", "pavement_type", "highway_grade", "structure_category", "source_sheet",
                "pci_observation_status", "pci_domain"]
Numeric = Literal["start_m","end_m","segment_length_m","pci_standard_t","pqi_t","rqi_t","rdi_t","sri_t","mqi_t"]
Scalar = str | int | float
MOUNTED_COLUMNS = ("route_id","route_code","route_name","segment_id","direction_code","lane_code","start_m",
                   "end_m","as_of_year","pci_standard_t","segment_length_m","source_locator","pavement_type",
                   "pqi_t","rqi_t","rdi_t","sri_t","mqi_t","pci_domain")
MOUNTED_SQL = """
WITH exact_unit AS (
SELECT inspection_id, MIN(segment_id) AS segment_id FROM segment_inspection_mapping
WHERE match_method='exact_lane_interval' GROUP BY inspection_id HAVING COUNT(DISTINCT segment_id)=1)
SELECT i.route_id, r.route_code, r.raw_route_name AS route_name, u.segment_id,
i.direction_code, i.lane_code, i.start_stake_m AS start_m, i.end_stake_m AS end_m,
i.evaluation_year AS as_of_year, i.pci_standard AS pci_standard_t, i.segment_length_m,
i.source_locator,i.pavement_type,i.pci_domain,i.pqi AS pqi_t,i.rqi AS rqi_t,i.rdi AS rdi_t,
i.sri AS sri_t,i.mqi AS mqi_t FROM inspections i JOIN routes r ON r.route_id=i.route_id
LEFT JOIN exact_unit u ON u.inspection_id=i.inspection_id
WHERE i.evaluation_year=? AND i.pci_standard IS NOT NULL
"""

DEFINITIONS = dict(
    record_count="所选年度及范围内的记录行数，保留重复区间",
    record_length_m="记录长度（米），逐行累加，优先使用有效记录长度，缺失时用终点减起点",
    unique_length_m="组内同路线有效桩号区间的并集长度（米），未按方向或车道分组时跨方向或车道去重",
    lane_km="分路线、方向、实测车道求区间并集后合计（车道公里），方向或车道不明的行不推算",
    pci_len_wmean="有效标准 PCI 按有效记录长度加权，分母仅含对应有效长度",
    pci_basis="仅汇总标准 PCI。同组有效记录的路面类型或 PCI 计算域不一时，保留计数与里程，按类型和计算域分组后再比较分值。",
    null_policy="空值、未检测和实测零值分别保留。缺测不补零，缺桩号不推算空间并集。",
    year_policy="按检测年等值筛选，未据此推定当年已获得资料。")


RESERVED_METRICS = {
    "record_count":("count_rows",None),"record_length_m":("sum_length_m",None),
    "unique_length_m":("sum_dedup_length_m",None),"lane_km":("sum_lane_km",None),
    "pci_len_wmean":("weighted_mean","pci_standard_t"),"pci_missing_count":("count_null","pci_standard_t"),
    "lane_missing_count":("count_null","lane_code"),
}


class Filter(Closed, str_strip_whitespace=False):
    field: Group | Numeric
    op: Literal["eq","in","gt","gte","lt","lte","is_null","not_null"]
    value: Scalar | list[Scalar] | None = None

    @model_validator(mode="after")
    def shape(self):
        if self.op in ("is_null","not_null"):
            if self.value is not None:
                raise ValueError("空值条件不带值")
            return self
        if self.op == "in":
            if not isinstance(self.value,list) or not 1 <= len(self.value) <= 500:
                raise ValueError("in 需要非空且有界的列表")
        elif self.value is None or isinstance(self.value,list):
            raise ValueError("需要单个比较值")
        numeric = self.field in Numeric.__args__ or self.field == "as_of_year"
        values = self.value if isinstance(self.value,list) else [self.value]
        if any(isinstance(v,str) == numeric for v in values) or (not numeric and self.op not in {"eq","in"}):
            raise ValueError("筛选类型与字段不符")
        return self


class Metric(Closed):
    op: Literal["count_rows","sum_length_m","sum_dedup_length_m","sum_lane_km","count_null","weighted_mean",
                "mean","min","max","sum"]
    alias: str = Field(pattern="^[a-z][a-z0-9_]{0,49}$")
    field: Numeric | Group | None = None
    weight: Literal["segment_length_m"] | None = None

    @model_validator(mode="after")
    def coherence(self):
        if self.alias in RESERVED_METRICS and RESERVED_METRICS[self.alias] != (self.op,self.field):
            raise ValueError("指标名称与计量定义不一致")
        field = self.op in {"count_null","weighted_mean","mean","min","max","sum"}
        if field != (self.field is not None) or (self.op == "weighted_mean") != bool(self.weight):
            raise ValueError("指标字段或权重与算子不匹配")
        if self.op != "count_null" and self.field and self.field not in Numeric.__args__:
            raise ValueError("数值聚合要求数值列")
        return self


class Sort(Closed):
    field: str = Field(pattern="^[a-z][a-z0-9_]{0,49}$")
    dir: Literal["asc","desc"] = "asc"


class TableQuery(Closed):
    source_view: Literal["normalized_units","raw_attached_rows"]
    as_of_year: int = Field(ge=1900,le=2099)
    filters: list[Filter] = Field(default_factory=list,max_length=16)
    group_by: list[Group] = Field(default_factory=list,max_length=8)
    metrics: list[Metric] = Field(min_length=1,max_length=24)
    sort_by: list[Sort] = Field(default_factory=list,max_length=8)
    limit: int = Field(default=10,ge=1,le=200)

    @model_validator(mode="after")
    def columns(self):
        aliases = [m.alias for m in self.metrics]
        names = self.group_by + aliases
        if (len(names) != len(set(names)) or set(aliases) & {"source_locators", "mixed_pci_basis", "year_policy", "null_policy", "pci_basis",
                                    "columns", *Group.__args__, *Numeric.__args__}
                or any(s.field not in names for s in self.sort_by)):
            raise ValueError("重复、保留或未投影的字段")
        return self


def standard_query(year, groups, *, source="normalized_units", filters=None):
    return TableQuery.model_validate(dict(source_view=source,as_of_year=year,group_by=groups,filters=filters or [],metrics=[
        dict(op="count_rows",alias="record_count"), dict(op="sum_length_m",alias="record_length_m"),
        dict(op="sum_dedup_length_m",alias="unique_length_m"), dict(op="sum_lane_km",alias="lane_km"),
        dict(op="count_null",field="pci_standard_t",alias="pci_missing_count"),
        dict(op="count_null",field="lane_code",alias="lane_missing_count"),
        dict(op="weighted_mean",field="pci_standard_t",weight="segment_length_m",alias="pci_len_wmean")]))


def metric_definitions(q):
    """Resolve the requested aggregations before issuing SQL, including custom aliases."""
    result = {k: DEFINITIONS[k] for k in ("year_policy", "null_policy")}
    if any(m.field == "pci_standard_t" for m in q.metrics):
        result["pci_basis"] = DEFINITIONS["pci_basis"]
    names = {v: k for k, v in RESERVED_METRICS.items()}
    labels = {"count_null": "缺失记录数", "mean": "非空记录的算术平均值", "min": "非空记录最小值",
              "max": "非空记录最大值", "sum": "非空记录之和", "weighted_mean": "以有效记录长度为权重的加权均值"}
    for m in q.metrics:
        name = names.get((m.op, m.field))
        definition = DEFINITIONS[name] if name in DEFINITIONS else f"{m.field} 的{labels[m.op]}"
        result[m.alias] = f"{m.alias} 为{definition}"
    result["columns"] = [m.model_dump(exclude_none=True) for m in q.metrics]
    return result


class ArtifactStore:
    def __init__(self, root):
        self.root = isolated(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def put(self, rows, *, meta, session_id="", metadata=None):
        payload = encode(dict(rows=rows, metadata=metadata or {})).encode()
        buf = StringIO(newline="")
        if rows:
            writer = csv.DictWriter(buf, fieldnames=list(rows[0]))
            writer.writeheader()
            for row in rows:
                writer.writerow({k: csv_cell(encode(v) if isinstance(v,dict) else v) for k,v in row.items()})
        csv_bytes = buf.getvalue().encode("utf-8-sig")
        header = dict(sha256=sha256(payload).hexdigest(), csv_sha256=sha256(csv_bytes).hexdigest(),
                      row_count=len(rows), project_id=meta.project_id, data_version=meta.data_version,
                      session_id=session_id, version="5.4", nonce=uuid4().hex)
        key = digest(header)[:32]
        folder = self.root/key
        folder.mkdir(mode=0o700)
        for name, data in (("table.json",payload), ("table.csv",csv_bytes), ("header.json",encode(header).encode())):
            path = folder/name
            with path.open("xb") as f:
                f.write(data)
            path.chmod(0o400)
        return self.handle(key)

    def _file(self, key, name):
        if not re.fullmatch("[a-f0-9]{32}", key):
            raise ValueError("无效产物标识")
        folder = self.root/key
        path = folder/name
        if path.is_symlink() or folder.is_symlink() or path.resolve().parent.parent != self.root:
            raise ValueError("禁止链接产物")
        if not path.is_file():
            raise KeyError("产物不存在")
        return path

    def handle(self, key):
        header = json.loads(self._file(key,"header.json").read_bytes())
        if digest(header)[:32] != key:
            raise ValueError("产物头 SHA-256 不符")
        header.pop("nonce")
        return ArtifactHandle(artifact_id=key, **header)

    def download(self, key, fmt="json"):
        if fmt not in ("csv","json"):
            raise ValueError("仅支持 CSV 或 JSON")
        handle = self.handle(key)
        data = self._file(key,"table."+fmt).read_bytes()
        if sha256(data).hexdigest() != (handle.sha256 if fmt == "json" else handle.csv_sha256):
            raise ValueError("产物 SHA-256 不符")
        return data

    def read(self, key):
        return json.loads(self.download(key))

    def source_path(self, meta):
        if not meta.source_sha256 or not meta.source_file or Path(meta.source_file).name != meta.source_file:
            raise ValueError("缺少原件登记")
        key = digest([meta.project_id,meta.data_version,meta.source_sha256])
        path = self.root/"sources"/key/meta.source_file
        if (path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink()
                or not path.resolve().is_relative_to(self.root)):
            raise ValueError("随件必须为独立副本")
        return path


def attach_source(store, meta, source):
    """A caller-supplied path never reaches DuckDB. Match content to the import before and after copy."""
    source = Path(source)
    if source.is_symlink() or source.suffix.lower() not in {".csv",".xlsx",".parquet"}:
        raise ValueError("不支持此原件或链接")
    src = onboarding._input_path(source)
    dest = store.source_path(meta)
    if (src.is_relative_to(store.root) or src.suffix.lower() != dest.suffix.lower()
            or file_hash(src) != meta.source_sha256):
        raise ValueError("原件 SHA-256 与项目登记不符")
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not dest.exists():
        with TemporaryDirectory(dir=dest.parent) as tmp:
            staging = Path(tmp)/"copy"
            copyfile(src, staging)
            if file_hash(staging) != meta.source_sha256 or file_hash(src) != meta.source_sha256:
                raise ValueError("原件复制期间发生变化")
            staging.chmod(0o400)
            dest.hardlink_to(staging)
    if file_hash(dest) != meta.source_sha256 or dest.samefile(src):
        raise ValueError("随件副本 SHA-256 不符")
    return dest


def _bindings(meta):
    if meta.sheets:
        return [dict(sheet=s.sheet_name,columns=s.mapping) for s in meta.sheets]
    return [dict(sheet=meta.overrides.get("sheet_name"),columns=meta.mapping)]


def _pci_status(value):
    if pd.isna(value) or not str(value).strip():
        return "blank"
    text = str(value).strip()
    if text == "未检测":
        return "uninspected"
    if text in onboarding.MISSING_MARKS:
        return "missing_marker"
    return "not_provided" if text=="未提供" else "unknown"


def _original(path, meta):
    if not path.is_file():
        raise FileNotFoundError("未挂载经过校验的原始随件")
    if file_hash(path) != meta.source_sha256:
        raise ValueError("原始随件 SHA-256 不符")
    if meta.sheets:
        frame = onboarding._combine_sheets(path, meta.sheets, meta.overrides.copy())[0]
    else:
        raw, sheet, _ = onboarding._read(path, meta.overrides.get("sheet_name"))
        frame = onboarding._normalize(raw, meta.mapping, meta.overrides.copy(), sheet, path)[0]
    if "pci_standard_t" not in frame:
        frame["pci_standard_t"] = float("nan")
    frame["pci_observation_status"] = "measured"
    # The V5.3 numeric normalizer intentionally coalesces markers. Restore their meaning from the
    # registered source cell only, including indicators originally stored as one column per year.
    for spec in _bindings(meta):
        missing = frame.pci_standard_t.isna()
        if spec["sheet"]:
            missing &= frame.source_sheet.eq(spec["sheet"])
        if not missing.any():
            continue
        if meta.sheets:
            raw = onboarding._read(path,spec["sheet"])[0]
        columns = {v:k for k,v in spec["columns"].items()}
        offset = 1 if path.suffix.lower()==".parquet" else 2
        for idx, row, year in frame.loc[missing,["source_row","as_of_year"]].itertuples():
            col = columns.get(f"pci_standard_t@{year}",columns.get("pci_standard_t"))
            status = _pci_status(raw.iloc[row-offset][col]) if col else "not_provided"
            frame.at[idx,"pci_observation_status"] = status
    if file_hash(path) != meta.source_sha256:
        raise ValueError("读取期间原始随件发生变化")
    return frame


def _observed(folder, project, name, source, full, mapping, sheets, opts, issues, *, parameters, purpose):
    """Publish only measured rows to V5.3. Missing-only years and identifiers stay in the raw dictionary."""
    params = onboarding.ProjectParameters.model_validate(
        parameters if parameters is not None else {"width_m":opts.pop("width_m",3.75)})
    onboarding.validate_methods(params,opts)
    valid = full[full.pci_standard_t.notna()].copy()
    years = sorted(valid.as_of_year.unique().tolist())
    units = valid[valid.as_of_year.eq(max(years))] if years else valid
    effective = onboarding.pricing_geometry(units,params.width_m)
    if purpose=="portfolio":
        onboarding._require_rows(effective,[k for k in onboarding.RANK_FIELDS if k!="direction_code"],"项目库")
    tier, missing = onboarding._tier(effective,years)
    if not years:
        missing.append("pci_standard_t")
    raw_dict = dict(years=sorted(full.as_of_year.unique().tolist()), route_ids=sorted(full.route_id.unique()),
                    segment_ids=sorted(set(full.segment_id)-set(valid.segment_id)))
    for col in ("region_name","direction_code"):
        if col in full:
            raw_dict[col] = sorted(full[col].dropna().unique())
    if "route_name" in full:
        raw_dict["route_names"] = full[["route_id","route_name"]].dropna().drop_duplicates().values.tolist()
    coverage = onboarding.history_coverage(valid) if years else {"observations":0,"annual":[],"consecutive_pairs":0}
    coverage["raw_attached"] = raw_dict
    version = uuid4().hex
    meta = onboarding.ProjectMetadata(project_id=project,display_name=name,data_source="project_parquet",
        data_version=version,management_version=version,parameters=params,years=years,
        route_ids=sorted(valid.route_id.unique()),unit_count=len(units),completeness_tier=tier,
        input_coverage=onboarding.input_coverage(effective),missing_fields=missing,columns=list(valid),
        import_issues={"count":len(issues),"excluded_observations":len(full)-len(valid)},
        history_coverage=coverage,overrides=opts,mapping=mapping,sheets=sheets,import_purpose=purpose,
        source_file=source.name,source_sha256=file_hash(source))
    meta.parameter_version = onboarding.version(meta,params)
    folder.mkdir()
    units.to_parquet(folder/"units.parquet",index=False)
    if len(years)>1:
        valid.to_parquet(folder/"panel.parquet",index=False)
    if issues:
        (folder/"import_issues.jsonl").write_text("".join(encode(i)+"\n" for i in issues))
    (folder/"metadata.json").write_text(meta.model_dump_json(indent=2))
    return meta


def ingest_attached(manager, store, project_id, source, mapping, *, overrides=None, sheets=(),
                    purpose="assessment", parameters=None, display_name=None):
    """Validate the source, its independent copy and both views before publishing a new project."""
    original = onboarding._input_path(source)
    if (Path(source).is_symlink() or original.is_relative_to(store.root)
            or original.suffix.lower() not in {".csv", ".xlsx", ".parquet"}):
        raise ValueError("不支持此原件或链接")
    expected = file_hash(original)
    root = manager.project_dir(project_id)
    if root.exists() or project_id.casefold() in ("empty",ROAD,"_staging"):
        raise ValueError("项目已存在或编号保留")
    name = onboarding.available_name(manager,project_id if display_name is None else display_name)
    manager.projects_root.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=manager.projects_root) as temp:
        folder = Path(temp)/project_id
        incoming = Path(temp)/(".input-"+uuid4().hex)
        incoming.mkdir()
        path = incoming/original.name
        copyfile(original, path)
        path.chmod(0o400)
        if file_hash(path) != expected or file_hash(original) != expected:
            raise ValueError("原件复制期间发生变化")
        opts, confirmed = dict(overrides or {}), []
        if sheets:
            if mapping or {"as_of_year","sheet_name","unit_hints","stake_unit"} & opts.keys():
                raise ValueError("合并时请逐表设置字段、年份和里程单位")
            specs = [onboarding.SheetMapping.model_validate(s) for s in sheets]
            full, confirmed, issues = onboarding._combine_sheets(path,specs,opts)
        else:
            if isinstance(mapping,onboarding.SchemaMappingProposal):
                if mapping.profile.get("sheet_name"):
                    opts.setdefault("sheet_name",mapping.profile["sheet_name"])
                mapping = mapping.mapping
            raw, sheet, _ = onboarding._read(path,opts.get("sheet_name"))
            full, mapping, issues = onboarding._normalize(raw,mapping,opts,sheet,path)
            if sheet:
                opts["sheet_name"] = sheet
        if "pci_standard_t" not in full:
            full["pci_standard_t"] = float("nan")
        if full.pci_standard_t.notna().all():
            meta = onboarding.confirm_and_ingest(project_id,path,mapping,opts,temp,sheets=confirmed,
                    parameters=parameters,display_name=name,purpose=purpose)
        else:
            meta = _observed(folder,project_id,name,path,full,mapping,confirmed,opts,issues,
                             parameters=parameters,purpose=purpose)
        if expected != meta.source_sha256 or file_hash(original) != expected:
            raise ValueError("原件哈希已变化")
        attach_source(store, meta, path)
        if file_hash(original) != expected or root.exists():
            raise ValueError("发布前原件或项目已变化")
        folder.rename(root)
    return manager.get_project(project_id)


class MissingColumn(ValueError):
    def __init__(self, field_path, name, columns):
        self.field_path, self.name = field_path, name
        self.columns = sorted(set(columns) & {*Group.__args__, *Numeric.__args__})
        super().__init__(f"缺少查询列 {name}")


def check_columns(query, columns):
    # Missing optional geometry may be counted or reported as null. A named grouping or
    # filtering dimension must actually exist to define the requested population.
    available = set(columns) | {"pci_observation_status"}
    for i,name in enumerate(query.group_by):
        if name not in available:
            raise MissingColumn(f"group_by.{i}",name,available)
    for i,condition in enumerate(query.filters):
        if condition.field not in available:
            raise MissingColumn(f"filters.{i}.field",condition.field,available)
    derived = {"start_m","end_m","segment_length_m","pci_standard_t","lane_code","direction_code"}
    for i,metric in enumerate(query.metrics):
        if metric.field and metric.field not in available | derived:
            raise MissingColumn(f"metrics.{i}.field",metric.field,available)


def _input(manager, meta, query, store, db):
    year = query.as_of_year
    if manager.get_project(meta.project_id).data_version != meta.data_version:
        raise ValueError("数据版本不一致")
    if query.source_view == "raw_attached_rows":
        if not meta.source_file or not meta.source_sha256:
            raise FileNotFoundError("没有挂载原始随件")
        frame = _original(store.source_path(meta),meta)
        frame = frame[frame.as_of_year.eq(year)].copy()
    elif meta.project_id == ROAD:
        # A partial spatial overlap must never duplicate a measurement or identify a specific lane.
        frame = db.execute(MOUNTED_SQL,[year]).df()
    else:
        frame = manager.units(meta.project_id,history=True,filters=[("as_of_year","=",year)])
        frame = frame[frame.pci_standard_t.notna()].copy()
    if "pci_observation_status" not in frame:
        frame["pci_observation_status"] = "measured"
    check_columns(query,frame.columns)
    for k in ("start_m","end_m","segment_length_m","pci_standard_t"):
        if k not in frame:
            frame[k] = float("nan")
    for k in ("lane_code","direction_code"):
        if k not in frame:
            frame[k] = None
    length = frame.end_m - frame.start_m
    frame["segment_length_m"] = frame.segment_length_m.where(frame.segment_length_m.gt(0),length.where(length.gt(0)))
    if "source_locator" not in frame:
        raise ValueError("缺少可复核来源定位")
    # The relation never contains free text, auxiliary workbook columns or future rows.
    return frame[[k for k in frame if k in {*Group.__args__, *Numeric.__args__, "source_locator"}]]


def _where(q):
    clauses, params = ['"as_of_year" = ?'], [q.as_of_year]
    for f in q.filters:
        col = f'"{f.field}"'
        if f.op == "in":
            clauses.append(col+" IN ("+",".join("?" for _ in f.value)+")")
            params.extend(f.value)
        elif f.op in ("is_null","not_null"):
            clauses.append(col+(" IS NULL" if f.op=="is_null" else " IS NOT NULL"))
        else:
            op = {"eq":"=","gt":">","lt":"<","gte":">=","lte":"<="}[f.op]
            clauses.append(f"{col} {op} ?")
            params.append(f.value)
    return " AND ".join(clauses), params


_MIXED_PCI = ("COUNT(DISTINCT (pavement_type,pci_domain)) "
              "FILTER (WHERE pci_standard_t IS NOT NULL) > 1")


def _expression(metric):
    f = f'"{metric.field}"'
    if metric.op == "weighted_mean":
        expr = (f"SUM({f}*segment_length_m) / NULLIF(SUM(segment_length_m) "
                f"FILTER (WHERE {f} IS NOT NULL), 0)")
    else:
        expr = {"count_rows":"COUNT(*)", "count_null":f"COUNT(*) FILTER (WHERE {f} IS NULL)",
                "sum_length_m":"SUM(segment_length_m)", "sum_dedup_length_m":"SUM(spatial_m)",
                "sum_lane_km":"SUM(lane_m)/1000.0", "mean":f"AVG({f})", "min":f"MIN({f})",
                "max":f"MAX({f})", "sum":f"SUM({f})"}[metric.op]
    if metric.field=="pci_standard_t" and metric.op!="count_null":
        expr = f"CASE WHEN {_MIXED_PCI} THEN NULL ELSE {expr} END"
    return f'{expr} AS "{metric.alias}"'


def _interval(groups, *, lane=False):
    partition = list(dict.fromkeys([*groups,"route_id",*(["direction_code","lane_code"] if lane else [])]))
    keys = ", ".join(f'"{g}"' for g in partition)
    valid = "start_m IS NOT NULL AND start_m >= 0 AND end_m > start_m"
    if lane:
        valid += " AND direction_code IS NOT NULL AND lane_code IS NOT NULL"
    # Running maximum, not LAG(end), also handles a short interval nested inside a long one.
    previous = (f"MAX(CASE WHEN {valid} THEN end_m END) OVER (PARTITION BY {keys} "
                "ORDER BY start_m, end_m, source_locator ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)")
    return f"CASE WHEN {valid} THEN greatest(0,end_m-greatest(start_m,coalesce({previous},start_m))) END"


def query_project_table(manager, meta, query, store, *, session_id=""):
    """Compute all groups, reconciling independently of sorting and the compact preview limit."""
    q = TableQuery.model_validate(query.model_dump() if isinstance(query,TableQuery) else query)
    definitions = metric_definitions(q)
    groups = [f'"{g}"' for g in q.group_by]
    selects = [*groups, *(_expression(m) for m in q.metrics), "LIST(source_locator ORDER BY source_locator) AS source_locators"]
    if any(m.field=="pci_standard_t" and m.op!="count_null" for m in q.metrics):
        selects.append(_MIXED_PCI + " AS mixed_pci_basis")
    where, params = _where(q)
    order = [f'"{s.field}" {s.dir.upper()}' for s in q.sort_by]
    order += [f'"{g}" ASC' for g in q.group_by if g not in {s.field for s in q.sort_by}]
    sql = f"""WITH scoped AS (SELECT * FROM v54_project WHERE {where}),
        pieces AS (SELECT *, {_interval(q.group_by)} AS spatial_m, {_interval(q.group_by,lane=True)} AS lane_m
                    FROM scoped)
        SELECT {', '.join(selects)} FROM pieces"""
    if groups:
        sql += " GROUP BY "+", ".join(groups)
    if order:
        sql += " ORDER BY "+", ".join(order)
    with duckdb.connect(str(mounted_database()),read_only=True) as db:
        frame = _input(manager,meta,q,store,db)
        # Unknown classifications remain null, and cannot be used as actual input columns.
        db.register("v54_project",frame.assign(**{col:None for col in ("pavement_type","pci_domain") if col not in frame}))
        data = db.execute(sql,params)
        keys = [d[0] for d in data.description]
        rows = [dict(zip(keys,row,strict=True)) for row in data.fetchall()]
    if not groups and rows and rows[0]["source_locators"] is None:
        rows = []
    count, missing, statuses = verify_table(rows,q,frame)
    metadata = dict(query=q.model_dump(),as_of_year=q.as_of_year,metric_definition=definitions,source_sha256=meta.source_sha256,
                    data_version=meta.data_version, record_count=count, pci_missing_count=missing,
                    pci_observation_counts=statuses,scope="inspection_year",total_groups=len(rows),verified=True,
                    mixed_pci_groups=sum(bool(r.get("mixed_pci_basis")) for r in rows))
    bindings = _bindings(meta) if meta.source_file else []
    # Keep executable text, bound values and locators in the session artifact only.
    execution = dict(sql=sql, parameters=params, source_view=q.source_view, trust="untrusted_source_data")
    handle = store.put(rows, meta=meta, session_id=session_id,
                       metadata=metadata | {"source_bindings": bindings, "execution": execution})
    head = min(5, q.limit, len(rows))
    def preview(block):
        return [{k:v for k,v in r.items() if k != "source_locators"} for r in block]
    return {**metadata, "artifact_id":handle.artifact_id, "sha256":handle.sha256, "preview":preview(rows[:head]),
            "preview_count": head, "preview_truncated": head < len(rows),
            "tail":preview(rows[-1:]) if len(rows) > head else [], "available_columns":sorted(frame.columns),
            "source_view":q.source_view}

