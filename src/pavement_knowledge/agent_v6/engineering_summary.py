"""Unit-grain aggregations computed locally before preview pagination."""
from collections import defaultdict
from math import fsum, isfinite

from ..decision_v4_1.engineering import charge_rows, route_identity


def route_mapping(rows):
    names = defaultdict(set)
    for row in rows:
        code, name = route_identity(row["route"], row.get("route_name"), row.get("route_code"))
        names[code, name, row["route"]].add(row.get("year", row.get("source_year")))
    mapping = [dict(route_code=code, route_name=name, route=rid, years=sorted(years))
               for (code, name, rid), years in sorted(names.items())]
    return dict(route_mapping=mapping, route_code_count=len({r["route_code"] for r in mapping}),
                management_section_count=len(mapping))


def measured_overview(rows):
    """One annual score version at a time. Unknown lengths are never silently assigned 100 m."""
    def summarize(items):
        values, missing_geometry = [], 0
        for row in items:
            value = row.get("value")
            if value is None or not isfinite(value) or row.get("quality_blocked"):
                continue
            lo, hi = row.get("start_m"), row.get("end_m")
            if lo is None or hi is None or not isfinite(hi-lo) or hi <= lo:
                missing_geometry += 1
                continue
            values.append((value, hi-lo, row))
        total = fsum(length for _, length, _ in values)
        def pct(cutoff):
            return round(100*fsum(d for v, d, _ in values if v >= cutoff)/total, 6) if total else None
        worst = min(values, key=lambda x: (x[0], x[2]["start_m"]), default=None)
        low = {k: worst[2].get(k) for k in ("value", "direction", "lane", "start_m", "end_m")} if worst else None
        return dict(evaluated_m=round(total, 4), geometry_missing_count=missing_geometry, worst=low,
                    evaluated_units=len(values), assessed_units=len(items),
                    weighted_mean=round(fsum(v*d for v, d, _ in values)/total, 8) if total else None,
                    excellent_rate_pct=pct(90), good_rate_pct=pct(80),
                    below_80_units=sum(v < 80 for v, _, _ in values), below_90_units=sum(v < 90 for v, _, _ in values))
    groups = defaultdict(list)
    for row in rows:
        code, name = route_identity(row["route"], row.get("route_name"), row.get("route_code"))
        groups[row["year"], row.get("score_version") or "", row["metric"], code, name, row["route"]].append(row)
    result = {}
    if len({key[:3] for key in groups}) == 1:
        result.update(summarize(rows))
    result["route_summary"] = [dict(year=y, score_version=v or None, metric=metric, route_code=code, route_name=name,
                                    route=rid, **summarize(items))
                               for (y, v, metric, code, name, rid), items in sorted(groups.items())]
    return result


def plan_overview(rows):
    by_route = defaultdict(list)
    for row in rows:
        by_route[row["route_code"], row["route_name"], row["route_id"]].append(row)
    output = []
    for (code, name, route), items in sorted(by_route.items()):
        scheduled = [item for item in items if item["scheduled_year"]]
        charges = charge_rows(scheduled)
        output.append(dict(route_code=code, route_name=name, route=route, assessed_units=len(items),
                           scheduled_units=len(scheduled), scheduled_sections=len({r["construction_section_id"] for r in charges}),
                           length_m=round(fsum(r["length_m"]*len(r.get("interventions") or [r]) for r in scheduled),2),
                           area_m2=round(fsum(r["area_m2"] for r in charges),2),
                           nominal_yuan=round(fsum(r["nominal_yuan"] for r in scheduled), 2),
                           preventive_units=sum(r["preventive_treated_m"] > 0 for r in scheduled),
                           rehab_units=sum(r["rehab_treated_m"] > 0 for r in scheduled)))
    return output


def cost_breakdown(rows):
    """Reconcile row-rounded charges to the cent. Unpriced preparation remains unknown."""
    work = charge_rows(rows)
    def area_charge(field):
        return round(fsum(r["area_m2"] * r[field] for r in work), 2)
    marking, cleaning = area_charge("marking_yuan_m2"), area_charge("cleaning_yuan_m2")
    # Allocate the rounding remainder of the combined variable charge to the main treatment.
    return dict(primary_yuan=round(fsum(r["variable_cost_yuan"] for r in work) - marking - cleaning, 2),
                marking_yuan=marking, cleaning_yuan=cleaning, pretreatment_yuan=None,
                setup_yuan=round(fsum(r["setup_yuan"] for r in work), 2))


def funding_text(metrics):
    assessment = (metrics.get("template_metadata") or {}).get("assessment")
    if not assessment:
        return _funding_status_text(metrics)
    fees = assessment["funding"]
    lines = [f"按可评车道公里，{assessment['label']}，逐年核查。"]
    for key, label in (("indicator_only_yuan", "仅为路率所需的新增工程费"),
                       ("base_yuan", "保留现有工程条件、放宽路率的支出"),
                       ("increment_yuan", "同条件路率增量")):
        if fees.get(key) is not None:
            lines.append(f"{label} {fees[key]:,.2f} 元。")
    if fees.get("increment_yuan") is None and fees.get("increment_bounds_yuan"):
        lo, hi = fees["increment_bounds_yuan"]
        lines.append(f"同条件路率增量区间 {lo:,.2f} 至 {hi:,.2f} 元。")
    if exceptions := assessment.get("length_exceptions"):
        lines.append(f"其中 {len(exceptions)} 段按实体障碍物间短段试排，须现场核验。")
    if (forecast := assessment.get("forecast")) and forecast["matched_m"]:
        lines.append(f"首年双模型对照 {forecast['matched_m']/1000:.3f} 车道公里，其中 "
                     f"{forecast['disagreement_m']/1000:.3f} 车道公里过线判定有分歧，短期结果供逐段复核。")
    last = assessment["years"][-1]
    lines.append(f"{last['year']} 年可评 {last['evaluated_m']/1000:.3f}、未评 {last['unknown_m']/1000:.3f} 车道公里，"
                 f"全清册路率界 {last['gross_lo_pct']:.3f}% 至 {last['gross_hi_pct']:.3f}%。")
    if watch := metrics.get("route_watch"):
        worst = min(watch, key=lambda row: (row["upper_can_reach"], row["gross_hi_pct"]))
        rate = f"可评路率 {worst['rate_pct']:.2f}%" if worst["rate_pct"] is not None else "暂无可评里程"
        lines.append(f"未设置分路线保底。{worst['route_id']} {worst['year']} 年{rate}，"
                     f"该范围全清册上界 {worst['gross_hi_pct']:.2f}%，建议单列复核。")
    if metrics.get("scheduled_sections") == 0 and fees.get("indicator_only_yuan") == 0:
        lines.append("本次交付零新增核查单，保留日常养护与专项复核。")
    lines.append(_funding_status_text(metrics))
    return "".join(lines)


def _funding_status_text(metrics):
    status = metrics.get("funding_status")
    if not status:
        return ""
    if status == "minimum_verified":
        return f"逐年按可评里程复核通过，在当前工法、连片与安全优先约束下，最低名义投入 {metrics['minimum_required_yuan']:,.2f} 元。"
    if status == "feasible_bound":
        lower = metrics.get("funding_lower_bound_yuan")
        interval = f"已证下界 {lower:,.2f} 元。" if lower is not None else ""
        return "已找到逐年达标的可行方案，尚未证明投入最低。" + interval
    if status == "unresolved":
        return "尚缺可核验的完整解或价格，未证明最低资金，也不能据此判定目标不可达。"
    if status == "not_evaluable":
        return "部分年度或分组无可评里程，未给出最低资金。"
    limits = []
    for item in metrics.get("funding_constraints", []):
        if not item.get("gap") or item["gap"] < 1e-9:
            continue
        name, unit = ("平均 PQI", "分") if item["measure"] == "mean" else ("路率", "%")
        label = "可达上限" if item["ceiling_exact"] else "理论上界"
        limits.append(f"{item['year']} 年{name}{label} {item['attainable']:.4f}{unit}，缺 {item['gap']:.4f}"
                      + (" 分" if unit == "分" else " 个百分点"))
    reason = "当前资金上限内不可行" if status == "cap_infeasible" else "逐年目标在现有工程条件下无法同时满足"
    return reason + "。所列费用仅对应缺口试排。" + "。".join(limits[:6]) + ("。" if limits else "")


def yearly_text(metrics):
    panel = metrics.get("yearly_panel") or ()
    if not panel or metrics.get("policy_mode") not in ("target_inversion", "gradient_remediation"):
        return ""
    def fmt(n, suffix=""):
        return f"{n:.6f}{suffix}" if n is not None else "待核"
    lines = []
    for y in panel[:5]:
        condition = (f"平均 PQI {fmt(y.get('mean_pqi_exact', y.get('mean_pqi')))}，优良率 {fmt(y.get('good_rate_pct'), '%')}，"
                     f"优等率 {fmt(y.get('excellent_rate_pct'), '%')}")
        assessment = (metrics.get("template_metadata") or {}).get("assessment")
        if assessment:
            year = next(a for a in assessment["years"] if a["year"] == y["year"])
            condition = (f"研究路率 {fmt(year['rate_pct'], '%')}，无新增时 {fmt(year['natural_rate_pct'], '%')}，"
                         f"达标车道公里 {year['good_m']/1000:.3f}")
        if metrics.get("policy_mode") == "gradient_remediation":
            condition = y.get("threshold_summary", "")
            if "poor_remaining_m" in y:
                condition += f"，新增 {y['poor_new_m']/1000:.3f}，剩余 {y['poor_remaining_m']/1000:.3f} 车道公里"
        if y.get("unknown_m"):
            condition += f"，另有 {y['unknown_m']/1000:.3f} 车道公里未评定"
        lines.append(f"{y['year']} 年 {condition}，{y.get('sections', 0)} 个施工段，"
                     f"{y.get('treated_km', 0):.3f} 车道公里，{y.get('spend_yuan', 0):,.2f} 元。")
    if len(panel) > 5:
        lines.append("以上列出前五年，完整年度见规划看板。")
    return "\n" + "\n".join(lines)
