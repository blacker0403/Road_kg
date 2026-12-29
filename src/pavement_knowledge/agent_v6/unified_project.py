"""One workspace interface for imported projects and copy-on-write survey snapshots."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, replace
import fcntl
from functools import lru_cache
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import get_args

import duckdb
import pandas as pd
import pyarrow.parquet as pq

from ..agent_v5 import MOUNT, ROAD, mounted_database
from ..agent_v5 import data_onboarding, history_interpolation, project_management, project_parameters
from ..agent_v5.schemas import ProjectMetadata, ProjectParameters
from ..agent_v5.workspace_manager import WorkspaceManager
from ..core.hashing import sha256
from . import supplemental_tables
from .schemas import ConflictCategory, ConflictSeverity, ConflictTable, DataConflictsSummary
from .unified_knowledge_store import jtg5310_coverage


# One row per PQI inspection. A direction-level MQI is not a lane measurement.
# Both supporting observations and the original score retain their own provenance.
_PANEL = """
WITH grades AS (
    SELECT route_id, min(highway_grade) AS highway_grade FROM read_parquet(?)
    GROUP BY route_id HAVING count(DISTINCT highway_grade) = 1
), volumes AS (
    SELECT m.segment_id, t.traffic_year, t.natural_traffic_veh_per_day, t.heavy_vehicle_veh_per_day,
           t.source_locator, t.spatial_granularity
    FROM segment_traffic_mapping m JOIN traffic_records t USING (traffic_record_id)
    WHERE m.match_method = 'full_toll_section_containment'
      AND m.confidence_status = 'verified_section_direction' AND NOT t.has_quality_flag
    QUALIFY count(*) OVER (PARTITION BY m.segment_id, t.traffic_year) = 1
)
SELECT i.route_id, r.display_name AS route_name, r.project_name AS management_unit, g.highway_grade,
       i.direction_code, i.lane_code, i.start_stake_m AS start_m, i.end_stake_m AS end_m,
       i.segment_length_m, i.pavement_type, i.evaluation_year AS as_of_year,
       CAST(i.inspection_date AS VARCHAR) AS inspection_date, i.date_precision AS inspection_date_precision,
       i.available_time_status, i.inspection_id, i.source_record_id, i.source_locator,
       s.relative_path AS source_relative_path, s.sheet_name AS source_sheet, s.row_number AS source_row,
       s.file_sha256, m.segment_id, c.record_id IS NOT NULL AS conflict,
       i.pci_standard AS pci_standard_t, i.pqi AS pqi_t, i.rqi AS rqi_t, i.rdi AS rdi_t,
       i.pbi AS pbi_t, CAST(i.pwi AS DOUBLE) AS pwi_t, i.sri AS sri_t, i.pssi, d.inspected_area_m2 AS area_m2,
       d.source_record_id AS distress_source_record_id, d.inspection_id AS distress_inspection_id,
       r.opening_year, i.evaluation_year - r.opening_year AS service_age_years,
       v.traffic_year, v.natural_traffic_veh_per_day, v.heavy_vehicle_veh_per_day,
       v.source_locator AS seed_traffic_locator, v.spatial_granularity AS traffic_spatial_granularity
FROM inspections i
JOIN routes r USING (route_id)
JOIN source_records s ON i.source_record_id = s.source_record_id
JOIN segment_inspection_mapping m ON i.inspection_id = m.inspection_id AND m.match_method = 'exact_lane_interval'
LEFT JOIN grades g ON g.route_id = i.route_id
LEFT JOIN inspections d ON d.inspection_id = i.paired_pqi_inspection_id AND d.paired_pqi_inspection_id = i.inspection_id
    AND d.route_id = i.route_id AND d.evaluation_year = i.evaluation_year AND d.pavement_type = i.pavement_type
    AND d.direction_code = i.direction_code AND d.lane_code = i.lane_code
    AND d.start_stake_m = i.start_stake_m AND d.end_stake_m = i.end_stake_m
LEFT JOIN volumes v ON v.segment_id = m.segment_id AND v.traffic_year = i.evaluation_year
LEFT JOIN (SELECT DISTINCT record_id FROM data_conflicts WHERE standard_table = 'inspections') c
    ON c.record_id = i.inspection_id
WHERE i.source_table_type = 'PQI'
ORDER BY i.route_id, i.direction_code, i.lane_code, i.start_stake_m, i.evaluation_year, i.inspection_id
"""


@lru_cache(maxsize=4)
def _h1_blocks(path, size, mtime):
    with path.open(encoding="utf-8") as stream:
        return frozenset((r["inspection_id"], int(r["evaluation_year"])) for r in map(json.loads, stream)
                         if r["status"] == "quality_blocked")


def seed_quality_keys(path=None):
    path = Path(path or MOUNT["h1"])
    info = path.stat()
    return _h1_blocks(path, info.st_size, info.st_mtime_ns)


def seed_quality_mask(panel):
    """Apply H1 at its original survey grain, never to every year of the segment."""
    mask = (panel.quality_blocked.isin([True]) if "quality_blocked" in panel
            else pd.Series(False, index=panel.index))
    if "inspection_id" in panel:
        keys = pd.MultiIndex.from_frame(panel[["inspection_id", "as_of_year"]])
        mask |= keys.isin(seed_quality_keys())
    return mask


def _model_history(panel):
    """Remove H1 observations without letting V5 recreate them as midpoint transitions."""
    blocked = seed_quality_mask(panel)
    eligible = panel.loc[~blocked]
    keys = history_interpolation.KEYS
    gaps = panel.loc[blocked & panel.as_of_year.lt(panel.as_of_year.max()), keys]
    if gaps.empty:
        return eligible
    index = pd.MultiIndex.from_frame(eligible[keys])
    for offset in (-1, 1):
        neighbour = gaps.assign(as_of_year=gaps.as_of_year + offset)
        gaps = gaps.loc[pd.MultiIndex.from_frame(neighbour).isin(index)]
    if gaps.empty:
        return eligible
    # V5 interpolates a missing *row* even if its survey was deliberately excluded.
    # A key-only non-observation vetoes interpolation and is then dropped for null PCI.
    gaps = gaps.assign(knowledge_kind="quality_exclusion", quality_blocked=False,
                       invalid_interpolation_fields="|" + "|".join(sorted(history_interpolation.NUMERIC)) + "|")
    return pd.concat([eligible, gaps], ignore_index=True)


@lru_cache(maxsize=2)
def _seed_structures(path, size, mtime):
    # Check uniqueness before filtering. A rejected neighbour at a boundary
    # must not turn the remaining partial overlap into a verified structure.
    with duckdb.connect(str(path), read_only=True) as db:
        structures = db.execute("""
            WITH mapped AS (
                SELECT *, count(*) OVER (PARTITION BY segment_id) AS matches
                FROM segment_structure_mapping
            )
            SELECT m.segment_id, m.route_id, m.direction_code, u.lane_code,
                   u.start_stake_m AS start_m, u.end_stake_m AS end_m,
                   m.structure_category, m.seg_struct_map_id, m.structure_id,
                   s.source_record_id AS seed_structure_source_record_id,
                   s.source_locator AS seed_structure_locator,
                   s.effective_time_status AS seed_structure_effective_time_status
            FROM mapped m JOIN pavement_structures s
              USING (structure_id, route_id, direction_code, structure_category)
            JOIN segment_master u USING (segment_id, route_id, direction_code)
            WHERE m.matches = 1 AND m.match_method = 'full_direction_containment'
              AND m.confidence_status = 'verified_direction_interval' AND m.coverage_ratio = 1
        """).df()
    if not structures.segment_id.is_unique:
        raise ValueError("路段与构造物映射不唯一。")
    return structures.set_index(["segment_id", "route_id", "direction_code", "lane_code", "start_m", "end_m"])


def enrich_seed_panel(panel):
    """Upgrade seed observations in memory, preserving old snapshots and appended surveys."""
    frame = panel.assign(quality_blocked=seed_quality_mask(panel))
    if "inspection_id" not in frame:
        return frame
    path = mounted_database()
    info = path.stat()
    structures = _seed_structures(path, info.st_size, info.st_mtime_ns)
    if not set(structures.index.names) <= set(frame):
        return frame
    # A later survey can share a verified physical structure only at exactly the same
    # lane interval. It cannot inherit its predecessor's thickness, dates or scores.
    matched = structures.reindex(pd.MultiIndex.from_frame(frame[structures.index.names])).set_axis(frame.index)
    if "structure_category" in frame:
        explicit = frame.inspection_id.isna() & frame.structure_category.notna()
        matched = matched.mask(explicit)
    for key in structures:
        values = matched[key]
        frame[key] = values if key not in frame else values.where(values.notna(), frame[key])
    return frame


@lru_cache(maxsize=4)
def _seed_info(path, size, mtime):
    """Cache public snapshot counts only, never a project's private documents or user fields."""
    with duckdb.connect(str(path), read_only=True) as db:
        tables = dict(distress_detail="distress_records", section="routes",
                      structure="pavement_structures", traffic="traffic_records",
                      maintenance_history="maintenance_observations", conflicts="data_conflicts")
        counts = {role: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for role, table in tables.items()}
        counts["inspection"] = db.execute("SELECT count(*) FROM inspections WHERE source_table_type='PQI'").fetchone()[0]
    return sha256(path), counts


def _seed():
    path = mounted_database()
    info = path.stat()
    return _seed_info(path, info.st_size, info.st_mtime_ns)


def seed_data_conflicts_summary(db_path, route=None):
    """Read only ledger counts. A missing route column cannot support a route-specific answer."""
    dimensions = (("category", ConflictCategory), ("standard_table", ConflictTable), ("severity", ConflictSeverity))
    with duckdb.connect(str(db_path), read_only=True) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info('data_conflicts')").fetchall()}
        if route is not None and "route_id" not in columns:
            return None
        fields = ", ".join(name if name in columns else "NULL" for name, _ in dimensions)
        where = " WHERE route_id = ?" if route is not None else ""
        rows = db.execute(f"SELECT {fields}, count(*) FROM data_conflicts{where} GROUP BY ALL ORDER BY ALL",
                          [route] if route is not None else []).fetchall()
    groups = []
    for index, (_, labels) in enumerate(dimensions):
        counts = Counter()
        for row in rows:
            if row[index] in get_args(labels):
                counts[row[index]] += row[-1]
        groups.append(dict(counts))
    return DataConflictsSummary(total_count=sum(row[-1] for row in rows), by_category=groups[0],
                                by_table=groups[1], by_severity=groups[2], scoped_to_route=route is not None).model_dump()


def project_conflicts_summary(supplemental, *, seed_path=None, route=None):
    """The sidebar and inventory count the same ledger entries, not distinct road segments."""
    base = (seed_data_conflicts_summary(seed_path, route) if seed_path is not None else
            DataConflictsSummary(total_count=0, scoped_to_route=route is not None).model_dump())
    if base is None:
        return None
    added = 0
    for key, category in (("conflict_count", "supplemental_field_conflict"),
                          ("ambiguous_count", "supplemental_boundary_ambiguous")):
        count = supplemental.get(key, 0)
        if count > 0:
            base["by_category"][category] = base["by_category"].get(category, 0) + count
            added += count
    if added:
        base["by_table"]["supplemental_tables"] = base["by_table"].get("supplemental_tables", 0) + added
        base["total_count"] += added
    return DataConflictsSummary.model_validate(base).model_dump()


def seed_identity(mount):
    return mount.model_copy(update=dict(display_name=mount.display_name or "高速公路养护项目",
                                        management_version=mount.data_version))


def _projection_meta(mount):
    params = ProjectParameters()
    digest, counts = _seed()
    return seed_identity(mount).model_copy(update=dict(
        data_source="project_parquet", parameters=params, parameter_version=project_parameters.version(mount, params),
        source_file=mounted_database().name, source_sha256=digest,
        columns=["route_id", "route_name", "direction_code", "segment_id", "as_of_year", "pci_standard_t"],
        overrides={"seed_data_version": mount.data_version, "seed_counts": dict(counts)},
        mapping={"pci_standard": "pci_standard_t", "pqi": "pqi_t", "rqi": "rqi_t", "rdi": "rdi_t",
                 "pbi": "pbi_t", "pwi": "pwi_t", "sri": "sri_t", "pssi": "pssi"}))


def _project_seed(out, meta):
    with duckdb.connect(str(mounted_database()), read_only=True) as db:
        panel = db.execute(_PANEL, [str(MOUNT["matrix"])]).df()
    if len(panel) != meta.overrides["seed_counts"]["inspection"] or panel.inspection_id.duplicated().any():
        raise ValueError("检测投影未完整保留原始记录。")
    panel = enrich_seed_panel(panel)
    panel["source_file"] = meta.source_file
    data_onboarding._check_identity(panel)
    units = panel.loc[panel.as_of_year.eq(max(meta.years))].reset_index(drop=True)
    # Keep interpolations out of the observed panel and use the same accounting as an imported survey.
    _, estimates = history_interpolation.interpolate(_model_history(panel), mapping=meta.mapping)
    effective = project_parameters.pricing_geometry(units, meta.parameters.width_m)
    tier, missing = data_onboarding._tier(effective, meta.years)
    updated = meta.model_copy(update=dict(
        columns=list(panel), unit_count=len(units), completeness_tier=tier, missing_fields=missing,
        input_coverage=data_onboarding.input_coverage(effective), estimated_area_count=int(effective.area_estimated.sum()),
        history_coverage=data_onboarding.history_coverage(panel) | {"interpolation": history_interpolation.summary(estimates)}))
    for name, frame in (("panel", panel), ("units", units)):
        initial = out / ("base_" + name + ".parquet")
        frame.to_parquet(initial, index=False)
        initial.chmod(0o444)
        # V6 publishes replacement files by rename. The original read-only inodes survive all edits.
        os.link(initial, out / (name + ".parquet"))
    os.link(out / "base_panel.parquet", out / "initial_panel.parquet")
    estimates.to_parquet(out / "interpolations.parquet", index=False)
    (out / "metadata.json").write_text(updated.model_dump_json(indent=2), encoding="utf-8")


class UnifiedProjectManager(WorkspaceManager):
    """Delegate the seed mount to V5 until an editable workspace is needed."""

    def __init__(self, projects_root=None):
        self._base = projects_root if isinstance(projects_root, WorkspaceManager) else WorkspaceManager(projects_root)
        self.projects_root = self._base.projects_root

    @staticmethod
    def seed_backed(project_id):
        return project_id == ROAD

    def has_overlay(self, project_id):
        if not self.seed_backed(project_id):
            return False
        path = self.project_dir(project_id) / "metadata.json"
        if path.is_symlink() or path.exists() and not path.is_file():
            raise ValueError("项目元数据文件无效。")
        return path.is_file()

    def imported_metadata(self, project_id):
        if not self.has_overlay(project_id):
            return self._base.imported_metadata(project_id)
        folder = self.project_dir(project_id)
        meta = ProjectMetadata.model_validate_json(supplemental_tables._bytes(folder / "metadata.json"))
        if (meta.project_id != project_id or meta.data_source != "project_parquet"
                or not meta.overrides.get("seed_data_version")):
            raise ValueError("项目副本与源数据绑定不一致。")
        return project_management.apply_identity(folder, meta)

    def project_identities(self):
        """List identities including trash, without opening a deleted project's data."""
        if self.has_overlay(ROAD):
            yield self.imported_metadata(ROAD)
        elif mount := self.available_default():
            yield seed_identity(mount)
        yield from project_management.imported(self)

    def get_project(self, project_id):
        if not self.has_overlay(project_id):
            return self._base.get_project(project_id)
        meta = self.imported_metadata(project_id)
        if meta.deleted_at:
            raise KeyError("项目已移至回收站。")
        return project_parameters.effective_metadata(self.project_dir(project_id), meta)

    def read_meta(self, project_id):
        """Present V5's editable contract to the host, without creating files or rebinding a frozen session."""
        meta = self.get_project(project_id)
        return _projection_meta(meta) if meta.data_source == "read_only_mount" else meta

    def ensure_overlay(self, project_id):
        if not self.seed_backed(project_id) or self.has_overlay(project_id):
            return self.get_project(project_id)
        self.projects_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with supplemental_tables.publish_lock():
            fd = os.open(self.projects_root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if not self.has_overlay(project_id):
                    folder = self.project_dir(project_id)
                    with TemporaryDirectory(dir=self.projects_root) as tmp:
                        # Keep metadata below */metadata.json until the complete project is visible.
                        out = Path(tmp) / "projection"
                        out.mkdir(mode=0o700)
                        _project_seed(out, self.read_meta(project_id))
                        if not folder.exists():
                            out.rename(folder)
                        else:
                            # A seed may already own plans or documents. Never replace the containing directory.
                            files = sorted((path.name for path in out.iterdir()), key=lambda n: n == "metadata.json")
                            if any((folder / name).exists() or (folder / name).is_symlink() for name in files):
                                raise ValueError("已有项目文件与首次投影冲突。")
                            supplemental_tables._publish(folder, out, files)
            finally:
                os.close(fd)
        return self.get_project(project_id)

    def units(self, project_id, *, history=False, columns=None, filters=None):
        if not self.seed_backed(project_id):
            from .source_reviews import apply_source_reviews
            review_fields = {"quality_blocked", "safety_recheck"}
            by_review = filters is not None and any(k in str(filters) for k in review_fields)
            if columns is not None and not review_fields.intersection(columns) and not by_review:
                return self._base.units(project_id, history=history, columns=columns, filters=filters)
            # Match the survey before projecting away its source coordinates.
            frame = self._base.units(project_id, history=history, filters=None if by_review else filters)
            frame = apply_source_reviews(self, self.imported_metadata(project_id), frame)
            if by_review or columns is not None:
                for key in review_fields - set(frame):
                    frame[key] = False
            if by_review:
                import pyarrow as pa
                frame = pa.Table.from_pandas(frame, preserve_index=False).filter(pq.filters_to_expression(filters)).to_pandas()
            return frame if columns is None else frame[list(columns)]
        if not self.has_overlay(project_id):
            with duckdb.connect(str(mounted_database()), read_only=True) as db:
                query = _PANEL
                if not history:
                    query = "SELECT * FROM (" + query + ") QUALIFY as_of_year=max(as_of_year) OVER ()"
                frame = db.execute(query, [str(MOUNT["matrix"])]).df()
            frame = enrich_seed_panel(frame)
            frame["source_file"] = mounted_database().name
            if columns is not None and "grade_source" in columns:
                from ..agent_v5.highway_grades import apply_highway_grades
                frame = apply_highway_grades(frame)
            if filters:
                import pyarrow as pa
                from pyarrow.parquet import filters_to_expression
                frame = pa.Table.from_pandas(frame, preserve_index=False).filter(filters_to_expression(filters)).to_pandas()
            return frame[columns] if columns is not None else frame
        name = "panel.parquet" if history else "units.parquet"
        path = supplemental_tables._local(self.project_dir(project_id) / name)
        legacy = not {"quality_blocked", "seed_structure_locator"} <= set(pq.read_schema(path).names)
        grade_fields = {"highway_grade", "grade_source"}
        resolve_grade = columns is None or grade_fields.intersection(columns) or (
            filters is not None and any(k in str(filters) for k in grade_fields))
        if legacy or resolve_grade:
            frame = pd.read_parquet(path)
            if legacy:
                frame = enrich_seed_panel(frame)
            if resolve_grade:
                from ..agent_v5.highway_grades import apply_highway_grades
                params = project_parameters.read_parameters(path.parent, self.imported_metadata(project_id))
                frame = apply_highway_grades(frame, params.highway_grades)
            if filters:
                import pyarrow as pa
                frame = pa.Table.from_pandas(frame, preserve_index=False).filter(pq.filters_to_expression(filters)).to_pandas()
            return frame[columns] if columns is not None else frame
        return pd.read_parquet(path, columns=columns, filters=filters)

    def segment_routes(self, project_id):
        if not self.has_overlay(project_id):
            return self._base.segment_routes(project_id)
        frame = self.units(project_id, history=True, columns=["segment_id", "route_id"])
        return dict(zip(frame.segment_id, frame.route_id))

    def imported_names(self, meta):
        if not self.seed_backed(meta.project_id):
            return self._base.imported_names(meta)
        if not self.has_overlay(meta.project_id):
            with duckdb.connect(str(mounted_database()), read_only=True) as db:
                routes = db.execute("SELECT route_id, route_code, display_name FROM routes ORDER BY route_id").fetchall()
                directions = db.execute("""SELECT DISTINCT direction_code FROM inspections
                                           WHERE direction_code IS NOT NULL ORDER BY 1""").fetchall()
            return tuple(routes), {"direction_code": tuple(d[0] for d in directions)}
        fields = [k for k in ("route_name", "region_name", "direction_code") if k in meta.columns]
        frame = self.units(meta.project_id, history=True, columns=["route_id", *fields])
        names = frame[["route_id", "route_name"]].dropna().drop_duplicates()
        routes = tuple((r, r, n) for r, n in names.itertuples(index=False, name=None))
        return routes, {k: tuple(sorted(frame[k].dropna().unique())) for k in fields if k != "route_name"}

    @contextmanager
    def regional_projection(self, project_id, *, for_model=True):
        """V5 reopens a project by ID. Only its temporary model input excludes H1 rows."""
        if not self.has_overlay(project_id):
            yield self, self.get_project(project_id)
            return
        with TemporaryDirectory(dir=self.projects_root) as tmp:
            alias = "projection"
            manager = WorkspaceManager(tmp)
            dest = manager.project_dir(alias)
            dest.mkdir(mode=0o700)
            with supplemental_tables.publish_lock():
                meta = self.get_project(project_id)
                if for_model:
                    # Both regional forecasting and library scenarios call _project_paths,
                    # which constructs a fresh V5 WorkspaceManager from these files.
                    for history, name in ((True, "panel.parquet"), (False, "units.parquet")):
                        frame = self.units(project_id, history=history)
                        eligible = _model_history(frame) if history else frame.loc[~seed_quality_mask(frame)]
                        eligible.to_parquet(dest / name, index=False)
                        if history:
                            meta = meta.model_copy(update={"columns": list(eligible)})
                        else:
                            meta = meta.model_copy(update={"unit_count": len(eligible)})
                for name in (("parameters.json",) if for_model else ("parameters.json", "units.parquet")):
                    path = supplemental_tables._local(self.project_dir(project_id) / name)
                    if path.is_file():
                        os.link(path, dest / name, follow_symlinks=False)
                (dest / "metadata.json").write_text(meta.model_copy(update={"project_id": alias}).model_dump_json())
            yield manager, manager.get_project(alias)


def runtime_stack_binding(profile, backend, project_id, flags, *, has_overlay=False):
    """Freeze the effective selectors, keeping pre-workbench and research snapshots compatible."""
    binding = profile.binding(backend, project_id)
    if profile.name == "legacy" and flags.default_corpus_version != "v4_1":
        binding.update(corpus_version=flags.default_corpus_version, enable_pcst_subgraph=flags.enable_pcst_subgraph)
    if (profile.name == "research_v4" and has_overlay
            and backend == "workspace" and UnifiedProjectManager.seed_backed(project_id)):
        binding.update(has_overlay=True, forecast_version="v3_3_regional", decision_version="agent_v5_regional_library")
    forecast = getattr(flags, "default_forecast_version", "v3_1")
    if backend == "workspace" and (forecast in ("v3_4", "v3_5", "v3_6") or getattr(flags, "pin_forecast_version", False)):
        if forecast == "v3_6":
            binding.update(forecast_version=forecast, enable_unified_forecast_v3_6=True)
        elif forecast == "v3_5":
            binding.update(forecast_version="v3_5", enable_triad_forecast_v3_5=True)
        elif forecast == "v3_4":
            binding.update(forecast_version="v3_4", enable_universal_forecast_v3_4=True)
        else:
            binding.update(forecast_version=forecast, pin_forecast_version=True)
        if has_overlay and UnifiedProjectManager.seed_backed(project_id):
            binding["has_overlay"] = True
    decision = flags.default_decision_version
    if backend == "workspace" and (decision == "v4_1" or flags.pin_decision_version):
        if decision == "v4_1":
            binding.update(decision_version=decision, enable_template_decision_v4_1=True)
        else:
            binding.update(decision_version=decision, pin_decision_version=True)
        if has_overlay and UnifiedProjectManager.seed_backed(project_id):
            binding["has_overlay"] = True
    return binding


def sectional_library(project, scope, metrics, rows, created_at):
    """Keep the annual solver's construction sections intact in the V5 library layout."""
    from ..decision_v3 import load_config

    origin = metrics["as_of_year"]
    year = origin + 1
    data = dict(metrics, project_id=project.project_id, route_id=scope.route, created_at=created_at,
                source_parameter_version=metrics["parameter_version"], parameter_version=project.parameter_version,
                horizon=1, total_yuan=metrics["effective_budget_yuan"], demand_count=None,
                parameters={"planning": {"discount_rate": load_config()["discount_rate"]}},
                support={"model_name": "SectionalMILP"},
                years=[dict(year=year, spend_yuan=metrics["spend_yuan"], sections=len(rows))])
    # A selected section can contain several observation units. Do not manufacture
    # segment IDs or a network-wide demand count from the selected sections.
    sections = [dict(row, section=row["section_id"], decision_unit="施工段", year=year, demand_year=year,
                     status="拟安排", basis_year=origin, method=row["treatment_name"],
                     direction_code=row["direction"], lane_code=row["lane"], pending=row["review"],
                     allocated_yuan=row["total_cost_yuan"], source_locator=row["source_record_ids"])
                for row in rows]
    return data, sections


def ordered_forecast_panel(frame):
    """Use one physical row order for v3.4 training, scope digests and planning."""
    # Preserve source locators and values. Upload order must not renumber
    # training groups or MILP variables, or invalidate a matching dual cache.
    keys = [k for k in ("route_id", "start_m", "end_m", "segment_id", "as_of_year",
                         "direction_code", "lane_code", "score_version", "metric") if k in frame]
    return frame.sort_values(keys, kind="stable", ignore_index=True) if keys else frame


@lru_cache(maxsize=32)
def _forecast_assessment(project_root, project_id, data_version, origin):
    """Keep only the aggregate assessment and scope digest, never project rows."""
    from ..prediction_v3_4.dynamic_features import build_causal_regional_panel
    from ..prediction_v3_4.universal_selector import _scope_digest, assess_project_maturity

    manager = UnifiedProjectManager(project_root)
    with supplemental_tables.publish_lock():
        if manager.get_project(project_id).data_version != data_version:
            raise project_management.ProjectConflict("项目数据已变化，请刷新后重新核对。")
        panel = manager.units(project_id, history=True)
    panel = ordered_forecast_panel(panel)
    pairs, current, profile = build_causal_regional_panel(panel, origin=origin)
    return assess_project_maturity(pairs, current, profile), _scope_digest(panel, origin), len(current)


def _v36_events(panel, origin):
    """Undated workbench notes only quarantine transitions. Never infer a C2 label."""
    events = []
    if "maintenance_reported_year" in panel:
        for r in panel.loc[panel.maintenance_reported_year.notna()].itertuples():
            year = int(r.maintenance_reported_year)
            seen = getattr(r, "maintenance_available_year", None)
            if year <= origin and (pd.isna(seen) or seen <= origin):
                treatment = getattr(r, "maintenance_treatment_id", None)
                status = getattr(r, "maintenance_event_status", None)
                ambiguous = pd.isna(status) or status in (
                    "same_year_order_unknown", "date_conflict", "conflict")
                name = "unknown" if pd.isna(treatment) else str(treatment)
                events.append((r.segment_id, r.route_id, year, name, name, ambiguous or name == "unknown", seen))
    if "maintenance_history_links" in panel:
        # A joined supplemental table keeps only the latest action in its summary.
        # Keep earlier matches from the dated links in the quarantine set as well.
        for r in panel.loc[panel.maintenance_history_links.notna()].itertuples():
            seen = getattr(r, "maintenance_available_year", None)
            if pd.notna(seen) and seen > origin:
                continue
            latest = getattr(r, "maintenance_reported_year", None)
            for _, year, _, overlap in json.loads(r.maintenance_history_links):
                if (year is not None and year <= origin and overlap > 0
                        and (pd.isna(latest) or year != latest)):
                    events.append((r.segment_id, r.route_id, int(year), "unknown", "unknown", True, seen))
    if "maintenance_records" in panel:
        for r in panel.loc[panel.maintenance_records.notna()].itertuples():
            seen = getattr(r, "maintenance_available_year", None)
            if pd.notna(seen) and seen > origin:
                continue
            for note in re.split(r"[,，;；\n]", str(r.maintenance_records)):
                if not note.strip():
                    continue
                dates = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", note)
                for year in map(int, dates or [r.as_of_year]):
                    if year <= origin:
                        events.append((r.segment_id, r.route_id, year, "unknown", "unknown", True, seen))
    return tuple(dict.fromkeys(events))


def v36_request(manager, meta, origin, horizon, *, source=None, read_only=True, allow_transfer=True,
                exclude_route_id=None, exclude_spatial_block_id=None):
    """One causal input and one cache namespace per project for forecasting and planning."""
    from ..prediction_v3_5 import panel_builder as ds
    from ..prediction_v3_6.api import inspect_project
    from ..prediction_v3_6.contract import ForecastRequest
    from ..prediction_v3_6.profile import load_asphalt_panel

    project = meta.project_id
    if source is None:
        with supplemental_tables.publish_lock():
            if manager.get_project(project).data_version != meta.data_version:
                raise ValueError("项目数据已变化，请刷新后重新核对。")
            source = manager.units(project, history=True, filters=[("as_of_year", "<=", origin)])
            from .decision_template import restore_pavement_aliases
            source = restore_pavement_aliases(source, manager.project_dir(project))
    source = ordered_forecast_panel(source.loc[source.as_of_year.le(origin)])
    panel = ds.build_regional_asphalt_panel(source, origin, exclude_route_id=exclude_route_id,
                                             exclude_spatial_block_id=exclude_spatial_block_id)
    if "score_version" in panel and "pci_version" not in panel:
        panel["pci_version"] = panel.score_version
    events = _v36_events(panel, origin) + tuple(source.attrs.get("events", ()))
    if manager.seed_backed(project):
        # Match original GD observations by survey ID. Appended overlay surveys
        # cannot borrow distress measurements from an earlier inspection.
        # Project-only grade resolution appears after the first save. It is not a model feature.
        panel = panel.drop(columns=["grade_source", "highway_grade"], errors="ignore")
        seed = load_asphalt_panel(mounted_database(), origin, h1_path=MOUNT["h1"])
        events += seed.attrs["events"]
        if "inspection_id" in panel:
            original = seed.set_index("inspection_id_pqi")
            original = original.loc[original.index.notna()]
            for field in [*ds.INDIVIDUAL, *ds.GROUPS, "dr_standard_pct"]:
                if field in original:
                    measured = panel.inspection_id.map(original[field])
                    panel[field] = panel[field].fillna(measured) if field in panel else measured
    panel = panel.drop(columns=["maintenance_records", "maintenance_history_links"], errors="ignore")
    keys = set(zip(panel.segment_id, panel.route_id))
    panel.attrs["events"] = tuple(dict.fromkeys(
        tuple(e) for e in events if tuple(e[:2]) in keys and pd.notna(e[2]) and e[2] <= origin
        and (pd.isna(e[-1]) or e[-1] <= origin)))
    # A write request carries projected metadata even before the first real overlay exists.
    mounted = manager.seed_backed(project) and not manager.has_overlay(project)
    directory = (manager.projects_root / ".v3_6_seed_cache" if mounted else manager.project_dir(project) / "models")
    request = ForecastRequest(panel, int(origin), horizon, data_version=meta.data_version,
                              cache_dir=directory, cache_read_only=read_only)
    # The only external donor pool is the registered, read-only reference mount.
    # Other user projects never participate. The selector checks physical overlap.
    if (allow_transfer and not manager.seed_backed(project) and panel.evaluation_year.eq(origin).any()
            and mounted_database().is_file() and MOUNT["h1"].is_file()
            and inspect_project(request)[1].validation_status == "fallback"):
        donors = ds.build_duckdb_asphalt_panel(mounted_database(), origin, h1_path=MOUNT["h1"],
                                                exclude_route_id=exclude_route_id,
                                                exclude_spatial_block_id=exclude_spatial_block_id)
        request = replace(request, donors=donors)
    return request


def v36_maturity(years):
    return "L1_cold_start" if years < 2 else "L2_two_year_local" if years == 2 else "L3_multi_year_adaptive"


def forecast_model_profile(manager, meta, *, origin=None, forecast_version="v3_4", allow_transfer=True):
    """Read the current project's model readiness without fitting or materializing the seed."""
    project_id = meta.project_id
    seed = manager.seed_backed(project_id)
    overlay = manager.has_overlay(project_id)
    latest = max(meta.years)
    origin = latest if origin is None else origin
    result = dict(seed_backed=seed, has_overlay=overlay, data_version=meta.data_version, latest_year=latest)
    if forecast_version == "v3_6":
        from ..prediction_v3_6.api import inspect_project
        from ..prediction_v3_6.cache import ForecastCache, cache_key
        from ..prediction_v3_6.router import select_route

        req = v36_request(manager, meta, origin, 1, allow_transfer=allow_transfer)
        years = int(req.panel.evaluation_year.nunique())
        units = int(req.panel.evaluation_year.eq(origin).sum())
        result.update(forecast_release_version="v3_6", latest_year=origin, years_available=years,
                      data_maturity_tier=v36_maturity(years), eligible_origin_units=units,
                      cached_ready=False, training_pairs=0, recommended_short_term="B1_persistence",
                      recommended_long_term="B1_persistence")
        if units:
            profile, route = inspect_project(req)
            key = cache_key(req)
            cached = ForecastCache(req.cache_dir, read_only=True).read("L3", key)
            result.update(recommended_short_term=route.model, forecast_route=route.scenario,
                          recommended_long_term=select_route(replace(profile, horizon=2)).model,
                          training_pairs=profile.donor_pairs if route.use_donors else profile.natural_pairs,
                          cached_ready=cached is not None, model_cache_sha256=key if cached else None,
                          forecast_warning_flags=list(route.warnings))
        return result

    from ..prediction_v3_4.model_cache import load_cached_forecast
    from ..prediction_v3_4.universal_selector import assess_project_maturity
    if forecast_version == "v3_5":
        from ..prediction_v3_5 import CFG as triad_config
        from ..prediction_v3_5.model_cache import load_cached_forecast as load_triad
        from ..prediction_v3_5.selector import HYBRID_F0, training_pool
        from ..prediction_v3_5.panel_builder import build_regional_asphalt_panel

        mounted = seed and not overlay
        directory = (Path(manager.projects_root) / ".v3_5_seed_cache" if mounted else manager.project_dir(project_id))
        cached = load_triad(directory, project_id=project_id, data_version=meta.data_version, origin=origin)
        if cached and cached.metadata.get("settings") != {k: triad_config[k] for k in ("seeds", "epochs")}:
            cached = None
        if mounted:
            result.update(asdict(assess_project_maturity(seed_snapshot=True)))
            result["years_available"] = sum(y <= origin for y in meta.years)
            ready = result["years_available"] >= 2
        else:
            assessment, scope, units = _forecast_assessment(manager.projects_root, project_id, meta.data_version, origin)
            result.update(asdict(assessment), eligible_origin_units=units)
            if cached and cached.metadata.get("scope") != scope:
                cached = None
            ready = cached is not None
            if not ready and units and assessment.training_pairs:
                with supplemental_tables.publish_lock():
                    source = manager.units(project_id, history=True)
                if "pci_standard_t" in source and any(k+"_t" in source for k in ("rqi", "rdi", "sri", "pbi", "pqi")):
                    panel = build_regional_asphalt_panel(source, origin)
                    ready = not panel.duplicated(["segment_id", "evaluation_year"]).any() and training_pool(panel, origin) is not None
        if ready:
            result["recommended_short_term"] = HYBRID_F0
        if cached:
            result.update(cached_ready=True, model_cache_sha256=cached.model_cache_sha256,
                          training_pairs=cached.metadata["summary"]["training_pairs"])
        return result
    if seed and not overlay:
        return result | asdict(assess_project_maturity(seed_snapshot=True)) | {"years_available": sum(y <= origin for y in meta.years)}

    assessment, scope, units = _forecast_assessment(manager.projects_root, project_id, meta.data_version, origin)
    result.update(asdict(assessment), eligible_origin_units=units)
    if not units:
        return result
    for transfer in (False, True):
        cached = load_cached_forecast(manager.project_dir(project_id), project_id=project_id,
                                      data_version=meta.data_version, origin=origin, allow_zero_shot_transfer=transfer)
        if (cached and cached.metadata.get("scope") == scope and not cached.metadata.get("transfer_pending")
                and (not cached.short_term.empty or assessment.training_pairs > 0)):
            result.update(cached_ready=True, fitted_parameters=cached.metadata.get("fitted_parameters", {}),
                          model_cache_sha256=cached.model_cache_sha256)
            break
    return result


def knowledge_profile(project_dir, meta, *, forecast_version="v3_4"):
    """Return project-wide evidence presence. A populated slot is not a claim of complete coverage."""
    from .document_pipeline import index_stats
    from .knowledge_index import _materials
    from .vision_summarizer import load_vision_summary
    from ..agent_v5.regional_materials import IMAGES

    project = supplemental_tables._local(Path(project_dir))
    manager = UnifiedProjectManager(project.parent)
    if project.absolute() != manager.project_dir(meta.project_id):
        raise ValueError("项目与资料目录不匹配。")
    seed = manager.seed_backed(meta.project_id)
    summary = {}
    with supplemental_tables.publish_lock():
        overlaid = manager.has_overlay(meta.project_id)
        if not seed or overlaid:
            if overlaid and meta.data_source == "read_only_mount":
                meta = manager.get_project(meta.project_id)
            summary = supplemental_tables.read_manifest(manager, meta)["summary"]
    counts = (meta.overrides.get("seed_counts") or _seed()[1]) if seed else {}
    conflicts = project_conflicts_summary(summary, seed_path=mounted_database() if seed else None)
    coverage = jtg5310_coverage(project, meta, {"summary": summary})
    readiness = {"inspection" if role == "inspection_append" else role: bool(value or counts.get(role))
                 for role, value in coverage.items()}
    stats = index_stats(project)
    material_count = vector_count = 0
    statuses = Counter()
    for item, _ in _materials(project, True):
        material_count += 1
        vector_count += int(stats.get(item["id"], {}).get("vector_indexed", False))
        if Path(item.get("filename") or "").suffix.lower() in IMAGES:
            result = load_vision_summary(project / "materials" / item["id"], item.get("sha256"))
            statuses[result.status if result else "not_requested"] += 1
    forecast = forecast_model_profile(manager, meta, forecast_version=forecast_version)
    from .planning_text import section_directory
    names = section_directory(meta.route_ids, manager.imported_names(meta)[0])
    return dict(project_id=meta.project_id, readiness=readiness, seed_backed=seed, has_overlay=overlaid,
                route_code_count=len({code for _, code, _ in names}), management_section_count=len(names),
                route_sections=[dict(route=rid, route_code=code, route_name=name) for rid, code, name in names],
                forecast_readiness={k: forecast[k] for k in ("data_maturity_tier", "years_available",
                    "recommended_short_term", "recommended_long_term", "cached_ready")},
                conflict_count=conflicts["total_count"], conflict_breakdown=conflicts,
                local_case_count=summary.get("local_case_count", 0), material_count=material_count,
                vector_indexed_count=vector_count, vision_summary_counts=dict(statuses))
