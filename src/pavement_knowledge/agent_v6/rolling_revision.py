"""Host-only revision of an immutable saved plan and local change accounting."""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
from io import StringIO

from ..agent_v5.library_store import csv_cell
from ..decision_v4_1.rolling_unified_planner import LockedYears
from .schemas import ScopeBinding


def _fen(row):
    return int((Decimal(str(row["total_spend_yuan"])) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def event_rows(rows):
    """Give each renewal a separate audit row, keeping the physical unit identity."""
    for row in rows:
        if not row.get("interventions"):
            yield row
            continue
        for n, action in enumerate(row["interventions"]):
            name = action.get("scheduled_method_name") or next((
                r["action_name"] for r in row.get("yearly",()) if r["year"] == action["year"]), None)
            yield dict(row | action, total_spend_yuan=action["nominal_yuan"],
                       scheduled_method_name=name or action.get("scheduled_method_id"), event_ordinal=n)


def _by_lane(rows):
    lanes = defaultdict(list)
    years = Counter()
    for r in event_rows(rows):
        if r.get("scheduled_year") is None:
            continue
        if not r["start_m"] < r["end_m"]:
            raise ValueError("原版安排包含无效桩号，无法按里程对照。")
        key = tuple(str(r.get(k) or "") for k in ("route_id", "route_name", "management_unit", "direction", "lane"))
        # Known duplicate stationing must never merge two physically ambiguous units.
        identity = str(r["segment_id"]) if r.get("interval_conflict") else ""
        lanes[key + (identity,r.get("event_ordinal",0))].append(r)
        years[int(r["scheduled_year"])] += _fen(r)
    for group in lanes.values():
        group.sort(key=lambda r: r["start_m"])
        if any(a["end_m"] > b["start_m"] for a, b in zip(group, group[1:])):
            raise ValueError("同一路线方向车道有重叠施工单元，请先核对原表。")
    return lanes, years


def _parts(rows, boundaries):
    """Allocate to the union grid in cents. Charge a mobilization at its original start."""
    i = 0
    for lo, hi in zip(boundaries, boundaries[1:]):
        while i < len(rows) and rows[i]["end_m"] <= lo:
            i += 1
        if i == len(rows) or rows[i]["start_m"] > lo:
            yield {}, 0
            continue
        row = rows[i]
        start, end = row["start_m"], row["end_m"]
        setup = round((row.get("setup_yuan") or 0) * 100)
        variable = _fen(row) - setup
        def accrued(x):
            return round(variable * (x-start) / (end-start))
        yield row, accrued(hi) - accrued(lo) + (setup if start == lo else 0)


def _change(x, y, delta):
    if not x:
        return "新增安排"
    if not y:
        return "转入储备"
    if x["scheduled_year"] != y["scheduled_year"]:
        return "前移" if x["scheduled_year"] > y["scheduled_year"] else "延后"
    if (x.get("scheduled_method_id"), x.get("scheduled_method_name")) != (
            y.get("scheduled_method_id"), y.get("scheduled_method_name")):
        return "工法变更"
    return "费用调整" if delta else None


def compare(before, after, years=()):
    """Reconcile section splits and partial exits on actual route / lane intervals."""
    left, original = _by_lane(before)
    right, revised = _by_lane(after)
    changes = []
    counts = Counter()
    lengths = Counter()
    for key in sorted(left.keys() | right.keys()):
        a, b = left.get(key, []), right.get(key, [])
        points = sorted({r[k] for r in a+b for k in ("start_m", "end_m")})
        for lo, hi, (x, old), (y, new) in zip(points[:-1], points[1:], _parts(a, points), _parts(b, points), strict=True):
            if not x and not y:
                continue
            change = _change(x, y, new-old)
            if not change:
                continue
            counts[change] += 1
            lengths[change] += hi-lo
            changes.append(dict(route_id=key[0], route_name=key[1], management_unit=key[2], direction=key[3],
                lane=key[4], start_m=lo, end_m=hi, length_m=round(hi-lo, 3), change=change,
                previous_section=x.get("construction_section_id"), current_section=y.get("construction_section_id"),
                previous_year=x.get("scheduled_year"), current_year=y.get("scheduled_year"),
                previous_method=x.get("scheduled_method_name"), current_method=y.get("scheduled_method_name"),
                previous_yuan=old/100, current_yuan=new/100, delta_yuan=(new-old)/100,
                interval_review=bool(key[5])))
    total = sum(revised.values()) - sum(original.values())
    if sum(round(r["delta_yuan"]*100) for r in changes) != total:
        raise ValueError("分段差额与年度现金支出不符。")
    annual = [dict(year=y, previous_yuan=original[y]/100, current_yuan=revised[y]/100,
                   delta_yuan=(revised[y]-original[y])/100)
              for y in sorted(set(years) | original.keys() | revised.keys())]
    return dict(count=len(changes), counts=dict(counts), length_m={k: round(v, 3) for k, v in lengths.items()},
                annual=annual, spend_change_yuan=total/100, rows=changes)


def changes_csv(diff):
    names = dict(change="调整类型", route_id="路线标识", route_name="路线名称", management_unit="管养单位", direction="方向",
        lane="车道", start_m="起点（米）", end_m="终点（米）", length_m="对照长度（米）", previous_section="原连续施工段",
        current_section="现连续施工段", previous_year="原实施年", current_year="现实施年", previous_method="原工法",
        current_method="现工法", previous_yuan="原名义支出（元）", current_yuan="现名义支出（元）",
        delta_yuan="名义增减（元）", interval_review="桩号重叠需核对")
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(names.values())
    for row in diff["rows"]:
        writer.writerow(csv_cell(row[k]) if k != "interval_review" else
                                                      ("是" if row[k] else "否") for k in names)
    return output.getvalue().encode("utf-8-sig")


def _signature(rows, through):
    """Do not silently accept a changed unit geometry, cost or intervention in locked years."""
    keys = ("segment_id", "route_id", "direction", "lane", "start_m", "end_m", "scheduled_year",
            "scheduled_method_id", "total_spend_yuan", "area_m2")
    return Counter(tuple(r.get(k) for k in keys) for r in event_rows(rows)
                   if r.get("scheduled_year") is not None and r["scheduled_year"] <= through)


def remaining(rows, through):
    """Discard elapsed plans, without treating them as either completed or unpaid work."""
    out = []
    for row in rows:
        if row.get("interventions"):
            future = [a for a in row["interventions"] if a["year"] > through]
            if future:
                out.append(row | {"interventions":future})
        elif row.get("scheduled_year") and row["scheduled_year"]>through:
            out.append(row)
    return out


def revise(adapter, parent, rows, controls, now, *, latest_origin=None):
    from .rolling_library import business_metrics, forecast_binding

    binding = forecast_binding(parent)
    h, previous = parent["horizon_years"], parent["origin"]
    refresh = latest_origin is not None
    origin = latest_origin if refresh else previous
    count, caps = controls.lock_years, controls.annual_caps_yuan
    total = controls.total_budget_yuan
    strict = bool(parent.get("assessment_rule") and parent.get("policy_mode") == "target_inversion")
    if (parent.get("decision_version") != "v4_1" or parent.get("model") != "rolling_unified_v4_1"
            or (not strict and parent.get("policy_mode") != "unified_milp") or not parent.get("advisory_only")
            or not parent.get("not_administrative_approval") or parent.get("is_counterfactual")
            or parent.get("execution_mode") == "counterfactual" or not parent.get("scheduled_sections")):
        raise ValueError("请从已保存的多期预算优化方案开始调整。")
    if refresh and (not strict or origin <= previous or count > max(0,previous+h-origin)):
        raise ValueError("更新基年时只可锁定原方案仍在未来的重叠年度。")
    if count >= h or len(caps) != h or (h < 2 and not refresh):
        raise ValueError("请逐年填写上限并至少保留一个可调整年份。")
    if any(v is not None and v < 0 for v in [total, *caps]):
        raise ValueError("预算和年度上限不能为负数。")
    through = origin + count
    elapsed = 0.
    if refresh:
        elapsed = round(sum(p["spend_yuan"] for p in parent["yearly_panel"] if p["year"]<=origin),2)
        rows = remaining(rows,origin)
    frozen = None
    if count:
        prefix = [p for p in parent["yearly_panel"] if origin < p["year"] <= through]
        if (any(cap is not None and p["spend_yuan"] > cap for p, cap in zip(prefix, caps[:count], strict=True))
                or total is not None and round(sum(p["spend_yuan"] for p in prefix), 2) > total):
            raise ValueError("新预算低于锁定年度的原定支出，请核对总额和分年上限。")
        choices = frozenset((r["segment_id"], r["scheduled_year"]-origin-1, r["scheduled_method_id"])
                            for r in event_rows(rows) if r.get("scheduled_year") is not None and r["scheduled_year"] <= through)
        frozen = LockedYears(count, choices)

    args = dict(library_years=h, total_budget_yuan=total, annual_caps_yuan=caps, policy_mode="unified_milp",
                include_ancillary_cost=parent["include_ancillary_cost"], decay_model=parent["decay_model"],
                metric="PQI", strategy=parent["strategy"])
    if strict:
        limited = total is not None or any(c is not None for c in caps)
        args.update(policy_mode="target_inversion", assessment_rule=parent["assessment_rule"],
                    funding_basis="capped" if limited else "minimum")
        if not limited:
            args.pop("annual_caps_yuan")
            args.pop("total_budget_yuan")
    for key in ("target_good_rate", "target_pqi", "rate_cutoff"):
        if parent.get(key) is not None:
            args[key] = parent[key]
    scope = ScopeBinding.model_validate(parent["preview_scope"])
    commission = scope.commission()
    if commission.pop("origin") != previous or h != scope.horizon_years:
        raise ValueError("保存的规划范围与基年不一致。")
    prior = dict(commission, as_of_year=origin, horizon_years=h, metric="PQI")
    rerun = adapter.execute("generate_maintenance_plan", args, prior, locked=frozen)
    m = rerun.metrics
    current = forecast_binding(m)
    if current:
        m = business_metrics(m)
    if bool(current) != bool(binding) or (not refresh and current != binding):
        raise ValueError("原版与调整版的统一预测绑定不一致。")
    if refresh:
        if (m["origin"] != origin or m["data_version"] != controls.expected_data_version
                or m["parameter_version"] != controls.expected_parameter_version
                or m.get("assessment_rule") != parent.get("assessment_rule")):
            raise ValueError("更新基年后数据版本或考核口径不一致。")
    elif (m["data_version"] != parent["data_version"] or m["parameter_version"] != parent["parameter_version"]
            or m.get("forecast_model") != parent.get("forecast_model")
            or Counter(r["segment_id"] for r in rerun.rows) != Counter(r["segment_id"] for r in rows)):
        raise ValueError("数据、参数、预测模型或评定范围已变化，请按最新版本重新试排。")
    if count and _signature(rows, through) != _signature(rerun.rows, through):
        raise ValueError("锁定方案的工程量、工法或金额有变化，请核对原版。")
    if (m["annual_caps_yuan"] != caps or total is not None and m["total_budget_yuan"] != total
            or m["effective_budget_yuan"] is not None and m["spend_yuan"] > m["effective_budget_yuan"] + .01
            or any(c is not None and p["spend_yuan"] > c + .01 for p, c in zip(m["yearly_panel"], caps, strict=True))):
        raise ValueError("实际生效的资金约束与调整要求不符，请核对。")
    scope_data = dict(prior, budget_yuan=m["total_budget_yuan"], policy_mode=m["policy_mode"],
                      strategy=m["strategy"], decay_model=m["decay_model"])
    summary = dict(m, project_id=parent["project_id"], route_id=scope.route, created_at=now,
                   horizon=h, years=m["yearly_panel"], total_yuan=m["total_budget_yuan"],
                   unit_count=len(rows), source_parameter_version=m["parameter_version"],
                   source_session_id=parent.get("source_session_id"), parent_library_id=parent["id"],
                   locked_through_year=through if count else None, revision_mode="carry" if count else "rebuild",
                   preview_scope=ScopeBinding.model_validate(scope_data).summary())
    diff = compare(rows, rerun.rows, m["years"])
    if refresh:
        summary.update(previous_origin=previous, revision_mode="new_inspection", elapsed_planned_yuan=elapsed,
                       previous_data_version=parent["data_version"], actual_execution_known=False)
    if round(m["spend_yuan"] - parent["spend_yuan"] + elapsed, 2) != diff["spend_change_yuan"]:
        raise ValueError("项目库金额和逐段变更金额不一致。")
    summary["change_counts"] = diff["counts"]
    summary["spend_change_yuan"] = diff["spend_change_yuan"]
    return summary, rerun.rows, diff


def page(changes, offset=0, limit=100):
    return changes | {"offset": offset, "rows": changes["rows"][offset:offset+limit]}
