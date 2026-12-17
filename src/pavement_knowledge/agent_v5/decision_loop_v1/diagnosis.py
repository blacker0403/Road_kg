"""Upper bounds on addressable deficits and a ranked, source-linked evidence request."""
from collections import Counter, defaultdict

import numpy as np


def supply(paths, options):
    """Relax mutual exclusion across years, budget, carbon and length interactions, never add an offer."""
    shape = paths.scores[:, 1:].shape
    gains, effects = np.zeros(shape), np.zeros(shape)
    for item in options:
        i = item.offer.index
        np.maximum(gains[i], item.gain, out=gains[i])
        np.maximum(effects[i], item.offer.effect, out=effects[i])
    means = paths.mean_lengths()
    rows, unassessed = [], 0
    for a in paths.assessments(paths.scores[:,1:]):
        group, year = a["group"], a["year"]
        if a["target_percent"] is None or not a["evaluated_m"]:
            unassessed += 1
            continue
        t = paths.years.index(year)
        mask = paths.groups == group
        need = max(0., a["target_percent"]*a["evaluated_m"]/100-a["passed_m"])/1000
        potential = gains[mask,t].sum()/1000
        mean_need = (a.get("mean_gap") or 0.)*a["evaluated_m"]/1000
        mean_potential = np.sum(effects[mask,t]*means[mask,t])/1000
        rows.append(dict(group=group, year=year, baseline_gap_km=need, potential_km=potential,
                         unavoidable_km=max(0., need-potential), baseline_mean_score_km=mean_need,
                         unavoidable_mean_score_km=max(0., mean_need-mean_potential),
                         partial=a["evaluated_units"] < a["units"]))
    def total(key):
        return sum(r[key] for r in rows) if rows else None
    return dict(groups=rows, unassessed=unassessed, partial=sum(r["partial"] for r in rows),
                baseline_gap_km_year=total("baseline_gap_km"), min_gap_km_year=total("unavoidable_km"),
                min_mean_gap_score_km_year=total("unavoidable_mean_score_km"),
                note="按分组和年份分别取每个单元能补足的最大里程，忽略资金、碳和跨年互斥。"
                     "下界只对当前候选工法、预测情景和有效里程成立。")


def _location(r):
    return {key:r.get(key) for key in ("route_id","segment_id","direction_code","lane_code","start_m","end_m",
                                       "source_locator","comparison_year","category","distress_quantities")}


def exposure(paths, demands, assessments):
    """Screening ceiling, with no price or treatment effect assumed for an unverified road."""
    deficits = {(a["group"],a["year"]):a["gap_pp"]*a["evaluated_m"]/1e5
                for a in assessments if a["gap_pp"] is not None and a["evaluated_m"]}
    failed = {}
    for i,r in demands.items():
        if r["status"]!="待核":
            continue
        group = paths.groups[i]
        cutoff = paths.targets[group]["cutoff"]
        failed[r["segment_id"]] = [((group,y),paths.length[i]/1000) for t,y in enumerate(paths.years)
                                   if y>=r["demand_year"] and (group,y) in deficits and paths.scores[i,t+1]<cutoff]
    def bound(items):
        length_km = Counter()
        for r in items:
            for key,km in failed[r["segment_id"]]:
                length_km[key] += km
        return sum(min(deficits[key],v) for key,v in length_km.items()) if deficits else None
    return bound


def evidence_requests(rows, graph, priority, bound):
    """Separate missing quotes from the largest unserved needs. Neither implies a feasible treatment."""
    methods, groups = defaultdict(list), defaultdict(list)
    for r in rows:
        if r["status"] != "待核":
            continue
        groups[r["category"]].append(r)
        if r["comparable_count"] != 1:
            continue
        for tid in dict.fromkeys(r["unpriced_ids"]):
            methods[tid].append(r)
    def summarize(items):
        by_route = defaultdict(list)
        for r in items:
            by_route[r["route_id"]].append(r)
        def score(items):
            return (sum(r["highway_grade"] == "expressway" for r in items) if priority == "expressway" else 0,
                    len(items), sum(r["length_m"] or 0. for r in items))
        lead = max(by_route.values(), key=score)
        example = next((r for r in lead if priority == "expressway" and r["highway_grade"] == "expressway"), lead[0])
        return dict(units=len(items), length_m=sum(r["length_m"] or 0. for r in items), at_stake_km_year=bound(items),
                    expressway_units=sum(r["highway_grade"] == "expressway" for r in items),
                    route_count=len(by_route), leading_route=example["route_id"], route_units=len(lead),
                    sample=_location(example))
    requests = []
    for tid, items in methods.items():
        method = graph[tid]
        requests.append(dict(**summarize(items), kind="parameters", treatment_id=tid, name=method["name"],
                             fields=["单价及来源", "进场费", "连续施工长度", "参考年限", "分项恢复比例"],
                             note="已在同一年度拥有一类可计价工法。补齐另一类参数后仍须重算连续施工和资金条件。"))
    requests.sort(key=lambda r: (-(r["expressway_units"] if priority == "expressway" else 0),
                                 -r["units"],-r["length_m"],r["treatment_id"]))
    work = []
    for category, items in groups.items():
        pending = Counter(k for r in items for k in r["pending"] if k != "同年可计价备选不足两项")
        work.append(dict(**summarize(items), kind="survey", name=category,
                         fields=[k for k,_ in pending.most_common(3)] or ["同年备选工法及适用条件"]))
    work.sort(key=lambda r: (r["name"] != "安全专项复核", -(r["expressway_units"] if priority=="expressway" else 0),
                             -(r["at_stake_km_year"] or 0.), -r["units"],r["name"]))
    # A safety review remains separate from improving ordinary treatment coverage.
    return [r for r in work if r["name"] == "安全专项复核"] + requests[:3] + [
        r for r in work if r["name"] != "安全专项复核"]


def diagnose(schedule, comparison, envelope, final, probe):
    issue = schedule.get("issue")
    if issue or final is None:
        if issue=="strategy_unavailable":
            listed = {"low_carbon": "工法施工碳因子", "net_benefit": "年度用户成本节约额与施工干扰费",
                      "service": "有明确年份、与评定单元匹配的交通量"}
            factor = listed.get(schedule["strategy"],"对应工法参数")
            return dict(code=issue, summary="本轮目标缺少可比数据，或可量化的方案未达到共同改善下限。",
                        action=f"先核对{factor}及改善下限。其他可行目标已另列，未代替本轮目标。")
        return dict(code=issue or "no_schedule", summary=schedule["solver_status"].rstrip("。")+"。",
                    action={"budget_not_set":"请先明确规划期投资上限，再核算资金安排。",
                            "missing_emissions":"补齐候选工法的施工碳因子后再核对排放上限。",
                            "target_infeasible":"逐组检查有效里程和硬目标缺口，保留原约束。",
                            "target_unresolved":"请按分组及路线进一步核实可行性，保留原约束。"
                            }.get(issue,"先核对同年工法、原表缺项和连续施工长度。"))
    if envelope["unassessed"] or envelope["partial"] or not envelope["groups"]:
        return dict(code="partial_coverage", summary="有效里程或目标覆盖不全，仅能核对已评价部分。",
                    action="先核对分方向记录、指标同口径和缺测情况。")
    if final["shortfall_km_year"] < 1e-7 and final["mean_gap_score_km_year"] < 1e-7:
        return dict(code="targets_met", summary="当前情景下各组路率和均值均无已知缺口。",
                    action="核对拟安排施工段的计量、单价和现场条件。")
    limited = envelope["min_gap_km_year"] > 1e-7 or envelope["min_mean_gap_score_km_year"] > 1e-7
    funding = probe and probe.get("identified")
    if funding and probe["exceeded_hold"] and not (probe["exceeded_years"] or probe["exceeded_total"]):
        return dict(code="spending_ceiling", summary="放宽原试排支出封顶后，项目预算内还有改善空间。",
                    action="本轮仍遵守原支出封顶。可对照增加的支出与路率、均值缺口的变化。")
    if limited and funding:
        message = ("放宽资金能缩小均值缺口，路率缺口仍受当前工法限制。"
                   if abs(probe["gap_reduction_km_year"])<1e-7 and envelope["min_gap_km_year"]>1e-7
                   else "放宽资金能缩小部分缺口，现有工法仍无法覆盖全部目标。")
        return dict(code="mixed", summary=message,
                    action="分开核查受限年度和缺少可用对策的路段。")
    if limited:
        action = ("优先核实第二类工法的计价与效果参数，再复算覆盖范围。" if comparison["supplement_priority"]
                  else "按缺口分组复核病害、结构条件与修复对策。")
        return dict(code="coverage", summary="现有工法覆盖不足，追加预算仍有目标缺口。", action=action)
    if funding:
        return dict(code="funding", summary="放宽资金上限的独立试验找到了缺口更小的组合。",
                    action="先复核年度限额与实施窗口，再决定是否调整资金。")
    return dict(code="tradeoff", summary="仍有目标缺口，现有证据不足以归因于预算。",
                action="核对工法有效期、逐年互斥、施工长度及所选效益偏好。")
