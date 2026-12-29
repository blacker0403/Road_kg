"""Keep virtual projects, mounted inputs, and writable project state separate."""
from datetime import date
from functools import lru_cache
import re

import duckdb
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from pavement_knowledge.core.hashing import digest, sha256
from pavement_knowledge.core.manifests import mainline_lock

from . import EMPTY, MOUNT, ROAD, ROOT, WORKSPACE, mounted_database
from .schemas import ProjectMetadata
from .project_management import apply_identity
from .project_parameters import effective_metadata, read_parameters
from .highway_grades import FIELDS as GRADE_FIELDS, apply_highway_grades, legacy_sources, restore_sources
from .config_v5 import local_db_path_v5


def _road_version():
    lock = mainline_lock(ROOT)
    releases = ("knowledge_v4_1", "prediction_v3_1", "prediction_v3_2", "decision_v3")
    inputs = [f"results/research/{name}/manifest.json" for name in releases]
    inputs += ["configs/decision_v3/decision_v3.yaml", "configs/decision_v3/treatment_lcca_catalog.yaml"]
    pins = lock["artifacts"] | lock["active"]
    for name in inputs:
        if sha256(ROOT / name) != pins[name]:
            raise ValueError(f"Mounted input differs from its seal: {name}")
    return digest("".join(pins[name] for name in inputs))


@lru_cache(maxsize=1)
def _road_index(database):
    with duckdb.connect(str(database), read_only=True) as db:
        # The workbench also loads these labels immediately after project discovery.
        db.execute("SELECT route_id, route_code, project_name FROM routes LIMIT 0")
        pairs = db.execute("SELECT segment_id, route_id FROM segment_master").fetchall()
        years = db.execute("SELECT DISTINCT evaluation_year FROM inspections ORDER BY 1").fetchall()
    return dict(pairs), [y for y, in years if y is not None]


def select_rows(frame, route_ids=None, segment_ids=None):
    if route_ids is not None:
        frame = frame[frame.route_id.isin(route_ids)]
    if segment_ids is not None:
        frame = frame[frame.segment_id.isin(segment_ids)]
    return frame


@lru_cache(maxsize=8)
def _imported_names(root, project_id, version, fields):
    """Use the same immutable project dictionary in chat and the workbench."""
    manager = WorkspaceManager(root)
    frame = manager.units(project_id, history=True, columns=["route_id", *fields])
    routes = ()
    if "route_name" in fields:
        names = frame[["route_id", "route_name"]].dropna().drop_duplicates()
        routes = tuple((r, r, n) for r, n in names.itertuples(index=False, name=None) if n)
    return routes, {c: tuple(sorted(v for v in frame[c].dropna().unique() if v)) for c in fields if c != "route_name"}


def json_value(value):
    """Arrow lists can contain arrays, structs and nulls at any depth."""
    if isinstance(value, (list, tuple, np.ndarray)):
        return [json_value(v) for v in value]
    if isinstance(value, dict):
        return {k: json_value(v) for k, v in value.items()}
    if pd.isna(value):
        return None
    if isinstance(value, date):
        return value.isoformat()
    return value.item() if isinstance(value, np.generic) else value


def records(frame):
    data = frame.astype(object).where(frame.notna(), None)
    for col in frame.columns[frame.dtypes.eq(object)]:
        data[col] = pd.Series([json_value(v) for v in data[col]], index=data.index, dtype=object)
    return data.to_dict("records")


class WorkspaceManager:
    def __init__(self, projects_root=None):
        self.projects_root = local_db_path_v5(projects_root or WORKSPACE["projects_root"])
        if self.projects_root.is_relative_to(ROOT) and not self.projects_root.is_relative_to(WORKSPACE["projects_root"]):
            raise ValueError("Repository projects must stay inside the Agent V5 projects directory")

    def project_dir(self, project_id):
        if not isinstance(project_id, str) or not re.fullmatch(r"[\w-][\w.-]{0,95}", project_id):
            raise ValueError("Invalid project_id")
        if project_id not in (EMPTY, ROAD) and project_id.casefold() in (EMPTY, ROAD):
            raise ValueError("Reserved project_id")
        path = self.projects_root / project_id
        if path.is_symlink() or path.resolve().parent != self.projects_root:
            raise ValueError("Project path escapes workspace")
        return path

    def available_default(self):
        """The optional read-only mount must not prevent discovery of local projects."""
        try:
            if not mounted_database().is_file() or not MOUNT["decision"].is_dir():
                return None
            for key, path in MOUNT.items():
                if key not in ("database", "decision"):
                    if not path.is_file():
                        return None
                    if path.suffix == ".parquet":
                        pq.read_schema(path)
            return self.get_project(ROAD)
        except (OSError, duckdb.Error, ValueError):
            return None

    def get_project(self, project_id):
        if project_id == EMPTY:
            return ProjectMetadata(project_id=EMPTY, data_source="empty", data_version="empty",
                                   completeness_tier="empty")
        if project_id == ROAD:
            index, years = _road_index(mounted_database())
            return ProjectMetadata(project_id=ROAD, data_source="read_only_mount",
                                   data_version=_road_version(),
                                   completeness_tier="no_fwd", route_ids=sorted(set(index.values())),
                                   years=years, unit_count=len(index))
        meta = self.imported_metadata(project_id)
        if meta.deleted_at:
            raise KeyError("项目已移至回收站，请先在「管理项目」中恢复。")
        return effective_metadata(self.project_dir(project_id), meta)

    def imported_metadata(self, project_id):
        """Read original import metadata plus the mutable name and bin status."""
        root = self.project_dir(project_id)
        if project_id.casefold() in (EMPTY, ROAD, "_staging"):
            raise ValueError("只能管理已导入的地区项目。")
        path = root / "metadata.json"
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Unknown project: {project_id}")
        meta = ProjectMetadata.model_validate_json(path.read_text())
        if meta.project_id != project_id or meta.data_source != "project_parquet":
            raise ValueError("Project binding mismatch")
        return apply_identity(root, meta)

    def units(self, project_id, *, history=False, columns=None, filters=None):
        if project_id in (EMPTY, ROAD):
            raise ValueError("Local parquet is only available for imported projects")
        root = self.project_dir(project_id)
        panel = root / "panel.parquet"
        path = panel if history and panel.exists() else root / "units.parquet"
        if path.is_symlink():
            raise ValueError("Project files must be local")
        derived = {"highway_grade", "grade_source"}
        grade_filter = filters is not None and any(key in str(filters) for key in derived)
        if columns is not None and not derived.intersection(columns) and not grade_filter:
            return pd.read_parquet(path, columns=columns, filters=filters)
        meta = self.imported_metadata(project_id)
        params = read_parameters(root, meta)
        fields = None
        if columns is not None and not grade_filter:
            available = set(pq.read_schema(path).names)
            fields = sorted((set(columns) - derived) | available.intersection(GRADE_FIELDS))
        frame = pd.read_parquet(path, columns=fields, filters=None if grade_filter else filters)
        frame = restore_sources(frame, legacy_sources(root, meta))
        resolved = apply_highway_grades(frame, params.highway_grades)
        if grade_filter:
            import pyarrow as pa
            resolved = pa.Table.from_pandas(resolved, preserve_index=False).filter(
                pq.filters_to_expression(filters)).to_pandas()
        return resolved if columns is None else resolved[list(columns)]

    def segment_routes(self, project_id):
        if project_id == ROAD:
            return _road_index(mounted_database())[0]
        if project_id == EMPTY:
            return {}
        frame = self.units(project_id, history=True, columns=["segment_id", "route_id"])
        return dict(zip(frame.segment_id, frame.route_id))

    def imported_names(self, meta):
        fields = tuple(k for k in ("route_name", "region_name", "direction_code") if k in meta.columns)
        return _imported_names(self.projects_root, meta.project_id, meta.data_version, fields) if fields else ((), {})

    def plans_dir(self, project_id):
        folder = self.project_dir(project_id) / "plans"
        if project_id == EMPTY or folder.is_symlink():
            raise ValueError("No writable plan directory")
        if project_id == ROAD:
            folder = folder / _road_version()
            if folder.is_symlink():
                raise ValueError("No writable plan directory")
        return folder
