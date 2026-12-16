"""Read-only regional demand analysis and constrained annual / five-year project libraries."""
from collections import Counter
from datetime import datetime, timezone

import numpy as np

from pavement_knowledge.decision_v3.lcca_catalog import _validate
from pavement_knowledge.knowledge_v4_1.network_adapter import matrix_state

from .data_onboarding import field_presence
from .decision_inputs import settings, safety_flags
from .import_fields import label
from .library_allocation import Offer, allowances, optimize, sections
from .library_scenarios import scenario
from .project_parameters import pricing_geometry
from .quality_targets import REPAIR, observed_rates, standards, thresholds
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


def _priced(unit, facts, i, t, engine, catalog, cfg, policy, paths):
    methods = catalog["treatments"]
    pretreat = catalog["pretreatments_per_m2"]
    extra = sum(catalog["ancillary_per_m2"].values())
    for tid in engine.treatments_for(unit.pavement_type):
        spec = methods.get(tid)
        if not spec or ("pavement_types" in spec and unit.pavement_type not in spec["pavement_types"]):
            continue
        # A local filter can narrow a method's use. It never bypasses a reviewed exclusion.
        if any(k not in facts or facts[k] > bound for k, bound in policy.method_limits.get(tid, {}).items()):
            continue
        evidence = engine.screen(tid, unit.facts | facts)
        if evidence.region not in cfg["epistemic"]["eligible_regions"]:
            continue
        codes = evidence.pretreatment_codes
        if set(codes)-pretreat.keys() or evidence.region == "POS_PRETREAT" and not codes:
            continue
        unit_rate = spec["price_"+policy.cost_basis]+extra+sum(pretreat[k] for k in codes)
        yield Offer(i, t, tid, unit_rate, paths.effect(i, t, spec), evidence.region, codes,
                    sorted(evidence.l2_missing))


def _needs(df, paths, meta, cfg, catalog):
    policy = meta.parameters.planning
    matrix, repair = thresholds(policy), REPAIR | policy.repair
    engine = screening_engine(meta)
    present = field_presence(df)
    safety = safety_flags(df, meta, engine.config).fillna(False).to_numpy(bool)
    safety_lines = {(spec["pavement_type"], grade): row["skid_lt"] for spec in engine.config["matrix"]
                    for grade in spec["grades"] for row in spec["rows"] if "skid_lt" in row}
    roadbed = df.reindex(columns=["structure_category"]).structure_category.isin(cfg["structure"]["roadbed"])
    price = present.all(axis=1) & roadbed & ~safety
    # Overlapping observations on one lane may be repeated measures. Do not budget either twice.
    lane = ["route_id", "direction_code", "lane_code"]
    # Assessment-only imports may have no lane column and no priceable rows.
    position = [*lane, "start_m", "end_m"]
    ordered = df.loc[price].reindex(columns=position).sort_values(position)
    collisions = set()
    last, last_end, last_index = None, None, None
    for idx, *values in ordered.itertuples(name=None):
        key, start, end = tuple(values[:3]), *values[3:]
        if last == key and start < last_end - 1e-6:
            collisions.update((last_index, idx))
            if end < last_end:
                continue
        last, last_end, last_index = key, end, idx
    if collisions:
        price.loc[list(collisions)] = False
    eligible = {u.segment_id: u for u in complete_network(df.loc[price], engine, "strict_upper_open")} if price.any() else {}
    keys = ["segment_id", "route_id", "route_name", *lane[1:], "start_m", "end_m", "pavement_type", "highway_grade",
            "structure_category", "management_unit", "source_locator", "area_m2", "area_estimated", "area_source", "pwi_t"]
    raw = df.reindex(columns=keys).astype(object)
    rows = raw.where(raw.notna(), None).to_dict("records")
    flags = present.to_numpy()
    demands, offers = {}, []
    for i, row in enumerate(rows):
        surface, grade = row["pavement_type"], row["highway_grade"]
        base = {"pavement_type": surface, "highway_grade": grade}
        if row["pwi_t"] is not None:
            base["pwi"] = row["pwi_t"]
        unit = eligible.get(row["segment_id"])
        pending = [label(k) for k, ok in zip(present, flags[i]) if not ok]
        if i in collisions:
            pending.append("同车道桩号重叠")
        if row["structure_category"] is not None and not roadbed.iat[i]:
            pending.append("构造物或特殊结构专项复核")
        if safety[i]:
            pending.append("安全专项复核")
        first, uncertain, offered, closed = None, None, False, False
        annual_need = [None]*len(paths.years)
        safety_line = safety_lines.get((surface, grade))
        for h in range(len(paths.years)+1):
            if h and not np.isfinite(paths.components["pci"][i, h]):
                break
            facts = base | {k: float(a[i, h]) for k, a in paths.components.items() if np.isfinite(a[i, h])}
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
            if kind == "指标待核":
                uncertain = uncertain or event
                continue
            if first is None:
                first = event
            if not unit or closed:
                continue
            if kind == "修复养护复核":
                if first is event:
                    checks = engine.rehab_review(unit)
                    passed = [v["treatment_id"] for v in checks if v["status"] == "passed"]
                    if passed:
                        event["reviewed_methods"] = passed
                closed = True
                continue
            if kind != "预防养护" or (h == 1 and offered):
                continue
            # Assess the measured state before the first planning year. Subsequent
            # windows use the untreated trajectory. Unknown performance is not a gain.
            if not np.isfinite(paths.scores[i, t+1]):
                continue
            for item in _priced(unit, facts, i, t, engine, catalog, cfg, policy, paths):
                item.variable = round(item.variable * row["area_m2"], 2)
                offers.append(item)
                offered = True
        if not (first or uncertain):
            continue
        event = first or uncertain
        if not np.isfinite(paths.scores[i, 1]):
            pending.append(f"{policy.metric} 同口径情景依据不足")
        if event["category"] == "修复养护复核":
            pending.append("需核实修复类型、结构条件和专项造价")
        elif event["category"] in ("养护调查", "指标待核") and not offered:
            pending.append(event["trigger"])
        elif event["category"] == "预防养护" and not offered and not pending:
            pending.append("无满足适用条件及项目阈值的可计价工法")
        demands[i] = dict(**row, **event, length_m=paths.length[i], pending=pending, status="待核",
                          year=event["demand_year"], method=None, estimate_yuan=None, allocated_yuan=None,
                          section=None, start_score=paths.scores[i, 0], need_path=annual_need,
                          pci_path=paths.components["pci"][i, 1:].tolist(),
                          baseline_path=paths.scores[i, 1:].tolist())
    return rows, demands, offers


def _schedule(paths, catalog, rows, demands, offers, params):
    pool = list(sections(offers, rows, catalog, paths))
    total, caps = allowances(params, len(paths.years))
    chosen, impacts, result = optimize(pool, paths, total, caps, params, rows, catalog)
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
    for item in offers:
        r = demands[item.index]
        if r["estimate_yuan"] is None and not r["pending"]:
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
            demands[i].update(year=year["year"], status="拟安排", section=f"S{j:05d}", method=spec["name"],
                              construction_kg_m2=factor, carbon_source=impact["carbon_source"],
                              carbon_t=rows[i]["area_m2"]*factor/1000 if factor is not None else None,
                              pv_yuan=pv, user_saving_pv_yuan=saving, user_source=impact["user_source"],
                              net_benefit_yuan=saving-pv if saving is not None else None,
                              improvement=float(offer.effect.sum())*paths.length[i]/1000,
                              unit_price=spec["price_"+params.planning.cost_basis],
                              life_years=spec["life_years"][0],
                              method_id=offer.method, estimate_yuan=offer.variable, setup_yuan=setup,
                              estimate_year=year["year"], allocated_yuan=round(offer.variable+setup, 2),
                              evidence=offer.review, gaps=offer.gaps, pretreatment=offer.pretreatment,
                              before=paths.scores[i, t+1], after=adjusted[i, t])
    accounts = Counter()
    for i, r in demands.items():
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


def build(manager, meta, horizon=5, route_id=None, *, metric=None, strategy=None, investment_yuan=None):
    if meta.data_source != "project_parquet" or horizon not in (1, 5):
        raise ValueError("请选择已导入的地区项目和年度或五年规划。")
    if metric or strategy or investment_yuan is not None:
        values = meta.parameters.model_dump()
        values["planning"].update({k: v for k, v in dict(metric=metric, strategy=strategy).items() if v is not None})
        if investment_yuan is not None:
            if horizon == 1:
                values["budget_yuan"] = investment_yuan
            else:
                values["planning"]["total_yuan"] = investment_yuan
        meta = meta.model_copy(update={"parameters": type(meta.parameters).model_validate(values)})
    params, origin = meta.parameters, max(meta.years)
    cfg, catalog = settings(meta)
    for spec in catalog["treatments"].values():
        _validate(spec)
    df = select_rows(manager.units(meta.project_id), [route_id] if route_id else None).reset_index(drop=True)
    if df.empty:
        raise ValueError("起报年没有该路线的检测记录。")
    df = pricing_geometry(df, params.width_m)
    paths = scenario(manager, meta, df, horizon, cfg, params.planning)
    rows, demands, offers = _needs(df, paths, meta, cfg, catalog)
    schedule = _schedule(paths, catalog, rows, demands, offers, params)
    notes = [
        "无新增养护情景不预测实测回升。历史回升较多时，基线路况可能偏低、需求可能偏高。请在地区资料与分析中回看上一年预测。",
        "按原表评定单元长度计算。未提供车道时按路线、方向和桩号区间分析。无效分数和缺少长度的单元不计入相应分母。",
        "优良分界为 80 分。默认按技术等级考核，高速公路采用 90 分优等线。自定义值仅用于项目情景。",
        "预防阈值按路面和等级选择。修复复核线默认取中等级区间中点 75 分，属于建模选值。安全、专项及未定价修复需求另列待核。",
        "以实测 PQI 为起点，按项目 PCI 轨迹和分项权重推演变化。RQI、RDI、SRI 采用研究情景年损耗，其他分项及缺测分项不计变化。",
        "按首次触发入库，每个单元期内最多安排一次。比较连续施工段和达到最小施工长度的分段，按参考寿命下限线性折减恢复幅度，不自动续做。",
        "储备估价含标线、清扫和已知预处理费，不含进场费。拟安排金额按施工段计一次进场费。恢复幅度为参数假设，未验证因果效果。",
        "现值以起报年末为基准，假定每年末发生支出。改善量是相对无新增养护的指标增量乘评定公里后逐年累加。仅核算规划期，不含期末残值。",
        "先求最大可弥补达标里程年，再按设置的保留比例求路况改善量。资金、低碳、净收益方案均受相同的两项改善下限约束。",
        "碳排放仅计材料生产、运输和施工。未知因子不按零处理，设碳上限或求低碳方案时只允许可计量工法。净收益须有逐年用户成本节约和施工干扰费。"]
    constraints = []
    if paths.support.get("interpolated_pairs"):
        notes.insert(0, "项目 PCI 情景纳入同一单元单个缺年的线性插值，两端相邻转移共享观测。插值不计入实测路率。")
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
    return json_value(dict(project_id=meta.project_id, data_version=meta.data_version,
                           parameter_version=meta.parameter_version, parameters=params.model_dump(),
                           created_at=datetime.now(timezone.utc).isoformat(), knowledge_kind="decision_analysis",
                           forecast_kind="model_prediction", model="regional_library_v1", route_id=route_id,
                           origin=origin, horizon=horizon, metric=params.planning.metric, unit_count=len(df),
                           investment_yuan=investment_yuan,
                           observed=observed_rates(df, mqi_same_unit=params.planning.mqi_same_unit),
                           support=paths.support, demand_count=len(ordered), categories=dict(Counter(
                               r["category"] for r in ordered)), counts=dict(Counter(r["status"] for r in ordered)),
                           priority_rule=PRIORITY_RULE, limitations=constraints, notes=notes, references=standards(), **schedule)), ordered
