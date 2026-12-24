"""Version-bound, read-only views over S03 publications and V5 engineering workspaces."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import csv
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import file_digest
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
from statistics import fmean, median
from tempfile import TemporaryDirectory

import duckdb
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
import pandas as pd

from ..agent_s02.journal import Problem
from ..agent_s03.facts import _check_cells, _detail_only
from ..agent_s03.fields import identity
from ..agent_s03.store import Store, snapshot
from ..agent_v5 import MOUNT, ROAD, ROOT, mounted_database
from ..agent_v5.workspace_manager import WorkspaceManager, json_value, records, select_rows
from . import supplemental_tables
from .guardrails import untrusted_source
from .schemas import (ProjectParametersSummary, SupplementalTablesSummary, canonical_treatment_ids,
                      lane_alias, location_selection, route_alias, route_section)

_LOCATION = ("route", "section", "direction", "lane", "start_m", "end_m")
_FIELDS = {"PCI": "pci_standard_t", **{k: k.lower() + "_t" for k in ("PQI", "RQI", "RDI", "SRI", "PBI", "PWI")},
           "PSSI": "pssi"}
_STATES = {"not_tested": "missing_not_tested", "non_asphalt": "non_asphalt_excluded",
           "未检测": "missing_not_tested", "未提供": "not_provided", "冲突": "conflict"}
_MISSING = ("observed_zero", "missing_not_tested", "not_provided", "conflict", "non_asphalt_excluded")


@dataclass
class DomainResult:
    rows: list[dict]
    metrics: dict
    status: str = "complete"
    knowledge_kind: str = "observed_summary"
    issues: list[dict] = field(default_factory=list)

    def __post_init__(self):
        if not self.rows:
            self.status = "empty"


class _PublishedStore(Store):
    """Store.__init__ creates tables. Queries.query also persists a run. Neither is a read."""
    def __init__(self, source):
        path = Path(source.path if isinstance(source, Store) else source).expanduser().resolve(strict=True)
        self.path = path / "s03.sqlite3" if path.is_dir() else path
        self.root = self.path.parent
        self.originals = self.root / "originals"

    @contextmanager
    def transaction(self, write=False):
        if write:
            raise PermissionError("S03 仅允许读取已发布版本")
        # S03 publishes in rollback-journal mode. Never create a shared-memory sidecar on a WAL file.
        wal = Path(str(self.path) + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise ValueError("S03 存在未合并的 WAL，请使用已完成发布的只读副本")
        with self.path.open("rb") as stream:
            wal_mode = stream.read(20)[18:20] == b"\x02\x02"
        uri = self.path.as_uri() + "?mode=ro" + ("&immutable=1" if wal_mode else "")
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            yield db


def _state(state, value):
    if state == "observed" and value == 0:
        return "observed_zero"
    return _STATES.get(state, state)


def _matches(row, scope):
    if scope.get("route") and route_alias(scope["route"], (row["route"],))[0] != row["route"]:
        return False
    if scope.get("lane") and lane_alias(scope["lane"]) != lane_alias(row["lane"]):
        return False
    for key in ("section", "direction", "segment_id", "year"):
        if scope.get(key) is not None and scope[key] != row[key]:
            return False
    if "start_m" in scope and (row["end_m"] is None or row["end_m"] <= scope["start_m"]):
        return False
    if "end_m" in scope and (row["start_m"] is None or row["start_m"] >= scope["end_m"]):
        return False
    return row["year"] <= scope.get("as_of_year", row["year"])


def _available_year(source):
    raw = str(source.get("times", {}).get("available_at") or "")
    try:
        return int(raw) if raw.isdecimal() and len(raw) == 4 else datetime.fromisoformat(raw.replace("/", "-")).year
    except ValueError:
        return None


def _s03_rows(facts, metric, cutoff=None):
    """Resolve one indicator at its surveyed grain, independently of PCI source priority."""
    key = _FIELDS[metric]
    groups, withheld = defaultdict(list), {}
    for fact in facts:
        if cutoff and fact["year"] > cutoff:
            continue
        primary = fact["indicator"] == key
        evidence = []
        for source in fact["sources"]:
            score = source if primary else source.get("metrics", {}).get(key)
            if score is not None:
                evidence.append((fact, source, score, _available_year(source)))
        if not evidence:
            continue
        current = [v for v in evidence if not cutoff or (v[3] or cutoff) <= cutoff]
        # Respect an explicit human choice on this indicator only. A decision
        # made from later evidence is not a historical observation.
        if primary and len(current) == len(evidence) and fact.get("primary_source_id") and not fact.get("pending_conflict"):
            current = [v for v in current if v[1]["id"] == fact["primary_source_id"]]
        grain = tuple(fact.get(k) for k in (*_LOCATION, "year", "survey_date", "batch", "score_version"))
        groups[grain].extend(current)
        if not current:
            # Retain a dated gap, never the unpublished score or its cell.
            _, first, _, available = min(evidence, key=lambda v: (v[3] or 0, v[1]["id"]))
            withheld[grain] = (fact, first, available)

    for grain, candidates in groups.items():
        observed = [v for v in candidates if v[2]["state"] == "observed"]
        if not candidates:
            fact, source, available = withheld[grain]
            score, state = {}, "not_available_at_origin"
        else:
            fact, source, score, available = min(observed or candidates, key=lambda v: (
                v[3] or 0, v[2]["state"], v[1]["id"]))
            conflict = (len({v[2]["value"] for v in observed}) > 1 or
                        any(v[2]["state"] == "conflict" for v in candidates))
            state = "conflict" if conflict else score["state"]
        value = score["value"] if state == "observed" else None
        location = {k: fact[k] for k in _LOCATION}
        row = dict(**location, segment_id=identity(location, fact.get("score_version"))[:24],
                   fact_id=fact["id"], row_key=source["id"], year=fact["year"],
                   survey_date=fact.get("survey_date"), batch=fact.get("batch"),
                   score_version=fact.get("score_version"), metric=metric, value=value,
                   state=_state(state, value), source_row=source["row"], cell=score.get("cell"),
                   source_id=source["file_id"], available_year=available)
        origins = list(dict.fromkeys(v[0]["id"] for v in candidates))
        if len(origins) > 1:
            row["fact_ids"] = origins
        yield row, fact


def _target_details(facts, metric, cutoff):
    # S03's interval selector tests a PCI-shaped availability flag. Project
    # only that flag onto the survey grain, keeping actual indicator rows intact.
    view = [dict(fact, indicator="pci_standard_t", state="observed" if row["value"] is not None else row["state"],
                 pci=row["value"], target_row=row) for row, fact in _s03_rows(facts, metric, cutoff)]
    return [item["target_row"] for item in _detail_only(view)]


def _excluded_rows(db, project, version):
    """Each normal release stores only its own issues. Restore follows the restored branch."""
    count = 0
    while version:
        row = db.execute("SELECT receipt,manifest FROM versions WHERE project=? AND version=?",
                         (project, version)).fetchone()
        if row is None:
            return None
        try:
            receipt, manifest = map(json.loads, row)
        except (ValueError, TypeError):
            return None
        if not isinstance(receipt, dict) or not isinstance(manifest, dict) or receipt.get("base_version") != version - 1:
            return None
        restored = receipt.get("restore_version")
        parent = restored or receipt.get("base_version")
        if type(parent) is not int or not 0 <= parent < version or not isinstance(manifest.get("issues"), list):
            return None
        if not restored:
            count += sum(issue.get("code") == "non_asphalt" for issue in manifest["issues"])
        version = parent
    return count


@dataclass(frozen=True)
class RoadMount:
    """Isolated inspection/envelope publication without a production portfolio ledger."""
    database: Path
    h1: Path
    envelope: Path


def _mounted_frame(metric, database=None):
    # Read at the original inspection grain. Never assign a direction-level MQI to each lane.
    field = "pci_standard" if metric == "PCI" else metric.lower()
    alias = _FIELDS[metric]
    with duckdb.connect(str(database or mounted_database()), read_only=True) as db:
        columns = {row[0] for row in db.execute("DESCRIBE inspections").fetchall()}
        # Older publications omit some indicators and/or the explicit survey length.
        # An absent score column is 'not_provided', distinct from a blank cell.
        projection = [f"i.{name}" for name in ("length_m", "segment_length_m") if name in columns]
        if field in columns:
            projection.append(f"i.{field} AS {alias}")
        optional = "".join(f"{item}," for item in projection)
        return db.execute(f"""
            SELECT i.route_id,r.project_name AS management_unit,i.direction_code,i.lane_code,
                   i.start_stake_m AS start_m,i.end_stake_m AS end_m,i.pavement_type,
                   i.evaluation_year AS as_of_year,i.inspection_id,i.source_record_id,
                   {optional}s.relative_path AS source_file,s.sheet_name AS source_sheet,
                   s.row_number AS source_row,s.file_sha256, m.segment_id, c.record_id IS NOT NULL AS conflict
            FROM inspections i JOIN routes r USING(route_id)
            JOIN source_records s ON i.source_record_id=s.source_record_id
            LEFT JOIN segment_inspection_mapping m ON i.inspection_id=m.inspection_id
                    AND m.match_method='exact_lane_interval'
            LEFT JOIN (SELECT DISTINCT record_id FROM data_conflicts WHERE standard_table='inspections') c
                   ON c.record_id=i.inspection_id
            WHERE i.source_table_type='PQI'
            ORDER BY i.route_id,i.direction_code,i.lane_code,start_m,as_of_year,i.inspection_id
        """).df()


def _groups(rows, keys):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in keys)].append(row)
    return groups


def _series(rows, origin):
    """Never mix score versions, lanes or multiple surveys of ambiguous annual order."""
    for group in _groups(rows, ["segment_id", *_LOCATION, "score_version"]).values():
        eligible = [r for r in group if r["year"] <= origin and (r.get("available_year") or origin) <= origin
                    and not r.get("quality_blocked")]
        years = _groups(eligible, ["year"])
        usable = {year: items[0] for (year,), items in years.items()
                  if len(items) == 1 and items[0]["value"] is not None}
        base = usable.get(origin)
        losses = [max(0., usable[y-1]["value"] - row["value"]) for y, row in usable.items() if y-1 in usable]
        last = max(eligible or group, key=lambda r: r["year"])
        reason = None
        if not base:
            reason = "missing_baseline" if len(years.get((origin,), [])) <= 1 else "ambiguous_baseline"
            if (origin,) not in years:
                at_origin = [r for r in group if r["year"] == origin]
                if at_origin:
                    last = at_origin[0]
                    reason = ("quality_blocked_excluded" if all(r.get("quality_blocked") for r in at_origin)
                              else "not_available_at_origin")
        yield (base or last), losses, reason


class DomainAdapter:
    @classmethod
    def closed_scenario(cls, project_id="closed_scenario", data_version=None, **options):
        return cls("closed_scenario", None, project_id, data_version, **options)

    def __init__(self, backend, source, project_id: str, data_version: str | None = None, *, mount: RoadMount | None = None,
                 duckdb_path=None, dense_provider=None, reranker_provider=None, standards=None, exclude_route_id=None,
                 exclude_spatial_block_id=None):
        self.mount = mount
        self.duckdb_path, self.standards = duckdb_path, standards
        self.dense_provider, self.reranker_provider = dense_provider, reranker_provider
        self.exclude_route_id, self.exclude_spatial_block_id = exclude_route_id, exclude_spatial_block_id
        self.backend, self.project_id = backend, project_id
        self.meta = self.manager = self.store = None
        if backend == "closed_scenario":
            self.source = self.mount = self.duckdb_path = None
            self.project_id = project_id or "closed_scenario"
            self.data_version = data_version or "closed_scenario_v1"
            self.parameter_version = "not_provided"
            self.latest_year = None
            self.versions = [self.data_version]
        elif backend == "s03":
            self.store = _PublishedStore(source)
            with self.store.transaction() as db:
                self.versions = [r[0] for r in db.execute(
                    "SELECT version FROM versions WHERE project=? ORDER BY version", (project_id,))]
                if not self.versions:
                    raise ValueError("项目没有已发布版本")
                version = int(data_version) if data_version is not None else self.versions[-1]
                if version not in self.versions:
                    raise ValueError("项目版本不匹配")
                try:
                    self.data = snapshot(db, project_id, version)
                    self.excluded = _excluded_rows(db, project_id, version)
                except Problem as exc:
                    raise ValueError("S03 发布版本校验失败") from exc
            self.data_version, self.parameter_version = str(version), "not_provided"
            self.latest_year = max(f["year"] for f in self.data["facts"])
        elif backend == "workspace":
            self.manager = source if isinstance(source, WorkspaceManager) else WorkspaceManager(source)
            self.meta = self._workspace_meta()
            if not self.meta.years or data_version is not None and data_version != self.meta.data_version:
                raise ValueError("项目无实测版本或版本不匹配")
            self.data_version = self.meta.data_version
            self.versions = [self.data_version]
            self.parameter_version = self.meta.parameter_version or "not_provided"
            self.latest_year = max(self.meta.years)
            if project_id == ROAD:
                with Path(mount.h1 if mount else MOUNT["h1"]).open(encoding="utf-8") as stream:
                    self.blocked = {(r["inspection_id"], int(r["evaluation_year"])) for r in map(json.loads, stream)
                                    if r["status"] == "quality_blocked"}
        else:
            raise ValueError("未知工程数据源")

    def check_output(self, path):
        if self.backend == "closed_scenario":
            return
        root = self.store.root if self.store else self.manager.projects_root
        if Path(path).expanduser().resolve().is_relative_to(root.resolve()):
            raise ValueError("会话和导出目录必须独立于原始项目")

    def _workspace_meta(self):
        if self.project_id == ROAD:
            return self.manager.get_project(self.project_id)
        with supplemental_tables.publish_lock():
            return self.manager.get_project(self.project_id)

    @contextmanager
    def _regional_read(self):
        """Validate the binding inside the same critical section as the dependent file reads."""
        with supplemental_tables.publish_lock():
            self._check_binding()
            yield

    def _check_binding(self):
        if self.manager:
            current = self._workspace_meta()
            if (current.data_version, current.parameter_version) != (self.data_version, self.meta.parameter_version):
                raise ValueError("项目或参数版本已变化，请新建会话")

    def current_versions(self):
        """A review needs the live publication, even when a historic release is mounted."""
        if self.backend == "closed_scenario":
            return self.data_version, self.parameter_version
        if self.store:
            with self.store.transaction() as db:
                latest, = db.execute("SELECT max(version) FROM versions WHERE project=?", (self.project_id,)).fetchone()
            return str(latest), self.parameter_version
        current = self._workspace_meta()
        return current.data_version, current.parameter_version or "not_provided"

    def _regional_observations(self):
        with self._regional_read():
            frame = self.manager.units(self.project_id, history=True)
            sources = supplemental_tables.read_manifest(self.manager, self.meta)["base_sources"]
            missing = {}
            issues = self.manager.project_dir(self.project_id) / "import_issues.jsonl"
            if self.meta.import_issues and issues.is_file() and not issues.is_symlink():
                with issues.open() as stream:
                    for line in stream:
                        item = json.loads(line)
                        missing[item["source_locator"], item["field"], str(item.get("as_of_year"))] = item.get("original_value")
        mapped = {key: set(mapping.values()) for key, mapping in supplemental_tables.source_mappings(sources).items()}
        return frame, mapped, missing

    def _records(self, scope, *, trace=False, descriptive=False):
        if self.backend == "closed_scenario":
            return []
        metric = scope.get("metric", "PCI")
        if self.store:
            candidates = _target_details(self.data["facts"], metric, scope.get("as_of_year"))
            routed = location_selection(candidates, {"route": scope.get("route")})
            return location_selection([row for row in routed if _matches(row, scope)], {"lane": scope.get("lane")})
        if self.project_id == ROAD:
            frame = _mounted_frame(metric, self.mount.database) if self.mount else _mounted_frame(metric)
            mapped, missing = {}, {}
        else:
            frame, mapped, missing = self._regional_observations()
        if scope.get("as_of_year"):
            frame = frame[frame.as_of_year.le(scope["as_of_year"])]
        route, prefix = route_alias(scope.get("route"), frame.route_id.values)
        frame = select_rows(frame, [route] if route else None)
        if prefix:
            # Resolve the qualifier before other filters can hide a known section.
            columns = ["management_unit", "region_name", "management_unit_from_section"]
            sections = {supplemental_tables.measured_section(r)
                        for r in records(frame[frame.columns.intersection(columns)].drop_duplicates())}
            section = route_section(prefix, sections)
            if section and scope.get("section") not in (None, section):
                return []
            if section:
                scope = scope | {"section": section}
        if scope.get("segment_id"):
            frame = select_rows(frame, segment_ids=[scope["segment_id"]])
        # Prefer exact lanes within the chosen survey and stake range, after filtering.
        scope = scope | {"route": route}
        result = []
        key = _FIELDS[metric]
        for r in records(frame):
            value = r.get(key)
            state = "observed" if value is not None else "not_provided" if key not in r else "blank"
            if value is None:
                filename = r.get("source_file")
                fields = mapped.get((filename, r.get("source_sheet")), mapped.get((filename, None)))
                if fields is not None and key not in fields and f"{key}@{r['as_of_year']}" not in fields:
                    state = "not_provided"
                else:
                    raw = missing.get((r.get("source_locator"), key, str(r["as_of_year"])))
                    state = _STATES.get(raw, state)
            if not descriptive and r.get("pavement_type") == "cement":
                state, value = "non_asphalt_excluded", None
            elif r.get("conflict"):
                state, value = "conflict", None
            sid = r.get("segment_id") or identity(*(r.get(k) for k in (
                "route_id", "direction_code", "lane_code", "start_m", "end_m")))[:24]
            fid = r.get("inspection_id") or identity(self.data_version, sid, r["as_of_year"], r.get("source_record_id"))
            row = dict(route=r["route_id"], section=supplemental_tables.measured_section(r),
                       direction=r.get("direction_code"), lane=r.get("lane_code"), start_m=r.get("start_m"),
                       end_m=r.get("end_m"), segment_id=sid, year=r["as_of_year"], score_version=None,
                       metric=metric, value=value, state=_state(state, value), fact_id=fid, row_key=fid,
                       source_row=r.get("source_row"), source_id=r.get("source_record_id"))
            surface = r.get("pavement_type")
            row["pavement_type"] = surface if surface in {"asphalt", "cement"} else "unknown"
            length = r.get("length_m") or r.get("segment_length_m")
            if _finite_number(length) and length > 0:
                row["length_m"] = length
            if trace and self.project_id != ROAD:
                row.update({k: r.get(k) for k in ("source_file", "source_sheet", "source_locator")})
            if self.project_id == ROAD:
                row["quality_blocked"] = (fid, row["year"]) in self.blocked
            if _matches(row, scope):
                result.append(row)
        return location_selection(result, {"lane": scope.get("lane")})

    def materials_project_dir(self):
        if self.backend == "closed_scenario":
            return None
        if self.manager:
            return self.manager.project_dir(self.project_id)
        if not re.fullmatch(r"[\w-][\w.-]{0,95}", self.project_id):
            raise ValueError("项目资料绑定无效")
        # S03's SQLite is shared. Never read a materials/ folder on its unscoped root.
        project = self.store.root / "projects" / self.project_id
        return project if project.exists() else self.store.root / self.project_id

    def material_scope(self, scope):
        """Resolve unique segment locations for retrieval and citation checks without changing the host scope."""
        bound = dict(route=scope.get("route"), region=scope.get("section"), segment_id=scope.get("segment_id"))
        if bound["segment_id"] and (not bound["region"] or not bound["route"]):
            rows = self._records({"segment_id": bound["segment_id"]})
            for key, field in (("region", "section"), ("route", "route")):
                if not bound[key]:
                    values = {row[field] for row in rows if row.get(field)}
                    if len(values) == 1:
                        bound[key] = values.pop()
        return bound

    def execute(self, tool_name: str, args: dict, scope: dict, *, flags=None, progress=None) -> DomainResult:
        self._check_binding()
        if tool_name in {"lookup_normative_clauses", "search_project_documents", "search_historical_cases"}:
            from .case_prototypes import search_historical_cases
            from .knowledge_index import KnowledgeIndex
            index = KnowledgeIndex(flags=flags, standards=self.standards, dense_provider=self.dense_provider,
                                   reranker_provider=self.reranker_provider)
            params = dict(args)
            cutoff = scope.get("as_of_year") or scope.get("year")
            if cutoff:
                params["as_of_year"] = min(params.get("as_of_year") or cutoff, cutoff)
            if tool_name == "lookup_normative_clauses":
                return index.lookup_normative_clauses(**params)
            if tool_name == "search_project_documents":
                if self.backend == "closed_scenario":
                    return DomainResult([], dict(eligible_count=0, as_of_year=params.get("as_of_year"),
                        list_only=params.get("list_only", False), max_doc_year=None,
                        availability_unknown_excluded=0, reranked_count=0), knowledge_kind="project_document")
                for key, bound in self.material_scope(scope).items():
                    if bound is not None:
                        if params.get(key, bound) != bound:
                            raise ValueError("项目资料不能替换宿主绑定的路线、政区或路段")
                        params[key] = bound
                return index.search_project_documents(self.materials_project_dir(), **params)
            for key, bound in (("exclude_route_id", self.exclude_route_id or scope.get("route")),
                               ("exclude_spatial_block_id", self.exclude_spatial_block_id)):
                if bound is not None:
                    if params.get(key, bound) != bound:
                        raise ValueError("不得替换宿主绑定的案例排除范围")
                    params[key] = bound
            if self.backend == "closed_scenario":
                return search_historical_cases(case_snapshot=True, **params)
            return search_historical_cases(duckdb_path=self.duckdb_path, **params)
        if tool_name == "trace_source_cells":
            result = self._trace(args, scope)
        elif tool_name in {"inspect_project_inventory", "query_measured_records"}:
            # Bound the read before resolving late observations or overlapping survey rows.
            # A later derived step may bind the session to this same read cutoff.
            cutoff = scope.get("as_of_year") or scope.get("year")
            scope = scope | {"as_of_year": cutoff or self.latest_year}
            if tool_name == "inspect_project_inventory":
                rows = self._records(scope)
                result = self._inventory(rows, scope)
            else:
                requested = args.get("metrics") or [scope.get("metric", "PCI")]
                if self.backend != "workspace" and args.get("pavement_type") in {"cement", "all"}:
                    raise ValueError("仅工作区实测支持水泥与全路面统计")
                rows = [row for metric in requested for row in self._records(
                    scope | {"metric": metric}, descriptive=self.backend == "workspace")]
                result = _query(rows, args, workspace=self.backend == "workspace")
                if self.latest_year is not None:
                    result.metrics["as_of_year"] = scope["as_of_year"]
        else:
            if self.backend == "closed_scenario":
                return self._empty_scenario_result(tool_name, args, scope)
            if (tool_name in {"assess_planning_readiness", "run_performance_forecast"}
                    and scope.get("metric", "PCI") != "PCI"):
                raise ValueError("当前预测与规划就绪评估只支持标准 PCI")
            # A one-year request is a valid historical forecast origin when the
            # caller supplied ``year``.  It is never allowed to leak a future
            # observation into the feature window.
            origin = scope.get("as_of_year", scope.get("year", self.latest_year))
            history = {**scope, "as_of_year": origin, "metric": "PCI"}
            history.pop("year", None)
            history_rows = self._records(history)
            cement = {r["segment_id"] for r in history_rows
                      if r["year"] == origin and r.get("pavement_type") == "cement"}
            rows = [r for r in history_rows if r["segment_id"] not in cement and r["state"] != "non_asphalt_excluded"
                    and (self.store or r["pavement_type"] == "asphalt")]
            series = list(_series(rows, origin))
            if tool_name in {"screen_treatments_and_voi", "generate_maintenance_plan"}:
                series = [s for s in series if s[2] != "quality_blocked_excluded"]
            if tool_name == "assess_planning_readiness":
                result = self._readiness(series, args, origin)
            elif tool_name == "run_performance_forecast":
                result = self._forecast(series, args, origin, progress=progress)
            elif tool_name == "screen_treatments_and_voi":
                result = self._screen(series, args, origin, progress=progress)
            elif tool_name == "generate_maintenance_plan":
                result = self._plan(series, args, scope, origin)
            else:
                raise ValueError("未知领域工具")
            result.metrics["non_asphalt_excluded"] = len(cement)
        if tool_name not in {"trace_source_cells", "query_measured_records"}:
            result.metrics["quality_blocked_excluded"] = sum(bool(r.get("quality_blocked")) for r in rows)
        self._check_binding()
        return result

    def _empty_scenario_result(self, tool_name, args, scope):
        """No survey series, screening engine or project planner is mounted in this mode."""
        origin = scope.get("as_of_year") or scope.get("year")
        if tool_name == "assess_planning_readiness":
            return self._readiness([], args, origin)
        if tool_name == "run_performance_forecast":
            return self._forecast([], args, origin)
        if tool_name == "screen_treatments_and_voi":
            return DomainResult([], dict(as_of_year=origin, total_segments=0, candidate_count=0),
                                knowledge_kind="rule_inference")
        if tool_name == "generate_maintenance_plan":
            return DomainResult([], dict(as_of_year=origin, selected_available=False, spend_yuan=None,
                plan_level="L1", horizon_years=args.get("library_years", 5), metric=scope.get("metric", "PCI"),
                strategy=args.get("strategy"), budget_yuan=args.get("budget_yuan")), knowledge_kind="decision_analysis")
        raise ValueError("未知领域工具")

    def _project_parameters_summary(self):
        """Read only the bound snapshot. Count explicit caps before the planner fills missing years."""
        params = self.meta.parameters if self.meta and self.project_id != ROAD else None
        policy = params.planning if params else None
        annual = params.budget_yuan if params else None
        total = policy.total_yuan if policy else None
        caps = sum(cap is not None for cap in policy.annual_yuan) if policy else 0
        rates = params.rates if params else {}
        # Project aliases, including TRT_-shaped ones, may contain private pricing details.
        methods = sorted(rates.keys() & canonical_treatment_ids()) if rates else []
        return ProjectParametersSummary(
            configured=params is not None, default_read_only=self.project_id == ROAD,
            parameter_version=self.parameter_version, annual_budget_yuan=annual, planning_total_yuan=total,
            annual_caps_count=caps, width_m=params.width_m if params else None,
            custom_rate_count=len(rates), custom_rate_methods=methods,
            target_pqi=policy.target_percent if policy and policy.metric == "PQI" else None,
            target_mqi=policy.target_percent if policy and policy.metric == "MQI" else None,
            budget_available=annual is not None or total is not None or caps > 0,
        ).model_dump()

    def _inventory(self, rows, scope):
        counts = _state_counts(rows)
        extra = {}
        summary = SupplementalTablesSummary().model_dump()
        if self.backend == "closed_scenario":
            sheets = []
        elif self.store:
            sheets = [dict(file=s["name"], sheet=s.get("sheet_name") or "CSV", rows=s["rows"],
                           headers=s["columns"], sha256=s["sha256"], selected=s["selected"]) for s in self.data["sheets"]]
            excluded = self.excluded
            if set(scope).intersection((*_LOCATION, "segment_id", "year")) or scope.get("as_of_year", self.latest_year) < self.latest_year:
                # S03 already removed non-asphalt cells before parsing their location.
                extra["project_non_asphalt_excluded"] = excluded
                extra["scoped_exclusions"] = "unlocated"
                counts["non_asphalt_excluded"] = None
            else:
                counts["non_asphalt_excluded"] = excluded
        elif self.project_id == ROAD:
            with duckdb.connect(str(self.mount.database if self.mount else mounted_database()), read_only=True) as db:
                sheets = records(db.execute("""SELECT relative_path AS file, sheet_name AS sheet,
                     file_sha256 AS sha256,count(*) AS rows FROM source_records
                     GROUP BY ALL ORDER BY file,sheet""").df())
        else:
            with self._regional_read():
                # Rows already encode the exact resolved route/lane selection. Reapplying
                # the surface labels as Parquet predicates would discard those hits.
                selected = {k: v for k, v in scope.items() if k not in ("route", "lane")}
                for key in ("route", "lane"):
                    labels = {r[key] for r in rows}
                    if scope.get(key) and len(labels) == 1:
                        selected[key] = next(iter(labels))
                sources, summary = supplemental_tables.inventory(self.manager, self.meta, selected, rows)
            sheets = []
            for source in sources:
                for spec in source["sheets"] or [source]:
                    sheets.append(dict(file=source["filename"], sheet=spec.get("sheet_name") or
                                       Path(source["filename"]).suffix[1:].upper(), role=source["role"],
                                       sha256=source["source_sha256"], headers=list(spec["mapping"])))
        for sheet in sheets:
            for key in ("file", "sheet", "headers"):
                if key in sheet:
                    sheet[key] = untrusted_source(str(sheet[key]), sheet["sha256"], key)
        metrics = dict(data_version=self.data_version, parameter_version=self.parameter_version, as_of_year=scope["as_of_year"],
                       project_parameters_summary=self._project_parameters_summary(), supplemental_tables=summary,
                       versions=self.versions, state_counts=dict.fromkeys(_MISSING, 0) | dict(counts),
                       record_count=len(rows), raw_observed_count=_raw_observed(rows),
                       total_segments=len({r["segment_id"] for r in rows}),
                       **{key + "s": sorted({r[key] for r in rows if r[key] is not None})
                          for key in ("year", "route", "section", "direction", "lane")})
        if self.store and self.excluded is None:
            return DomainResult(sheets, metrics | extra, "partial", issues=[
                dict(code="lineage_unavailable", message="发布来源链不完整，非沥青排除数待核")])
        return DomainResult(sheets, metrics | extra)

    def _readiness(self, series, args, origin):
        params = {}
        if self.meta and self.meta.parameters and not self.mount:
            from ..agent_v5.agentic_v5_3.tools import read_project_parameters
            with self._regional_read():
                params = read_project_parameters(self.project_id, projects_root=self.manager.projects_root).result
        missing = []
        if not params.get("budget_available") and args.get("budget_yuan") is None:
            missing.append("budget_yuan")
        if not params.get("parameters", {}).get("width_m"):
            missing.append("width_m")
        if not self.meta or not self.meta.parameters or not self.meta.parameters.rates:
            missing.append("project_unit_prices")
        rows = [dict(**_locator(r), adjacent_pairs=len(loss), baseline_available=not reason, reason=reason)
                for r, loss, reason in series]
        pairs = sum(len(loss) for _, loss, _ in series)
        available = sum(not reason for _, _, reason in series)
        levels = dict(L1="screenable" if available else "verify_baseline",
                      L2="verify_pricing" if missing else "price_comparison", L3="field_verification")
        metrics = dict(levels=levels, as_of_year=origin, adjacent_pairs=pairs, total_segments=len(rows),
                       project_parameters_summary=self._project_parameters_summary(),
                       baseline_segments=available, missing=missing, parameter_status=params.get("classification", {}))
        return DomainResult(rows, metrics, "partial" if missing or available < len(rows) or not pairs else "complete")

    @property
    def supports_decay_model(self):
        return bool(self.manager and self.project_id != ROAD)

    def _forecast(self, series, args, origin, *, progress=None):
        horizon = args.get("horizon_years", 5)
        curves, model, issues = {}, "same_site_mean_annual_loss", []
        traffic_scenarios = False
        if self.store and args.get("decay_model"):
            raise ValueError("S03 仅支持同址相邻年衰减基线，请省略地区模型参数")
        if self.manager and any(not reason for _, _, reason in series):
            curves, model, traffic_scenarios = self._workspace_curves(origin, horizon, args)
        rows = []
        for r, losses, reason in _with_progress(series, progress):
            yearly = []
            if not reason and self.store:
                if losses:
                    # No-new-maintenance scenario. Improvements contribute zero loss.
                    loss = fmean(losses)
                    yearly = [dict(year=origin + h, pci=round(max(0., r["value"] - h * loss), 6))
                              for h in range(1, horizon + 1)]
                else:
                    reason = "no_adjacent_pair"
            elif not reason:
                yearly = curves.get(r["segment_id"], [])
                if len(yearly) != horizon:
                    reason = "no_model_support"
            rows.append(dict(**_locator(r), as_of_year=origin, baseline_pci=r["value"] if reason in
                             (None, "no_adjacent_pair", "no_model_support") else None,
                             adjacent_pairs=len(losses), yearly=yearly, reason=reason,
                             knowledge_kind="model_prediction"))
        valid = sum(len(r["yearly"]) for r in rows)
        reasons = Counter(r["reason"] for r in rows if r["reason"])
        for code, count in reasons.items():
            label = {"missing_baseline": "缺基期标准 PCI", "ambiguous_baseline": "同年多次检测待核",
                     "quality_blocked_excluded": "基期观测被 H1 质量隔离",
                     "not_available_at_origin": "资料尚未可用", "no_model_support": "模型缺少可用支持",
                     "no_adjacent_pair": "无同址相邻年配对"}[code]
            issues.append(dict(code=code, message=f"{count} 段{label}"))
        metrics = dict(as_of_year=origin, horizon_years=horizon, model=model, decay_model=args.get("decay_model"), total_segments=len(rows),
                       forecastable_segments=sum(len(r["yearly"]) == horizon for r in rows),
                       missing_baseline_segments=reasons["missing_baseline"], valid_values=valid,
                       availability="按检测年截断，资料实际可用时间未知时不假设当年已知")
        if self.manager and self.project_id != ROAD:
            metrics["traffic_scenarios"] = traffic_scenarios
        return DomainResult(rows, metrics, "partial" if reasons else "complete", "model_prediction", issues)

    def _workspace_curves(self, origin, horizon, args):
        from ..agent_v5.regional_forecast import _fit_lock, _project_paths
        from ..agent_v5.tools_prediction import _validate
        traffic_scenarios = False
        if self.project_id == ROAD:
            if args.get("decay_model"):
                raise ValueError("内置路网使用已封存的情景包络，不适用地区衰减模型")
            paths = pd.read_parquet(self.mount.envelope if self.mount else MOUNT["envelope"], filters=[("as_of_year", "=", origin),
                                    ("scenario", "=", "medium"), ("horizon", "<=", horizon)])
            _validate(paths)
            kind = "mounted_ipcw_envelope"
        else:
            kind = args.get("decay_model") or self.meta.parameters.planning.decay_model
            with self._regional_read(), _fit_lock:
                _, paths, _, support = _project_paths(self.manager.projects_root, self.project_id,
                                                      self.data_version, origin, kind)
            if paths is None:
                return {}, kind, False
            traffic_scenarios = support["traffic_scenarios"]
            scenario = "medium" if traffic_scenarios else "baseline"
            paths = paths[paths.scenario.eq(scenario) & paths.horizon.le(horizon)]
        curves = defaultdict(list)
        for row in paths.sort_values(["segment_id", "target_year"]).itertuples():
            if row.as_of_year != origin or row.target_year != origin + row.horizon:
                raise ValueError("预测起报年与目标年不符")
            curves[row.segment_id].append(dict(year=row.target_year, pci=row.pci_stabilized_ipcw,
                                              pci_min=row.pci_min, pci_max=row.pci_max))
        return curves, kind, traffic_scenarios

    def _trace(self, args, scope, *, audit_progress=None):
        if "indicator_facts" in args:
            rows, issues = [], []
            for name, ids in args["indicator_facts"].items():
                traced = self._trace({"fact_ids": ids}, scope | {"metric": name})
                rows.extend(traced.rows)
                issues.extend(traced.issues)
                if len(rows) > 50:
                    raise ValueError("各指标展开后原格超过 50 条")
            return DomainResult(rows, dict(verified_count=sum(r["verified"] for r in rows)),
                                "partial" if issues else "complete", "source_evidence", issues)
        requested = args.get("fact_ids") or args.get("row_keys") or [args.get("fact_id") or args.get("row_key")]
        order = {key: i for i, key in enumerate(dict.fromkeys(requested)) if key}
        ids = set(order)
        if not ids or len(ids) > 50 and not (self.store and audit_progress):
            raise ValueError("每次须指定 1 至 50 条来源")
        metric = scope.get("metric", "PCI")
        rows = []
        if self.store:
            sources, found = [], set()
            sheets = {s["id"]: s for s in self.data["sheets"]}
            for index, fact in enumerate(self.data["facts"]):
                if audit_progress and index % 25 == 0:
                    audit_progress(0, len(ids))
                for source in fact["sources"]:
                    match = ids.intersection((fact["id"], source["id"]))
                    if not match:
                        continue
                    cutoff = scope.get("as_of_year") or scope.get("year")
                    if audit_progress and scope.get("year") and fact["year"] != scope["year"]:
                        continue
                    if cutoff and (fact["year"] > cutoff or (_available_year(source) or cutoff) > cutoff):
                        continue
                    key = _FIELDS[metric]
                    if source["field"] != key:
                        score = source.get("metrics", {}).get(key)
                        if not score:
                            continue
                        sheet = sheets[source["sheet_id"]]
                        header = next(c for c, f in sheet["mapping"].items() if f == key)
                        source = dict(source, **score, field=key, header=header,
                                      column=get_column_letter(sheet["columns"].index(header) + 1))
                    found.update(match)
                    sources.append(source)
                    rows.append(_cell(fact["id"], source["id"], source, True))
            if found != ids or len(sources) > 50 and not audit_progress:
                raise ValueError("来源不在当前版本或原格超过 50 条")
            try:
                paths = self.store.verify(self.data["files"])
                if audit_progress:
                    _audit_cells(self.data, paths, sources, audit_progress)
                else:
                    _check_cells(self.data, paths, sources)
            except Problem as exc:
                raise ValueError("原件缺失、摘要变化或原格与发布版本不符") from exc
        else:
            selection = {"metric": metric}
            if cutoff := scope.get("as_of_year") or scope.get("year"):
                selection["as_of_year"] = cutoff
            for r in self._records(selection, trace=True):
                if r["fact_id"] in ids:
                    rows.append(self._workspace_cell(r))
            if len(rows) != len(ids):
                raise ValueError("来源不在当前项目版本")
        rows.sort(key=lambda r: order.get(r["fact_id"], order.get(r["row_key"])))
        for row in rows:
            row["metric"] = metric
        count = sum(r["verified"] for r in rows)
        issues = [] if count == len(rows) else [dict(code="original_unavailable", message="仅能追溯已发布记录，未核验原格")]
        return DomainResult(rows, dict(verified_count=count), "partial" if issues else "complete", "source_evidence", issues)

    def _workspace_cell(self, row):
        if self.project_id == ROAD:
            return self._read_workspace_cell(row)
        with self._regional_read():
            return self._read_workspace_cell(row)

    def _read_workspace_cell(self, row):
        header_row = 1
        if self.project_id == ROAD:
            with duckdb.connect(str(self.mount.database if self.mount else mounted_database()), read_only=True) as db:
                name, sheet, digest = db.execute("""SELECT relative_path,sheet_name,file_sha256
                    FROM source_records WHERE source_record_id=?""", [row["source_id"]]).fetchone()
            folder, path = ((self.mount.database.parent, self.mount.database.parent / name)
                            if self.mount else (ROOT / "data/raw", ROOT / name))
            header = row["metric"]
        else:
            folder = self.manager.project_dir(self.project_id)
            sources = supplemental_tables.read_manifest(self.manager, self.meta)["base_sources"]
            locator = row.get("source_locator") or ""
            name = row.get("source_file") or next((s["source_file"] for s in sources if locator.startswith(
                (s["source_file"] + "#sheet=", s["source_file"] + "!R"))), self.meta.source_file)
            entry = next((s for s in sources if s["active"] and s["source_file"] == name), None)
            if entry is None:
                raise ValueError("检测原件未登记或已停用")
            digest = entry["source_sha256"]
            if not name or Path(name).name != name:
                raise ValueError("项目原件名无效")
            path = folder / "originals" / name
            if path.parent.is_symlink() or path.is_symlink():
                raise ValueError("项目原件必须位于项目内")
            if not path.exists() and entry is sources[0]:
                path = folder / name
            sheet = row["source_sheet"]
            spec = next((s for s in entry["sheets"] if s["sheet_name"] == sheet), entry)
            mapping = spec["mapping"]
            header_row = spec.get("header_row", 1)
            key = _FIELDS[row["metric"]]
            inverse = {v: k for k, v in mapping.items()}
            header = inverse.get(f"{key}@{row['year']}", inverse.get(key))
        source = dict(file=name, sheet=sheet or path.suffix[1:].upper(), row=row["source_row"], sha256=digest,
                      header=header, column=None, cell=None, raw_value=None)
        verified = False
        if (path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(folder.resolve())
                and digest and header and row["source_row"]):
            with path.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("地区原件摘要与发布记录不符")
            n, headers = row["source_row"], []
            if path.suffix.lower() == ".csv":
                for encoding in ("utf-8-sig", "gb18030"):
                    try:
                        with path.open(encoding=encoding, newline="") as stream:
                            reader = csv.reader(stream)
                            headers = next((line for line in reader if reader.line_num == header_row), [])
                            raw_row = next((line for line in reader if reader.line_num == n), ())
                        break
                    except UnicodeDecodeError:
                        if encoding == "gb18030":
                            raise
            elif path.suffix.lower() == ".xlsx":
                with closing(load_workbook(path, read_only=True, keep_links=False)) as workbook:
                    page = workbook[sheet] if sheet else workbook.active
                    page.reset_dimensions()
                    headers = list(next(page.iter_rows(min_row=header_row, max_row=header_row, values_only=True), ()))
                    raw_row = next(page.iter_rows(min_row=n, max_row=n, values_only=True), ())
            elif path.suffix.lower() == ".parquet":
                frame = pd.read_parquet(path)
                headers = frame.columns.astype(str).tolist()
                raw_row = next(frame.iloc[n - 1:n].itertuples(index=False, name=None), ())
            else:
                raw_row = ()
            if self.project_id != ROAD and path.suffix.lower() in (".csv", ".xlsx"):
                headers = supplemental_tables.column_names(headers, len(raw_row))
            if header in headers and len(raw_row) > headers.index(header):
                index = headers.index(header)
                col = get_column_letter(index + 1)
                raw = raw_row[index]
                if path.suffix.lower() == ".parquet":
                    raw = json_value(raw)
                    # Preserve exact decimals and invalid source literals without emitting non-JSON numbers.
                    if raw is not None and (not isinstance(raw, (str, int, float))
                                            or isinstance(raw, float) and not isfinite(raw)):
                        raw = str(raw)
                source.update(column=col, cell=f"{col}{n}", raw_value=raw)
                try:
                    verified = row["value"] is not None and float(raw) == row["value"]
                except (TypeError, ValueError):
                    verified = False
        return _cell(row["fact_id"], row["row_key"], source, verified)

    def _screen(self, series, args, origin, *, progress=None):
        from ..agent_v5.tools_knowledge import screening_engine
        from ..knowledge_v4_1.combinatorial_voi import PackagePlanner, expected_gain
        from ..knowledge_v4_1.deontic_screening import Screening
        from ..knowledge_v4_1.network_adapter import RoadUnitRecord, maintenance_triage, matrix_state

        engine = screening_engine(self.meta) if self.meta else Screening()
        cfg = engine.config
        if args.get("treatment_id") and args["treatment_id"] not in engine.catalog:
            raise ValueError("工法不在已审核清单中")
        matrices = {(m["pavement_type"], g): m["rows"] for m in cfg["matrix"] for g in m["grades"]}
        observations = {}
        if self.meta and self.project_id != ROAD:
            with self._regional_read():
                frame = self.manager.units(self.project_id, history=True, filters=[("as_of_year", "=", origin)])
            observations = {r["segment_id"]: r for r in records(frame)}
        elif self.store:
            by_site = defaultdict(dict)
            for name, key in _FIELDS.items():
                if name == "PCI":
                    continue
                rows = self._records(dict(year=origin, as_of_year=origin, metric=name))
                eligible = [r for r in rows if (r["available_year"] or origin) <= origin]
                for (sid,), evidence in _groups(eligible, ["segment_id"]).items():
                    values = {r["value"] for r in evidence if r["value"] is not None}
                    conflict = len(values) > 1 or any(r["state"] == "conflict" for r in evidence)
                    ids = dict.fromkeys(fid for r in evidence for fid in r.get("fact_ids", [r["fact_id"]]))
                    by_site[sid].setdefault("indicator_sources", {})[name] = dict(
                        fact_ids=list(ids), state="conflict" if conflict else next(
                            (r["state"] for r in evidence if r["value"] is not None), evidence[0]["state"]))
                    if conflict:
                        by_site[sid].setdefault("conflicts", []).append(name.lower())
                    elif values:
                        by_site[sid][key] = values.pop()
            observations = by_site
        else:
            from ..agent_v5.tools_knowledge import mounted_observations, read_matrix
            if origin == self.latest_year and series and not self.mount:
                frame = mounted_observations(read_matrix(segment_ids=[r["segment_id"] for r, _, _ in series]))
                observations = {r["segment_id"]: r for r in records(frame)}
            # Join on the actual survey, never on segment alone across years.
            with duckdb.connect(str(self.mount.database if self.mount else mounted_database()), read_only=True) as db:
                surveyed = {r["inspection_id"]: r for r in records(db.execute("""
                    SELECT inspection_id,pavement_type,rqi,rdi,sri,pbi FROM inspections
                    WHERE evaluation_year=? AND source_table_type='PQI'
                """, [origin]).df())}
            for r, _, _ in series:
                sid = r["segment_id"]
                obs = observations.setdefault(sid, {})
                obs.update(surveyed.get(r["fact_id"], {}))
                obs["highway_grade"] = cfg["operational_benchmark"]["highway_grade"]
        budget = args.get("voi_budget_yuan")
        if budget is None and self.meta and self.meta.parameters:
            budget = self.meta.parameters.voi_budget_yuan
        rows, candidates, matrix = [], [], []
        for r, _, reason in _with_progress(series, progress):
            obs = observations.get(r["segment_id"], {}) if reason in (None, "missing_baseline") else {}
            facts = {k: v for k, v in obs.items() if k in engine.layers and v is not None}
            for name, key in _FIELDS.items():
                if obs.get(key) is not None:
                    facts[name.lower()] = obs[key]
            if self.store:
                facts["pavement_type"] = "asphalt"
            elif r.get("pavement_type"):
                facts["pavement_type"] = r["pavement_type"]
            if not reason:
                facts["pci"] = r["value"]
            else:
                facts.pop("pci", None)
            if facts.get("structure_category") not in cfg["domains"]["structure_category"]:
                facts.pop("structure_category", None)
            available = {k for k in ("pci", "rqi", "rdi", "sri", "pbi") if k in facts}
            mode = "full" if len(available) == 5 else "pci_fallback"
            rules = matrices.get((facts.get("pavement_type"), facts.get("highway_grade")))
            state = matrix_state(facts, rules, False) if rules else "unknown"
            triage = maintenance_triage(facts, state == "yes", mode) if "pci" in facts else "verify_baseline"
            treatments = engine.treatments_for(facts["pavement_type"]) if "pavement_type" in facts else engine.catalog
            decisions = [engine.screen(tid, facts) for tid in treatments if not args.get("treatment_id") or tid == args["treatment_id"]]
            if not reason and state == "yes" and None not in (r["start_m"], r["end_m"]):
                candidates.append(RoadUnitRecord(
                    r["segment_id"], r["route"], r["start_m"], r["end_m"], facts,
                    True, matrix_state(facts, rules, True) == "yes", "strict_upper_open", state,
                    source_record_id=r["row_key"] if self.store else r["source_id"],
                    direction_code=r["direction"], lane_code=r["lane"], input_mode=mode))
                matrix.append(decisions)
            packages = []
            for name, spec in cfg["test_packages"].items():
                gain = expected_gain(decisions, spec["fields"], cfg["voi"])
                if gain.objective > 0:
                    packages.append(dict(package=name, objective=gain.objective))
            packages.sort(key=lambda p: (-p["objective"], p["package"]))
            sources = {"PCI": dict(fact_ids=r.get("fact_ids", [r["fact_id"]]), state=r["state"])}
            if self.store:
                sources.update(obs.get("indicator_sources", {}))
            else:
                for name in _FIELDS:
                    if name != "PCI" and name.lower() in facts:
                        sources[name] = dict(fact_ids=[r["fact_id"]], state=_state("observed", facts[name.lower()]))
            ids = list(dict.fromkeys(fid for item in sources.values() for fid in item["fact_ids"]))
            rows.append(dict(**_locator(r), fact_ids=ids, indicator_sources=sources, L1=triage, candidate_state=state,
                             L2="verified" if state == "yes" and any(d.l2_verified for d in decisions) else "pending_verification",
                             L3="field_verification", missing_indicators=sorted({"pci", "rqi", "rdi", "sri", "pbi"} - available),
                             conflicting_indicators=sorted(obs.get("conflicts", [])),
                             voi_ranking=packages, treatments=[
                                 dict(treatment_id=d.treatment_id, region=d.region, Bel=d.Bel, Pl=d.Pl,
                                      min_verification_set=d.min_verification_set) for d in decisions]))
        metrics = dict(triage=dict(Counter(r["L1"] for r in rows)), voi_budget_yuan=budget,
                       treatment_id=args.get("treatment_id"),
                       candidate_count=len(candidates))
        if budget is not None and candidates:
            summary, orders = PackagePlanner(candidates, matrix, cfg).solve(budget)
            metrics.update(voi_objective=summary["objective"], spent_yuan=summary["spent_yuan"])
            chosen = _groups(orders, ["segment_id"])
            for r in rows:
                r["selected_packages"] = chosen[(r["segment_id"],)]
        return DomainResult(rows, metrics, "partial" if any(r["L2"] != "verified" for r in rows) else "complete",
                            "rule_inference")

    def _plan(self, series, args, scope, origin):
        budget, horizon = args.get("budget_yuan"), args.get("library_years", 5)
        requested_metric = args.get("metric") or (scope.get("metric") if scope.get("metric") in {"PQI", "MQI"} else None)
        metrics = dict(as_of_year=origin, requested_budget_yuan=budget, effective_budget_yuan=None,
                       price_basis="研究情景参考价，未经审批")

        def finish(rows, level, years, metric, strategy, *, partial=False, issues=None):
            issues = list(issues or [])
            metrics.update(plan_level=level, horizon_years=years, library_years=years,
                           metric=metric, strategy=strategy, budget_yuan=metrics["effective_budget_yuan"])
            if years != horizon:
                metrics["requested_horizon"] = horizon
                issues.append(dict(code="annual_only", message=f"仅有 {years} 年结果，未覆盖请求的 {horizon} 年"))
            for field, requested in (("metric", requested_metric), ("strategy", args.get("strategy"))):
                if requested and requested != metrics[field]:
                    metrics["requested_" + field] = requested
                    issues.append(dict(code=field + "_mismatch",
                                       message=f"请求 {requested}，实际执行 {metrics[field]}"))
            return DomainResult(rows, metrics, "partial" if partial or issues else "complete",
                                "decision_analysis", issues)

        current = {r["segment_id"]: r for r, _, reason in series if not reason}
        gap = "缺项目单价、宽度及施工连续性资料"
        if self.manager and current and origin == self.latest_year and self.project_id != ROAD:
            from ..agent_v5.regional_library import build

            class ScopedWorkspace(WorkspaceManager):
                def units(self, *a, **kw):
                    return select_rows(super().units(*a, **kw), segment_ids=list(current))

            # build() is the unsaved preview engine. Its public V5 wrapper drops the demand rows.
            try:
                with self._regional_read():
                    data, demands = build(ScopedWorkspace(self.manager.projects_root), self.meta, horizon,
                                          next(iter(current.values()))["route"] if scope.get("route") else None,
                                          investment_yuan=budget, strategy=args.get("strategy"),
                                          metric=requested_metric if requested_metric in {"PQI", "MQI"} else None)
            except ValueError as exc:
                gap = untrusted_source(str(exc)[:240], self.data_version, "planning_gap")
            else:
                for key in ("scheduled_sections", "spend_yuan", "total_yuan", "demand_count", "counts",
                            "selected_available", "solver_status", "issue",
                            "available_sections", "decay_model", "algorithm", "model"):
                    if key in data:
                        metrics[key] = data[key]
                metrics["effective_budget_yuan"] = data.get("total_yuan", budget)
                years = data.get("horizon", horizon)
                issues = []
                support = data.get("support") or {}
                metrics["support"] = {k: support.get(k) for k in ("projected_units", "score_units")}
                if years > 1:
                    for key, label in (("projected_units", "衰减预测"), ("score_units", "规划指标投影")):
                        n = support.get(key)
                        if n is None or n < data.get("unit_count", len(current)):
                            issues.append(dict(code=key + "_gap", message=f"{label}覆盖 {n if n is not None else '待核'}/{len(current)} 段"))
                unsupported = years > 1 and not all(metrics["support"].values())
                unavailable = (data.get("selected_available") is False or data.get("issue") == "strategy_unavailable"
                               or data.get("solver_status") == "strategy_unavailable")
                if unavailable:
                    metrics.update(selected_available=False, spend_yuan=None)
                    issues.append(dict(code=data.get("issue") or "strategy_unavailable", message="所选策略无可用解，支出待核"))
                metrics["forecast_backed"] = years > 1 and not unsupported
                rows = []
                for d in demands:
                    row = {k: d.get(k) for k in ("priority_rank", "category", "demand_year", "method_id",
                           "method", "area_m2", "allocated_yuan", "estimate_yuan", "year", "status", "options",
                           "comparison_year", "comparable_count", "technical_count", "pending")}
                    row.update(_locator(current[d["segment_id"]]), construction_section=d.get("section"))
                    rows.append(json_value(row))
                if not rows and data["demand_count"] == 0:
                    ordered = sorted(current.values(), key=lambda r: (r["value"], r["segment_id"]))
                    rows = [dict(**_locator(r), condition_ranking=i, baseline_pci=r["value"], status="monitored")
                            for i, r in enumerate(ordered, 1)]
                    metrics["monitored_count"] = len(rows)
                policy = data.get("parameters", {}).get("planning", {})
                defaults = self.meta.parameters.planning
                scheduled = data["scheduled_sections"] and not unsupported and not unavailable
                return finish(rows, "L2" if scheduled else "L1", years, data.get("metric", defaults.metric),
                              data.get("strategy") or policy.get("strategy", defaults.strategy),
                              partial=data["counts"].get("待核") or not scheduled, issues=issues)
        elif self.project_id == ROAD and self.manager and current and origin == self.latest_year and budget and not self.mount:
            from ..agent_v5.plan_ledgers import read_ledger
            from ..agent_v5.tools_decision import solve_sectional_portfolio
            from ..decision_v3.lcca_catalog import SCORE
            # This V5 engine always exports ledgers. Only a disposable, unmounted directory is writable.
            with TemporaryDirectory(prefix="v6-portfolio-") as tmp:
                result = solve_sectional_portfolio(ROAD, budget, segment_ids=list(current), projects_root=tmp).result
                if result.get("plan_id"):
                    frame, _, _ = read_ledger(WorkspaceManager(tmp), ROAD, result["plan_id"], "01")
                    if not frame.empty:
                        metrics.update(scheduled_sections=len(frame), spend_yuan=result["spend_yuan"], effective_budget_yuan=budget,
                                       model="SectionalMILP", weight_regime=result.get("weight_regime", "W_ordinal"))
                        return finish(records(frame), "L2", 1, SCORE, "mandatory_preempt")
                gap = result.get("conflict", "预算内未形成连续施工段")
        elif self.manager:
            gap = "当前范围缺少可用基期或当期预算，历史起报年不采用后续项目库参数"
        rows = []
        ranked = sorted(series, key=lambda t: (t[2] is not None, t[0]["value"] if not t[2] else 0, t[0]["segment_id"]))
        for rank, (r, _, reason) in enumerate(ranked, 1):
            rows.append(dict(**_locator(r), level="L1", priority_rank=rank,
                             baseline_pci=r["value"] if not reason else None,
                             status=reason or "demand_review", L2="verify_pricing", L3="field_verification"))
        metrics.update(demand_count=len(current), priority_rule="基期标准 PCI 从低到高，缺基期另列")
        return finish(rows, "L1", 1, "PCI", "condition_ranking", issues=[dict(code="planning_gap", message=gap)])


def _audit_cells(data, paths, sources, progress):
    """Scan each selected sheet once, polling even across gaps between requested rows."""
    from ..agent_s03.inventory import records as physical_records
    from ..agent_s03.observations import _raw

    needed = defaultdict(lambda: defaultdict(list))
    for source in sources:
        needed[source["sheet_id"]][source["row"]].append(source)
    done = 0
    for sheet in data["sheets"]:
        rows = needed.get(sheet["id"])
        if not rows:
            continue
        for index, (number, row) in enumerate(physical_records(paths[sheet["file_id"]], sheet)):
            if index % 25 == 0:
                progress(done, len(sources))
            for source in rows.pop(number, ()):
                if (source["file_id"] != sheet["file_id"] or source["sha256"] != sheet["sha256"]
                        or source["header"] not in row or _raw(row[source["header"]]) != source["raw_value"]):
                    raise ValueError("原格与发布版本不符")
                done += 1
            if not rows:
                break
    if done != len(sources):
        raise ValueError("无法定位全部已发布原格")
    progress(done, len(sources))


def _with_progress(rows, progress):
    """Retain whole-network constraints while checking cancellation between units."""
    for i, row in enumerate(rows, 1):
        yield row
        if progress:
            progress(i, len(rows))


def _locator(row):
    return {k: row[k] for k in (*_LOCATION, "segment_id", "fact_id", "row_key")} | {"source_year": row["year"]}


def _cell(fid, row_key, source, verified):
    cell = {k: source.get(k) for k in ("file", "sheet", "row", "column", "cell", "header", "raw_value", "sha256")}
    for key in ("file", "sheet", "header", "raw_value"):
        if isinstance(cell[key], str):
            cell[key] = untrusted_source(cell[key], row_key, key)
    return dict(fact_id=fid, row_key=row_key, verified=verified,
                status="verified" if verified else "unverified",
                mismatch_reason=None if verified else ("value_not_confirmed" if cell["cell"] else "original_unavailable"),
                **cell)


def _state_counts(rows):
    counts = Counter("quality_blocked_excluded" if r.get("quality_blocked") else r["state"] for r in rows)
    return dict.fromkeys((*_MISSING, "observed", "quality_blocked_excluded"), 0) | dict(counts)


def _raw_observed(rows):
    return sum(r["state"] in ("observed", "observed_zero") for r in rows)


def _finite_number(value):
    return type(value) in (int, float) and isfinite(value)


def _row_length_m(row):
    length = row.get("length_m")
    if _finite_number(length) and length > 0:
        return length
    start, end = row.get("start_m"), row.get("end_m")
    if _finite_number(start) and _finite_number(end) and end > start and isfinite(end - start):
        return end - start
    return None


def _statistics(rows, *, moments=True, multi_metric=False):
    """Use the same valid sample for counts, means and extrema, including observed zeros."""
    states = _state_counts(rows)
    observed, weighted = [], []
    total_length = 0
    measured_grains = set()
    for row in rows:
        weight = _row_length_m(row)
        if multi_metric and weight is not None:
            grain = tuple(row.get(k) for k in ("segment_id", *_LOCATION, "year", "survey_date", "batch", "score_version"))
            if grain not in measured_grains:
                total_length += weight
                measured_grains.add(grain)
        elif not multi_metric:
            total_length += weight or 0
        value = row["value"]
        if (row["state"] in {"observed", "observed_zero"} and not row.get("quality_blocked")
                and _finite_number(value)):
            observed.append(value)
            if weight is not None and not multi_metric:
                weighted.append((value, weight))
    length = sum(w for _, w in weighted)
    missing = sum(n for state, n in states.items() if state not in {
        "observed", "observed_zero", "conflict", "non_asphalt_excluded", "quality_blocked_excluded",
        "not_available_at_origin"})
    stats = dict(total=len(rows), count=len(observed), observed=len(observed), missing=missing,
                 raw_observed_count=_raw_observed(rows), state_counts=states,
                 quality_blocked_excluded=states["quality_blocked_excluded"],
                 total_length_km=round(total_length / 1000., 6) if total_length else None)
    if multi_metric:
        return stats  # A physical survey can have different valid coverage for each indicator.
    stats.update(length_covered_count=len(weighted), effective_length_m=round(length, 6) if weighted else None,
                 effective_length_km=round(length / 1000., 6) if weighted else None)
    if moments:
        stats.update(mean=fmean(observed) if observed else None,
                     median=median(observed) if observed else None,
                     weighted_mean=sum(v * w for v, w in weighted) / length if weighted else None,
                     min=min(observed, default=None), max=max(observed, default=None))
    return stats


def _versioned_statistics(rows):
    versions = _groups(rows, ["score_version"])
    stats = _statistics(rows, moments=len(versions) <= 1)
    if len(versions) > 1:
        stats["by_score_version"] = {v or "": _statistics(items) for (v,), items in versions.items()}
    return stats


def _pavement_stats(rows):
    groups = _groups(rows, ["pavement_type"])
    fields = ("count", "mean", "median", "weighted_mean", "effective_length_km")
    result = {}
    for label in ("asphalt", "cement", "unknown", "all"):
        if label == "unknown" and (label,) not in groups:
            continue
        stats = _statistics(rows if label == "all" else groups[label,])
        result[label] = {key: stats[key] for key in fields}
    return result


def _query(rows, args, *, workspace=False):
    surface = args.get("pavement_type")
    summarize = workspace and (surface == "all" or surface is None and any(
        r["pavement_type"] == "cement" for r in rows))
    if surface in {"asphalt", "cement"} and workspace:
        rows = [r for r in rows if r["pavement_type"] == surface]
    for bound, lower in (("min_value", True), ("max_value", False)):
        if args.get(bound) is not None:
            rows = [r for r in rows if r["value"] is not None and
                    (r["value"] >= args[bound] if lower else r["value"] <= args[bound])]
    descriptive = rows
    if workspace and surface is None and summarize:
        # Preserve legacy null placeholders unless a value filter would remove them.
        filtered = args.get("min_value") is not None or args.get("max_value") is not None
        rows = [dict(r, state="non_asphalt_excluded", value=None) if r["pavement_type"] == "cement" else r
                for r in rows if not filtered or r["pavement_type"] != "cement"]
    requested = args.get("metrics") or []
    group_by = list(args.get("group_by", []))
    if workspace and surface and group_by:
        group_by.append("pavement_type")
    metrics = dict(record_count=len(rows), group_by=group_by)
    if len(requested) > 1:
        by_metric = _groups(rows, ["metric"])
        metrics.update(_statistics(rows, moments=False, multi_metric=True), metrics=requested,
                       by_metric={m: _versioned_statistics(by_metric[m,]) for m in requested})
    else:
        metrics.update(_versioned_statistics(rows))
    if workspace and (surface or summarize):
        metrics["pavement_type"] = surface or "asphalt"
    if summarize:
        if len(requested) > 1:
            raw = _groups(descriptive, ["metric"])
            for metric, stats in metrics["by_metric"].items():
                stats["by_pavement_type"] = _pavement_stats(raw[metric,])
        else:
            metrics["by_pavement_type"] = _pavement_stats(descriptive)
    gaps = metrics["state_counts"].get("not_available_at_origin", 0)
    issues = [dict(code="not_available_at_origin", message=f"{gaps} 条记录在起报年尚不可用")] if gaps else []
    if args.get("group_by"):
        keys = list(dict.fromkeys([*group_by, "metric", "score_version"]))
        grouped = []
        for key, items in _groups(rows, keys).items():
            grouped.append(dict(zip(keys, key)) | dict(**_statistics(items),
                           fact_ids=list(dict.fromkeys(fid for r in items for fid in r.get("fact_ids", [r["fact_id"]])))))
        return DomainResult(grouped, metrics, "partial" if issues else "complete", issues=issues)
    return DomainResult(rows, metrics, "partial" if issues else "complete", "measured_record", issues)
