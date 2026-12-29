"""Local project assumptions. Source measurements and saved plan snapshots stay immutable."""
import json
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from pavement_knowledge.core.hashing import digest
from pavement_knowledge.decision_v3 import load_catalog

from .schemas import Contract, ProjectParameters, TreatmentRate
from . import highway_grades


class ParameterChange(Contract):
    expected_version: str
    parameters: ProjectParameters


def version(meta, parameters, revision=0):
    # Imported and previously saved parameters keep their original content hash.
    values = parameters.model_dump()
    if not values.get("highway_grades"):
        values.pop("highway_grades", None)
    fields = [meta.data_version, values]
    if revision:
        fields.append(revision)
    return digest(json.dumps(fields, sort_keys=True, allow_nan=False))


def validate_methods(parameters, overrides):
    from .quality_targets import thresholds
    known = (set(load_catalog()["treatments"]) | set(overrides.get("treatment_overrides", {}))
             | set(overrides.get("cost_overrides", {})))
    from .tools_knowledge import _engine
    from .portfolio_v2.knowledge import rule_groups
    scenarios = parameters.planning.scenarios.keys()
    if scenarios and not scenarios <= rule_groups(_engine()).keys():
        raise ValueError("只能为已有审核规则的工法补录规划参数。")
    if parameters.rates.keys() & scenarios:
        raise ValueError("同一工法请只保留一套项目报价。")
    if not parameters.planning.effects.keys() <= known - scenarios:
        raise ValueError("请在已计价工法下调整年限或效果，新增工法应在补录时一并填写。")
    if (not parameters.rates.keys() <= known or
            not (parameters.planning.method_limits.keys() | parameters.planning.impacts.keys()) <= known | scenarios):
        raise ValueError("项目单价包含当前目录没有的工法，请重新选择。")
    thresholds(parameters.planning)


def pricing_geometry(frame, width):
    """Raw area, then measured width, then explicitly labelled project-width estimates."""
    area = (pd.to_numeric(frame.area_m2, errors="coerce") if "area_m2" in frame
            else pd.Series(np.nan, index=frame.index, dtype=float))
    area = area.where(area.gt(0) & np.isfinite(area))
    source = pd.Series("待补", index=frame.index)
    source.loc[area.notna()] = "原表面积"
    if "area_from_width" in frame:
        source.loc[frame.area_from_width.eq(True) & area.notna()] = "实测宽度 × 桩号长度"
    elif "width_m" in frame:
        # Earlier imports stored the derived value without its method.
        source.loc[frame.width_m.notna() & area.notna()] = "原表面积或导入时按宽度换算"
    estimated = pd.Series(False, index=frame.index)
    if {"start_m", "end_m"} <= set(frame):
        length = frame.end_m - frame.start_m
        length = length.where(length.gt(0) & frame.start_m.ge(0) & np.isfinite(length))
        if "width_m" in frame:
            measured = frame.width_m
            computed = length * measured.where(measured.gt(0) & np.isfinite(measured))
            source.loc[area.isna() & computed.notna()] = "实测宽度 × 桩号长度"
            area = area.fillna(computed)
        if width is not None:
            estimated = area.isna() & length.notna()
            area = area.fillna(length * width)
    source.loc[estimated] = "项目宽度 × 桩号长度"
    return frame.assign(area_m2=area, area_estimated=estimated, area_source=source)


@lru_cache(maxsize=32)
def _coverage(root, data_version, width, grades, legacy):
    from .data_onboarding import GEOMETRY, input_coverage
    path = root / "units.parquet"
    if path.is_symlink():
        raise ValueError("项目数据必须在本地项目目录。")
    columns = set(pq.read_schema(path).names)
    fields = sorted(columns.intersection((*GEOMETRY, "width_m", "segment_id", *highway_grades.FIELDS)))
    raw = pd.read_parquet(path, columns=fields or None)
    raw = highway_grades.restore_sources(raw, legacy)
    effective = pricing_geometry(highway_grades.apply_highway_grades(raw, grades), width)
    missing = [k for k in ("area_m2", "highway_grade") if k not in effective or effective[k].isna().any()]
    return input_coverage(effective), int(effective.area_estimated.sum()), missing


def effective_metadata(root, meta):
    params, revision = _snapshot(root, meta)
    counts, estimated, gaps = _coverage(root, meta.data_version, params.width_m, tuple(params.highway_grades),
                                        highway_grades.legacy_sources(root, meta))
    missing = [k for k in meta.missing_fields if k not in ("area_m2", "highway_grade")] + gaps
    columns = (meta.columns if meta.overrides.get("seed_data_version")
               else list(dict.fromkeys([*meta.columns, "highway_grade", "grade_source"])))
    return meta.model_copy(update=dict(parameters=params, parameter_version=version(meta, params, revision),
                                       estimated_area_count=estimated, missing_fields=missing,
                                       columns=columns, input_coverage=counts.copy()))


def grade_candidates(manager, meta):
    """Return editable assumptions, including missing routes in pre-upgrade projects."""
    if meta.data_source != "project_parquet":
        return []
    if meta.overrides.get("seed_data_version"):
        # The native mount already supplies the route grades and owns its own projection.
        return [g.model_dump(exclude_none=True) for g in meta.parameters.highway_grades]
    fields = [field for field in highway_grades.FIELDS if field in meta.columns]
    frame = manager.units(meta.project_id, history=True, columns=fields)
    return highway_grades.candidates(frame, meta.parameters.highway_grades)


def catalogue(meta=None):
    """Provide editable values, excluding source documents and the rest of the research catalog."""
    if meta:
        from .decision_inputs import settings
        _, base = settings(meta.model_copy(update={"parameters": None}))
    else:
        base = load_catalog()
    return {tid: {"name": spec.get("name", tid), **{k: spec.get(k) for k in TreatmentRate.model_fields}}
            for tid, spec in base["treatments"].items()}


def read_parameters(root, meta):
    return _snapshot(root, meta)[0]


def _snapshot(root, meta):
    path = root / "parameters.json"
    if path.is_symlink():
        raise ValueError("项目参数文件必须位于本地项目目录。")
    if path.exists():
        values = json.loads(path.read_text())
        revision = values.pop("_revision", 0)
        if type(revision) is not int or revision < 0:
            raise ValueError("项目参数版本无效。")
        return ProjectParameters.model_validate(values), revision
    if meta.parameters is not None:
        return meta.parameters, 0
    # Compatibility for imports created before the parameter editor.
    return ProjectParameters(width_m=meta.overrides.get("width_m", 3.75)), 0


def save_parameters(manager, meta, change):
    if meta.data_source != "project_parquet":
        raise ValueError("仅可设置已导入的地区项目。")
    if change.expected_version != meta.parameter_version:
        raise ValueError("项目参数已变更，请刷新后重新核对。")
    params = change.parameters
    root = manager.project_dir(meta.project_id)
    current, revision = _snapshot(root, meta)
    if version(meta, current, revision) != change.expected_version:
        raise ValueError("项目参数已变更，请刷新后重新核对。")
    if "highway_grades" not in params.model_fields_set:
        params = params.model_copy(update={"highway_grades": current.highway_grades})
    else:
        # A grade-only update from the import/attachment forms must not reset
        # previously confirmed widths, unit prices, annual ceilings or policies.
        params = current.model_copy(update={k: getattr(params, k) for k in params.model_fields_set})
    validate_methods(params, meta.overrides)
    if params.highway_grades != current.highway_grades:
        if any(g.route_id not in meta.route_ids and g not in current.highway_grades for g in params.highway_grades):
            raise ValueError("公路技术等级包含未导入的路线，请核对路线编码。")
        additions = [g for g in params.highway_grades if g.grade_source == "route_inferred_l1"
                     and g not in current.highway_grades]
        if additions:
            fields = [k for k in ("route_id", *highway_grades.CONTEXT) if k in meta.columns]
            frame = manager.units(meta.project_id, history=True, columns=fields)
            inferred = highway_grades.inferred_routes(frame)
            if any(g.route_id not in inferred for g in additions):
                raise ValueError("缺少高速公路推定依据，请核实后再确认技术等级。")
    with TemporaryDirectory(dir=root) as tmp:
        pending = Path(tmp) / "parameters.json"
        # One atomic file, one human revision, even when defaults were explicitly retained.
        pending.write_text(json.dumps(params.model_dump() | {"_revision": revision+1},
                                      ensure_ascii=False, indent=2, allow_nan=False))
        pending.replace(root / "parameters.json")
    return manager.get_project(meta.project_id)
