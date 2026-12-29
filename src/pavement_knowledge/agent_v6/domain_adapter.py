"""Version-bound, read-only views over S03 publications and V5 engineering workspaces."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import csv
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import file_digest, sha256
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
from statistics import fmean
from tempfile import TemporaryDirectory
from typing import Literal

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
from . import plan_summary, supplemental_tables
from .guardrails import untrusted_source
from .unified_project import (UnifiedProjectManager, forecast_model_profile, ordered_forecast_panel,
                              project_conflicts_summary, seed_quality_keys)
from .schemas import (DecisionV4Metrics, ForecastReadinessSummary, ProjectParametersSummary, SPATIAL,
                      SupplementalTablesSummary, canonical_treatment_ids)

_LOCATION = ("route", "section", "direction", "lane", "start_m", "end_m")
_SERIES_KEY = ("segment_id", *_LOCATION, "score_version")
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
    for key in ("route", "section", "direction", "lane", "segment_id", "year"):
        if scope.get(key) is not None and scope[key] != row[key]:
            if key == "section" and scope[key] == row.get("route_name"):
                continue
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
    with duckdb.connect(str(database or mounted_database()), read_only=True) as db:
        # Older read-only project snapshots retain just route_id and project_name.
        columns = set(db.execute("SELECT * FROM routes LIMIT 0").df().columns)
        code = "r.route_code" if "route_code" in columns else "NULL"
        label = "r.display_name" if "display_name" in columns else "NULL"
        return db.execute(f"""
            SELECT i.route_id,r.project_name AS management_unit,{code} AS route_code,{label} AS route_name,
                   i.direction_code,i.lane_code,
                   i.start_stake_m AS start_m,i.end_stake_m AS end_m,i.pavement_type,
                   i.evaluation_year AS as_of_year,i.inspection_id,i.source_record_id,
                   i.{field} AS {_FIELDS[metric]},s.relative_path AS source_file,s.sheet_name AS source_sheet,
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


def _inspection_cues(observation):
    """Keep local screening hints separate from the facts consumed by approved rules."""
    cues = {}
    if observation.get("distress_detail_count"):
        cues["distress_diagnosis"] = {k: bool(observation.get(k)) for k in (
            "has_patch_trace", "has_alligator_crack", "requires_pretreatment", "requires_dual_point_coring")}
    if observation.get("environment_risk_tags"):
        cues["environment_risk_tags"] = observation["environment_risk_tags"]
    return cues


def _groups(rows, keys):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in keys)].append(row)
    return groups


def _series_groups(rows, origin):
    """Never mix score versions, lanes or multiple surveys of ambiguous annual order."""
    for identity, group in _groups(rows, _SERIES_KEY).items():
        eligible = [r for r in group if r["year"] <= origin and (r.get("available_year") or origin) <= origin
                    and not r.get("quality_blocked")]
        years = _groups(eligible, ["year"])
        usable = {year: items[0] for (year,), items in years.items()
                  if len(items) == 1 and items[0]["value"] is not None}
        yield identity, group, eligible, years, usable


def _series(rows, origin):
    for _, group, eligible, years, usable in _series_groups(rows, origin):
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


def _has_lengths(rows):
    return all(r.get("start_m") is not None and r.get("end_m") is not None and r["end_m"] > r["start_m"]
               for r in rows if r.get("yearly") and not r.get("reason"))


def _forecast_cohort(rows, score, horizon):
    """Use the same eligible cohort and one unit of weight for every year of a comparison."""
    from math import fsum
    historical, yearly = defaultdict(list), defaultdict(list)
    baseline = []
    count = 0
    weighted = _has_lengths(rows)

    def mean(pairs):
        return fsum(v*w for v, w in pairs) / fsum(w for _, w in pairs)

    for row in rows:
        if row["reason"] or len(row["yearly"]) != horizon:
            continue
        count += 1
        weight = row["end_m"] - row["start_m"] if weighted else 1
        value = row.get("baseline_" + score)
        if value is not None and isfinite(value):
            baseline.append((value, weight))
        for point in row["historical"]:
            historical[point["year"]].append((point[score], weight))
        for point in row["yearly"]:
            yearly[point["year"]].append((point, weight))
    forecast = []
    for year, points in sorted(yearly.items()):
        summary = dict(year=year, mean=mean([(p[score], w) for p, w in points]), n=len(points))
        bounds = [(p[score+"_min"], p[score+"_max"]) for p, _ in points
                  if p.get(score+"_min") is not None and p.get(score+"_max") is not None]
        if bounds:
            summary.update(min=min(lo for lo, _ in bounds), max=max(hi for _, hi in bounds))
        forecast.append(summary)
    return dict(n=count, baseline_mean=mean(baseline) if baseline else None,
                historical=[dict(year=y, mean=mean(v), n=len(v)) for y, v in sorted(historical.items())],
                yearly=forecast)


class DomainAdapter:
    def __init__(self, backend, source, project_id: str, data_version: str | None = None, *, mount: RoadMount | None = None,
                 duckdb_path=None, dense_provider=None, reranker_provider=None, standards=None, exclude_route_id=None,
                 exclude_spatial_block_id=None, forecast_version: Literal["v3_1", "v3_3", "v3_4", "v3_5", "v3_6"] = "v3_1",
                 decision_version: Literal["v3", "v4", "v4_1"] = "v3"):
        if decision_version not in ("v3", "v4", "v4_1"):
            raise ValueError("未知决策版本")
        self.decision_version = decision_version
        if forecast_version not in ("v3_1", "v3_3", "v3_4", "v3_5", "v3_6"):
            raise ValueError("未知预测版本")
        self.forecast_version = forecast_version
        self.mount = mount
        self.duckdb_path, self.standards = duckdb_path, standards
        self.dense_provider, self.reranker_provider = dense_provider, reranker_provider
        self.exclude_route_id, self.exclude_spatial_block_id = exclude_route_id, exclude_spatial_block_id
        self.backend, self.project_id = backend, project_id
        self.meta = self.manager = self.store = None
        self.seed_backed = self.has_overlay = self.uses_seed_snapshot = False
        if backend == "s03":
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
            if (forecast_version in ("v3_4", "v3_5", "v3_6") or decision_version == "v4_1") and not getattr(self, "stack_profile", None):
                # A directly constructed opt-in adapter still needs a delegation binding.
                from ..agent_v6_4.stack_unification import get_stack_profile
                self.stack_profile = get_stack_profile("legacy")
            self.manager = source if isinstance(source, UnifiedProjectManager) else UnifiedProjectManager(source)
            self.meta = self._workspace_meta()
            self.seed_backed = self.manager.seed_backed(project_id)
            self.uses_seed_snapshot = self.meta.data_source == "read_only_mount"
            self.has_overlay = self.seed_backed and not self.uses_seed_snapshot
            if not self.meta.years or data_version is not None and data_version != self.meta.data_version:
                raise ValueError("项目无实测版本或版本不匹配")
            self.data_version = self.meta.data_version
            self.versions = [self.data_version]
            self.parameter_version = self.meta.parameter_version or "not_provided"
            self.latest_year = max(self.meta.years)
            if self.seed_backed:
                self.blocked = seed_quality_keys(mount.h1 if mount else MOUNT["h1"])
        else:
            raise ValueError("未知工程数据源")

    def check_output(self, path):
        root = self.store.root if self.store else self.manager.projects_root
        if Path(path).expanduser().resolve().is_relative_to(root.resolve()):
            raise ValueError("会话和导出目录必须独立于原始项目")

    def _workspace_meta(self):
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

    def _records(self, scope, *, trace=False, with_age=False):
        metric = scope.get("metric", "PCI")
        if self.store:
            candidates = _target_details(self.data["facts"], metric, scope.get("as_of_year"))
            return [row for row in candidates if _matches(row, scope)]
        if self.uses_seed_snapshot:
            frame = _mounted_frame(metric, self.mount.database) if self.mount else _mounted_frame(metric)
            if self.forecast_version in ("v3_5", "v3_6") and (self.exclude_route_id or self.exclude_spatial_block_id):
                frame = self._v34_eligible_panel(frame)
            mapped, missing = {}, {}
        else:
            frame, mapped, missing = self._regional_observations()
            if with_age and self.forecast_version in ("v3_4", "v3_5", "v3_6"):
                frame = self._v34_eligible_panel(frame)
        frame = select_rows(frame, [scope["route"]] if scope.get("route") else None,
                            [scope["segment_id"]] if scope.get("segment_id") else None)
        if scope.get("as_of_year"):
            frame = frame[frame.as_of_year.le(scope["as_of_year"])]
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
            if r.get("pavement_type") == "cement":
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
            row["pavement_type"] = r.get("pavement_type")
            if self.forecast_version in ("v3_4", "v3_5", "v3_6"):
                from ..decision_v4_1.engineering import route_identity
                row["route_code"], row["route_name"] = route_identity(r["route_id"], r.get("route_name"), r.get("route_code"))
            if not self.uses_seed_snapshot:
                row.update(_inspection_cues(r))
                if r.get("quality_blocked"):
                    row["quality_blocked"] = True
            if with_age:
                row["service_age_years"] = r.get("service_age_years")
                if self.forecast_version in ("v3_4", "v3_5", "v3_6"):
                    row.update(score_version=r.get("score_version"), available_year=r.get("available_year"),
                               quality_blocked=bool(r.get("quality_blocked")))
            if trace and not self.uses_seed_snapshot:
                row.update({k: r.get(k) for k in ("source_file", "source_sheet", "source_locator")})
            if self.seed_backed:
                row["quality_blocked"] = bool(r.get("quality_blocked")) or (fid, row["year"]) in self.blocked
            if _matches(row, scope):
                result.append(row)
        return result

    def materials_project_dir(self):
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

    def _case_exclusions(self, scope, cutoff):
        from .case_prototypes import segment_exclusions
        route, block = scope.get("route"), None
        if scope.get("segment_id"):
            location = {"segment_id": scope["segment_id"]}
            if cutoff is not None:
                location["as_of_year"] = cutoff
            route, block = segment_exclusions(self._records(location), route)
        for key, bound, derived in (("exclude_route_id", self.exclude_route_id, route),
                                    ("exclude_spatial_block_id", self.exclude_spatial_block_id, block)):
            if bound is not None and derived is not None and bound != derived:
                raise ValueError("案例排除范围与宿主路段不一致")
            yield key, bound or derived

    def execute(self, tool_name: str, args: dict, scope: dict, *, flags=None, progress=None, incumbent=None, locked=None) -> DomainResult:
        self._check_binding()
        if progress is None and tool_name == "run_performance_forecast":
            from . import workbench_status
            if workbench_status.active():
                progress = workbench_status.forecast_progress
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
                for key, bound in self.material_scope(scope).items():
                    if bound is not None:
                        if params.get(key, bound) != bound:
                            raise ValueError("项目资料不能替换宿主绑定的路线、政区或路段")
                        params[key] = bound
                return index.search_project_documents(self.materials_project_dir(), **params)
            for key, bound in self._case_exclusions(scope, params.get("as_of_year")):
                if bound is not None:
                    if params.get(key, bound) != bound:
                        raise ValueError("不得替换宿主绑定的案例排除范围")
                    params[key] = bound
            if "local_cases_path" in params:
                raise ValueError("本地案例目录由项目绑定。")
            if self.manager and not self.uses_seed_snapshot and params.get("case_source") != "reference_cohort":
                with self._regional_read():
                    local = supplemental_tables.local_cases_path(self.manager, self.meta)
                    return search_historical_cases(duckdb_path=self.duckdb_path, local_cases_path=local, **params)
            return search_historical_cases(duckdb_path=self.duckdb_path, **params)
        template = self.decision_version == "v4_1" or getattr(flags, "default_decision_version", None) == "v4_1"
        if tool_name == "generate_maintenance_plan" and (template or self.decision_version == "v4" and self.uses_seed_snapshot):
            origin = scope.get("as_of_year", scope.get("year", self.latest_year))
            if template and (incumbent is not None or locked is not None):
                result = self._template_plan(args, scope, origin, incumbent=incumbent, locked=locked)
            else:
                result = self._plan([], args, scope, origin, template=template)
            self._check_binding()
            return result
        if tool_name == "trace_source_cells":
            result = self._trace(args, scope)
        elif tool_name in {"inspect_project_inventory", "query_measured_records"}:
            # Bound the read before resolving late observations or overlapping survey rows.
            # The inventory's effective cutoff does not change the caller's selection.
            cutoff = scope.get("as_of_year") or scope.get("year")
            if tool_name == "inspect_project_inventory" or cutoff is not None:
                scope = scope | {"as_of_year": cutoff or self.latest_year}
            workbench = self.manager is not None and self.forecast_version in ("v3_4", "v3_5", "v3_6")
            if (workbench and tool_name == "query_measured_records" and cutoff is None
                    and "year" not in args.get("group_by", ())):
                scope = scope | {"year": self.latest_year, "as_of_year": self.latest_year}
            rows = self._records(scope)
            result = self._inventory(rows, scope) if tool_name == "inspect_project_inventory" else _query(rows, args)
            if workbench:
                years = sorted(y for y in self.meta.years if y <= scope.get("as_of_year", self.latest_year))
                year = scope.get("year")
                count = self.meta.unit_count
                status = ("matched" if result.metrics["record_count"] else "empty_project" if not count else
                          "year_unavailable" if year is not None and year not in years else "no_match")
                result.metrics.update(project_unit_count=count, available_years=years, effective_year=year,
                                      selection_status=status, selection_filters={k: scope[k] for k in
                                      (*_LOCATION, "segment_id", "year", "metric", "as_of_year") if k in scope})
                if status in ("year_unavailable", "no_match"):
                    reason = f"{year} 年暂无实测" if status == "year_unavailable" else "本次筛选无匹配"
                    dates = "、".join(map(str, years)) or "当前截止年内无可用年份"
                    result.issues.append(dict(code=status, message=f"{reason}。项目共 {count} 个单元，可用年份 {dates}。"))
        else:
            selected_forecast = (tool_name == "run_performance_forecast" and self.manager is not None
                                 and self.forecast_version in ("v3_3", "v3_4", "v3_5", "v3_6"))
            metric = scope.get("metric", "PCI")
            if selected_forecast and metric not in {"PCI", "RQI", "RDI", "SRI", "PQI"}:
                if self.forecast_version == "v3_3":
                    raise ValueError("v3.3 仅支持 PCI、RQI、RDI、SRI、PQI")
                if metric != "PBI":
                    raise ValueError("当前预测版本仅支持 PCI、RQI、RDI、SRI、PBI、PQI")
            if (tool_name in {"assess_planning_readiness", "run_performance_forecast"}
                    and not selected_forecast and metric != "PCI"):
                raise ValueError("当前预测与规划就绪评估只支持标准 PCI")
            # A one-year request is a valid historical forecast origin when the
            # caller supplied ``year``.  It is never allowed to leak a future
            # observation into the feature window.
            origin = scope.get("as_of_year", scope.get("year", self.latest_year))
            rows, cement = self._analysis_rows(scope, origin, forecast_metric=metric if selected_forecast else None)
            series = list(_series(rows, origin))
            if tool_name in {"screen_treatments_and_voi", "generate_maintenance_plan"}:
                series = [s for s in series if s[2] != "quality_blocked_excluded"]
            if tool_name == "assess_planning_readiness":
                result = self._readiness(series, args, origin)
            elif tool_name == "run_performance_forecast":
                result = self._forecast(series, args, origin, progress=progress, metric=metric,
                                        history=rows if selected_forecast else None, observed_rows=rows)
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

    def _forecast_readiness_summary(self, origin):
        profile = forecast_model_profile(self.manager, self.meta, origin=origin, forecast_version=self.forecast_version)
        return ForecastReadinessSummary(
            data_maturity_tier=profile["data_maturity_tier"],
            years_available=profile["years_available"],
            recommended_short_term=profile["recommended_short_term"],
            recommended_long_term=profile["recommended_long_term"],
            cached_ready=bool(profile.get("cached_ready", False)),
        ).model_dump()

    def _project_parameters_summary(self):
        """Read only the bound snapshot. Count explicit caps before the planner fills missing years."""
        params = self.meta.parameters if self.meta and not self.uses_seed_snapshot else None
        policy = params.planning if params else None
        annual = params.budget_yuan if params else None
        total = policy.total_yuan if policy else None
        caps = sum(cap is not None for cap in policy.annual_yuan) if policy else 0
        rates = params.rates if params else {}
        # Project aliases, including TRT_-shaped ones, may contain private pricing details.
        methods = sorted(rates.keys() & canonical_treatment_ids()) if rates else []
        return ProjectParametersSummary(
            configured=params is not None, default_read_only=self.uses_seed_snapshot,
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
        if self.store:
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
        elif self.uses_seed_snapshot:
            with duckdb.connect(str(self.mount.database if self.mount else mounted_database()), read_only=True) as db:
                sheets = records(db.execute("""SELECT relative_path AS file, sheet_name AS sheet,
                     file_sha256 AS sha256,count(*) AS rows FROM source_records
                     GROUP BY ALL ORDER BY file,sheet""").df())
        else:
            with self._regional_read():
                sources, summary = supplemental_tables.inventory(self.manager, self.meta, scope, rows)
            diagnoses = [r["distress_diagnosis"] for r in rows if "distress_diagnosis" in r]
            tags = sorted({tag for r in rows for tag in r.get("environment_risk_tags", [])})
            if diagnoses:
                extra["distress_diagnosis"] = {k: any(d[k] for d in diagnoses) for k in diagnoses[0]}
            if tags:
                extra["environment_risk_tags"] = tags
            sheets = []
            for source in sources:
                for spec in source["sheets"] or [source]:
                    sheets.append(dict(file=source["filename"], sheet=spec.get("sheet_name") or
                                       Path(source["filename"]).suffix[1:].upper(), role=source["role"],
                                       sha256=source["source_sha256"], headers=list(spec["mapping"])))
        if self.seed_backed or summary.get("conflict_count") or summary.get("ambiguous_count"):
            seed_path = (self.mount.database if self.mount else mounted_database()) if self.seed_backed else None
            conflicts = project_conflicts_summary(summary, seed_path=seed_path, route=scope.get("route"))
            if conflicts is not None:
                extra["data_conflicts_summary"] = conflicts
        if self.manager and self.forecast_version in ("v3_4", "v3_5", "v3_6"):
            from .engineering_summary import route_mapping
            extra.update(route_mapping(rows))
            extra["forecast_readiness"] = self._forecast_readiness_summary(scope["as_of_year"])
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
        summary = self._project_parameters_summary()
        if self.meta and self.meta.parameters and not self.mount:
            from ..agent_v5.agentic_v5_3.tools import read_project_parameters
            # V5's five-year read deliberately ignores a stand-alone annual allocation.
            annual_only = (summary["annual_budget_yuan"] is not None and summary["planning_total_yuan"] is None
                           and not summary["annual_caps_count"])
            with self._regional_read(), self.manager.regional_projection(
                    self.project_id, for_model=False) as (manager, meta):
                params = read_project_parameters(meta.project_id, library_years=1 if annual_only else 5,
                                                 projects_root=manager.projects_root).result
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
                       project_parameters_summary=summary,
                       baseline_segments=available, missing=missing, parameter_status=params.get("classification", {}))
        return DomainResult(rows, metrics, "partial" if missing or available < len(rows) or not pairs else "complete")

    @property
    def supports_decay_model(self):
        return bool(self.manager and not self.uses_seed_snapshot)

    def _v33_curves(self, history, metric, origin, horizon, args):
        from ..prediction_v3_3.model_selector import MECHANISTIC, operational_forecast, regional_forecast, select_model

        request = dict(metric=metric, origin=origin, horizon_years=horizon)
        decay = args.get("decay_model")
        if self.uses_seed_snapshot:
            if self.mount or mounted_database().resolve() != MOUNT["database"].resolve():
                raise ValueError("v3.3 运营快照仅绑定内置路网")
            if decay:
                raise ValueError("内置路网不适用地区衰减模型")
            growth = args.get("traffic_growth", "baseline")
            selection = select_model(horizon, traffic_growth=growth, stress_test=args.get("stress_test", False),
                                     ipcw=args.get("ipcw", False))
            curves = operational_forecast(selection, **request, traffic_growth=growth)
            if selection["selected_model"] == MECHANISTIC:
                selection["traffic_growth"] = growth
            return selection, curves
        eligible = [row for row in history if not row.get("quality_blocked")]
        selection, curves = regional_forecast(eligible, **request, by_identity=True,
                                              prefer_exponential=decay == "exponential")
        aliases = {"markov": "regional_markov", "modified_s": "appendix_c_modified_s_age",
                   "exponential": "appendix_c_exponential"}
        if decay == "modified_s" and selection["selected_model"] != aliases[decay]:
            selection["requested_decay_model"] = decay
        elif decay and aliases.get(decay) != selection["selected_model"]:
            raise ValueError("当前地区资料不支持指定模型，请省略 decay_model 使用数据分层选择")
        return selection, curves

    def _v34_eligible_panel(self, frame):
        """Apply the same host holdout and physical order to fitting, optimization and display."""
        if self.forecast_version in ("v3_4", "v3_5", "v3_6"):
            frame = ordered_forecast_panel(frame)
        if self.exclude_route_id is not None:
            frame = frame.loc[frame.route_id.ne(self.exclude_route_id)]
        block = self.exclude_spatial_block_id
        if block is None:
            return frame
        excluded = pd.Series(False, index=frame.index)
        for column in ("spatial_block_id", "spatial_eval_block_id"):
            if column in frame:
                excluded |= frame[column].eq(block).fillna(False)
        # The training adapter pads kilometre numbers, the case library does not.
        # Also withhold straddling units and unlocated units on the affected route.
        if match := re.fullmatch(r"(.+)_KM(\d+)", block):
            route, km = match[1], int(match[2])
            overlap = frame.route_id.eq(route)
            if "start_m" in frame and "end_m" in frame:
                overlap &= (frame.start_m.isna() | frame.end_m.isna()
                            | (frame.start_m.lt((km + 1) * 1000) & frame.end_m.gt(km * 1000)))
            excluded |= overlap
        elif self.forecast_version in ("v3_5", "v3_6") and (match := re.fullmatch(r"(.+)\|([^|]+)\|(\d+)", block)):
            direction = frame.direction_code.str.upper().replace({"上行": "UP", "下行": "DOWN"})
            start = int(match[3]) * 1000
            excluded |= (frame.route_id.eq(match[1]) & direction.eq(match[2])
                         & frame.start_m.lt(start + 1000) & frame.end_m.gt(start))
        elif block.endswith("_unlocated"):
            unlocated = frame.route_id.eq(block.removesuffix("_unlocated"))
            if "start_m" in frame:
                unlocated &= frame.start_m.isna()
            excluded |= unlocated
        return frame.loc[~excluded]

    def _v36_result(self, origin, horizon, *, panel=None, planning=False, allow_transfer=True):
        """Bind a single model result to the complete causal input, independent of display scope."""
        from ..prediction_v3_6 import api
        from ..prediction_v3_6.cache import cache_key
        from .decision_template import WorkbenchForecastAudit
        from .unified_project import v36_request

        if self.forecast_version != "v3_6" or self.manager is None:
            raise ValueError("统一预测需要绑定 v3.6 工作台项目。")
        if self.seed_backed and (self.mount or mounted_database().resolve() != MOUNT["database"].resolve()
                                 or self.duckdb_path and Path(self.duckdb_path).resolve() != MOUNT["database"].resolve()):
            raise ValueError("统一预测仅支持已绑定的内置路网。")
        self._check_binding()
        req = v36_request(self.manager, self.meta, origin, horizon, source=panel, read_only=planning,
                          allow_transfer=allow_transfer, exclude_route_id=self.exclude_route_id,
                          exclude_spatial_block_id=self.exclude_spatial_block_id)
        key = cache_key(req)
        previous = getattr(self, "_unified_result", None)
        if previous is not None and previous.audit.cache_key == key:
            return previous
        result = api.run_unified_forecast(req)
        self._check_binding()
        roster = req.panel.loc[req.panel.evaluation_year.eq(origin), ["segment_id", "route_id"]]
        if (result.audit.cache_key != key or result.audit.origin != origin or result.audit.horizon != horizon
                or roster.segment_id.astype(str).duplicated().any()
                or set(roster.itertuples(index=False, name=None)) != set(zip(result.annual.segment_id, result.annual.route_id))):
            raise ValueError("预测结果与起报输入或单元清册不一致。")
        audit = WorkbenchForecastAudit(**vars(result.audit), training_years=int(req.panel.evaluation_year.nunique()),
                                       recorded_events=len(req.panel.attrs["events"]))
        result = replace(result, audit=audit)
        self._unified_result = result
        return result

    def _v36_curves(self, history, metric, origin, horizon, args, *, progress=None):
        from .forecast_view import v36_curves
        from .unified_project import v36_maturity

        if progress:
            progress(0, 1)
        result = self._v36_result(origin, horizon, allow_transfer=args.get("allow_zero_shot_transfer") is not False)
        curves, bounds = v36_curves(result, metric)
        audit = result.audit
        selection = dict(audit.forecast_fields(), selected_model=audit.model, feature_tier=audit.feature,
                         data_maturity_tier=v36_maturity(audit.training_years), training_pairs=audit.natural_n,
                         training_years=audit.training_years, calibration_mode=audit.calibration_mode,
                         model_cache_sha256=audit.cache_key, knowledge_kind=audit.knowledge_kind,
                         probability_calibrated=False, _partial_pqi=bounds,
                         selection_rationale="按起报时可用的自然配对、空间覆盖与服役年龄选模。次年复检采用观测区间。")
        if progress:
            progress(1, 1)
        return self._forecast_fields(selection), curves

    def _v35_curves(self, history, metric, origin, horizon, args, *, progress=None):
        from ..prediction_v3_5.selector import run_triad_forecast

        request = {k: args[k] for k in ("decay_model", "scenario_treatment", "allow_zero_shot_transfer",
                                        "stress_test", "ipcw", "traffic_growth") if k in args}
        panel = None
        if self.uses_seed_snapshot:
            if self.mount or mounted_database().resolve() != MOUNT["database"].resolve():
                raise ValueError("v3.5 仅使用已绑定的内置路网")
            request.update(seed_snapshot=True, db_path=mounted_database(), h1_path=MOUNT["h1"],
                           cache_dir=Path(self.manager.projects_root) / ".v3_5_seed_cache")
        else:
            with self._regional_read():
                panel = self.manager.units(self.project_id, history=True)
            panel = self._v34_eligible_panel(panel)
            request.update(by_identity=True, project_dir=self.manager.project_dir(self.project_id))
            if self.has_overlay and mounted_database().resolve() == MOUNT["database"].resolve():
                request.update(db_path=mounted_database(), h1_path=MOUNT["h1"])
        selection, curves = run_triad_forecast(panel, metric=metric, origin=origin, horizon_years=horizon,
            project_id=self.project_id, data_version=self.data_version, progress=progress,
            exclude_route_id=self.exclude_route_id, exclude_spatial_block_id=self.exclude_spatial_block_id, **request)
        if "years_available" in selection:
            selection["training_years"] = selection["years_available"]
        return self._forecast_fields(selection), curves

    def _v34_curves(self, history, metric, origin, horizon, args, *, progress=None):
        from ..prediction_v3_4.universal_selector import run_universal_forecast

        transfer = args.get("allow_zero_shot_transfer", False)
        if type(transfer) is not bool:
            raise ValueError("跨路网冷启动必须显式指定布尔值")
        request = dict(metric=metric, origin=origin, horizon_years=horizon, progress=progress,
                       traffic_growth=args.get("traffic_growth", "baseline"), stress_test=args.get("stress_test", False),
                       ipcw=args.get("ipcw", False), decay_model=args.get("decay_model"),
                       allow_zero_shot_transfer=transfer)
        if self.uses_seed_snapshot:
            if self.mount or mounted_database().resolve() != MOUNT["database"].resolve():
                raise ValueError("v3.4 运营快照仅绑定内置路网")
            selection, curves = run_universal_forecast(None, seed_snapshot=True, **request)
            selection["feature_tier"] = "frozen"
        else:
            # The caller's history is a single indicator in the requested display scope.
            # Train both arms on the full, version-bound project, then join by _SERIES_KEY.
            with self._regional_read():
                panel = self.manager.units(self.project_id, history=True)
            panel = self._v34_eligible_panel(panel)
            # A holdout fit must never replace the shared full-project cache.
            shared = self.exclude_route_id is None and self.exclude_spatial_block_id is None
            selection, curves = run_universal_forecast(
                panel, by_identity=True, project_id=self.project_id, data_version=self.data_version,
                project_dir=self.manager.project_dir(self.project_id) if shared else None, **request)
            selection["training_years"] = selection["years_available"]
        return self._forecast_fields(selection), curves

    @staticmethod
    def _forecast_fields(selection):
        # Only expose the forecast summary, never feature lists or cache internals.
        fields = ("selected_model", "selection_rationale", "normative_basis", "research_reference_basis",
                  "normative_review_status", "forecast_release_version", "forecast_snapshot_sha256",
                  "traffic_growth", "requested_decay_model", "data_status", "uncertainty",
                  "data_maturity_tier", "feature_tier", "active_feature_count", "training_pairs", "training_years",
                  "calibration_mode", "cache_hit", "model_cache_sha256", "ood_warning_level", "transfer_warning",
                  "transfer_unavailable", "year1_coupling_gap", "model_coverage_counts",
                  "jump_diagnostics", "monotonic_violations", "_partial_pqi")
        if selection.get("forecast_release_version") == "v3_6":
            fields += ("knowledge_kind", "probability_calibrated", "forecast_model", "forecast_first_year_model",
                       "forecast_tail_model", "forecast_calibration_mode", "forecast_warning_flags",
                       "forecast_input_digest", "forecast_route", "forecast_validation_status", "forecast_support_counts")
        if selection.get("forecast_release_version") == "v3_5":
            fields += ("_triad_references", "scenario_treatment", "maint_head_available", "distress_detail_available",
                       "pbi_carry_forward", "knowledge_kind")
        return {key: selection[key] for key in fields if key in selection}

    def _forecast(self, series, args, origin, *, progress=None, metric="PCI", history=None, observed_rows=None):
        horizon = args.get("horizon_years", 1 if self.forecast_version in ("v3_5", "v3_6") else 5)
        curves, model, issues = {}, "same_site_mean_annual_loss", []
        traffic_scenarios = False
        if self.store and args.get("decay_model"):
            raise ValueError("S03 仅支持同址相邻年衰减基线，请省略地区模型参数")
        selection = {}
        if history is not None:
            if self.forecast_version in ("v3_4", "v3_5", "v3_6"):
                fit_progress = progress
                if progress and series:
                    # Reserve the final tenth for joining rows, including cancellation checks.
                    report = progress
                    fit_progress = lambda done, total: report(9 * done, 10 * total)
                    progress = lambda done, total: report(9 * total + done, 10 * total)
                dispatch = {"v3_6": self._v36_curves, "v3_5": self._v35_curves, "v3_4": self._v34_curves}[self.forecast_version]
                selection, curves = dispatch(history, metric, origin, horizon, args, progress=fit_progress)
            else:
                selection, curves = self._v33_curves(history, metric, origin, horizon, args)
            model = selection["selected_model"]
        elif self.manager and any(not reason for _, _, reason in series):
            curves, model, traffic_scenarios = self._workspace_curves(origin, horizon, args)
        # Display evidence uses the same annual eligibility rules, independently of model selection.
        if observed_rows is None:
            observed_rows = history if history is not None else ()
        score = metric.lower()
        observed = {
            identity: [{"year": int(y), score: usable[y]["value"]} for y in sorted(usable)]
            for identity, _, _, _, usable in _series_groups(observed_rows, origin)
        }
        references = selection.pop("_triad_references", None)
        evaluated = []
        bounds = selection.pop("_partial_pqi", {})
        rows, habits, propensities = [], [], []
        for r, losses, reason in _with_progress(series, progress):
            identity = tuple(r[k] for k in _SERIES_KEY)
            yearly = []
            bound_key = r["segment_id"] if self.uses_seed_snapshot or self.forecast_version == "v3_6" else identity
            if (self.forecast_version in ("v3_4", "v3_5", "v3_6") and metric == "PQI"
                    and (not self.uses_seed_snapshot or self.forecast_version == "v3_6")
                    and reason == "missing_baseline" and r["year"] == origin
                    and bound_key in curves):
                # The engine can synthesize PQI from the supported component profile.
                # Keep the unreported measured baseline null.
                reason = None
            if not reason and self.store:
                if losses:
                    # No-new-maintenance scenario. Improvements contribute zero loss.
                    loss = fmean(losses)
                    yearly = [dict(year=origin + h, pci=round(max(0., r["value"] - h * loss), 6))
                              for h in range(1, horizon + 1)]
                else:
                    reason = "no_adjacent_pair"
            elif not reason:
                key = bound_key if selection else r["segment_id"]
                yearly = curves.get(key, [])
                if len(yearly) != horizon:
                    reason = "no_model_support"
                elif "observed_habit_mean" in yearly[0]:
                    # These model-only references are never primary row predictions.
                    point = yearly[0].copy()
                    habits.append(point.pop("observed_habit_mean"))
                    propensity = point.pop("jump_propensity", None)
                    if propensity is not None:
                        propensities.append(propensity)
                    yearly = [point, *yearly[1:]]
            row = dict(**_locator(r), as_of_year=origin)
            if bound_key in bounds and reason not in ("quality_blocked_excluded", "not_available_at_origin",
                                                       "ambiguous_baseline"):
                row["pqi_bounds"] = bounds[bound_key]
            if r.get("route_name") is not None:
                row.update(route_name=r["route_name"], route_code=r.get("route_code"))
            if not reason and selection.get("data_status") == "insufficient_local_pairs":
                row["support_note"] = "缺少相邻年配对，持平仅作初筛，不能据此认定没有衰减。"
            elif yearly and r.get("value") == 100 and all(y.get(score) == 100 for y in yearly):
                row["support_note"] = "模型在该范围给出持平情景，需复核满分记录与分项变化。"
            row["baseline_" + score] = r["value"] if reason in (None, "no_adjacent_pair", "no_model_support") else None
            if references is not None and yearly and not reason:
                evaluated.append(bound_key)
            if selection:
                row["advisory_only"] = True
            rows.append(dict(**row, adjacent_pairs=len(losses), yearly=yearly, reason=reason,
                             knowledge_kind="model_prediction", historical=observed.get(identity, [])))
        if references is not None:
            from ..prediction_v3_5.selector import compare
            selection["triad_comparison"] = compare(references, args.get("decay_model") or "hybrid_f0", evaluated)
        valid = sum(len(r["yearly"]) for r in rows)
        reasons = Counter(r["reason"] for r in rows if r["reason"])
        for code, count in reasons.items():
            label = {"missing_baseline": "缺基期标准 " + metric, "ambiguous_baseline": "同年多次检测待核",
                     "quality_blocked_excluded": "基期观测被 H1 质量隔离",
                     "not_available_at_origin": "资料尚未可用", "no_model_support": "模型缺少可用支持",
                     "no_adjacent_pair": "无同址相邻年配对"}[code]
            issues.append(dict(code=code, message=f"{count} 段{label}"))
        metrics = dict(as_of_year=origin, horizon_years=horizon, model=model, decay_model=args.get("decay_model"), total_segments=len(rows),
                       forecastable_segments=sum(len(r["yearly"]) == horizon for r in rows),
                       missing_baseline_segments=reasons["missing_baseline"], valid_values=valid,
                       availability="按检测年截断，资料实际可用时间未知时不假设当年已知")
        cohort = metrics["cohort_summary"] = _forecast_cohort(rows, score, horizon)
        metrics["aggregation_basis"] = "length_m" if _has_lengths(rows) else "unit_count"
        metrics["partial_pqi_count"] = sum("pqi_bounds" in r for r in rows)
        metrics["persistence_review_count"] = sum("support_note" in r for r in rows)
        if self.forecast_version in ("v3_4", "v3_5", "v3_6"):
            from .engineering_summary import route_mapping
            from .forecast_view import by_section, score_ranges
            metrics.update(route_mapping(rows), score_ranges=score_ranges(rows, score),
                           section_forecasts=by_section(rows, score, horizon,
                                                        weighted=metrics["aggregation_basis"] == "length_m"))
            metrics["scope_label"] = "本次预测范围"
        if selection:
            metrics.update(selection, metric=metric, advisory_only=True)
            if self.forecast_version == "v3_6":
                from .forecast_view import v36_summary
                metrics["forecast_comparison"] = v36_summary(rows, score)
            if diagnostic := metrics.get("jump_diagnostics"):
                if cohort["yearly"]:
                    first = cohort["yearly"][0]["mean"]
                    diagnostic = metrics["jump_diagnostics"] = dict(diagnostic, natural_decay_mean=first)
                    if habits:
                        observed_mean = fmean(habits)
                        diagnostic.update(observed_habit_mean=observed_mean, habit_natural_gap=first-observed_mean,
                                          predicted_jump_propensity_mean=fmean(propensities) if propensities else None)
                else:
                    del metrics["jump_diagnostics"]
            if self.forecast_version == "v3_5" and references is None:
                metrics.update(knowledge_kind="model_prediction")
                if args.get("decay_model") in ("hybrid_f0", "b3_linear", "b4_lgbm"):
                    metrics["decay_model"] = None
            if selection.get("requested_decay_model"):
                metrics["decay_model"] = None
            risks = [p["joint_any_exceed_prob"] for row in rows for p in row["yearly"]
                     if p.get("joint_any_exceed_prob") is not None]
            if risks:
                metrics.update(joint_any_exceed_prob=fmean(risks), joint_risk_segments=len(risks))
        elif self.manager and not self.uses_seed_snapshot:
            metrics["traffic_scenarios"] = traffic_scenarios
        partial = reasons or selection.get("data_status") in ("insufficient_local_pairs", "stratified") or (
            "requested_decay_model" in selection)
        return DomainResult(rows, metrics, "partial" if partial else "complete", "model_prediction", issues)

    def _workspace_curves(self, origin, horizon, args):
        from ..agent_v5.regional_forecast import _fit_lock, _project_paths
        from ..agent_v5.tools_prediction import _validate
        traffic_scenarios = False
        if self.uses_seed_snapshot:
            if args.get("decay_model"):
                raise ValueError("内置路网使用已封存的情景包络，不适用地区衰减模型")
            paths = pd.read_parquet(self.mount.envelope if self.mount else MOUNT["envelope"], filters=[("as_of_year", "=", origin),
                                    ("scenario", "=", "medium"), ("horizon", "<=", horizon)])
            _validate(paths)
            kind = "mounted_ipcw_envelope"
        else:
            kind = args.get("decay_model") or self.meta.parameters.planning.decay_model
            with self._regional_read(), self.manager.regional_projection(self.project_id) as (manager, meta), _fit_lock:
                _, paths, _, support = _project_paths(manager.projects_root, meta.project_id,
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
            for r in self._records({"metric": metric}, trace=True):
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
        if self.uses_seed_snapshot:
            return self._read_workspace_cell(row)
        with self._regional_read():
            return self._read_workspace_cell(row)

    def _read_workspace_cell(self, row):
        header_row = 1
        seed_cell = self.uses_seed_snapshot or (self.has_overlay and row.get("source_file") == self.meta.source_file)
        if seed_cell:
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
            if not seed_cell and path.suffix.lower() in (".csv", ".xlsx"):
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
        if self.meta and not self.uses_seed_snapshot:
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
            rows.append(dict(**_locator(r), **_inspection_cues(obs), fact_ids=ids, indicator_sources=sources,
                             L1=triage, candidate_state=state,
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

    def _analysis_rows(self, scope, origin, *, forecast_metric=None):
        history = {**scope, "as_of_year": origin, "metric": forecast_metric or "PCI"}
        history.pop("year", None)
        history_rows = self._records(history, with_age=forecast_metric is not None and not self.uses_seed_snapshot)
        cement = {r["segment_id"] for r in history_rows
                  if r["year"] == origin and r.get("pavement_type") == "cement"}
        rows = [r for r in history_rows if r["segment_id"] not in cement and r["state"] != "non_asphalt_excluded"]
        return rows, cement

    def regional_preview(self, scope, args, current=None):
        """Use the identical eligible baseline set for previews and human-requested replays."""
        from ..agent_v5.highway_grades import apply_highway_grades
        from ..agent_v5.regional_library import build
        from ..decision_v4_1.network_loader import structure_kind
        from .planning_premises import resolve_premises

        premises = resolve_premises(getattr(self, "planning_memory", None), self.meta, scope,
                                    self.latest_year, args["library_years"])
        args = premises.plan_args(args, scope)
        grades = self.meta.parameters.highway_grades

        if current is None:
            rows, _ = self._analysis_rows(scope, self.latest_year)
            current = {r["segment_id"]: r for r, _, reason in _series(rows, self.latest_year) if not reason}
        ids = sorted(current)
        if not ids:
            raise ValueError("当前范围没有可用于试排的基期单元。")

        class ScopedWorkspace(WorkspaceManager):
            def units(self, *a, **kw):
                frame = select_rows(super().units(*a, **kw), segment_ids=ids)
                if not meta.overrides.get("seed_data_version"):
                    from .source_reviews import apply_source_reviews
                    frame = apply_source_reviews(self, meta, frame)
                frame = premises.apply_grades(apply_highway_grades(frame, grades))
                if not kw.get("history"):
                    # The legacy price gate reads structure_category only. Keep
                    # supplemental overlaps out of its ordinary roadbed pool too.
                    kinds = pd.Series([structure_kind(row) for row in records(frame)], index=frame.index)
                    if kinds.ne("").any():
                        frame.loc[kinds.ne(""), "structure_category"] = kinds[kinds.ne("")]
                return frame

        overrides = {"decay_model": args["decay_model"]} if args.get("decay_model") else {}
        with self._regional_read(), self.manager.regional_projection(self.project_id) as (manager, meta):
            data, demands = build(ScopedWorkspace(manager.projects_root), meta,
                                  args["library_years"], scope.get("route"), investment_yuan=args.get("budget_yuan"),
                                  strategy=args.get("strategy"), metric=args.get("metric"), **overrides)
        data["project_id"] = self.project_id
        premises.annotate(data)
        # Include monitored (non-demand) units in the identity of a scoped plan.
        data["scope_sha256"] = sha256(json.dumps(ids, ensure_ascii=False).encode()).hexdigest()
        return data, demands, self.plan_rows(demands, current)

    @staticmethod
    def plan_rows(demands, current):
        rows = []
        for d in demands:
            row = {k: d.get(k) for k in ("priority_rank", "category", "demand_year", "method_id",
                   "method", "area_m2", "allocated_yuan", "estimate_yuan", "year", "status", "options",
                   "comparison_year", "comparable_count", "technical_count", "pending", *plan_summary.ROW)}
            row.update(_locator(current[d["segment_id"]]), construction_section=d.get("section"))
            rows.append(json_value(row))
        return rows

    def _template_plan(self, args, scope, origin, *, incumbent=None, locked=None):
        from ..agent_v5.project_parameters import pricing_geometry
        from ..decision_v4_1 import validate_horizon
        from ..decision_v4_1.network_loader import load_seed_network_units, seed_review_rows, units_from_regional_frame
        from ..decision_v4_1.review_inventory import scope_counts
        from ..decision_v4_1.rolling_unified_planner import run_unified_rolling_plan
        from .planning_premises import resolve_premises
        from .decision_template import (decision_metrics, overlay_review_fields, planning_inputs, regional_paths,
                                        restore_pavement_aliases)

        if scope.get("metric") == "MQI" or args.get("metric") == "MQI":
            raise ValueError("融合决策模板按 PQI 规划，不支持 MQI 目标。")
        if not self.manager or origin not in self.meta.years or scope.get("year", origin) != origin:
            raise ValueError("融合决策模板需要所选基年的工作台检测数据。")
        horizon = validate_horizon(args["library_years"] if args.get("library_years") is not None
                                   else scope.get("horizon_years", 5))
        # Distinguish explicit inputs from project defaults and confirmed premises.
        # Saving a preview replays these controls against the same survey scope.
        from .rolling_library import replay_inputs
        from .workbench_status import update
        update("核对基年检测与项目条件", year=origin+1, end_year=origin+horizon)
        replay = replay_inputs(args, scope)
        premises = resolve_premises(getattr(self, "planning_memory", None), self.meta, scope, origin, horizon)
        args = premises.plan_args(args, scope)
        parameters = None if self.uses_seed_snapshot else self.meta.parameters
        config, request = planning_inputs(args, scope, origin, horizon, parameters)
        isolated = []
        withheld = []
        if self.uses_seed_snapshot and self.forecast_version != "v3_6":
            default = MOUNT["database"].resolve()
            if self.mount or mounted_database().resolve() != default or (
                    self.duckdb_path and Path(self.duckdb_path).resolve() != default):
                raise ValueError("内置规划仅支持原始路网挂载。")
            units = load_seed_network_units(as_of_year=origin, horizon_years=horizon)
            premises.apply_to_seed(units)
            # The released forecast grid omits H1 quarantines. These records
            # participate in scope accounting, never in an ordinary offer.
            inventory = seed_review_rows(origin, isolated_only=True)
            reviews = {r["segment_id"]: r for r in inventory if _matches(r, scope)}
            covered = {u.segment_id for u in units}
            withheld = [r for r in inventory if r["segment_id"] not in covered]
            for unit in units:
                if (review := reviews.get(unit.segment_id)) and review["is_special"]:
                    unit.is_special, unit.special_kind = True, review["special_kind"]
            if config.get("assessment"):
                # H1 and the released model grid have different support. Restore each missing
                # observation once before scope selection, never as a forecast or an offer.
                if withheld:
                    units.extend(units_from_regional_frame(pd.DataFrame(withheld)))
                    withheld = []
            else:
                isolated = [r for r in reviews.values() if r["quarantined"]]
        else:
            with self._regional_read():
                panel = self.manager.units(self.project_id, history=True, filters=[("as_of_year", "<=", origin)])
                panel = restore_pavement_aliases(panel, self.manager.project_dir(self.project_id))
            panel = self._v34_eligible_panel(panel).copy()
            if "available_year" in panel:
                panel = panel.loc[panel.available_year.isna() | panel.available_year.le(origin)].copy()
            if "conflict" in panel:
                panel.loc[panel.conflict.eq(True), "quality_blocked"] = True
            if parameters is None:
                from ..agent_v5.schemas import ProjectParameters
                parameters = ProjectParameters()
            frame = pricing_geometry(panel.loc[panel.as_of_year.eq(origin)].copy(), parameters.width_m)
            if frame.empty:
                raise ValueError("基年没有可用的项目单元。")
            if self.has_overlay or self.uses_seed_snapshot:
                frame = overlay_review_fields(frame, config, origin)
            frame = premises.apply_grades(frame)
            eligible = panel
            if "quality_blocked" in panel:
                eligible = panel.loc[~panel.quality_blocked.eq(True).fillna(False)]
            if "pavement_type" in eligible:
                eligible = eligible.loc[~eligible.pavement_type.eq("cement").fillna(False)]
            update("生成全项目无新增养护预测", units=len(frame))
            if self.forecast_version == "v3_6" and not eligible.as_of_year.eq(origin).any():
                # Retain a review-only inventory even for entirely isolated / cement projects.
                paths, model = {}, None
            else:
                paths, model = regional_paths(self, eligible, request)
            units = units_from_regional_frame(frame, natural_paths_by_unit=paths,
                                              highway_grades=parameters.highway_grades)
            for unit in units:
                if unit.management_unit == "未填管养单位" and self.meta.display_name:
                    unit.management_unit = self.meta.display_name
                if unit.natural_paths:
                    unit.forecast_model, unit.forecast_origin = model, origin

        from ..decision_v4_1.engineering import route_identity
        scoped = [u for u in units if _matches(
            dict(segment_id=u.segment_id, route=u.route_id, section=u.management_unit, year=origin,
                 route_name=route_identity(u.route_id, u.route_name, u.route_code)[1],
                 direction=u.direction, lane=u.lane, start_m=u.start_m, end_m=u.end_m), scope)]
        if not scoped and isolated:
            # A request confined to withheld units still returns the reason
            # for review, with no imputed observations or construction offers.
            scoped = units_from_regional_frame(pd.DataFrame(isolated))
            isolated = []
        if not scoped:
            raise ValueError("所选路线、方向、车道或桩号范围内没有基年单元。")
        update("按目标反求资金" if request.mode == "target_inversion" else "分年排程与资金优化", units=len(scoped))
        result = run_unified_rolling_plan(scoped, request, config, incumbent=incumbent, locked=locked)
        update("核对逐段工程量、支出和年度路况")
        if isolated:
            result.metadata.update(scope_counts([*result.unit_schedule, *isolated]))
        else:
            result.metadata["scope_inventory_units"] = len(scoped)
        from ..decision_v4_1.engineering import network_scope
        full_network = units
        if self.uses_seed_snapshot and withheld:
            full_network = [*units, *units_from_regional_frame(pd.DataFrame(withheld))]
        result.metadata.update(network_scope(full_network))
        metrics = decision_metrics(result, request, args)
        from .material_prices import applied_prices
        metrics["applied_prices"] = applied_prices(result.unit_schedule, config, request, parameters)
        metrics.update(data_version=self.data_version, parameter_version=self.parameter_version,
                       model="rolling_unified_v4_1", scope_inventory_units=result.metadata["scope_inventory_units"],
                       replay_inputs=replay)
        premises.annotate(metrics)
        return DomainResult(result.unit_schedule, metrics, knowledge_kind="decision_analysis")

    def _plan(self, series, args, scope, origin, *, template=False):
        if template or self.decision_version == "v4_1":
            return self._template_plan(args, scope, origin)
        budget, horizon = args.get("budget_yuan"), args.get("library_years", 5)
        if self.decision_version == "v4" and self.uses_seed_snapshot:
            from ..decision_v4.selector_v4 import load_snapshot
            default_db = MOUNT["database"].resolve()
            if (not self.manager or self.mount or mounted_database().resolve() != default_db
                    or self.duckdb_path and Path(self.duckdb_path).resolve() != default_db):
                raise ValueError("决策快照仅绑定内置路网原始挂载")
            if (any(scope.get(k) is not None for k in SPATIAL) or args.get("metric") not in (None, "PQI")
                    or scope.get("metric") not in (None, "PCI", "PQI") or args.get("strategy") not in (None, "performance")
                    or args.get("decay_model") not in (None, "modified_s")):
                raise ValueError("决策快照仅支持全网 PQI 性能目标和修正 S 路径")
            view = load_snapshot(horizon, budget if budget is not None else scope.get("budget_yuan"))
            metrics = DecisionV4Metrics.model_validate(view.metrics)
            if origin != metrics.as_of_year or scope.get("year", origin) != origin or origin != self.latest_year:
                raise ValueError("决策快照与起报年份不匹配")
            return DomainResult(view.rows, metrics.model_dump(), knowledge_kind="decision_analysis")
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
        if self.manager and current and origin == self.latest_year and not self.uses_seed_snapshot:
            try:
                params = args | dict(library_years=horizon,
                                     metric=requested_metric if requested_metric in {"PQI", "MQI"} else None)
                data, _, rows = self.regional_preview(scope, params, current)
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
                # Library replay needs the bound data version locally, including the
                # seed's 64-character digest. The public wire uses its own allowlist.
                metrics.update(plan_summary.summary(data), scope_sha256=data["scope_sha256"],
                               data_version=self.data_version)
                if data.get("is_counterfactual") or data.get("execution_mode") == "counterfactual":
                    metrics["is_counterfactual"] = True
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
        elif self.uses_seed_snapshot and self.manager and current and origin == self.latest_year and budget and not self.mount:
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
                                       origin=origin, data_version=self.data_version, parameter_version=self.parameter_version,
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


def _statistics(rows, *, moments=True):
    """Use the same valid sample for counts, means and extrema, including observed zeros."""
    states = _state_counts(rows)
    observed = [r["value"] for r in rows if r["value"] is not None and not r.get("quality_blocked")]
    missing = sum(n for state, n in states.items() if state not in {
        "observed", "observed_zero", "conflict", "non_asphalt_excluded", "quality_blocked_excluded",
        "not_available_at_origin"})
    stats = dict(total=len(rows), count=len(observed), observed=len(observed), missing=missing,
                 raw_observed_count=_raw_observed(rows), state_counts=states,
                 quality_blocked_excluded=states["quality_blocked_excluded"])
    if moments:
        stats.update(mean=fmean(observed) if observed else None,
                     min=min(observed, default=None), max=max(observed, default=None))
    return stats


def _query(rows, args):
    for bound, lower in (("min_value", True), ("max_value", False)):
        if args.get(bound) is not None:
            rows = [r for r in rows if r["value"] is not None and
                    (r["value"] >= args[bound] if lower else r["value"] <= args[bound])]
    versions = _groups(rows, ["score_version"])
    metrics = dict(record_count=len(rows), group_by=args.get("group_by", []),
                   **_statistics(rows, moments=len(versions) <= 1))
    if rows and "route_name" in rows[0]:
        from .engineering_summary import measured_overview
        metrics.update(measured_overview(rows))
    if len(versions) > 1:
        metrics["by_score_version"] = {v or "": _statistics(items) for (v,), items in versions.items()}
    gaps = metrics["state_counts"].get("not_available_at_origin", 0)
    issues = [dict(code="not_available_at_origin", message=f"{gaps} 条记录在起报年尚不可用")] if gaps else []
    if args.get("group_by"):
        if "route" in metrics["group_by"] and rows and "route_name" in rows[0]:
            names = {(r["route"], r["route_name"]) for r in rows}
            if len(names) > len({route for route, _ in names}):
                metrics["group_by"] = [*metrics["group_by"], "route_name"]
        keys = list(dict.fromkeys([*metrics["group_by"], "metric", "score_version"]))
        grouped = []
        for key, items in _groups(rows, keys).items():
            grouped.append(dict(zip(keys, key)) | dict(**_statistics(items),
                           fact_ids=list(dict.fromkeys(fid for r in items for fid in r.get("fact_ids", [r["fact_id"]])))))
        return DomainResult(grouped, metrics, "partial" if issues else "complete", issues=issues)
    return DomainResult(rows, metrics, "partial" if issues else "complete", "measured_record", issues)
