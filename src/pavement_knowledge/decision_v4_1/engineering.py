"""Local evidence, lengths and cash-flow reconciliation for a rolling plan."""
from collections import defaultdict
import json
from math import fsum, isfinite


def route_identity(route_id, name=None, code=None):
    """Keep the technical ID for joins and a separate source-derived display name."""
    key = str(route_id)
    code = str(code or key.split("_", 1)[0])
    name = str(name or key).strip()
    for suffix in ("_" + code, " " + code):
        if name.endswith(suffix):
            name = name[:-len(suffix)].strip()
    return code, name or key


def _union_m(intervals):
    end = None
    length = 0.
    for a, b in sorted(intervals):
        if b > a:
            length += max(0., b - max(a, end if end is not None else a))
            end = max(b, end) if end is not None else b
    return length


def mark_overlapping_intervals(units):
    """Resolve the physical adjacency graph before filtering by eligibility, year or treatment."""
    lanes = defaultdict(list)
    for u in units:
        if u.direction and u.lane:
            lanes[u.management_unit, u.route_id, u.route_name, u.direction, u.lane].append(u)
    for lane in lanes.values():
        frontier = None
        for u in sorted(lane, key=lambda item: (item.start_m, item.end_m, item.segment_id)):
            if frontier is not None and u.start_m < frontier.end_m - 1e-7:
                u.interval_conflict = frontier.interval_conflict = True
            if frontier is None or u.end_m > frontier.end_m:
                frontier = u


def network_scope(units):
    """Observed station union per route, independent of lane multiplicity and user filters."""
    by_code, sections = defaultdict(list), defaultdict(list)
    for u in units:
        code, name = route_identity(u.route_id, u.route_name, u.route_code)
        by_code[code].append((u.start_m, u.end_m))
        sections[code, name, u.route_id, u.management_unit].append(u)
    mapping = []
    for (code, name, key, section), items in sorted(sections.items()):
        mapping.append(dict(route_code=code, route_name=name, route=key, section=section,
                            unit_count=len(items), lane_km=round(fsum(u.length_m for u in items)/1000, 6),
                            managed_km=round(_union_m((u.start_m, u.end_m) for u in items)/1000, 6)))
    return dict(project_managed_km=round(fsum(map(_union_m, by_code.values()))/1000, 6),
                project_lane_km=round(fsum(u.length_m for u in units)/1000, 6),
                route_code_count=len(by_code), management_section_count=len(mapping), route_mapping=mapping,
                managed_length_basis="按项目基年实测路线编码合并桩号区间，方向与车道去重。缺测空档未计入，非登记里程。")


_DISTRESS = {"alligator_crack": "龟裂", "block_crack": "块裂", "transverse_crack": "横向裂缝",
             "longitudinal_crack": "纵向裂缝", "raveling": "松散", "pothole": "坑槽",
             "block_patch": "块状修补痕迹", "strip_patch": "条状修补痕迹", "rutting": "车辙"}


def distress_summary(diagnosis):
    if not diagnosis:
        return None
    if isinstance(diagnosis, str):
        try:
            diagnosis = json.loads(diagnosis)
        except (ValueError, TypeError):
            return None
    if not isinstance(diagnosis, dict):
        return None
    parts = []
    for key, item in diagnosis.items():
        if not isinstance(item, dict):
            continue
        labels = [f"{v:g}{label}" for k, label in (("area_m2", "㎡"), ("length_m", "m"))
                  if isinstance(v := item.get(k), (float, int)) and isfinite(v) and v > 0]
        if labels or item.get("count"):
            parts.append(_DISTRESS.get(key, "其他病害") + " ".join(labels))
    return "、".join(parts) or ("已记录零值" if any(isinstance(v, dict) and v.get("measured_zero_count")
                                                   for v in diagnosis.values()) else None)


def rate_pair(items):
    """Compute both published bands on the same observed metres before rounding."""
    values = [(max(u.length_m, 0.), v) for u, v in items if v is not None and isfinite(v)]
    total = fsum(length for length, _ in values)
    result = {}
    for label, threshold in (("excellent", 90), ("good", 80)):
        length = fsum(d for d, score in values if score >= threshold)
        result[label + "_m"] = round(length, 3)
        result[label + "_rate_pct"] = round(100*length/total, 4) if total else None
    return result


def attach_evidence(rows, units, cfg, req, runs_by_year):
    rate = float(cfg["discount_rate"])
    fees = cfg["ancillary_per_m2"] if req.include_ancillary_cost else {}
    identifiers = {}
    for year, runs in runs_by_year.items():
        def order(run):
            u = units[run[1][0]]
            return u.route_id, u.direction, u.lane, u.start_m, u.segment_id, run[0]
        for n, (_, members, _) in enumerate(sorted(runs, key=order), 1):
            for pos, index in enumerate(members):
                identifiers[index] = (f"{year}-{n:04d}", pos == 0)
    for i, (row, u) in enumerate(zip(rows, units, strict=True)):
        code, name = route_identity(u.route_id, u.route_name, u.route_code)
        year = row["scheduled_year"]
        method = cfg["treatments"].get(row["scheduled_method_id"])
        section_id, is_first = identifiers.get(i, (None, False))
        offset = year - req.as_of_year if year else 0
        cost = row["total_spend_yuan"]
        setup = float(method["setup_yuan"]) if is_first and req.include_setup_cost else 0.
        price = float(method["price_" + req.cost_basis]) if method else None
        marking = float(fees.get("marking", 0)) if year else 0.
        cleaning = float(fees.get("cleaning", 0)) if year else 0.
        if method:
            expected = round(round(row["area_m2"] * (price + marking + cleaning), 2) + setup, 2)
            if abs(cost - expected) > .011 or not section_id:
                raise ValueError("连续施工段费用与求解结果不一致，请核对单价及进场费。")
        area = row["area_m2"]
        note = None
        if method and method["category"] == "preventive":
            if u.base_intact is False or u.structural_strength_adequate is False:
                note = "基层或结构条件不满足预防工法，转修复性复核"
            elif u.structure_thickness_conflict or (not u.l2_verified and (
                    u.base_intact is not True or u.structural_strength_adequate is not True
                    or u.surface_thickness_cm is None or u.base_thickness_cm is None)):
                note = "网级初筛预排，需先核验基层与结构完好性、面层和基层厚度"
        if not note and year and not row["l2_verified"]:
            note = "项目级复核，核对病害、结构和工法适用条件"
        if u.interval_conflict:
            note = "同车道桩号重叠，需核对方向和原表" + ("。" + note if note else "")
        if note:
            row["l2_verified"] = False
        priority = "优先" if row["safety_review_required"] or u.structure_thickness_conflict or (
            method and (method["category"] == "rehabilitation" or u.requires_pretreatment)) else "常规" if note else None
        row.update(route_code=code, route_name=name, construction_section_id=section_id,
                   interval_conflict=u.interval_conflict,
                   source_record_id=u.source_record_id, source_locator=u.source_locator,
                   structure_source_locator=u.structure_source_locator, distress_source_locator=u.distress_source_locator,
                   special_kind=u.special_kind, surface_thickness_cm=u.surface_thickness_cm,
                   base_thickness_cm=u.base_thickness_cm, structure_thickness_conflict=u.structure_thickness_conflict,
                   structure_status=("厚度冲突待核" if u.structure_thickness_conflict else
                                     "厚度资料待补" if None in (u.surface_thickness_cm, u.base_thickness_cm)
                                     else "厚度有记录，完好性另核"),
                   distress_summary=u.distress_summary, requires_pretreatment=u.requires_pretreatment,
                   base_intact=u.base_intact, structural_strength_adequate=u.structural_strength_adequate,
                   rut_depth_mm=u.rut_depth_mm, verification_note=note, verification_priority=priority,
                   area_source=u.area_source or ("项目宽度 × 桩号长度" if row["area_estimated"] else "原表面积"),
                   width_m=round(area/u.length_m, 6) if u.length_m > 0 else None,
                   base_price_yuan_m2=price, marking_yuan_m2=marking, cleaning_yuan_m2=cleaning,
                   ancillary_yuan_m2=marking + cleaning, pretreatment_yuan_m2=None,
                   pretreatment_note="需预处理，待核量计价" if u.requires_pretreatment else "未另计，待核",
                   mobilizations=int(is_first), setup_yuan=setup, variable_cost_yuan=round(cost-setup, 2),
                   nominal_yuan=cost, present_value_yuan=round(cost/(1+rate)**offset, 2), discount_rate=rate,
                   implementation_pqi=row["yearly"][offset-1]["post_pqi"] if year else None)


def financial_summary(yearly, rows, cfg):
    rate = float(cfg["discount_rate"])
    for t, panel in enumerate(yearly, 1):
        funded = [r for r in rows if r["scheduled_year"] == panel["year"]]
        discounted = round(panel["spend_yuan"]/(1+rate)**t, 2)
        panel.update(present_value_yuan=discounted, discount_rate=rate, nominal_yuan=panel["spend_yuan"],
                     setup_yuan=round(fsum(r["setup_yuan"] for r in funded), 2),
                     area_m2=round(fsum(r["area_m2"] for r in funded), 2))
        # Allocate any sub-cent rounding remainder to keep exported cash flows additive.
        if funded:
            residual = round(discounted - fsum(r["present_value_yuan"] for r in funded), 2)
            if residual:
                target = max(funded, key=lambda r: r["nominal_yuan"])
                target["present_value_yuan"] = round(target["present_value_yuan"] + residual, 2)
    return dict(discount_rate=rate, discount_convention="以基年末为现值时点，各规划年末支出，逐年折现到分",
                present_value_yuan=round(fsum(x["present_value_yuan"] for x in yearly), 2),
                nominal_yuan=round(fsum(x["spend_yuan"] for x in yearly), 2),
                setup_yuan=round(fsum(x["setup_yuan"] for x in yearly), 2),
                verification_required_units=sum(bool(r["scheduled_year"] and r["verification_note"]) for r in rows))
