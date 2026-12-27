"""Universal decision-template formatter and live-formula Excel (.xlsx) / CSV exporter."""
import csv
from collections import defaultdict
from io import BytesIO, StringIO
from math import isfinite

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import load_config, validate_horizon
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
)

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
    return _safe_num(series[t]) if series is not None and t < len(series) else None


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
                round(goal_sum / goal_support, 2) if goal_support else None)

    rate, rate_lo, rate_hi, target = aggregate("percent", "target_percent")
    mean, mean_lo, mean_hi, target_mean = aggregate("mean", "target_mean")
    if checks:
        status = "fail" if "fail" in checks else "undetermined" if "undetermined" in checks else "pass"
    return dict(
        metric=metric, rate_label="优等/优良路率", total_m=total if rows else None,
        evaluated_m=measured if rows else None, unknown_m=total-measured if rows else None,
        coverage_pct=round(100*measured/total, 2) if total else None,
        rate_pct=rate, rate_lo_pct=rate_lo, rate_hi_pct=rate_hi, target_rate_pct=target,
        mean_lo=mean_lo, mean_hi=mean_hi, kpi_status=status or "undetermined",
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
    if item.get("l2_missing"):
        return "；".join(item["l2_missing"])
    return "无" if item.get("l2_verified") and not item.get("excluded_reason") else "待核"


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
            "unit_schedule": result.unit_schedule,
            "metadata": result.metadata,
        }

    # Generic adapter for v3, v4, regional_library, or L1 fallback outputs.
    metrics = dict(metrics or {})
    rows = list(rows or [])
    origin = int(as_of_year or metrics.get("as_of_year") or metrics.get("origin") or 2025)
    source_years = metrics.get("years") or []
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
        grade_raw = r.get("highway_grade") or ("expressway" if metrics.get("decision_version") in ("v3", "v4") else None)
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
            })

        raw_l2 = _verification_gaps(r)
        pave_raw = str(r.get("pavement_type") or r.get("raw_pavement_label") or "unknown")
        unit_schedule.append({
            "segment_id": str(r.get("segment_id") or r.get("section_id") or f"ROW_{idx:04d}"),
            "route_id": route_id,
            "direction": direction,
            "lane": lane,
            "highway_grade": grade_label,
            "highway_grade_code": grade_code,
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
            "baseline_mqi": _safe_num(r.get("baseline_mqi")),
            "baseline_sci": _safe_num(r.get("baseline_sci")),
            "baseline_pqi": _safe_num(r.get("baseline_pqi")),
            "baseline_pci": base_pci,
            "baseline_rqi": _safe_num(r.get("baseline_rqi")),
            "baseline_rdi": _safe_num(r.get("baseline_rdi")),
            "baseline_sri": _safe_num(r.get("baseline_sri")),
            "baseline_pbi": _safe_num(r.get("baseline_pbi")),
            "baseline_pwi": _safe_num(r.get("baseline_pwi")),
            "baseline_bci": _safe_num(r.get("baseline_bci")),
            "baseline_tci": _safe_num(r.get("baseline_tci")),
            "safety_recheck": bool(r.get("safety_recheck", False)),
            "is_special": bool(r.get("is_special", False)),
            "quarantined": bool(r.get("quarantined") or r.get("quality_blocked")),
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
            "threshold_summary": str(metrics.get("strategy") or "约束试排"),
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
    return {
        "template_version": "decision_template_v1",
        "as_of_year": origin,
        "horizon_years": h,
        "years": years,
        "mode": str(metrics.get("mode") or metrics.get("model") or "legacy_adapter"),
        "decay_model": str(metrics.get("decay_model") or "not_specified"),
        "solver_status": str(metrics.get("solver_status") or "complete"),
        "mip_gap": _safe_num(metrics.get("mip_gap")),
        "total_budget_yuan": _first_num(metrics.get("effective_budget_yuan"), metrics.get("budget_yuan"),
                                        metrics.get("total_yuan")),
        "total_spend_yuan": total_spend,
        "total_treated_km": round(sum(y["treated_km"] for y in yearly_panel), 3),
        "scheduled_sections": int(metrics.get("scheduled_sections") or sum(y["sections"] for y in yearly_panel)),
        "yearly_panel": yearly_panel,
        "group_assessments": list(assessments),
        "admin_summary": admin_sum,
        "unit_schedule": unit_schedule,
        "metadata": dict(cfg["metadata"]) | {
            "source_decision_version": str(metrics.get("decision_version") or "v3"),
            "metric": metric,
            "plan_level": str(metrics.get("plan_level") or "L2"),
        },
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
    col_end_grade = col_cursor + 3
    col_l2_gap = col_cursor + 4
    headers.extend([
        f"{h}年累计养护里程（m）", f"{h}年累计投入资金（元）",
        "主要措施大类", "期末PQI等级", "L2核验与待补项",
    ])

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
            _safe_text(item.get("raw_pavement_label") or item.get("pavement_type")),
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
            ws1.cell(r_offset, ym["demand"], _safe_text(yrec.get("demand_class")))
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
            pci_ref = f"{get_column_letter(year_col_map[y]['post_pci'])}{r_offset}"
            pqi_ref = f"{get_column_letter(pqi_col)}{r_offset}"
            pqi = _pqi_formula(item, yrec, r_offset, pci_ref, profiles)
            mqi = _mqi_formula(item, yrec, r_offset, pqi_ref, mqi_weights)
            _style_cell(ws1.cell(r_offset, pqi_col, pqi), num_fmt="0.00")
            _style_cell(ws1.cell(r_offset, mqi_col, mqi), num_fmt="0.00")

        # Live row totals across the H planning years.
        ws1.cell(r_offset, col_tot_m, f"=SUM({','.join(m_sum_refs)})")
        _style_cell(ws1.cell(r_offset, col_tot_m), num_fmt="#,##0")
        ws1.cell(r_offset, col_tot_yuan, f"=SUM({','.join(yuan_sum_refs)})")
        _style_cell(ws1.cell(r_offset, col_tot_yuan), num_fmt="#,##0.00")
        if main_cat == "无需养护" and not item.get("scheduled_year"):
            main_cat = _safe_text(item.get("scheduled_method_name") or main_cat)
        ws1.cell(r_offset, col_cat_flag, main_cat)
        _style_cell(ws1.cell(r_offset, col_cat_flag))

        end_pqi_ref = f"{get_column_letter(post_pqi_cols[years[-1]])}{r_offset}"
        ws1.cell(
            r_offset, col_end_grade,
            f'=IF({end_pqi_ref}="","待核",IF({end_pqi_ref}>=90,"优",IF({end_pqi_ref}>=80,"良",IF({end_pqi_ref}>=70,"中",IF({end_pqi_ref}>=60,"次","差")))))',
        )
        _style_cell(ws1.cell(r_offset, col_end_grade))
        gap_txt = _verification_text(item)
        ws1.cell(r_offset, col_l2_gap, _safe_text(gap_txt))
        _style_cell(ws1.cell(r_offset, col_l2_gap), align="left")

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
    ]
    for c_idx, title in enumerate(panel_headers, 1):
        _style_cell(ws2.cell(1, c_idx, title), font=_HEADER_FONT, fill=_FILL_BASE)

    cat_col = get_column_letter(col_cat_flag)
    cat_rng = f"'养护项目库明细'!${cat_col}$2:${cat_col}${last_row}"
    for idx_y, yp in enumerate(template_library["yearly_panel"], start=2):
        y = yp["year"]
        ym = year_col_map[y]
        # Older ledgers contain selected work only. Their reported network KPIs
        # cannot be reconstructed from that subset.
        if n_rows and meta.get("grade_cutoffs"):
            rate, lower, upper, mean = _dashboard_scores(
                last_row, post_pqi_cols[y], ym["demand"], template_library["admin_summary"]["grade_columns"],
                meta["grade_cutoffs"], idx_y,
            )
        else:
            rate, lower, upper, mean = (yp.get(k) for k in ("rate_pct", "rate_lo_pct", "rate_hi_pct", f"mean_{metric.lower()}"))
        tm_rng = f"'养护项目库明细'!${get_column_letter(ym['treated_m'])}$2:${get_column_letter(ym['treated_m'])}${last_row}"
        cost_rng = f"'养护项目库明细'!${get_column_letter(ym['spend_yuan'])}$2:${get_column_letter(ym['spend_yuan'])}${last_row}"
        additional = yp.get("additional_budget_needed_yuan")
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
            _safe_text(yp.get("rate_label") or "优良路率"),
            rate, lower, upper,
            yp.get("target_rate_pct"),
            mean,
            {"pass": "达标", "fail": "未达标", "undetermined": "待判定"}.get(yp.get("kpi_status"), "待判定"),
            yp.get("shortfall_pp"),
            "未反演" if additional is None else "不可达" if additional == "infeasible" else additional / 10000,
        ]
        for c_idx, v in enumerate(vals, 1):
            fmt = "0.000" if c_idx in (5, 6, 7) else ("0.00" if c_idx in (8, 9, 10, 12, 13, 14, 15, 16, 18, 19) else None)
            _style_cell(ws2.cell(idx_y, c_idx, v), num_fmt=fmt)

    tot_r = len(template_library["yearly_panel"]) + 2
    ws2.cell(tot_r, 1, f"{h}年合计")
    # Each counterfactual holds prior years fixed. These increases are not additive.
    ws2.cell(tot_r, 19, "—")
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
    notes = [
        ("项目库模板版本", template_library.get("template_version")),
        ("起报年份", template_library.get("as_of_year")),
        ("规划年限", f"{h} 年（{years[0]}–{years[-1]}）"),
        ("排程模式", template_library.get("mode")),
        ("衰减模型", template_library.get("decay_model")),
        ("总预算上限（元）", template_library.get("total_budget_yuan") if template_library.get("total_budget_yuan") is not None else "未设硬上限"),
        ("规划期拟投入总额（元）", template_library.get("total_spend_yuan")),
        ("规划期拟养护总里程（km）", template_library.get("total_treated_km")),
        ("合规与认识论声明", "本表为科研与工程辅助决策方案，参考单价不等于实际结算价，模型恢复曲线差值不等于因果养护效应，所有入选路段须经工程师 L2 现场复核与行政审批后方可实施。"),
        ("规范口径说明", "PQI 权重严格按《公路技术状况评定标准》JTG 5210-2018 表 7.4.3 区分公路等级与路面类型；路率考核按《公路养护技术标准》JTG 5110-2023 表 3.5.2 采用里程加权计算；水泥混凝土路段与桥隧构造物独立核查，不混入普通沥青路面计价。"),
        ("水泥路面独立核查单元数", meta.get("cement_isolated_units", 0)),
        ("桥隧/特殊结构专项核验单元数", meta.get("special_structure_units", 0)),
        ("质量隔离待复测单元数", meta.get("quarantined_units", 0)),
        ("自然路径外推", f"最早从第 {boundary+1} 年起按基期至末个预测点的平均年变化外推。"
         if boundary is not None else "未使用路径外推"),
        ("计算说明", "单元在规划期内最多安排一次。年度判定、目标缺口与追加预算按原方案求解，调整排程后需重新求解。"),
    ]
    _style_cell(ws4.cell(1, 1, "项目"), font=_HEADER_FONT, fill=_FILL_BASE)
    _style_cell(ws4.cell(1, 2, "取值 / 说明"), font=_HEADER_FONT, fill=_FILL_BASE)
    for r_i, (k, v) in enumerate(notes, start=2):
        _style_cell(ws4.cell(r_i, 1, k), font=_BOLD_FONT, align="left")
        _style_cell(ws4.cell(r_i, 2, _safe_text(v)), align="left")
    if n_rows:
        ws4["B8"] = f"=ROUND('年度目标与资金看板'!H{tot_r}*10000,2)"
        ws4["B9"] = f"='年度目标与资金看板'!E{tot_r}"
        ws4["B8"].number_format = "#,##0.00"
        ws4["B9"].number_format = "#,##0.000"

    # Set clean column widths across all sheets.
    for ws in (ws1, ws2, ws3, ws4):
        for col in range(1, ws.max_column+1):
            letter = get_column_letter(col)
            ws.column_dimensions[letter].width = 16 if ws is not ws4 else (28 if letter == "A" else 88)
    ws1.row_dimensions[1].height = 45
    ws2.row_dimensions[1].height = 45
    ws2.column_dimensions["B"].width = 34
    ws2.freeze_panes = "C2"
    ws3.freeze_panes = "C3"
    for idx in (10, 11, 16):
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
    headers.extend([f"{h}年累计养护里程（m）", f"{h}年累计投入资金（元）", "期末PQI等级", "L2核验与待补项"])
    writer.writerow(headers)

    for item in template_library["unit_schedule"]:
        row = [
            _safe_text(item.get("route_id")), _safe_text(item.get("direction")),
            _safe_text(item.get("lane")), _safe_text(item.get("highway_grade")),
            _safe_text(item.get("admin_class")), _safe_text(item.get("start_stake")),
            _safe_text(item.get("end_stake")), item.get("length_m"),
            _safe_text(item.get("raw_pavement_label") or item.get("pavement_type")),
            _safe_text(item.get("management_unit")),
            item.get("baseline_mqi"), item.get("baseline_sci"),
            item.get("baseline_pqi"), item.get("baseline_pci"),
        ]
        for t in range(h):
            yr = item["yearly"][t]
            row.extend([
                yr.get("initial_pci"), _safe_text(yr.get("demand_class")),
                _safe_text(yr.get("action_name")), yr.get("treated_length_m"),
                yr.get("spend_yuan"), f"{_design_pci(yr):.16g}" if _design_pci(yr) is not None else None,
            ])
        for t in range(h):
            row.append(item["yearly"][t].get("post_pqi"))
        for t in range(h):
            row.append(item["yearly"][t].get("post_mqi"))
        row.extend([
            item.get("total_treated_m"), item.get("total_spend_yuan"),
            _safe_text(item.get("end_pqi_grade")),
            _safe_text(_verification_text(item)),
        ])
        writer.writerow(row)
    return stream.getvalue().encode("utf-8-sig")
