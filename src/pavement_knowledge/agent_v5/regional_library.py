"""Read-only regional demand analysis and constrained annual / five-year project libraries."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np

from pavement_knowledge.knowledge_v4_1.network_adapter import matrix_state

from .data_onboarding import RANK_FIELDS, field_presence
from .decision_inputs import safety_flags
from .import_fields import label
from .library_allocation import allowances, optimize, sections
from .library_scenarios import scenario
from .portfolio_v2.choices import Countermeasures, annual_facts, snapshot, traffic
from .portfolio_v2.units import directions
from .portfolio_v2.knowledge import condition_sets, distress_index, graph_catalog, regional_catalog
from .portfolio_v2.distress import investigation, node_for, observations
from .project_parameters import pricing_geometry
from .quality_targets import REPAIR, lengths, observed_rates, standards, thresholds
from .tools_knowledge import complete_network, screening_engine
from .workspace_manager import json_value, select_rows


PRIORITY_RULE = "初筛优先级按首次需求年从早到晚，同年安全专项复核优先，再按触发时 PCI 从低到高，同分并列。仅用于需求复核，不决定资金安排。"


def _prioritize(demands):
    """Rank triggered demand independently of construction and pricing eligibility."""
    def priority(row):
        return (row["demand_year"], row["category"] != "安全专项复核", row["pci"])

    ordered = sorted(demands, key=lambda r: (*priority(r), r["route_id"], r["start_m"] or 0, r["segment_id"]))
    previous = None
    for index, row in enumerate(ordered, 1):
        key = priority(row)
        if key != previous:
            rank, previous = index, key
        row["priority_rank"] = rank
    return ordered


def _triage(facts, rows, repair):
    low = [f"{k.upper()} {facts[k]:.2f} < {lim:g}" for k, lim in repair.items()
           if k in facts and facts[k] < lim and (k != "rdi" or facts.get("pavement_type") == "asphalt")]
    if low:
        return "修复养护复核", "、".join(low)
    if not rows:
        return "指标待核", "缺少路面类型或公路技术等级"
    state = matrix_state(facts, rows, False)
    if state == "yes":
        match = next(i for i, row in enumerate(rows, 1) if matrix_state(facts, [row], False) == "yes")
        return "预防养护", f"符合本组预防养护矩阵第 {match} 行"
    if state in ("unknown", "conflict"):
        return "指标待核", "预防养护矩阵所需指标缺测或抗滑指标冲突"
    if any(k in facts and facts[k] < min(row[k][0] for row in rows if k in row)
           for k in ("pci", "rqi", "rdi") if any(k in row for row in rows)):
        return "养护调查", "低于预防养护适用区间，尚需病害或结构调查"
    return None, ""


def _needs(df, paths, meta, cfg, catalog, graph, *, trace=None, excluded_treatments=()):
    policy = meta.parameters.planning
    matrix, repair = thresholds(policy), REPAIR | policy.repair
    engine = screening_engine(meta)
    choices = Countermeasures(engine, catalog, cfg, policy, graph)
    present = field_presence(df)
    safety = safety_flags(df, meta, engine.config).fillna(False).to_numpy(bool)
    safety_lines = {(spec["pavement_type"], grade): row["skid_lt"] for spec in engine.config["matrix"]
                    for grade in spec["grades"] for row in spec["rows"] if "skid_lt" in row}
    roadbed = df.reindex(columns=["structure_category"]).structure_category.isin(cfg["structure"]["roadbed"])
    located = present[RANK_FIELDS].all(axis=1)
    price = located & present.area_m2 & (roadbed | ~present.structure_category) & ~safety
    if not policy.allow_network_estimates:
        price &= present.structure_category & ~df.area_estimated
    collisions = paths.conflicts
    original_length = lengths(df)
    if collisions:
        price.loc[list(collisions)] = False
    eligible = {u.segment_id: u for u in complete_network(df.loc[located], engine, "strict_upper_open")} if located.any() else {}
    lane = ["route_id", "direction_code", "lane_code"]
    keys = ["segment_id", "route_id", "route_name", *lane[1:], "start_m", "end_m", "pavement_type", "highway_grade",
            "structure_category", "management_unit", "source_locator", "area_m2", "area_estimated", "area_source", "pwi_t",
            "traffic_year", "natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day", "traffic_class",
            "ambient_temperature_c", "surface_dry","traffic_load_class","base_intact","structural_strength_adequate"]
    raw = df.reindex(columns=keys).astype(object)
    rows = raw.where(raw.notna(), None).to_dict("records")
    flags = present.to_numpy()
    direction_keys = directions(df).fillna("").to_list()
    demands, offers = {}, []
    symptoms = observations(df)
    aliases = {k:spec["rule_treatment"] for k,spec in meta.overrides.get("treatment_overrides",{}).items()
               if isinstance(spec,dict) and spec.get("rule_treatment")}
    family = {tid:node["family"] for tid,node in graph.items()}
    def distinct(ids):
        return len({family[k] for k in ids})
    for i, row in enumerate(rows):
        surface, grade = row["pavement_type"], row["highway_grade"]
        base = {"pavement_type": surface, "highway_grade": grade}
        if row["pwi_t"] is not None:
            base["pwi"] = row["pwi_t"]
        unit = eligible.get(row["segment_id"])
        row["flow"], row["heavy"] = traffic(row, max(meta.years))
        row["pqi_source"] = paths.pqi_sources[i]
        row["measurement_eligible"] = bool(price.iat[i])
        row["distress_quantities"] = symptoms[i]
        row["distresses"] = [x["name"] for x in symptoms[i]]
        linked = {link["treatment_id"] for name in row["distresses"]
                  for link in (node_for(surface, name) or {}).get("methods",[])}
        row["linked_ids"] = sorted(linked)
        row["direction_key"] = direction_keys[i]
        row["decision_unit"] = ("方向待核" if not present.direction_code.iat[i] else
                                "车道级" if present.lane_code.iat[i] else "方向级" if direction_keys[i] else "原表不分方向")
        row["estimate_level"] = ("网级估算" if row["area_estimated"] or not present.structure_category.iat[i]
                                 else "原表计量")
        pending = [label(k) for k, ok in zip(present, flags[i]) if not ok and k != "lane_code"]
        if i in collisions:
            pending.append("桩号重叠，需核对方向、车道与原表范围")
        if row["structure_category"] is not None and not roadbed.iat[i]:
            pending.append("构造物或特殊结构专项复核")
        if safety[i]:
            pending.append("安全专项复核")
        first, uncertain, offered, closed = None, None, False, False
        best, best_year, technical, waiting, missing_specs, best_event = [], None, [], [], [], {}
        best_support = (-1,-1,-1)
        windows = {}
        evaluated_periods = set()
        annual_need = [None]*len(paths.years)
        safety_line = safety_lines.get((surface, grade))
        for h in range(len(paths.years)+1):
            if h and not np.isfinite(paths.components["pci"][i, h]):
                break
            facts = base | annual_facts(paths, i, h)
            kind, reason = _triage(facts, matrix.get((surface, grade)), repair)
            if np.isfinite(paths.pqi[i, h]):
                facts["pqi"] = float(paths.pqi[i, h])
            if safety[i] or safety_line is not None and any(facts[k] < safety_line for k in ("sri", "pwi") if k in facts):
                kind, reason = "安全专项复核", "检测安全标记或抗滑复核条件触发"
                if h and not safety[i] and not closed:
                    pending.append("规划期抗滑专项复核")
                closed = True
            if h:
                annual_need[h-1] = kind or "未触发"
            if not kind:
                continue
            t = max(0, h-1)
            event = dict(demand_year=paths.years[t], basis_year=max(meta.years)+h, category=kind,
                         trigger=reason, pci=round(facts["pci"], 2), score=paths.scores[i, h])
            if trace is not None and t not in trace:
                trace[t] = (event, facts, [])
            if kind == "指标待核":
                uncertain = uncertain or event
                continue
            if first is None:
                first = event
            if not unit or closed or t in evaluated_periods:
                continue
            # The first year uses the measured state if already triggered. Other
            # windows use their own forecast, never another year's candidates.
            evaluated_periods.add(t)
            rehab = kind in ("修复养护复核", "养护调查")
            checks = list(choices.evaluate(unit, facts, rehab, detailed=trace is not None,
                                           load_class=row["traffic_load_class"]))
            if excluded_treatments:
                # Exclude before counting distinct families, and before forming continuous sections.
                checks = [d for d in checks if d["id"] not in excluded_treatments
                          and aliases.get(d["id"]) not in excluded_treatments]
            if trace is not None:
                trace[t] = (event, facts, checks)
            potential = [d["id"] for d in checks if d["state"] in ("可比选","待补参数","预处理待计价")]
            need = [d["id"] for d in checks if d["state"] == "待补证"]
            options = []
            if price.iat[i] and np.isfinite(paths.scores[i,t+1]):
                options = [choices.candidate(d, row, paths, i, t) for d in checks if d["state"] == "可比选"]
            # A locally renamed quote never creates a second technical option.
            if aliases:
                options = list({aliases.get(o.method,o.method):o for o in sorted(
                    options,key=lambda o:o.variable, reverse=True)}.values())
            potential.sort(key=lambda k:k not in linked)
            n_priced = distinct(o.method for o in options)
            support = (n_priced, distinct(potential), len(options))
            if n_priced >= 2:
                windows[t] = (potential,need,event)
            if support > best_support:
                best_support = support
                best_event = event
                best, best_year, technical, waiting = options, paths.years[t], potential, need
                available = {family[o.method] for o in options}
                missing_specs = [d["id"] for d in checks if d["state"] == "待补参数"
                                 and family[d["id"]] not in available]
            if n_priced >= 2:
                offers.extend(options)
                offered = True
        if not (first or uncertain):
            continue
        event = first or uncertain
        if not np.isfinite(paths.scores[i, 1]):
            pending.append(f"{policy.metric} 同口径情景依据不足")
        if event["category"] == "修复养护复核" and not offered:
            pending.append("需核实修复类型、结构条件和专项造价")
        elif event["category"] in ("养护调查", "指标待核") and not offered:
            pending.append(event["trigger"])
        if not offered:
            pending.append("同年可计价备选不足两项")
        count = distinct(o.method for o in best)
        row.update(comparison_year=best_year, comparison_basis=best_event.get("basis_year"),
                   comparison_category=best_event.get("category"),technical_ids=technical, verification_ids=waiting,
                   unpriced_ids=missing_specs if count < 2 else [],
                   investigation_ids=investigation(row,best_event.get("category",event["category"])),
                   technical_count=distinct(technical), comparable_count=count,
                   comparison_gap=max(0, 2-count), _best=best, _windows=windows)
        demands[i] = dict(**row, **event, length_m=original_length[i], pending=pending, status="待核",
                          year=event["demand_year"], method=None, estimate_yuan=None, allocated_yuan=None,
                          section=None, start_score=paths.scores[i, 0], need_path=annual_need,
                          origin_pci=paths.components["pci"][i, 0], pci_path=paths.components["pci"][i, 1:].tolist(),
                          baseline_path=paths.scores[i, 1:].tolist())
    return rows, demands, offers


def _schedule(paths, catalog, rows, demands, offers, params, graph, review=None, *, allocation=None):
    total, caps = allowances(params, len(paths.years))
    if allocation is None:
        pool = list(sections(offers, rows, catalog, paths))
        if review is not None:
            review.observe(paths, pool)
        chosen, impacts, result = optimize(pool, paths, total, caps, params, rows, catalog, review=review)
    else:
        pool, chosen, impacts, result = allocation
    if review and review.final and any(step["accepted"] for step in review.steps):
        from .decision_loop_v1.review import recovery_test
        review.sensitivity = recovery_test(review,chosen,paths,offers,rows,catalog,params,total,caps)
    adjusted = paths.scores[:, 1:].copy()
    yearly = [dict(year=y, cap_yuan=cap, spend_yuan=0., sections=0, funded_units=0, new_demands=0,
                   pv_yuan=0., carbon_t=0., reserve=0, pending=0, open_reserve=0, open_pending=0) for y, cap in zip(paths.years, caps)]
    for r in demands.values():
        yearly[paths.years.index(r["demand_year"])]["new_demands"] += 1
    for candidate in pool:
        o = candidate.offer
        r = demands[o.index]
        if r["estimate_yuan"] is None or o.variable < r["estimate_yuan"]:
            r.update(status="储备", method=catalog["treatments"][o.method]["name"],
                     method_id=o.method, estimate_yuan=o.variable, evidence=o.review, gaps=o.gaps,
                     estimate_year=paths.years[o.period], pretreatment=o.pretreatment)
    for r in demands.values():
        if r["comparable_count"] >= 2 and r["estimate_yuan"] is None:
            r["pending"].append("连续长度不足")
    for j, section in enumerate(chosen, 1):
        t = section.period
        year = yearly[t]
        impact = impacts[id(section)]
        first, last = section.members[0], section.members[-1]
        length = rows[last.index]["end_m"] - rows[first.index]["start_m"]
        if length < catalog["treatments"][first.method]["min_length_m"] - 1e-6:
            raise ValueError("所选施工段长度不足，未写入项目库。")
        year["pv_yuan"] += impact["pv_yuan"]
        if year["carbon_t"] is not None:
            year["carbon_t"] = None if impact["carbon_t"] is None else year["carbon_t"] + impact["carbon_t"]
        year["spend_yuan"] += section.cents/100
        year["sections"] += 1
        year["funded_units"] += len(section.members)
        for pos, offer in enumerate(section.members):
            i = offer.index
            adjusted[i] += offer.effect
            spec = catalog["treatments"][offer.method]
            setup = round(spec["setup_yuan"], 2) if not pos else 0.
            factor = impact["kg_m2"]
            saving = impact["user_saving_pv_yuan"]
            if saving is not None:
                saving *= rows[i]["area_m2"]/impact["area_m2"]
            pv = (offer.variable+setup)/(1+params.planning.discount_rate)**(t+1)
            improvement = float(offer.effect.sum())*paths.length[i]/1000
            demands[i].update(year=year["year"], status="拟安排", section=f"S{j:05d}", method=spec["name"],
                              construction_kg_m2=factor, carbon_source=impact["carbon_source"],
                              carbon_t=rows[i]["area_m2"]*factor/1000 if factor is not None else None,
                              pv_yuan=pv, user_saving_pv_yuan=saving, user_source=impact["user_source"],
                              net_benefit_yuan=saving-pv if saving is not None else None,
                              improvement=improvement,
                              service=365*improvement*rows[i]["flow"] if rows[i]["flow"] is not None else None,
                              heavy_service=365*improvement*rows[i]["heavy"] if rows[i]["heavy"] is not None else None,
                              method_id=offer.method, estimate_yuan=offer.variable, setup_yuan=setup,
                              estimate_year=year["year"], allocated_yuan=round(offer.variable+setup, 2),
                              evidence=offer.review, gaps=offer.gaps, pretreatment=offer.pretreatment,
                              before=paths.scores[i, t+1], after=adjusted[i, t])
    # Preserve the actual comparison window in the immutable library. Never
    # compare the commissioned method with an alternative from another year.
    selected_options = {}
    for o in offers:
        r = demands[o.index]
        if r.get("estimate_year") == paths.years[o.period]:
            selected_options.setdefault(o.index, []).append(o)
    accounts = Counter()
    for i, r in demands.items():
        best = r.pop("_best")
        window = selected_options.get(i, best)
        windows = r.pop("_windows")
        if window and window[0].period in windows:
            r["technical_ids"], r["verification_ids"], event = windows[window[0].period]
            r["comparison_basis"],r["comparison_category"] = event["basis_year"],event["category"]
            r["investigation_ids"] = investigation(r,event["category"])
            r["technical_count"] = len({graph[k]["family"] for k in r["technical_ids"]})
        if window:
            r["comparison_year"] = paths.years[window[0].period]
            r["comparable_count"] = len({graph[o.method]["family"] for o in window})
            r["comparison_gap"] = max(0, 2-r["comparable_count"])
        r["options"] = [snapshot(o, paths, catalog) | dict(family=graph[o.method]["family"],
                        linked=o.method in r["linked_ids"]) for o in sorted(
                        window, key=lambda o:(o.method not in r["linked_ids"],o.variable,o.method))]
        if r["comparable_count"] == 1:
            o = min(window, key=lambda o:o.variable)
            r.update(estimate_year=paths.years[o.period], estimate_yuan=o.variable,
                     method=catalog["treatments"][o.method]["name"], method_id=o.method)
        r["option_names"] = [o["name"] for o in r["options"]]
        r["option_costs"] = [o["estimate_yuan"] for o in r["options"]]
        if r.get("method_id"):
            spec = catalog["treatments"][r["method_id"]]
            r.update(unit_price=spec["price_"+params.planning.cost_basis], life_years=spec["life_years"][0],
                     price_source=spec["price_source"], price_proxy=spec.get("price_proxy"),
                     life_source=spec["life_source"], recovery_source=spec["recovery_source"])
            guide = graph[r["method_id"]]["guidance"] or {}
            r["preparation_review"] = [k for k in r["distresses"] if k in guide.get("required_preparation",[])]
            if r["preparation_review"]:
                r["pending"].append("需预处理并核价（表 4.4.3）" + "、".join(r["preparation_review"]))
        r["pci_plan_path"] = next((o["pci_path"] for o in r["options"]
                                    if r["status"] == "拟安排" and o["id"] == r["method_id"]),
                                   r["pci_path"] if result["selected_available"] else [None]*len(paths.years))
        r["plan_path"] = adjusted[i].tolist() if result["selected_available"] else [None]*len(paths.years)
        for y in yearly:
            if y["year"] < r["demand_year"]:
                continue
            if r["status"] == "拟安排" and r["year"] <= y["year"]:
                continue
            y["open_pending" if r["status"] == "待核" else "open_reserve"] += 1
        if r["status"] == "拟安排":
            accounts[r["year"]] += round(100*r["allocated_yuan"])
        else:
            year = yearly[paths.years.index(r["year"])]
            year["reserve" if r["status"] == "储备" else "pending"] += 1
    for year in yearly:
        year["spend_yuan"] = round(year["spend_yuan"], 2)
        if accounts[year["year"]] != round(year["spend_yuan"]*100):
            raise ValueError("年度明细与施工段金额不一致，未写入项目库。")
        if not result["selected_available"]:
            year["pv_yuan"] = year["carbon_t"] = None
    return dict(total_yuan=total, spend_yuan=round(sum(y["spend_yuan"] for y in yearly), 2),
                years=yearly, assessments=list(paths.assessments(adjusted)), **result,
                available_sections=sum(o.required is not None for o in pool), scheduled_sections=len(chosen))


@dataclass
class Prepared:
    meta: object
    route_id: str | None
    investment_yuan: float | None
    df: object
    paths: object
    catalog: dict
    graph: dict
    rows: list
    demands: dict
    offers: list


def prepare(manager, meta, horizon=5, route_id=None, *, metric=None, strategy=None, investment_yuan=None,
            decay_model=None, excluded_treatments=()):
    if meta.data_source != "project_parquet" or horizon not in (1, 5):
        raise ValueError("请选择已导入的地区项目和年度或五年规划。")
    if metric or strategy or decay_model or investment_yuan is not None:
        values = meta.parameters.model_dump()
        values["planning"].update({k: v for k, v in dict(metric=metric, strategy=strategy, decay_model=decay_model).items() if v is not None})
        if investment_yuan is not None:
            if horizon == 1:
                values["budget_yuan"] = investment_yuan
            else:
                values["planning"]["total_yuan"] = investment_yuan
        meta = meta.model_copy(update={"parameters": type(meta.parameters).model_validate(values)})
    params = meta.parameters
    cfg, catalog = regional_catalog(meta, screening_engine(meta))
    graph = graph_catalog(meta)
    df = select_rows(manager.units(meta.project_id), [route_id] if route_id else None).reset_index(drop=True)
    if df.empty:
        raise ValueError("起报年没有该路线的检测记录。")
    df = pricing_geometry(df, params.width_m)
    paths = scenario(manager, meta, df, horizon, cfg, params.planning)
    rows, demands, offers = _needs(df, paths, meta, cfg, catalog, graph, excluded_treatments=excluded_treatments)
    return Prepared(meta, route_id, investment_yuan, df, paths, catalog, graph, rows, demands, offers)


def build(manager, meta, horizon=5, route_id=None, *, metric=None, strategy=None, investment_yuan=None,
          decay_model=None, review=None):
    prepared = prepare(manager, meta, horizon, route_id, metric=metric, strategy=strategy,
                       investment_yuan=investment_yuan, decay_model=decay_model)
    return assemble(prepared, review=review)


def assemble(prepared, *, review=None, allocation=None):
    """One reporting path for the legacy solver and explicitly selected V5.3 portfolios."""
    meta, route_id, investment_yuan = prepared.meta, prepared.route_id, prepared.investment_yuan
    params, origin = meta.parameters, max(meta.years)
    df, paths, catalog, graph = prepared.df, prepared.paths, prepared.catalog, prepared.graph
    rows, offers, horizon = prepared.rows, prepared.offers, len(paths.years)
    # Scheduling consumes scratch fields and appends pending items. Never mutate another candidate.
    demands = prepared.demands if allocation is None else {
        i: dict(row, pending=row["pending"].copy()) for i, row in prepared.demands.items()}
    schedule = _schedule(paths, catalog, rows, demands, offers, params, graph, review, allocation=allocation)
    paired = sum(r["comparable_count"] >= 2 for r in demands.values())
    estimated = sum(r["estimate_level"] == "网级估算" and r["status"] == "拟安排" for r in demands.values())
    single_gaps = Counter(tid for r in demands.values() if r["comparable_count"] == 1 for tid in r["unpriced_ids"])
    missing = [dict(id=k,name=graph[k]["name"],family=graph[k]["family"], units=n)
               for k,n in single_gaps.most_common()]
    comparison = dict(paired_units=paired, shortfall_units=len(demands)-paired, estimated_funded=estimated,
                      preparation_review=sum(bool(r.get("preparation_review")) and r["status"]=="拟安排"
                                             for r in demands.values()),
                      technical_pairs=sum(r["technical_count"] >= 2 for r in demands.values()),
                      single_units=sum(r["comparable_count"] == 1 for r in demands.values()),
                      supplement_priority=missing,
                      pending_categories=dict(Counter(r["category"] for r in demands.values() if r["status"]=="待核")),
                      flow_units=sum(r["flow"] is not None for r in demands.values()),
                      heavy_units=sum(r["heavy"] is not None for r in demands.values()))
    notes = [
        "同一单元同一年至少两类可计价技术方案参加试排。同类的不同产品保留各自价格和曲线，计数时合并。估价不含进场费，待补证工法不计数。",
        "按原表评定单元决策，高速和一级公路按方向独立计算目标缺口。有车道记录时进一步分车道。已知桥隧、重叠和安全专项不参加普通试排。",
        "交通服务改善按有年份的日均车流、评定里程和逐年指标改善量估算，重车是其中的子集。",
        "无新增养护情景不预测实测回升。历史回升较多时，基线路况可能偏低、需求可能偏高。请在地区资料与分析中回看上一年预测。",
        "按原表评定单元长度计算。未提供车道时按路线、方向和桩号区间分析。无效分数和缺少长度的单元不计入相应分母。",
        "目标以行业要求和已录入的规划下限为底线。同口径下默认保持起报年水平，附录 A 按道路类别和分区参考。分方向沿用该等级的目标。",
        "路率和 PQI 情景均值按有效评定长度加权。各组 MQI 先求路线内有效单元算术平均，再按路线有效评定长度加权。缺口不因预算不足而调低。",
        "预防阈值按路面和等级选择。修复复核线默认取中等级区间中点 75 分，属于建模选值。安全、专项及未定价修复需求另列待核。",
        "优先以原表 PQI 为起点，按 JTG 5210 表 7.4.3 分项权重推演变化。RQI、RDI、SRI 优先按同路面相邻年实测标定，马尔可夫模式下三项用实测平均年损耗。无配对时沿用研究年损耗，缺测分项不计变化。",
        "按首次触发入库，每个单元期内最多安排一次。比较连续施工段和达到最小施工长度的分段，按参考寿命下限线性折减恢复幅度，不自动续做。",
        "储备估价含标线、清扫和已知预处理费，不含进场费。拟安排金额按施工段计一次进场费。恢复幅度为参数假设，未验证因果效果。",
        "现值以起报年末为基准，假定每年末发生支出。改善量是相对无新增养护的指标增量乘评定公里后逐年累加。仅核算规划期，不含期末残值。",
        "优先达标先补路率缺口，再补各组均值缺口。路况改善方案保留指定比例的达标里程改善量，资金、低碳、净收益和交通服务共用里程及路况改善下限。",
        "碳排放仅计材料生产、运输和施工。未知因子不按零处理，设碳上限或求低碳方案时只允许可计量工法。净收益须有逐年用户成本节约和施工干扰费。"]
    constraints = []
    if paths.support["derived_pqi_units"]:
        constraints.append(f'{paths.support["derived_pqi_units"]:,} 个单元原表无 PQI，按 JTG 5210 表 7.4.3 由齐全的分项重算，仅用于规划情景，原表统计保持不变。')
    if paths.conflicts:
        constraints.append(f"有 {len(paths.conflicts)} 个评定单元的空间范围冲突，保留原记录，暂不计入试排和目标里程。")
    if n := paths.support["direction_review_units"]:
        constraints.append(f"有 {n:,} 个高速或一级公路单元缺少独立方向，保留检测记录，不计入分方向达标里程和资金试排。")
    if any(r.get("floor_adjusted") for r in paths.targets.values()):
        constraints.append("项目输入低于行业或规划下限的分组已按下限计算。")
    if any(r.get("below_current") for r in paths.targets.values()):
        constraints.append("部分目标低于起报年实测，需说明原因并复核。")
    if paths.support.get("interpolated_pairs"):
        notes.insert(0, "项目 PCI 情景纳入同一单元单个缺年的线性插值，两端相邻转移共享观测。插值不计入实测路率。")
    if schedule.get("algorithm") == "network_search":
        notes.insert(0, "大规模试算采用连续施工窗口启发式搜索，按原单元复核限额和长度。结果为已找到的可行组合，未证明全局最优。")
    if not schedule["available_sections"] and demands:
        gaps = Counter(key for r in demands.values() for key in r["pending"])
        if gaps:
            constraints.append("主要待核项包括" + "、".join(k for k, _ in gaps.most_common(3)) + "。")
        else:
            constraints.append("请核对建库基础字段和工法适用范围。")
    if params.planning.metric == "MQI":
        notes.append("须确认 MQI 与 PQI 属于同一评定单元。其余分项不变，按 0.70 倍 PQI 变化推演；原 MQI 为零不提升。")
        if not params.planning.mqi_same_unit or not paths.support["mqi_supplied"]:
            constraints.insert(0, "未提供数值型 MQI 或尚未确认评定单元一致，仅生成需求储备，不计算 MQI 目标完成率。")
    elif not paths.support["score_units"] and paths.support["projected_units"]:
        constraints.insert(0, "缺少同口径 PQI 或对应等级的分项权重，无法核算未来目标。")
    if paths.support["static_comparison"]:
        constraints.append("缺少可用的相邻年预测支持。年度库按起报实测做静态方案比较，不代表下一年预测。")
    elif paths.support["projected_units"] < len(df):
        constraints.append("未获预测支持的单元只列现有需求，不计未来目标，不跨年复制。")
    notes = constraints + notes
    ordered = _prioritize(demands.values())
    if review is not None:
        schedule["decision_review"] = review.finish(schedule, ordered, graph, demands, paths, comparison, catalog)
    return json_value(dict(project_id=meta.project_id, data_version=meta.data_version,
                           parameter_version=meta.parameter_version, parameters=params.model_dump(),
                           created_at=datetime.now(timezone.utc).isoformat(), knowledge_kind="decision_analysis",
                           forecast_kind="model_prediction", model="regional_library_v2", route_id=route_id,
                           decision_units=dict(Counter(r["decision_unit"] for r in rows)),
                           comparison=comparison, decay_model=params.planning.decay_model,
                           distress_index=distress_index(), investigation_options=condition_sets(),
                           method_evidence=graph, ancillary_per_m2=catalog["ancillary_per_m2"],
                           pretreatments_per_m2=catalog["pretreatments_per_m2"],
                           origin=origin, horizon=horizon, metric=params.planning.metric, unit_count=len(df),
                           investment_yuan=investment_yuan,
                           observed=observed_rates(df, mqi_same_unit=params.planning.mqi_same_unit, rated_length=paths.length),
                           support=paths.support, demand_count=len(ordered), categories=dict(Counter(
                               r["category"] for r in ordered)), counts=dict(Counter(r["status"] for r in ordered)),
                           priority_rule=PRIORITY_RULE, limitations=constraints, notes=notes, references=standards(), **schedule)), ordered
