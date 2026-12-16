"""Full-scope descriptive statistics and local sources for maintenance review."""
from datetime import date

import pandas as pd

from .portfolio_v2.distress import FIELDS, statistics
from .data_onboarding import GEOMETRY, RANK_FIELDS, field_presence, input_coverage
from .import_fields import LABELS, label
from .project_parameters import pricing_geometry
from .quality_targets import observed_rates
from .regional_materials import TOPICS, materials
from .workspace_manager import json_value, records, select_rows

SCORES = {"pci_standard_t": "PCI", "pqi_t": "PQI", "mqi_t": "MQI", "rqi_t": "RQI", "rdi_t": "RDI",
          "pbi_t": "PBI", "sri_t": "SRI", "pwi_t": "PWI", "pssi": "PSSI"}
# Retrieval terms locate passages for human review. They are not assertions
# about whether the factor is present, nor inputs to any engineering model.
PASSAGES = {
    "climate": ("冻融", "冻胀", "低温", "降水", "高温", "气候分区", "积水"),
    "traffic": ("重载", "重车", "轴载", "交通量", "车辙"),
    "maintenance": ("完工", "交工", "施工", "养护", "修补"),
    "inspection": ("裂缝", "坑槽", "车辙", "沉陷", "松散", "破碎"),
    "standard": ("适用范围", "适用于", "技术要求", "养护标准"),
    "planning": ("预算", "资金", "投资", "规划", "年度计划"),
}


def _review(manager, meta, frame, year, review_year):
    evidence = []
    for item in materials(manager, meta, passages=PASSAGES):
        if not item["active"] or max(item["source_year"] or 0, item["available_year"] or 0) > review_year:
            continue
        if year < max(meta.years) and item["available_year"] is None:
            continue
        block = frame
        if item["route_id"]:
            block = block[block.route_id.eq(item["route_id"])]
        if item.get("segment_id"):
            block = block[block.segment_id.eq(item["segment_id"])]
        if item["region"]:
            block = block[block.region_name.eq(item["region"])]
        if block.empty:
            continue
        title, field, code, advice = TOPICS[item["kind"]]
        hit = item["hits"][0]
        terms = [t for t in PASSAGES.get(item["kind"], ()) if t in hit["excerpt"]]
        if item["kind"] == "inspection" and "车辙" in terms:
            field, code, advice = "rdi_t", "RDI", "对照巡查记录与车辙深度，核对行车方向、轮迹带和检测时间。"
        elif item["kind"] == "climate" and set(terms) & {"降水", "积水"}:
            advice = "核对排水设施与低分单元的位置，复查雨后积水和路面松散记录。"
        score = block[field].dropna() if field in block else pd.Series(dtype=float)
        check = None
        if len(score):
            row = block.loc[score.idxmin()]
            check = {k: json_value(row.get(k)) for k in ("route_id", "direction_code", "lane_code", "start_m",
                                                        "end_m", "segment_id", "source_locator")}
            check["score"] = float(row[field])
        evidence.append(dict(id=item["id"], filename=item["filename"], sha256=item["sha256"],
                             topic=title, kind=item["kind"], route_id=item["route_id"], region=item["region"],
                             segment_id=item.get("segment_id"), terms=terms,
                             available_year=item["available_year"], source_year=item["source_year"],
                             scope_count=len(block), indicator=code, measured=len(score),
                             mean=float(score.mean()) if len(score) else None, review=advice,
                             check_unit=check, passage=hit))
    return evidence


def _readiness(frame, width):
    frame = pricing_geometry(frame, width)
    present = field_presence(frame)
    missing = {}
    for key in GEOMETRY:
        gap = ~present[key]
        if gap.any():
            examples = frame.loc[gap, "source_locator"].dropna().head(3).tolist() if "source_locator" in frame else []
            missing[key] = dict(label=label(key), count=int(gap.sum()), examples=examples)
    optional = {name: len(frame) - int(frame[key].count()) if key in frame else len(frame)
                for key, name in SCORES.items() if key != "pci_standard_t"}
    return dict(**input_coverage(frame, present=present), missing=missing, optional_missing=optional,
                network_estimate=int(present[[*RANK_FIELDS, "area_m2"]].all(axis=1).sum()),
                estimated_area_count=int(frame.area_estimated.sum()), default_width_m=width)


def assessment(manager, meta, *, route_id=None, segment_id=None, as_of_year=None, region=None, direction_code=None,
               source_detail=False, current_review=False, readiness=False, distress_key=None, offset=0, limit=5):
    """Count every in-scope observation. Do not extrapolate a facts preview."""
    if meta.data_source != "project_parquet":
        raise ValueError("请先选择已导入的地区项目。")
    if not meta.years:
        raise ValueError("当前项目没有有效的检测记录。")
    year = as_of_year or max(meta.years)
    if current_review and year != max(meta.years):
        raise ValueError("回看历史路况时只使用当年已有的资料。")
    review_year = max(year, date.today().year) if current_review else year
    fields = {"route_id", "segment_id", "source_sheet", "source_locator", "start_m", "end_m", "lane_code",
              "direction_code", "region_name", "pci_grade", "pqi_grade", "mqi_t", "segment_length_m", *SCORES}
    if not readiness:
        fields.update(FIELDS)
    if readiness:
        fields.update(GEOMETRY)
        fields.add("width_m")
    detail = source_detail and segment_id is not None
    columns = None if detail or not meta.columns else [k for k in meta.columns if k in fields]
    filters = [("as_of_year", "=", year)]
    if segment_id:
        filters.append(("segment_id", "=", segment_id))
    frame = manager.units(meta.project_id, history=year != max(meta.years), columns=columns, filters=filters)
    frame = select_rows(frame, [route_id] if route_id else None,
                        [segment_id] if segment_id else None)
    if region:
        if "region_name" not in frame:
            raise ValueError("当前项目没有政区名称列。")
        frame = frame[frame.region_name.eq(region)]
    if direction_code:
        if "direction_code" not in frame:
            raise ValueError("当前项目没有行车方向列。")
        frame = frame[frame.direction_code.eq(direction_code)]
    scope = dict(route_id=route_id, segment_id=segment_id, region=region, direction_code=direction_code)
    result = dict(as_of_year=year, scope=scope, unit_count=len(frame), route_count=frame.route_id.nunique(),
                  available_years=meta.years,
                  source_sheets=sorted(frame.source_sheet.dropna().unique()) if "source_sheet" in frame else [])
    if readiness:
        width = meta.parameters.width_m if meta.parameters and year == max(meta.years) else None
        return dict(**result, readiness=_readiness(frame, width))
    result["distresses"] = statistics(frame, key=distress_key, offset=offset, limit=limit)
    if distress_key:
        return result
    result.update(review_year=review_year, indicators={}, grades={}, directions=[], materials=[], lowest=[])
    if frame.empty:
        return result
    result["quality_rates"] = observed_rates(
        frame, mqi_same_unit=bool(meta.parameters and meta.parameters.planning.mqi_same_unit))
    if detail:
        row = frame.iloc[0]
        mapping = next((sheet.mapping for sheet in meta.sheets if sheet.sheet_name == row.get("source_sheet")), meta.mapping)
        result["source_fields"] = [
            dict(column=col, field=key, label=LABELS.get(key, key), value=json_value(row[key]))
            for col, target in mapping.items() for key, _, dated in [target.partition("@")]
            if key in row and (not dated or int(dated) == year)
        ]
    for field, code in SCORES.items():
        if field not in frame:
            continue
        valid = frame[field].dropna()
        result["indicators"][code] = dict(count=len(valid), missing=len(frame)-len(valid),
                                          mean=float(valid.mean()) if len(valid) else None,
                                          median=float(valid.median()) if len(valid) else None)
    for code in ("PCI", "PQI"):
        field = code.lower() + "_grade"
        if field not in frame:
            continue
        grades = frame[field]
        known = grades[grades.isin(["优", "良", "中", "次", "差"])]
        if len(known):
            count = int(known.isin(["次", "差"]).sum())
            good = int(known.isin(["优", "良"]).sum())
            result["grades"][code] = dict(graded=len(known), poor=count, poor_share=count/len(known),
                                          good=good, good_share=good/len(known),
                                          original_counts=known.value_counts().to_dict())
    if "direction_code" in frame:
        directions = frame.groupby("direction_code").pci_standard_t.agg(["size", "mean"]).reset_index()
        directions.columns = ["direction", "count", "pci_mean"]
        result["directions"] = records(directions)
    cols = ["segment_id", "route_id", "direction_code", "start_m", "end_m", "pci_standard_t", "source_locator"]
    result["lowest"] = records(frame.nsmallest(5, "pci_standard_t").reindex(columns=cols))
    result["materials"] = _review(manager, meta, frame, year, review_year)
    return result
