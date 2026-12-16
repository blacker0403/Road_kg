"""Fill a single enclosed year in regional scenarios, independently of observed facts."""
from functools import lru_cache

import pandas as pd

from .import_fields import INDICATORS, label

KEYS = ["route_id", "segment_id", "as_of_year"]
ALIGN = ["direction_code", "lane_code", "start_m", "end_m", "pavement_type"]
LOCATION = [*ALIGN, "highway_grade", "region_name", "route_name", "segment_length_m", "structure_category"]
NUMERIC = INDICATORS | {"rut_depth_mm", "dr_pct", "iri_m_per_km"}
ORIGIN = "pci_standard_t"
AUDIT = [*KEYS, "field", "value", "missing_row", "source_locator", "source_column", "left_year", "left_value",
         "left_source", "left_column", "right_year", "right_value", "right_source", "right_column"]


def _aligned(left, right):
    return (left.eq(right).fillna(False) | (left.isna() & right.isna())).all(axis=1)


def interpolate(panel, *, mapping=None, sheets=()):
    """Both endpoints must be original values exactly two years apart. Never chain estimates.

    Each endpoint is joined on the full project segment identity. An absent observation
    can inherit stable grouping keys for this derived series only. No traffic, structure
    condition, location, cost, or evidence record is invented for a missing measurement.
    """
    frame = panel.reset_index(drop=True)
    columns = {s.sheet_name: {v: k for k, v in s.mapping.items()} for s in sheets}
    single = {v: k for k, v in (mapping or {}).items()}

    def original_column(sheet, field, year):
        names = columns.get(sheet, single)
        return names.get(f"{field}@{year}", names.get(field))

    fields = sorted(NUMERIC.intersection(frame))
    if ORIGIN not in fields or frame.empty or frame.as_of_year.max()-frame.as_of_year.min() < 2:
        return frame, pd.DataFrame(columns=AUDIT)
    values = frame[KEYS].copy()
    index = pd.MultiIndex.from_frame(values)
    values["as_of_year"] += 2
    match = index.get_indexer(pd.MultiIndex.from_frame(values))
    left = frame.loc[match >= 0].reset_index(drop=True)
    right = frame.iloc[match[match >= 0]].reset_index(drop=True)
    middle = left[KEYS].copy()
    middle["as_of_year"] += 1
    hits = index.get_indexer(pd.MultiIndex.from_frame(middle))
    exist = hits >= 0
    current = frame.reindex(hits).reset_index(drop=True)
    align = [k for k in ALIGN if k in frame]
    allowed = _aligned(left[align], right[align])
    # An explicitly conflicting midpoint cannot be repaired by arithmetic.
    for k in align:
        allowed &= current[k].isna() | current[k].eq(left[k]).fillna(False)
    stable = [k for k in LOCATION if k in frame]
    for k in stable:
        middle[k] = left[k].where(left[k].eq(right[k]))
    result, events = frame.copy(), []
    for k in fields:
        valid = allowed & current[k].isna() & left[k].notna() & right[k].notna()
        if "invalid_interpolation_fields" in current:
            valid &= ~current.invalid_interpolation_fields.fillna("").str.contains("|"+k+"|", regex=False)
        if k == ORIGIN:
            # A synthetic row is created only if it has a supported PCI.
            insert = valid.to_numpy(bool) & ~exist
        if not valid.any():
            continue
        data = (left[k] + right[k]) / 2
        middle[k] = data.where(valid)
        cells = valid.to_numpy(bool) & exist
        result.loc[hits[cells], k] = data[cells].to_numpy()
        audit = middle.loc[valid, KEYS].copy()
        audit["field"] = k
        audit["value"] = data[valid]
        audit["missing_row"] = ~exist[valid.to_numpy(bool)]
        for prefix, end in (("source", current), ("left", left), ("right", right)):
            if prefix != "source":
                audit[prefix+"_year"] = end.loc[valid, "as_of_year"]
                audit[prefix+"_value"] = end.loc[valid, k]
            location = "source_locator" if prefix == "source" else prefix+"_source"
            audit[location] = end.loc[valid, "source_locator"] if "source_locator" in end else None
            audit[prefix+"_column"] = None
            if columns or single:
                names = end.loc[valid, "source_sheet"] if "source_sheet" in end else [None]*len(audit)
                audit[prefix+"_column"] = [original_column(s, k, int(y)) if pd.notna(y) else None
                                           for s, y in zip(names, end.loc[valid, "as_of_year"])]
        events.append(audit)
    if not events:
        return frame, pd.DataFrame(columns=AUDIT)
    audit = pd.concat(events, ignore_index=True)
    if insert.any():
        additions = middle.loc[insert].copy()
        additions.index = pd.RangeIndex(len(result), len(result)+len(additions))
        # Reindexing keeps unmeasured columns missing, even if both endpoint rows agree.
        result = result.reindex(range(len(result)+len(additions)))
        for name in additions:
            result.loc[additions.index, name] = additions[name]
    result["interpolated_pci"] = False
    pci = audit.loc[audit.field.eq(ORIGIN)]
    if not pci.empty:
        result.loc[pd.MultiIndex.from_frame(result[KEYS]).isin(pd.MultiIndex.from_frame(pci[KEYS])),
                   "interpolated_pci"] = True
    return result, audit


def summary(audit):
    return dict(method="linear_single_gap_v1", fields={k: int(n) for k, n in audit.field.value_counts().items()},
                cells=len(audit), missing_rows=int(audit.loc[audit.missing_row.eq(True), KEYS].drop_duplicates().shape[0]),
                years=sorted(map(int, audit.as_of_year.unique())))


@lru_cache(maxsize=2)
def _audit(root, project_id, version):
    from .workspace_manager import WorkspaceManager
    manager = WorkspaceManager(root)
    meta = manager.get_project(project_id)
    if meta.data_version != version or meta.data_source != "project_parquet":
        raise ValueError("请重新选择当前地区项目。")
    path = manager.project_dir(project_id) / "interpolations.parquet"
    if path.is_symlink():
        raise ValueError("插值记录应位于本项目目录。")
    if path.is_file():
        return pd.read_parquet(path)
    if meta.history_coverage.get("interpolation", {}).get("cells") == 0 or max(meta.years) - min(meta.years) < 2:
        return pd.DataFrame(columns=AUDIT)
    # Existing projects are never rewritten. Derive the same history on a read-only snapshot.
    fields = [*KEYS, *ALIGN, *NUMERIC, "source_locator", "source_sheet", "invalid_interpolation_fields"]
    frame = manager.units(project_id, history=True, columns=[k for k in fields if k in meta.columns])
    return interpolate(frame, mapping=meta.mapping, sheets=meta.sheets)[1]


def scope(manager, meta, *, through=None, route_id=None, segment_id=None):
    audit = _audit(manager.projects_root, meta.project_id, meta.data_version)
    if through is not None:
        audit = audit[audit.right_year.le(through)]
    if route_id:
        audit = audit[audit.route_id.eq(route_id)]
    if segment_id:
        audit = audit[audit.segment_id.eq(segment_id)]
    return audit


def report(manager, meta, **filters):
    from .workspace_manager import records
    audit = scope(manager, meta, **filters)
    return dict(**summary(audit), examples=records(audit.head(30)), labels={k: label(k) for k in audit.field.unique()},
                knowledge_kind="linear_interpolation", source_sha256=meta.source_sha256,
                note="仅补同一单元、同口径指标中间缺失的一年。取前后实测值的平均数，后一年度可用后才参与趋势情景，不计入实测路率。")


def export(manager, meta, **filters):
    import csv
    import io
    from .library_store import csv_cell
    frame = scope(manager, meta, **filters)
    data = frame.assign(field=frame.field.map(label), missing_row=frame.missing_row.map({True: "整年缺行", False: "指标空缺"}))
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["路线编码", "单元编号", "补值年份", "指标", "线性插值", "原缺失类型", "原空值位置", "原空值列",
                     "前一年", "前一年实测", "前一年位置", "前一年列", "后一年", "后一年实测", "后一年位置", "后一年列"])
    for row in data[AUDIT].itertuples(index=False, name=None):
        writer.writerow([csv_cell(v) if pd.notna(v) else None for v in row])
    return output.getvalue().encode("utf-8-sig")
