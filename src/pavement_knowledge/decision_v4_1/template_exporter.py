"""Universal decision-template formatter and live-formula Excel (.xlsx) / CSV exporter."""
import csv
from collections import defaultdict
from io import BytesIO, StringIO
from math import isfinite

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import load_config, validate_horizon
from .engineering import route_identity
from .admin_summary import (
    GRADE_ORDER,
    build_admin_summary,
    classify_admin_road_class,
    normalize_grade_label,
)
from .rolling_unified_planner import (
    RollingPlanResult,
    format_stake,
    normalize_grade_code,
    normalize_pavement_type,
    pqi_grade_label,
    safety_status_for_row,
)
from .review_inventory import COUNT_KEYS, export_inventory, review_fields

# Color palette matching the engineering decision template visual hierarchy.
_FILL_BASE = PatternFill("solid", fgColor="DCE6F1")
_YEAR_FILLS = [
    PatternFill("solid", fgColor="FFF2CC"),  # Year 1
    PatternFill("solid", fgColor="E2EFDA"),  # Year 2
    PatternFill("solid", fgColor="FCE4D6"),  # Year 3
    PatternFill("solid", fgColor="F8CBAD"),  # Year 4
    PatternFill("solid", fgColor="D9E1F2"),  # Year 5
]
_FILL_POST = PatternFill("solid", fgColor="EDEDED")
_FILL_ADMIN = PatternFill("solid", fgColor="D9EAD3")
_FILL_TOTAL = PatternFill("solid", fgColor="FFF2CC")
_THIN = Side(style="thin", color="BFBFBF")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_HEADER_FONT = Font(name="Microsoft YaHei", size=10, bold=True)
_BODY_FONT = Font(name="Microsoft YaHei", size=10)
_BOLD_FONT = Font(name="Microsoft YaHei", size=10, bold=True)


def _safe_text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "、".join(str(x) for x in value)
    if isinstance(value, str):
        # Neutralize spreadsheet formula injection in untrusted text cells.
        if value.lstrip(" ").startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value
    return value


def _safe_num(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and isfinite(value):
        return float(value)
    return None


def _first_num(*values):
    return next((n for v in values if (n := _safe_num(v)) is not None), None)


def _allocation_rows(rows):
    """Use v4 section allocations exactly once. Preserve the parent ID for counting."""
    for idx, section in enumerate(rows, 1):
        key = section.get("section_id") or section.get("section_index") or section.get("construction_section") or idx
        allocations = section.get("unit_allocations")
        if not allocations:
            yield key, section
            continue
        parent_cost = _first_num(section.get("allocated_yuan"), section.get("total_cost_yuan"))
        actual = sum(a["allocated_yuan"] for a in allocations)
        if parent_cost is not None and abs(actual-parent_cost) > .005:
            raise ValueError("施工段金额与单元分摊不一致。")
        scope = {k: v for k, v in section.items() if k not in {
            "length_m", "area_m2", "total_cost_yuan", "allocated_yuan", "station_range", "unit_allocations",
        }}
        for allocation in allocations:
            yield key, scope | allocation


def _path_value(row, key, t):
    series = row.get(key)
    return _safe_num(series[t]) if isinstance(series, (list, tuple)) and t < len(series) else None


def _checked_years(library):
    h = validate_horizon(library["horizon_years"])
    expected = [library["as_of_year"] + t for t in range(1, h+1)]
    if (list(library["years"]) != expected
            or [p["year"] for p in library["yearly_panel"]] != expected
            or any([y["year"] for y in r["yearly"]] != expected for r in library["unit_schedule"])):
        raise ValueError("规划期、年度看板和单元明细的年份不一致。")
    return expected


def _assessment_metrics(rows, status, metric="PQI"):
    """Check each upstream assessment before forming descriptive network averages."""
    weights = [max(0., _safe_num(r.get("evaluated_m")) or 0.) for r in rows]
    lengths = [max(w, _first_num(r.get("total_m"), w)) for r, w in zip(rows, weights)]
    measured, total = sum(weights), sum(lengths)
    checks = []
    deficit_m = target_m = 0.

    def aggregate(key, goal_key):
        nonlocal deficit_m, target_m
        score = support = goal_sum = goal_support = lower = upper = 0.
        for row, w, length in zip(rows, weights, lengths):
            value = _safe_num(row.get(key))
            goal = _safe_num(row.get(goal_key))
            if key == "percent" and w and (passed := _safe_num(row.get("passed_m"))) is not None:
                value = 100 * passed / w
            known = w if value is not None else 0.
            points = (value or 0.) * known
            lo, hi = points, points + 100 * (length - known)
            lower += lo
            upper += hi
            score += points
            support += known
            if goal is None or not length:
                continue
            goal_sum += goal * w
            goal_support += w
            checks.append("pass" if lo / length + 1e-9 >= goal else
                          "fail" if hi / length + 1e-9 < goal else "undetermined")
            if key == "percent" and known:
                deficit_m += max(0., (goal * known - points) / 100)
                target_m += known
        return (round(score / support, 2) if support else None,
                round(lower / total, 2) if total else None,
                round(upper / total, 2) if total else None,
                round(goal_sum / goal_support, 2) if goal_support else None,
                score / support if support else None)

    rate, rate_lo, rate_hi, target, _ = aggregate("percent", "target_percent")
    mean, mean_lo, mean_hi, target_mean, mean_exact = aggregate("mean", "target_mean")
    if checks:
        status = "fail" if "fail" in checks else "undetermined" if "undetermined" in checks else "pass"
    return dict(
        metric=metric, rate_label="原方案分组考核", total_m=total if rows else None,
        evaluated_m=measured if rows else None, unknown_m=total-measured if rows else None,
        coverage_pct=round(100*measured/total, 2) if total else None,
        rate_pct=rate, rate_lo_pct=rate_lo, rate_hi_pct=rate_hi, target_rate_pct=target,
        mean_lo=mean_lo, mean_hi=mean_hi, kpi_status=status or "undetermined",
        mean_pqi_exact=mean_exact if metric == "PQI" else None,
        mean_pqi=mean if metric == "PQI" else None, target_mean_pqi=target_mean if metric == "PQI" else None,
        mean_mqi=mean if metric == "MQI" else None, target_mean_mqi=target_mean if metric == "MQI" else None,
        mean_pci=mean if metric == "PCI" else None, target_mean_pci=target_mean if metric == "PCI" else None,
        shortfall_pp=round(100 * deficit_m / target_m, 9) if target_m else None,
        shortfall_km=round(deficit_m / 1000, 9) if target_m else None,
    )


def _verification_gaps(row):
    gaps = []
    for key in ("l2_missing", "review", "pending"):
        value = row.get(key)
        if not value:
            continue
        if isinstance(value, bool):
            gaps.append("待核")
        elif isinstance(value, (list, tuple)):
            gaps.extend(str(v) for v in value if v)
        else:
            gaps.append(str(value))
    if row.get("L2") == "verify_pricing":
        gaps.append("计价待核")
    return list(dict.fromkeys(gaps))


def _verification_text(item):
    gaps = _verification_gaps(item)
    status = item.get("safety_status") or safety_status_for_row(item)
    label = "无" if item.get("l2_verified") and not item.get("excluded_reason") else "待核"
    text = "；".join(gaps) if gaps else label
    # Preserve the independently escaped value of an untrusted cell. In that
    # case the visible review status travels with the demand label instead.
    return text if _safe_text(text) != text else f"{status}；{text}"


def _demand_text(item, entry):
    demand = entry.get("demand_class")
    if item.get("l2_missing") and _safe_text(_verification_text(item)) != _verification_text(item):
        return f"{demand}（{item.get('safety_status') or safety_status_for_row(item)}）"
    return demand


def _method_category(method_id: str | None, method_name: str | None, cfg: dict) -> str | None:
    if method_id and method_id in cfg["treatments"]:
        return cfg["treatments"][method_id]["category"]
    name = str(method_name or "")
    if any(k in name for k in ("挖补", "铣刨重铺", "大修", "中修", "结构性修复", "补强")):
        return "rehabilitation"
    if name and "无需" not in name:
        return "preventive"
    return None


def build_template_library(
    *,
    result: RollingPlanResult | None = None,
    rows: list[dict] | None = None,
    metrics: dict | None = None,
    as_of_year: int | None = None,
    horizon_years: int | None = None,
    cfg: dict | None = None,
) -> dict:
    """Convert a 1–30 year decision output into the unified template library format."""
    cfg = cfg or load_config()
    if result is not None:
        validate_horizon(result.horizon_years)
        # Old snapshots may have cached "normal" before a later annual gap
        # was attached. Reconcile the display without mutating the artifact.
        schedule = [r if r.get("safety_status") == safety_status_for_row(r) else r | review_fields(r)
                    for r in result.unit_schedule]
        metadata = export_inventory(schedule, dict(result.metadata), complete=True)
        return {
            "template_version": "decision_template_v1",
            "as_of_year": result.as_of_year,
            "horizon_years": result.horizon_years,
            "years": list(result.years),
            "mode": result.mode,
            "decay_model": result.decay_model,
            "solver_status": result.solver_status,
            "mip_gap": result.mip_gap,
            "total_budget_yuan": result.total_budget_yuan,
            "total_spend_yuan": result.total_spend_yuan,
            "total_treated_km": result.total_treated_km,
            "scheduled_sections": result.scheduled_sections,
            "yearly_panel": result.yearly_panel,
            "group_assessments": result.group_assessments,
            "admin_summary": result.admin_summary,
            "unit_schedule": schedule,
            "metadata": metadata,
        }

    # Generic adapter for v3, v4, regional_library, or L1 fallback outputs.
    metrics = dict(metrics or {})
    rows = list(rows or [])
    origin = int(as_of_year or metrics.get("as_of_year") or metrics.get("origin") or 2025)
    source_years = metrics.get("yearly_panel") or metrics.get("years") or []
    h = validate_horizon(next(v for v in (horizon_years, metrics.get("horizon_years"),
                                         metrics.get("library_years"), len(source_years) or 1) if v is not None))
    years = [origin + k for k in range(1, h + 1)]

    unit_schedule: list[dict] = []
    sections = defaultdict(set)
    assessments = metrics.get("yearly_assessments") or metrics.get("assessments") or []
    metric = str(metrics.get("metric") or next((a["metric"] for a in assessments if a.get("metric")), "PCI")).upper()
    if metric not in ("PQI", "MQI", "PCI"):
        metric = "PCI"
    for idx, (section_key, r) in enumerate(_allocation_rows(rows), 1):
        route_id = str(r.get("route_id") or r.get("route") or "未命名路线")
        direction = str(r.get("direction") or r.get("direction_code") or "上行")
        lane = str(r.get("lane") or r.get("lane_code") or "—")
        grade_raw = r.get("highway_grade_code") or r.get("highway_grade") or (
            "expressway" if metrics.get("decision_version") in ("v3", "v4") else None)
        grade_code = normalize_grade_code(grade_raw)
        grade_label = normalize_grade_label(grade_code) if grade_raw else "等级待核"
        start_m = _safe_num(r.get("start_m")) or 0.0
        end_m = _safe_num(r.get("end_m"))
        length_m = _first_num(r.get("length_m"), r.get("segment_length_m"))
        if length_m is None and end_m is not None and end_m > start_m:
            length_m = end_m - start_m
        length_m = float(length_m or 0.0)
        if end_m is None:
            end_m = start_m + length_m

        sched_year = r.get("year", r.get("scheduled_year"))
        status_txt = str(r.get("status") or "")
        cost_yuan = _first_num(r.get("total_cost_yuan"), r.get("allocated_yuan"), r.get("estimate_yuan"), 0)
        method_id = r.get("primary_treatment_id") or r.get("method_id") or r.get("treatment_id")
        is_scheduled = (
            status_txt in ("", "拟安排", "scheduled")
            and bool(method_id or r.get("treatment_name") or r.get("method"))
            and cost_yuan > 0
        )
        method_name = r.get("treatment_name") or r.get("method") or (
            cfg["treatments"][method_id]["name"] if method_id in cfg["treatments"] else method_id
        )
        if is_scheduled:
            if sched_year is None:
                sched_year = years[0]  # Undated annual v3 section ledgers.
            elif isinstance(sched_year, str) and sched_year.strip().isdigit():
                sched_year = int(sched_year)
            if sched_year not in years:
                raise ValueError("拟安排的施工年份超出规划期。")
            sections[sched_year].add(section_key)
        cat = _method_category(method_id, method_name, cfg) if is_scheduled else None
        base_pci = _first_num(r.get("baseline_pci"), r.get("pci_standard_t"), r.get("pci_t"), r.get("pci"))
        before_score = _safe_num(r.get("before"))
        after_score = _safe_num(r.get("after"))
        demand_cat = str(r.get("category") or ("结构性修复" if cat == "rehabilitation" else
                         "预防性养护" if is_scheduled else "养护需求待核"))
        demand_year = _first_num(r.get("demand_year"), sched_year)
        if demand_year is None and (r.get("category") or status_txt == "储备"):
            demand_year = years[0]

        yearly = []
        tot_m = 0.0
        tot_yuan = 0.0
        prev_m = rehab_m = prev_yuan = rehab_yuan = 0.0
        original_years = {p.get("year"): p for p in r.get("yearly") or [] if isinstance(p, dict)}
        for t, y in enumerate(years):
            active_now = is_scheduled and int(sched_year) == y
            t_m = length_m if active_now else 0.0
            c_y = cost_yuan if active_now else 0.0
            if active_now:
                tot_m += t_m
                tot_yuan += c_y
                if cat == "rehabilitation":
                    rehab_m += t_m
                    rehab_yuan += c_y
                else:
                    prev_m += t_m
                    prev_yuan += c_y
            before = before_score if active_now and metric == "PCI" else None
            after = after_score if active_now else None
            initial_pci = _first_num(before, _path_value(r, "pci_path", t), base_pci)
            post_pci = _first_num(_path_value(r, "pci_plan_path", t), after if metric == "PCI" else None,
                                  initial_pci)
            post_score = _first_num(_path_value(r, "plan_path", t), after)
            unfunded = (demand_year is not None and demand_year <= y and demand_cat != "无需养护"
                        and (not is_scheduled or y < sched_year))
            yearly.append({
                "year": y,
                "natural_pci": _first_num(_path_value(r, "pci_path", t),
                                          _path_value(r, "baseline_path", t) if metric == "PCI" else None),
                "natural_pqi": _first_num(_path_value(r, "pqi_path", t),
                                          _path_value(r, "baseline_path", t) if metric == "PQI" else None),
                "natural_sri": _first_num(original_years.get(y, {}).get("natural_sri"), _path_value(r, "sri_path", t)),
                "natural_pwi": _first_num(original_years.get(y, {}).get("natural_pwi"), _path_value(r, "pwi_path", t)),
                "initial_pci": round(initial_pci, 2) if initial_pci is not None else None,
                "demand_class": demand_cat if active_now or unfunded else "无需养护",
                "method_id": method_id if active_now else None,
                "action_name": str(method_name) if active_now else "未获资金安排" if unfunded else "无需养护",
                "action_category": cat if active_now else None,
                "treated_length_m": round(t_m, 2),
                "spend_yuan": round(c_y, 2),
                "post_pci": round(post_pci, 2) if post_pci is not None else None,
                "post_pqi": post_score if metric == "PQI" else None,
                "post_mqi": post_score if metric == "MQI" else None,
                "post_components": None,
                "natural_pqi_bounds": original_years.get(y, {}).get("natural_pqi_bounds"),
                "post_pqi_bounds": original_years.get(y, {}).get("post_pqi_bounds"),
            })

        raw_l2 = _verification_gaps(r)
        pave_raw = str(r.get("pavement_type") or r.get("raw_pavement_label") or "unknown")
        review = review_fields(r | dict(l2_missing=raw_l2, highway_grade_code=grade_code,
                                        pavement_type=normalize_pavement_type(pave_raw),
                                        yearly=[*(r.get("yearly") or ()), *yearly]))
        code, display = route_identity(route_id, r.get("route_name"), r.get("route_code"))
        unit_schedule.append({
            **{k: r.get(k) for k in (
                "skid_review_limit", "interval_conflict", "source_record_id", "source_locator", "structure_source_locator",
                "distress_source_locator", "special_kind", "surface_thickness_cm", "base_thickness_cm",
                "structure_thickness_conflict", "structure_status", "distress_summary", "requires_pretreatment",
                "base_intact", "structural_strength_adequate", "rut_depth_mm", "verification_note",
                "verification_priority", "area_source", "width_m", "base_price_yuan_m2", "marking_yuan_m2",
                "cleaning_yuan_m2", "ancillary_yuan_m2", "pretreatment_yuan_m2", "pretreatment_note",
                "mobilizations", "setup_yuan", "variable_cost_yuan", "present_value_yuan", "discount_rate")},
            "route_code": code, "route_name": display,
            "nominal_yuan": round(tot_yuan, 2),
            "construction_section_id": (r.get("construction_section_id") or str(section_key)) if is_scheduled else None,
            "implementation_pqi": next((a["post_pqi"] for a in yearly if a["year"] == sched_year), None)
                                  if is_scheduled else None,
            "segment_id": str(r.get("segment_id") or r.get("section_id") or f"ROW_{idx:04d}"),
            "route_id": route_id,
            "direction": direction,
            "lane": lane,
            "highway_grade": grade_label,
            "highway_grade_code": grade_code,
            "grade_source": r.get("grade_source"),
            "grade_note": r.get("grade_note"),
            "admin_class": classify_admin_road_class(route_id, grade_label),
            "start_m": round(start_m, 3),
            "end_m": round(end_m, 3),
            "start_stake": r.get("station_range") or format_stake(start_m),
            "end_stake": "" if r.get("station_range") else format_stake(end_m),
            "length_m": round(length_m, 2),
            "area_m2": round(_safe_num(r.get("area_m2")) or 0.0, 2),
            "area_estimated": bool(r.get("area_estimated", False)),
            "pavement_type": normalize_pavement_type(pave_raw),
            "raw_pavement_label": pave_raw,
            "management_unit": str(r.get("management_unit") or r.get("section") or "未填管养单位"),
            "baseline_mqi": _first_num(r.get("baseline_mqi"), r.get("mqi_t"), r.get("MQI")),
            "baseline_sci": _safe_num(r.get("baseline_sci")),
            "baseline_pqi": _first_num(r.get("baseline_pqi"), r.get("pqi_t"), r.get("PQI")),
            "baseline_pci": base_pci,
            "baseline_rqi": _first_num(r.get("baseline_rqi"), r.get("rqi_t"), r.get("RQI")),
            "baseline_rdi": _first_num(r.get("baseline_rdi"), r.get("rdi_t"), r.get("RDI")),
            "baseline_pbi": _first_num(r.get("baseline_pbi"), r.get("pbi_t"), r.get("PBI")),
            "baseline_bci": _safe_num(r.get("baseline_bci")),
            "baseline_tci": _safe_num(r.get("baseline_tci")),
            **review,
            "excluded_reason": r.get("excluded_reason"),
            "scheduled_year": int(sched_year) if is_scheduled else None,
            "scheduled_method_id": method_id if is_scheduled else None,
            "scheduled_method_name": str(method_name) if is_scheduled else yearly[-1]["action_name"],
            "total_treated_m": round(tot_m, 2),
            "total_spend_yuan": round(tot_yuan, 2),
            "preventive_treated_m": round(prev_m, 2),
            "rehab_treated_m": round(rehab_m, 2),
            "preventive_spend_yuan": round(prev_yuan, 2),
            "rehab_spend_yuan": round(rehab_yuan, 2),
            "end_pqi_grade": pqi_grade_label(yearly[-1]["post_pqi"]),
            "l2_verified": bool(r.get("l2_verified", r.get("L2") == "verified")) and not raw_l2,
            "l2_missing": list(raw_l2),
            "yearly": yearly,
        })

    # Reconcile yearly panel from upstream metrics.years / yearly_assessments if available.
    by_year_metrics = {int(y["year"]): y for y in source_years if isinstance(y, dict) and y.get("year") is not None}
    assess_by_year: dict[int, list[dict]] = {}
    for item in assessments:
        if item.get("year") is not None:
            assess_by_year.setdefault(int(item["year"]), []).append(item)

    yearly_panel = []
    caps = metrics.get("annual_caps_yuan") or []
    for t, y in enumerate(years):
        ym = by_year_metrics.get(y, {})
        ass = assess_by_year.get(y, [])
        t_km = sum(r["yearly"][t]["treated_length_m"] for r in unit_schedule) / 1000.0
        p_km = sum(r["yearly"][t]["treated_length_m"] for r in unit_schedule if r["yearly"][t]["action_category"] == "preventive") / 1000.0
        r_km = sum(r["yearly"][t]["treated_length_m"] for r in unit_schedule if r["yearly"][t]["action_category"] == "rehabilitation") / 1000.0
        t_yuan = _safe_num(ym.get("spend_yuan"))
        if t_yuan is None:
            t_yuan = sum(r["yearly"][t]["spend_yuan"] for r in unit_schedule)
        p_yuan = sum(r["yearly"][t]["spend_yuan"] for r in unit_schedule if r["yearly"][t]["action_category"] == "preventive")
        r_yuan = sum(r["yearly"][t]["spend_yuan"] for r in unit_schedule if r["yearly"][t]["action_category"] == "rehabilitation")
        yearly_panel.append({
            "year": y,
            "cap_yuan": ym.get("cap_yuan", caps[t] if t < len(caps) else metrics.get("annual_budget_yuan")),
            "threshold_summary": str(metrics.get("strategy") or "约束试排"),
            **{k: ym.get(k) for k in ("excellent_m", "good_m", "excellent_rate_pct", "good_rate_pct",
                                     "area_m2", "discount_rate", "present_value_yuan", "setup_yuan")},
            "nominal_yuan": round(float(t_yuan), 2),
            "trigger_pci": None,
            "sections": int(ym["sections"]) if ym.get("sections") is not None else len(sections[y]),
            "treated_units": sum(1 for r in unit_schedule if r["yearly"][t]["treated_length_m"] > 0),
            "treated_km": round(t_km, 3),
            "preventive_km": round(p_km, 3),
            "rehab_km": round(r_km, 3),
            "spend_yuan": round(float(t_yuan), 2),
            "spend_wan_yuan": round(float(t_yuan) / 10000.0, 4),
            "preventive_wan_yuan": round(p_yuan / 10000.0, 4),
            "rehab_wan_yuan": round(r_yuan / 10000.0, 4),
            **_assessment_metrics(ass, metrics.get("jtg5110_kpi_status"), metric),
            "additional_budget_needed_yuan": None,
        })

    admin_sum = build_admin_summary(unit_schedule, h)
    total_spend = round(_first_num(metrics.get("spend_yuan"), sum(y["spend_yuan"] for y in yearly_panel)), 2)
    meta = dict(cfg["metadata"]) | {
        "source_decision_version": str(metrics.get("decision_version") or "v3"),
        "metric": metric,
        "plan_level": str(metrics.get("plan_level") or "L2"),
    }
    for source in (metrics.get("metadata") or {}, metrics.get("template_metadata") or {}, metrics):
        for key in (*COUNT_KEYS, "scope_inventory_units", "safety_status_counts", "annual_caps_yuan",
                    "include_ancillary_cost", "total_budget_yuan"):
            if source.get(key) is not None:
                meta[key] = source[key]
    for key, alias in (("cement_isolated_units", "non_asphalt_excluded"),
                       ("quarantined_units", "quality_blocked_excluded")):
        if key not in meta and metrics.get(alias) is not None:
            meta[key] = metrics[alias]
    export_inventory(unit_schedule, meta)
    return {
        "template_version": "decision_template_v1",
        "as_of_year": origin,
        "horizon_years": h,
        "years": years,
        "mode": str(metrics.get("mode") or metrics.get("model") or "legacy_adapter"),
        "decay_model": str(metrics.get("decay_model") or "not_specified"),
        "solver_status": str(metrics.get("solver_status") or "complete"),
        "mip_gap": _safe_num(metrics.get("mip_gap")),
        "total_budget_yuan": _first_num(metrics.get("total_budget_yuan"), metrics.get("effective_budget_yuan"), metrics.get("budget_yuan"),
                                        metrics.get("total_yuan")),
        "total_spend_yuan": total_spend,
        "total_treated_km": round(sum(y["treated_km"] for y in yearly_panel), 3),
        "scheduled_sections": int(metrics.get("scheduled_sections") or sum(y["sections"] for y in yearly_panel)),
        "yearly_panel": yearly_panel,
        "group_assessments": list(assessments),
        "admin_summary": admin_sum,
        "unit_schedule": unit_schedule,
        "metadata": meta,
    }


def _style_cell(cell, *, font=_BODY_FONT, fill=None, align="center", num_fmt=None):
    cell.font = font
    if fill is not None:
        cell.fill = fill
    cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True)
    cell.border = _BORDER
    if num_fmt:
        cell.number_format = num_fmt


def _design_pci(record):
    # Preserve the underlying precision for live PQI. Excel displays two decimals.
    state = record.get("post_components")
    return state["pci"] if state else record.get("post_pci")


def _pqi_formula(item, record, row, pci_ref, profiles):
    """Apply the modelled annual changes to the referenced baseline components."""
    state = record.get("post_components")
    if not state:
        # Legacy assessments may supply a PQI without any component forecasts.
        return _safe_num(record.get("post_pqi"))
    weights = profiles[item["pavement_type"]][item["highway_grade_code"]]
    columns = {"rqi": "O", "rdi": "P", "pbi": "Q", "sri": "R"}
    terms, refs = [], []
    for key, weight in weights.items():
        if key == "pci":
            term = pci_ref
            refs.append(pci_ref)
        else:
            ref = f"{columns[key]}{row}"
            value = state.get(key)
            base = item.get("baseline_" + key)
            if key == "sri":
                if value is None:
                    value = state.get("pwi")
                if base is None:
                    base = item.get("baseline_pwi")
            if value is None:
                return None
            if base is None:
                # A forecast can exist without a measurement. Do not invent a baseline.
                term = f"{float(value):.15g}"
            else:
                refs.append(ref)
                delta = value - base
                term = ref if abs(delta) < 1e-12 else f"({ref}{delta:+.15g})"
        terms.append(f"{float(weight):g}*{term}")
    return f'=IF(COUNT({",".join(refs)})={len(refs)},{"+".join(terms)},"")'


def _mqi_formula(item, record, row, pqi_ref, weights):
    if record.get("post_pqi") is None and record.get("post_mqi") is not None:
        return _safe_num(record["post_mqi"])
    if all(item.get("baseline_"+k) is not None for k in ("sci", "bci", "tci")):
        formula = (f'{weights["sci"]:g}*L{row}+{weights["pqi"]:g}*{pqi_ref}'
                   f'+{weights["bci"]:g}*S{row}+{weights["tci"]:g}*T{row}')
        return f'=IF(COUNT({pqi_ref},L{row},S{row},T{row})=4,{formula},"")'
    if item.get("baseline_mqi") is not None and item.get("baseline_pqi") is not None:
        return (f'=IF(COUNT({pqi_ref},K{row},M{row})=3,'
                f'MAX(0,MIN(100,K{row}+{weights["pqi"]:g}*({pqi_ref}-M{row}))),"")')
    return _safe_num(record.get("post_mqi"))


def _dashboard_scores(last, pqi_column, demand_column, grades, cutoffs, panel_row):
    """Mirror the network KPI denominator and unknown-PQI envelope on Sheet 2."""
    def detail(col):
        return f"'养护项目库明细'!${col}$2:${col}${last}"

    length, grade = detail("H"), detail("D")
    pqi, demand = detail(get_column_letter(pqi_column)), detail(get_column_letter(demand_column))
    total = f'SUMIF({demand},"<>质量隔离待复测",{length})'
    measured = f'SUMIF({pqi},"<>",{length})'
    passed = "+".join(
        f'SUMIFS({length},{grade},"{g}",{pqi},">={float(cutoffs[g]):g}")'
        for g in grades if g in cutoffs
    ) or "0"
    return (
        f'=IF({measured}>0,100*({passed})/{measured},"")',
        f'=IF({total}>0,100*({passed})/{total},"")',
        f'=IF({total}>0,M{panel_row}+100*(1-{measured}/{total}),"")',
        f'=IF({measured}>0,SUMPRODUCT({length},{pqi})/{measured},"")',
    )


ENGINEERING_COLUMNS = (
    ("segment_id", "评定单元编号"), ("route_code", "路线编码"), ("route_name", "标准路线名"),
    ("construction_section_id", "连续施工段编号"), ("scheduled_year", "实施年份"),
    ("implementation_pqi", "实施当年养后PQI"), ("final_score", "期末PQI"), ("change_note", "期末状态说明"),
    ("area_m2", "面积（㎡）"), ("width_m", "计价折算宽度（m）"), ("area_source", "面积依据"),
    ("grade_status", "等级来源"), ("structure_kind", "桥隧及特殊构造物"), ("distress_summary", "主要病害"),
    ("surface_thickness_cm", "面层厚度（厘米）"), ("base_thickness_cm", "基层厚度（厘米）"),
    ("structure_status", "结构资料状态"), ("rut_depth_mm", "车辙深度（毫米）"),
    ("verification_note", "施工前复核"), ("verification_priority", "补测优先级"),
    ("base_price_yuan_m2", "主体单价（元/㎡）"), ("marking_yuan_m2", "标线单价（元/㎡）"),
    ("cleaning_yuan_m2", "清扫单价（元/㎡）"), ("pretreatment_yuan_m2", "预处理单价（元/㎡）"),
    ("pretreatment_note", "预处理计价说明"), ("setup_yuan", "本行进场费（元）"),
    ("mobilizations", "规划期进场次数"), ("nominal_yuan", "名义支出（元）"),
    ("discount_rate", "年折现率"), ("present_value_yuan", "折现现值（元）"),
    ("source_locator", "原表定位"), ("distress_source_locator", "病害原表定位"),
    ("structure_source_locator", "结构原表定位"), ("baseline_sri", "现状SRI"), ("baseline_pwi", "现状PWI"),
)
CSV_COMPONENTS = (("baseline_rqi", "现状RQI"), ("baseline_rdi", "现状RDI"), ("baseline_pbi", "现状PBI"),
                  ("baseline_bci", "现状BCI"), ("baseline_tci", "现状TCI"))


def _surface(item):
    label = item.get("raw_pavement_label") or item.get("pavement_type")
    if _safe_text(label) != label:
        return _safe_text(label)
    return {"asphalt": "沥青混凝土", "cement": "水泥混凝土"}.get(item.get("pavement_type"), "路面类型待核")


def _grade_origin(item):
    labels = {"engineer_confirmed": "工程师已核定", "source_table": "原表记录", "route_inferred_l1": "按编号预填，待核",
              "project_default": "项目预填，待核", "conflict": "等级冲突", "invalid": "原值待核"}
    return labels.get(item.get("grade_source"), "待核")


def _engineering_values(item):
    year, final = item.get("scheduled_year"), item["yearly"][-1]
    kind = {"tunnel": "隧道", "bridge": "桥梁", "special": "特殊构造物", "boundary": "结构交界"}
    data = dict(item, grade_status=_grade_origin(item),
                final_score=final.get("post_pqi"),
                structure_kind=kind.get(item.get("special_kind"), "专项核查" if item.get("is_special") else "未标记"))
    if year:
        note = f"{year} 年拟实施，" + ("期末分项不足，无法定级" if data["final_score"] is None
                                 else "实施当年为期末" if year == final["year"] else "期末为实施后继续衰减的情景值")
    else:
        note = "未安排，待专项复核" if item.get("excluded_reason") else "未安排，按自然路径评定"
    data["change_note"] = note
    return [_safe_text(data.get(key)) for key, _ in ENGINEERING_COLUMNS]


def _annual_columns(panel, last, pqi_col, live, index):
    if live:
        length = f"'养护项目库明细'!$H$2:$H${last}"
        score = f"'养护项目库明细'!${pqi_col}$2:${pqi_col}${last}"
        measured = f"SUMPRODUCT(--ISNUMBER({score}),{length})"
        def percentage(threshold):
            return f'=IF({measured}>0,100*SUMIFS({length},{score},">={threshold}")/{measured},"")'
        band = [percentage(80), percentage(90), f"={measured}/1000"]
    else:
        band = [panel.get("good_rate_pct"), panel.get("excellent_rate_pct"),
                panel["evaluated_m"]/1000 if panel.get("evaluated_m") is not None else None]
    return band + [panel["unknown_m"]/1000 if panel.get("unknown_m") is not None else None,
                   panel.get("target_mean_pqi"), {True: "达到", False: "未达到"}.get(panel.get("evaluated_target_met"), "—"),
                   panel.get("setup_yuan"), panel.get("discount_rate"),
                   f"=ROUND(H{index}*10000/(1+AB{index})^{index-1},2)" if panel.get("discount_rate") is not None
                   else panel.get("present_value_yuan"), panel.get("poor_opening_m"), panel.get("poor_new_m"),
                   panel.get("poor_remaining_m")]


_REVIEW_HEADERS = ("首年规划自然PQI", "首年短期PQI", "P(PQI≤90)未校准", "首年过线分歧")


def _review_values(item):
    review = item.get("first_year_review") or {}
    verdict = ("复核" if review["crossing_disagreement"] else "一致") if review else None
    return (item["yearly"][0].get("natural_pqi"), review.get("short_pqi"),
            review.get("pqi_prob_le90_raw"), verdict)


_EFFECT_FIELDS = ("无新增养护PQI", "养护情景PQI差值", "分项回升与后续衰减", "计价依据", "缺项PQI界（无新增→试排后）", "计划处治类别")
_PRICE_BASIS = {"proxy":"代理参考价", "reference":"参考价", "project":"项目录入价", "project_scenario":"项目试算价"}
_EFFECT_BASIS = {"project":"项目参数", "reference":"参考情景", "observational":"观测情景", "retrospective":"回顾情景"}
_DECAY = {"observed_scenario":"观测损耗情景", "nonlinear_retention":"非线性保留", "reset_redecay":"回升后重算"}


def _price_note(spec):
    if not spec.get("priced"):
        return "待核价"
    label = _PRICE_BASIS.get(spec.get("price_basis"), "待核参考价")
    source = spec.get("source_ref") if spec.get("price_basis") in {"reference", "proxy"} else None
    return f"{label} {spec['price_yuan_m2']:g} 元/㎡" + (f" · {source}" if source else "")


def _effect_values(item, point, assessment):
    """Use committed, unrounded state differences. Do not impute an unknown or historical score."""
    condition = price = bounds = None
    method = point.get("method_id")
    if method:
        spec = assessment.get("methods",{}).get(method,{})
        price = _price_note(spec)
        movement = point.get("immediate_gain") or {}
        gains = [f"{k.upper()} {v:+.4g}" for k,v in movement.items() if _safe_num(v) is not None and v]
        basis = _EFFECT_BASIS.get(point.get("recovery_assumption"), "依据待核")
        decay = _DECAY.get(point.get("post_decay_source"), "衰减待核")
        condition = f"{basis} · {decay} · " + ("，".join(gains) if gains else "无可列分项增量")
    if item.get("pavement_type") == "asphalt" and not item.get("quarantined"):
        before, after = point.get("natural_pqi_bounds"),point.get("post_pqi_bounds")
        if (before is not None and after is not None and
                all(_safe_num(v) is not None for v in (*before,*after))):
            bounds = f"[{before[0]:.4f}, {before[1]:.4f}] → [{after[0]:.4f}, {after[1]:.4f}]"
    label = {"preventive":"预防性养护", "rehabilitation":"结构性修复"}.get(point.get("action_category"))
    return point.get("natural_pqi"),point.get("pqi_scenario_gain"),condition,price,bounds,label


_FORECAST_COLUMNS = {
    "forecast_release_version": "预测版本", "forecast_model": "自然预测模型",
    "forecast_first_year_model": "首年模型", "forecast_tail_model": "后续年度模型",
    "forecast_route": "预测分流", "forecast_validation_status": "预测验证状态",
    "forecast_calibration_mode": "预测校准方式", "forecast_warning_flags": "预测警示",
    "forecast_input_digest": "预测输入摘要",
}
_BAND_COLUMNS = {"pqi_q10_obs": "次年PQI观测下限（10%）", "pqi_q90_obs": "次年PQI观测上限（90%）",
                 "pqi_q10_nat": "次年PQI自然下限（10%）", "pqi_q90_nat": "次年PQI自然上限（90%）"}


def _forecast_notes(meta):
    evidence = meta["forecast_evidence"]
    yield from ((title, meta[key]) for key, title in _FORECAST_COLUMNS.items())
    yield "预测用途", "优化使用无新增养护的分项中位数。次年观测80%区间用于复检，自然80%区间用于敏感性分析。"
    yield "PQI核对差", "预测分项按模型权重合成的 PQI 减去预测 PQI 中位数。规划按本项目评定配置另行合成。"
    yield "概率校准状态", "超限概率未经独立校准。无校准支持的区间留空。"
    yield "训练截止年", evidence["train_max_year"]
    yield "校准年份", evidence["cal_years"]
    yield "模型代码摘要", evidence["code_sha256"]
    yield "模型配置摘要", evidence["config_sha256"]
    yield "预测支持样本", "，".join(f"{k}={v}" for k, v in meta["forecast_support_counts"].items())
    for name, guard in evidence["guard"].items():
        method = "沿用基期值" if name == "pbi" else guard["method"]
        reason = guard.get("guarded_fallback_reason") or "通过"
        yield (f"{name.upper()} 曲线保护",
               f"{method}，{reason}，有效年龄数 {guard['unique_ages']}，跨度 {guard['span']:g} 年，"
               f"缺年龄 {guard['missing_age']}，层级步长回退 {guard.get('hierarchy_rejected_rows', 0)}")


def export_template_xlsx(template_library: dict) -> bytes:
    """Export a clean, 4-sheet live-formula Excel workbook matching the engineering template."""
    wb = openpyxl.Workbook()
    meta = template_library.get("metadata", {})
    defaults = load_config() if "pqi_weights" not in meta or "mqi_weights" not in meta else {}
    profiles = meta.get("pqi_weights") or defaults["pqi_weights"]
    mqi_weights = meta.get("mqi_weights") or defaults["mqi_weights"]
    years = _checked_years(template_library)
    h = len(years)
    rows: list[dict] = list(template_library["unit_schedule"])
    n_rows = len(rows)
    last_row = max(2, n_rows + 1)

    # =========================================================================
    # Sheet 1: 养护项目库明细 (template-aligned 6-column per-year blocks + live PQI/MQI)
    # =========================================================================
    ws1 = wb.active
    ws1.title = "养护项目库明细"
    ws1.freeze_panes = "L2"

    base_headers = [
        "路线编号", "路幅/方向", "车道", "公路等级", "行政类别",
        "起点桩号", "终点桩号", "路段长度（m）", "路面类型", "管养单位",
        "现状MQI", "现状SCI", "现状PQI", "现状PCI",
        "现状RQI", "现状RDI", "现状PBI", "现状SRI/PWI", "现状BCI", "现状TCI",
    ]
    headers = list(base_headers)
    # Track exact column indices (1-based) for formula generation!
    year_col_map: dict[int, dict[str, int]] = {}
    col_cursor = len(headers) + 1
    for t, y in enumerate(years):
        year_col_map[y] = {
            "init_pci": col_cursor,
            "demand": col_cursor + 1,
            "action": col_cursor + 2,
            "treated_m": col_cursor + 3,
            "spend_yuan": col_cursor + 4,
            "post_pci": col_cursor + 5,
        }
        headers.extend([
            f"{y}年初始PCI", f"{y}年段落划分", f"{y}年详细措施",
            f"{y}年实施养护里程（m）", f"{y}年投入资金（元）", f"{y}年设计后PCI",
        ])
        col_cursor += 6

    post_pqi_cols: dict[int, int] = {}
    for y in years:
        post_pqi_cols[y] = col_cursor
        headers.append(f"{y}年设计后PQI")
        col_cursor += 1
    post_mqi_cols: dict[int, int] = {}
    for y in years:
        post_mqi_cols[y] = col_cursor
        headers.append(f"{y}年设计后MQI")
        col_cursor += 1

    col_tot_m = col_cursor
    col_tot_yuan = col_cursor + 1
    col_cat_flag = col_cursor + 2
    col_extra = col_cursor + 3
    col_end_grade = col_extra + len(ENGINEERING_COLUMNS)
    col_l2_gap = col_end_grade + 1
    headers.extend([
        f"{h}年累计养护里程（m）", f"{h}年累计投入资金（元）",
        "主要措施大类", *(title for _, title in ENGINEERING_COLUMNS), "期末PQI等级", "L2核验与待补项",
    ])

    assessment = meta.get("assessment")
    if assessment:
        headers.extend(f"{y}年研究口径优等车道米" if assessment["cutoff"] == 90
                       else f"{y}年研究口径优良车道米" for y in years)
        if assessment.get("forecast"):
            headers.extend(_REVIEW_HEADERS)
        headers.extend(f"{y}年{field}" for y in years for field in _EFFECT_FIELDS)
    first_effect = len(headers) - h*len(_EFFECT_FIELDS) + 1 if assessment else None
    # Freeze all live-formula and assessment indices before appending local trace columns.
    unified = meta.get("forecast_release_version") == "v3_6"
    if unified:
        trace_start = len(headers) + 1
        headers.extend(_FORECAST_COLUMNS.values())
        headers.extend(_BAND_COLUMNS.values())
        headers.extend(f"{y}年{title}" for y in years for title in ("预测PQI中位数", "PQI核对差"))
    for c_idx, title in enumerate(headers, 1):
        cell = ws1.cell(1, c_idx, title)
        fill = _FILL_BASE
        for t, y in enumerate(years):
            ym = year_col_map[y]
            if ym["init_pci"] <= c_idx <= ym["post_pci"]:
                fill = _YEAR_FILLS[t % len(_YEAR_FILLS)]
                break
        if c_idx > year_col_map[years[-1]]["post_pci"]:
            fill = _FILL_POST
        _style_cell(cell, font=_HEADER_FONT, fill=fill)

    # Column letter references for baseline subindices (1-based: D=4 grade, H=8 len, I=9 pave,
    # L=12 SCI, O=15 RQI, P=16 RDI, Q=17 PBI, R=18 SRI/PWI, S=19 BCI, T=20 TCI).
    for r_offset, item in enumerate(rows, start=2):
        sri_or_pwi = item.get("baseline_sri") if item.get("baseline_sri") is not None else item.get("baseline_pwi")
        base_vals = [
            _safe_text(item.get("route_id")),
            _safe_text(item.get("direction")),
            _safe_text(item.get("lane")),
            _safe_text(item.get("highway_grade")),
            _safe_text(item.get("admin_class")),
            _safe_text(item.get("start_stake")),
            _safe_text(item.get("end_stake")),
            item.get("length_m"),
            _surface(item),
            _safe_text(item.get("management_unit")),
            item.get("baseline_mqi"),
            item.get("baseline_sci"),
            item.get("baseline_pqi"),
            item.get("baseline_pci"),
            item.get("baseline_rqi"),
            item.get("baseline_rdi"),
            item.get("baseline_pbi"),
            sri_or_pwi,
            item.get("baseline_bci"),
            item.get("baseline_tci"),
        ]
        for c_idx, val in enumerate(base_vals, 1):
            cell = ws1.cell(r_offset, c_idx, val)
            num_fmt = "#,##0.00" if c_idx >= 11 else ("#,##0" if c_idx == 8 else None)
            _style_cell(cell, num_fmt=num_fmt)

        m_sum_refs = []
        yuan_sum_refs = []
        main_cat = "无需养护"
        for t, y in enumerate(years):
            yrec = item["yearly"][t]
            ym = year_col_map[y]
            ws1.cell(r_offset, ym["init_pci"], yrec.get("initial_pci"))
            ws1.cell(r_offset, ym["demand"], _safe_text(_demand_text(item, yrec)))
            ws1.cell(r_offset, ym["action"], _safe_text(yrec.get("action_name")))
            ws1.cell(r_offset, ym["treated_m"], yrec.get("treated_length_m"))
            ws1.cell(r_offset, ym["spend_yuan"], yrec.get("spend_yuan"))
            ws1.cell(r_offset, ym["post_pci"], _design_pci(yrec))
            for k, fmt in (
                ("init_pci", "0.00"), ("demand", None), ("action", None),
                ("treated_m", "#,##0"), ("spend_yuan", "#,##0.00"), ("post_pci", "0.00"),
            ):
                _style_cell(ws1.cell(r_offset, ym[k]), num_fmt=fmt)
            m_sum_refs.append(f"{get_column_letter(ym['treated_m'])}{r_offset}")
            yuan_sum_refs.append(f"{get_column_letter(ym['spend_yuan'])}{r_offset}")
            if yrec.get("action_category") == "rehabilitation":
                main_cat = "结构性修复"
            elif yrec.get("action_category") == "preventive" and main_cat == "无需养护":
                main_cat = "预防性养护"

        for t, y in enumerate(years):
            yrec = item["yearly"][t]
            pqi_col, mqi_col = post_pqi_cols[y], post_mqi_cols[y]
            if assessment:
                _style_cell(ws1.cell(r_offset, col_l2_gap+1+t, yrec.get("assessment_good_m")), num_fmt="#,##0.###")
                start = first_effect + t*len(_EFFECT_FIELDS)
                for col, value in enumerate(_effect_values(item, yrec, assessment), start):
                    if value is not None:
                        _style_cell(ws1.cell(r_offset,col,_safe_text(value)), num_fmt="0.0000" if col < start+2 else None)
            pci_ref = f"{get_column_letter(year_col_map[y]['post_pci'])}{r_offset}"
            pqi_ref = f"{get_column_letter(pqi_col)}{r_offset}"
            pqi = _pqi_formula(item, yrec, r_offset, pci_ref, profiles)
            mqi = _mqi_formula(item, yrec, r_offset, pqi_ref, mqi_weights)
            _style_cell(ws1.cell(r_offset, pqi_col, pqi), num_fmt="0.00")
            _style_cell(ws1.cell(r_offset, mqi_col, mqi), num_fmt="0.00")

        if assessment and assessment.get("forecast"):
            for col, value in enumerate(_review_values(item), col_l2_gap + h + 1):
                _style_cell(ws1.cell(r_offset, col, value), num_fmt="0.0000" if isinstance(value, float) else None)
        # Live row totals across the H planning years.
        ws1.cell(r_offset, col_tot_m, f"=SUM({','.join(m_sum_refs)})")
        _style_cell(ws1.cell(r_offset, col_tot_m), num_fmt="#,##0")
        ws1.cell(r_offset, col_tot_yuan, f"=SUM({','.join(yuan_sum_refs)})")
        _style_cell(ws1.cell(r_offset, col_tot_yuan), num_fmt="#,##0.00")
        if main_cat == "无需养护" and not item.get("scheduled_year"):
            main_cat = _safe_text(item.get("scheduled_method_name") or main_cat)
        ws1.cell(r_offset, col_cat_flag, main_cat)
        _style_cell(ws1.cell(r_offset, col_cat_flag))

        for idx, value in enumerate(_engineering_values(item)):
            if value in (None, ""):
                continue
            key = ENGINEERING_COLUMNS[idx][0]
            cell = ws1.cell(r_offset, col_extra+idx, value)
            if key == "discount_rate":
                cell.number_format = "0.00%"
            elif key.endswith("_yuan"):
                cell.number_format = "#,##0.00"
        end_pqi_ref = f"{get_column_letter(post_pqi_cols[years[-1]])}{r_offset}"
        ws1.cell(
            r_offset, col_end_grade,
            f'=IF({end_pqi_ref}="","待核",IF({end_pqi_ref}>=90,"优",IF({end_pqi_ref}>=80,"良",IF({end_pqi_ref}>=70,"中",IF({end_pqi_ref}>=60,"次","差")))))',
        )
        _style_cell(ws1.cell(r_offset, col_end_grade))
        gap_txt = _verification_text(item)
        ws1.cell(r_offset, col_l2_gap, _safe_text(gap_txt))
        _style_cell(ws1.cell(r_offset, col_l2_gap), align="left")
        if unified and item.get("forecast_annual"):
            values = [meta[k] for k in _FORECAST_COLUMNS]
            values.extend(item["forecast_annual"].get(k) for k in _BAND_COLUMNS)
            values.extend(p.get(k) for p in item["yearly"] for k in ("pqi_q50", "pqi_reconciliation_gap"))
            for col, value in enumerate(values, trace_start):
                if value is not None:
                    _style_cell(ws1.cell(r_offset, col, _safe_text(value)),
                                num_fmt="0.000000" if isinstance(value, float) else None)

    # =========================================================================
    # Sheet 2: 年度目标与资金看板 (live length-weighted formulas + target check)
    # =========================================================================
    ws2 = wb.create_sheet("年度目标与资金看板")
    metric = template_library["yearly_panel"][0].get("metric", "PQI")
    panel_headers = [
        "规划年份", "治差策略/触发阈值", "施工段数", "实施单元数",
        "维修总里程（km）", "其中预防里程（km）", "其中修复里程（km）",
        "维修总费用（万元）", "其中预防费用（万元）", "其中修复费用（万元）",
        "考核口径", "里程加权达标率（%）", "达标率下界（%）", "达标率上界（%）",
        "规范/设定目标（%）", f"里程加权平均{metric}", "达标判定", "目标缺口（百分点）", "达标需追加预算（万元）",
        "年度上限（元）", "优良路率（≥80，%）", "优等路率（≥90，%）", "有效评定里程（车道km）",
        "未评定里程（车道km）", "平均PQI目标", "可评里程目标判定", "进场费（元）", "年折现率",
        "折现现值（元）", "期初次差路（m）", "当年新增（m）", "期末剩余（m）",
    ]
    for c_idx, title in enumerate(panel_headers, 1):
        _style_cell(ws2.cell(1, c_idx, title), font=_HEADER_FONT, fill=_FILL_BASE)

    for idx_y, yp in enumerate(template_library["yearly_panel"], start=2):
        y = yp["year"]
        ym = year_col_map[y]
        # A renewed unit may switch treatment class. Legacy single-action ledgers
        # retain their original category column and their original formulas.
        class_index = col_cat_flag
        if assessment:
            class_index = first_effect + (idx_y-2)*len(_EFFECT_FIELDS) + _EFFECT_FIELDS.index("计划处治类别")
        cat_col = get_column_letter(class_index)
        cat_rng = f"'养护项目库明细'!${cat_col}$2:${cat_col}${last_row}"
        # Older ledgers contain selected work only. Their reported network KPIs
        # cannot be reconstructed from that subset.
        if assessment:
            verified = assessment["years"][idx_y-2]
            rate, lower, upper = (verified[k] for k in ("rate_pct", "gross_lo_pct", "gross_hi_pct"))
            mean = yp.get("mean_pqi_exact")
        elif n_rows and meta.get("grade_cutoffs"):
            rate, lower, upper, mean = _dashboard_scores(
                last_row, post_pqi_cols[y], ym["demand"], template_library["admin_summary"]["grade_columns"],
                meta["grade_cutoffs"], idx_y,
            )
        else:
            rate, lower, upper, mean = (yp.get(k) for k in ("rate_pct", "rate_lo_pct", "rate_hi_pct", f"mean_{metric.lower()}"))
        tm_rng = f"'养护项目库明细'!${get_column_letter(ym['treated_m'])}$2:${get_column_letter(ym['treated_m'])}${last_row}"
        cost_rng = f"'养护项目库明细'!${get_column_letter(ym['spend_yuan'])}$2:${get_column_letter(ym['spend_yuan'])}${last_row}"
        additional = yp.get("additional_budget_needed_yuan")
        annual_limit = yp.get("cap_yuan", "未提供")
        if annual_limit is None:
            annual_limit = "受总包约束" if template_library.get("total_budget_yuan") is not None else "未设硬上限"
        vals = [
            y,
            _safe_text(yp.get("threshold_summary")),
            yp.get("sections", 0),
            f'=COUNTIF({tm_rng},">0")' if n_rows else 0,
            f"=SUM({tm_rng})/1000" if n_rows else 0.0,
            f'=SUMIF({cat_rng},"预防性养护",{tm_rng})/1000' if n_rows else 0,
            f'=SUMIF({cat_rng},"结构性修复",{tm_rng})/1000' if n_rows else 0,
            f"=SUM({cost_rng})/10000" if n_rows else 0.0,
            f'=SUMIF({cat_rng},"预防性养护",{cost_rng})/10000' if n_rows else 0,
            f'=SUMIF({cat_rng},"结构性修复",{cost_rng})/10000' if n_rows else 0,
            _safe_text(assessment["label"] if assessment else yp.get("rate_label") or "考核口径待核"),
            rate, lower, upper,
            yp.get("target_rate_pct"),
            mean,
            {"pass": "达标", "fail": "未达标", "undetermined": "待判定"}.get(yp.get("kpi_status"), "待判定"),
            yp.get("shortfall_pp"),
            "未反演" if additional is None else "不可达" if additional == "infeasible" else additional / 10000,
            annual_limit,
        ]
        vals.extend(_annual_columns(yp, last_row, get_column_letter(post_pqi_cols[y]),
                                    not assessment and n_rows and meta.get("grade_cutoffs"), idx_y))
        for c_idx, v in enumerate(vals, 1):
            fmt = "0.000" if c_idx in (5, 6, 7) else ("0.00" if c_idx in (8, 9, 10, 12, 13, 14, 15, 16, 18, 19) else None)
            if c_idx in (12, 15, 16, 21, 22, 23, 24, 25):
                fmt = "0.000000"
            elif c_idx == 28:
                fmt = "0.00%"
            elif c_idx in (27, 29):
                fmt = "#,##0.00"
            _style_cell(ws2.cell(idx_y, c_idx, v), num_fmt=fmt)

    tot_r = len(template_library["yearly_panel"]) + 2
    ws2.cell(tot_r, 1, f"{h}年合计")
    # Each counterfactual holds prior years fixed. These increases are not additive.
    ws2.cell(tot_r, 19, "—")
    for col in ("AA", "AC"):
        ws2[f"{col}{tot_r}"] = f'=IF(COUNT({col}2:{col}{tot_r-1})>0,SUM({col}2:{col}{tot_r-1}),"")'
    ws2.cell(tot_r, 3, f"=SUM(C2:C{tot_r - 1})")
    ws2.cell(tot_r, 4, f"=SUM(D2:D{tot_r - 1})")
    for c_idx, col_l, fmt in (
        (5, "E", "0.000"), (6, "F", "0.000"), (7, "G", "0.000"),
        (8, "H", "0.00"), (9, "I", "0.00"), (10, "J", "0.00"),
    ):
        ws2.cell(tot_r, c_idx, f"=SUM({col_l}2:{col_l}{tot_r - 1})")
        ws2.cell(tot_r, c_idx).number_format = fmt
    for c_idx in range(1, len(panel_headers) + 1):
        _style_cell(ws2.cell(tot_r, c_idx), font=_BOLD_FONT, fill=_FILL_TOTAL)

    # =========================================================================
    # Sheet 3: 行政上报汇总表 (live SUMIFS matching CK:DB 管养单位 × 行政类别 × 公路等级)
    # =========================================================================
    ws3 = wb.create_sheet("行政上报汇总表")
    admin = template_library["admin_summary"]
    grades = admin.get("grade_columns") or list(GRADE_ORDER[:5])
    # Header rows 1-2 (merged per grade: 里程(km) + 资金(万元))
    ws3.cell(1, 1, "管养单位")
    ws3.cell(1, 2, "行政类别")
    ws3.merge_cells("A1:A2")
    ws3.merge_cells("B1:B2")
    col_p = 3
    grade_start_cols: dict[str, int] = {}
    for g in grades:
        grade_start_cols[g] = col_p
        ws3.cell(1, col_p, _safe_text(g))
        ws3.merge_cells(start_row=1, start_column=col_p, end_row=1, end_column=col_p + 1)
        ws3.cell(2, col_p, "里程（km）")
        ws3.cell(2, col_p + 1, "资金（万元）")
        col_p += 2
    tot_km_col = col_p
    tot_wan_col = col_p + 1
    ws3.cell(1, tot_km_col, f"{h}年小计")
    ws3.merge_cells(start_row=1, start_column=tot_km_col, end_row=1, end_column=tot_wan_col)
    ws3.cell(2, tot_km_col, "里程（km）")
    ws3.cell(2, tot_wan_col, "资金（万元）")

    for r_h in (1, 2):
        for c_h in range(1, tot_wan_col + 1):
            _style_cell(ws3.cell(r_h, c_h), font=_HEADER_FONT, fill=_FILL_ADMIN)

    unit_rng = f"'养护项目库明细'!$J$2:$J${last_row}"
    class_rng = f"'养护项目库明细'!$E$2:$E${last_row}"
    grade_rng = f"'养护项目库明细'!$D$2:$D${last_row}"
    tot_m_rng = f"'养护项目库明细'!${get_column_letter(col_tot_m)}$2:${get_column_letter(col_tot_m)}${last_row}"
    tot_y_rng = f"'养护项目库明细'!${get_column_letter(col_tot_yuan)}$2:${get_column_letter(col_tot_yuan)}${last_row}"

    cur_r = 3
    subtotal_rows: list[int] = []
    first_class_row = cur_r
    for prow in admin.get("pivot_rows", []):
        is_sub = prow["row_type"] == "unit_subtotal"
        ws3.cell(cur_r, 1, _safe_text(prow["management_unit"]))
        ws3.cell(cur_r, 2, _safe_text(prow["admin_class"]))
        if is_sub:
            # Each management unit owns one contiguous block of administrative classes.
            for col in range(3, tot_wan_col+1):
                letter = get_column_letter(col)
                ws3.cell(cur_r, col, f"=SUM({letter}{first_class_row}:{letter}{cur_r-1})")
            first_class_row = cur_r+1
        else:
            for col in grade_start_cols.values():
                grade_ref = f"${get_column_letter(col)}$1"
                # Escape Excel's escape character first, then its two wildcards.
                literal = f'"="&SUBSTITUTE(SUBSTITUTE(SUBSTITUTE($A{cur_r},"~","~~"),"*","~*"),"?","~?")'
                conditions = f"{unit_rng},{literal},{class_rng},$B{cur_r},{grade_rng},{grade_ref}"
                ws3.cell(cur_r, col, f"=SUMIFS({tot_m_rng},{conditions})/1000")
                ws3.cell(cur_r, col+1, f"=SUMIFS({tot_y_rng},{conditions})/10000")
            for offset, total in enumerate((tot_km_col, tot_wan_col)):
                refs = ",".join(f"{get_column_letter(c+offset)}{cur_r}" for c in grade_start_cols.values())
                ws3.cell(cur_r, total, f"=SUM({refs})")
        fill = _FILL_TOTAL if is_sub else None
        font = _BOLD_FONT if is_sub else _BODY_FONT
        for c_i in range(1, tot_wan_col + 1):
            fmt = "0.000" if (c_i >= 3 and (c_i - 3) % 2 == 0) else ("0.00" if c_i >= 3 else None)
            _style_cell(ws3.cell(cur_r, c_i), font=font, fill=fill, num_fmt=fmt)
        if is_sub:
            subtotal_rows.append(cur_r)
        cur_r += 1

    # Grand total row across all management units.
    ws3.cell(cur_r, 1, "全部管养单位")
    ws3.cell(cur_r, 2, f"{h}年总计")
    for c_i in range(3, tot_wan_col + 1):
        col_l = get_column_letter(c_i)
        if len(subtotal_rows) > 255:
            # Excel limits the number of arguments in a SUM function.
            ws3.cell(cur_r, c_i, f'=SUMIF($B$3:$B${cur_r-1},"合计",{col_l}3:{col_l}{cur_r-1})')
        elif subtotal_rows:
            refs = ",".join(f"{col_l}{sr}" for sr in subtotal_rows)
            ws3.cell(cur_r, c_i, f"=SUM({refs})")
        else:
            ws3.cell(cur_r, c_i, 0.0)
    for c_i in range(1, tot_wan_col + 1):
        fmt = "0.000" if (c_i >= 3 and (c_i - 3) % 2 == 0) else ("0.00" if c_i >= 3 else None)
        _style_cell(ws3.cell(cur_r, c_i), font=_BOLD_FONT, fill=_FILL_ADMIN, num_fmt=fmt)

    # =========================================================================
    # Sheet 4: 模型参数与合规声明
    # =========================================================================
    ws4 = wb.create_sheet("模型参数与合规声明")
    boundary = meta.get("extrapolated_after_horizon")
    def count(key):
        value = meta.get(key)
        return value if value is not None else "未提供"

    notes = [
        ("项目库模板版本", template_library.get("template_version")),
        ("起报年份", template_library.get("as_of_year")),
        ("规划年限", f"{h} 年（{years[0]}–{years[-1]}）"),
        ("排程模式", {"target_inversion": "目标反求", "unified_milp": "多期连片优化",
                    "gradient_remediation": "梯度治差"}.get(template_library.get("mode"),
                        {"regional_library_v2": "地区项目库", "SectionalMILP": "连片预算优化",
                         "legacy_adapter": "历史方案"}.get(template_library.get("mode"), template_library.get("mode")))),
        ("处治后衰减参数" if unified else "衰减模型", {"modified_s": "修正 S 形（优先取项目预测路径）", "weibull_template": "威布尔参考曲线",
                    "exponential": "指数衰减"}.get(template_library.get("decay_model"), "历史方案未注明")),
        ("总预算上限（元）", template_library.get("total_budget_yuan") if template_library.get("total_budget_yuan") is not None else "未设硬上限"),
        ("规划期拟投入总额（元）", template_library.get("total_spend_yuan")),
        ("规划期拟养护总里程（km）", template_library.get("total_treated_km")),
        ("使用边界", "本表为科研与工程辅助决策方案，参考单价不等于实际结算价，模型恢复曲线差值不等于因果养护效应，所有入选路段须经工程师 L2 现场复核与行政审批后方可实施。"),
        ("计算口径说明", "按方案保存的等级、路面类型和项目评定配置进行里程加权。可评里程单列优良路率（≥80）和优等路率（≥90）。"
         "有缺测时另列全网区间。规范版本、适用条款及项目考核目标须由工程师核对。"),
        ("水泥路面独立核查单元数", count("cement_isolated_units")),
        ("桥隧/特殊结构专项核验单元数", count("special_structure_units")),
        ("质量隔离待复测单元数", count("quarantined_units")),
        ("安全复核单元数（含规划期抗滑待核）", count("safety_review_units")),
        ("自然路径外推", f"最早从第 {boundary+1} 年起按基期至末个预测点的平均年变化外推。"
         if boundary is not None else "未使用路径外推"),
        ("计算说明", "按工法寿命到期后可再次处治的情景试排，同一单元有效期不重叠。各年措施及费用分别列示。"
         if assessment and meta.get("post_decay_mode")=="nonlinear_retention" else
         "单元在规划期内最多安排一次。年度判定、目标缺口与追加预算按原方案求解，调整排程后需重新求解。"),
        ("基年核查范围单元数", count("scope_inventory_units")),
        ("统计口径", "各类按单元编号去重，可交叉，不可相加。已隔离的单元可能不在排程明细内。"
         "历史方案缺完整范围时仅列可核实的数量，其余标为未提供。拟安排不等于已销号。"),
    ]
    notes.extend([
        ("全项目实测管养里程（km）", meta.get("project_managed_km")),
        ("全项目评定单元合计（车道km）", meta.get("project_lane_km")),
        ("里程口径", meta.get("managed_length_basis") or "历史方案未提供全项目实测里程。"),
        ("附属费用", "标线及清扫按明细单列" if meta.get("include_ancillary_cost") else
         "未另计标线、清扫费用" if "include_ancillary_cost" in meta else "历史方案未说明"),
        ("预处理与进场", "病害预处理未单独核价。每个连续施工段在起点行记录一次进场，其他行不重复计取。"),
        ("折现口径", meta.get("discount_convention")), ("折现现值合计（元）", meta.get("present_value_yuan")),
        ("求解说明", "达到时限，保留可行方案，尚未证明最优" if template_library.get("solver_status") == "time_limit_incumbent"
         else "按本版策略试排，按年度看板核对可达性"),
        ("最优性差距", template_library.get("mip_gap") if template_library.get("solver_status") == "time_limit_incumbent" else None),
        ("项目级待核单元数", meta.get("verification_required_units")),
        ("反求结论", {"minimum_verified": "已证最低", "feasible_bound": "可行，最低未证", "infeasible": "目标不可达",
                  "cap_infeasible": "当前预算不足", "not_evaluable": "可评里程不足",
                  "unresolved": "求解或计价待核"}.get(meta.get("funding_status"), "未作联合反求")),
        ("最低名义资金（元）", meta.get("minimum_required_yuan")),
        ("反求下界（元）", meta.get("funding_lower_bound_yuan")),
        ("反求边界", "按各年可评里程和安全优先约束计算。全网覆盖区间另列，单项上限不代表可同时达到。"),
    ])
    for constraint in meta.get("funding_constraints") or ():
        if constraint.get("gap"):
            name = "平均分" if constraint["measure"] == "mean" else "路率"
            notes.append((f"{constraint['year']} 年 {constraint['group']} {name}",
                          f"目标 {constraint['target']:g}，单项上界 {constraint['attainable']:.6f}，缺口 {constraint['gap']:.6f}"))
    if assessment:
        fees = assessment["funding"]
        notes.extend([
            ("研究考核口径", assessment["label"] + "。按可评车道公里逐年核验，标准等级另列。"),
            ("核验依据", "采用原精度计算的逐单元优等或优良车道米。看板为试算快照，手工改数后须重新试算。"),
            ("研究考核摘要", assessment["digest"]),
            ("仅为路率新增（元）", fees["indicator_only_yuan"]),
            ("放宽路率后工程基准（元）", fees["base_yuan"]),
            ("同条件路率增量（元）", fees["increment_yuan"]),
            ("待核预处理单元", assessment["pending_pretreatment"]),
        ])
        from .assessment_v1 import route_watch
        for route in route_watch(assessment):
            value = f"{route['rate_pct']:.3f}%" if route["rate_pct"] is not None else "暂无可评里程"
            notes.append((f"{route['year']} 年分路线提示 · {route['route_id']}",
                          f"{route['management_unit']}。可评路率 {value}，未评 {route['unknown_m']/1000:.3f} 车道公里，"
                          f"全清册上界 {route['gross_hi_pct']:.3f}%。仅供复核，未设置分路线保底。"))
        notes.append(("计划处治类别", "年度预防与修复里程、费用按当年工法分别汇总。同一单元复养时类别可改变。"))
        notes.append(("养护情景PQI差值", "同年试排后 PQI 减去无新增养护 PQI，含前期措施的剩余作用。缺测留空，分项回升只在实施年列出。"))
        selected = {point["method_id"] for row in rows for point in row["yearly"] if point.get("method_id")}
        for method in sorted(selected | set(assessment.get("unpriced_methods",()))):
            spec = assessment.get("methods",{}).get(method)
            if spec:
                notes.append((spec["name"] + " · 试算依据", _price_note(spec) +
                              f"。寿命情景 {spec['life_years'][0]} 至 {spec['life_years'][1]} 年，"
                              + _EFFECT_BASIS.get(spec.get("recovery_basis"), "回升待核") + "。"))
        if (forecast := assessment.get("forecast")):
            notes.extend([("规划自然模型", forecast["long_model"]), ("首年短期复核模型", forecast["short_model"]),
                          ("首年同口径比较车道米", forecast["matched_m"]),
                          ("首年过线分歧车道米", forecast["disagreement_m"]),
                          ("预测输入摘要", forecast["input_digest"]),
                          ("复核用途", "短期过线概率取自分项联合抽样，未作本项目独立校准。缺项范围不进入达标分母。")])
        for item in assessment["years"]:
            notes.append((f"{item['year']} 年研究口径车道米",
                          f"优等或优良 {item['good_m']:,.3f}，可评 {item['evaluated_m']:,.3f}，"
                          f"最低要求 {item['required_m'] if item['required_m'] is not None else '待核'}，"
                          f"未评 {item['unknown_m']:,.3f}。"))
    if unified:
        notes.extend(_forecast_notes(meta))
    _style_cell(ws4.cell(1, 1, "项目"), font=_HEADER_FONT, fill=_FILL_BASE)
    _style_cell(ws4.cell(1, 2, "取值 / 说明"), font=_HEADER_FONT, fill=_FILL_BASE)
    for r_i, (k, v) in enumerate(notes, start=2):
        _style_cell(ws4.cell(r_i, 1, k), font=_BOLD_FONT, align="left")
        _style_cell(ws4.cell(r_i, 2, _safe_text(v)), align="left")
        if k == "折现现值合计（元）" and v is not None:
            ws4.cell(r_i, 2, f"=ROUND('年度目标与资金看板'!AC{tot_r},2)").number_format = "#,##0.00"
        if k == "最优性差距" and v is not None:
            ws4.cell(r_i, 2).number_format = "0.000000%"
    review_header = len(notes) + 3
    for column, title in enumerate(("明细单元编号", "安全复核状态", "路线编号", "起点桩号", "终点桩号",
                                    "结构专项", "质量隔离", "水泥路面", "拟安排年度", "等级来源"), 1):
        _style_cell(ws4.cell(review_header, column, title), font=_HEADER_FONT, fill=_FILL_BASE)
    for item in rows:
        status = item.get("safety_status") or safety_status_for_row(item)
        cement = item.get("pavement_type") == "cement"
        if status == "正常" and not (cement or item.get("is_special") or item.get("quarantined")):
            continue
        ws4.append([_safe_text(value) for value in (item.get("segment_id"), status, item.get("route_id"),
                    item.get("start_stake"), item.get("end_stake"), "是" if item.get("is_special") else None,
                    "是" if item.get("quarantined") else None, "是" if cement else None,
                    item.get("scheduled_year"), _grade_origin(item))])
    if ws4.max_row > review_header:
        ws4.auto_filter.ref = f"A{review_header}:J{ws4.max_row}"
    if n_rows:
        ws4["B8"] = f"=ROUND('年度目标与资金看板'!H{tot_r}*10000,2)"
        ws4["B9"] = f"='年度目标与资金看板'!E{tot_r}"
        ws4["B8"].number_format = "#,##0.00"
        ws4["B9"].number_format = "#,##0.000"

    # Set clean column widths across all sheets.
    for ws in (ws1, ws2, ws3, ws4):
        for col in range(1, ws.max_column+1):
            letter = get_column_letter(col)
            ws.column_dimensions[letter].width = 16 if ws is not ws4 else (36 if letter == "A" else 88 if letter == "B" else 20)
    ws1.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{last_row}"
    if assessment:
        ws2.column_dimensions["K"].width = 36
        for col in range(col_l2_gap+1, len(headers)+1):
            ws1.column_dimensions[get_column_letter(col)].width = (
                48 if col >= first_effect and (col-first_effect)%len(_EFFECT_FIELDS)>=2 else 27)
    for i, (key, _) in enumerate(ENGINEERING_COLUMNS, col_extra):
        if key.endswith("_locator") or key in ("change_note", "verification_note", "distress_summary"):
            ws1.column_dimensions[get_column_letter(i)].width = 48
    ws1.column_dimensions[get_column_letter(col_l2_gap)].width = 48
    ws1.row_dimensions[1].height = 45
    ws2.row_dimensions[1].height = 45
    ws2.column_dimensions["B"].width = 34
    ws2.freeze_panes = "C2"
    ws3.freeze_panes = "C3"
    for idx in (10, 11, 17, 19):
        ws4.row_dimensions[idx].height = 60

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_template_csv(template_library: dict) -> bytes:
    """Export all years of the unified schedule as UTF-8-SIG CSV."""
    years = _checked_years(template_library)
    h = len(years)
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    headers = [
        "路线编号", "路幅/方向", "车道", "公路等级", "行政类别",
        "起点桩号", "终点桩号", "路段长度（m）", "路面类型", "管养单位",
        "现状MQI", "现状SCI", "现状PQI", "现状PCI",
    ]
    for y in years:
        headers.extend([
            f"{y}年初始PCI", f"{y}年段落划分", f"{y}年详细措施",
            f"{y}年实施养护里程（m）", f"{y}年投入资金（元）", f"{y}年设计后PCI",
        ])
    for y in years:
        headers.append(f"{y}年设计后PQI")
    for y in years:
        headers.append(f"{y}年设计后MQI")
    headers.extend(title for _, title in (*CSV_COMPONENTS, *ENGINEERING_COLUMNS))
    headers.extend([f"{h}年累计养护里程（m）", f"{h}年累计投入资金（元）", "期末PQI等级", "L2核验与待补项"])
    assessment = template_library.get("metadata", {}).get("assessment")
    if assessment:
        headers.append("研究考核口径")
        headers.extend(f"{y}年研究口径达标车道米" for y in years)
        if assessment.get("forecast"):
            headers.extend(_REVIEW_HEADERS)
        headers.extend(f"{y}年{field}" for y in years for field in _EFFECT_FIELDS)
    writer.writerow(headers)

    for item in template_library["unit_schedule"]:
        row = [
            _safe_text(item.get("route_id")), _safe_text(item.get("direction")),
            _safe_text(item.get("lane")), _safe_text(item.get("highway_grade")),
            _safe_text(item.get("admin_class")), _safe_text(item.get("start_stake")),
            _safe_text(item.get("end_stake")), item.get("length_m"),
            _surface(item),
            _safe_text(item.get("management_unit")),
            item.get("baseline_mqi"), item.get("baseline_sci"),
            item.get("baseline_pqi"), item.get("baseline_pci"),
        ]
        for t in range(h):
            yr = item["yearly"][t]
            row.extend([
                yr.get("initial_pci"), _safe_text(_demand_text(item, yr)),
                _safe_text(yr.get("action_name")), yr.get("treated_length_m"),
                yr.get("spend_yuan"), f"{_design_pci(yr):.16g}" if _design_pci(yr) is not None else None,
            ])
        for t in range(h):
            row.append(item["yearly"][t].get("post_pqi"))
        for t in range(h):
            row.append(item["yearly"][t].get("post_mqi"))
        row.extend(_safe_text(item.get(k)) for k, _ in CSV_COMPONENTS)
        row.extend(_engineering_values(item))
        row.extend([
            item.get("total_treated_m"), item.get("total_spend_yuan"),
            _safe_text(item.get("end_pqi_grade")),
            _safe_text(_verification_text(item)),
        ])
        if assessment:
            row.append(assessment["label"])
            row.extend(yr.get("assessment_good_m") for yr in item["yearly"])
            if assessment.get("forecast"):
                row.extend(_review_values(item))
            for point in item["yearly"]:
                row.extend(_safe_text(v) for v in _effect_values(item,point,assessment))
        writer.writerow(row)
    return stream.getvalue().encode("utf-8-sig")
