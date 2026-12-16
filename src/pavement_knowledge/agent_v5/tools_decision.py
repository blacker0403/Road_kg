"""A4 research decisions and A5 non-optimizing plan inspection."""
import json
from math import fsum

import numpy as np
import pandas as pd

from pavement_knowledge.decision_v3.experiments import GREEDY, record
from pavement_knowledge.decision_v3.lcca_catalog import SCORE, eligible, price_options
from pavement_knowledge.decision_v3.sectional_milp import SectionalMILP
from pavement_knowledge.decision_v3.tiered_queues import SafetyPreemptionQueue

from . import MOUNT, ROAD
from .decision_inputs import (MissingInputs, NoCurrentObservations, decision_pool, live_ranks, settings,
                              solver_cache, stage_frames)
from .plan_ledgers import diff_plans, ledger_rows, save_plan
from .registry import output, tool
from .schemas import InfeasibilityReport
from .tools_knowledge import package_planner
from .tools_prediction import ForecastUnavailable
from .workspace_manager import WorkspaceManager, records

PRICE_NOTE = {"price_basis": "参考价及代理价仅作情景试算，不代表结算价", "causal_effect": False}
DEFAULT = "Scenario-Full"
STRICT = "strict_upper_open"
BRIDGE = "allow_gap_bridging"


@tool
def preview_maintenance_library(project_id, library_years=5, route_id=None, metric=None, strategy=None,
                                investment_yuan=None, decay_model=None, *, projects_root=None):
    """An advisory computation. Publishing a project library requires the separate workbench action."""
    from .regional_library import build
    if library_years not in (1, 5) or type(library_years) is not int or metric not in (None, "PQI", "MQI"):
        raise ValueError("请选择年度或五年项目库，以及 PQI 或 MQI。")
    manager = WorkspaceManager(projects_root)
    meta = manager.get_project(project_id)
    from .library_allocation import STRATEGIES
    if strategy is not None and strategy not in STRATEGIES:
        raise ValueError("未识别的规划目标。")
    data, _ = build(manager, meta, library_years, route_id, metric=metric, strategy=strategy,
                    investment_yuan=investment_yuan, decay_model=decay_model)
    data.pop("parameters")
    for key in ("method_evidence", "distress_index", "investigation_options"):
        data.pop(key, None)
    data["pending_count"] = data["counts"].get("待核", 0)
    return output(data, f"{library_years} 年库预览，首触发需求 {data['demand_count']} 条，"
                  f"拟安排 {data['scheduled_sections']} 个施工段。", mode="live_optimization",
                  source="project_parquet", units="金额为元，按评定单元长度分级核算。仅预览，未保存。",
                  refs=[meta.source_sha256 or meta.data_version, *data["references"]],
                  dependencies=["regional_forecast", "verified_standard_rules_v4_1", data["model"],
                                data.get("algorithm", "multiobjective_milp"), "discounted_program_cost", "construction_carbon"],
                  uncertainty=PRICE_NOTE)


def _scope(pool):
    return dict(**pool.coverage, candidate_pool_size=len(pool.candidates), pending_units=len(pool.pending),
                ood_warnings=pool.candidates.ood_warning_level.value_counts().to_dict(),
                input_modes=pool.candidates.input_mode.value_counts().to_dict(),
                evidence_count=len(pool.evidence), evidence_treatments=sorted(pool.evidence.treatment_id.unique()))


@tool
def compute_smaa_ranking(project_id, route_ids=None, segment_ids=None, weight_regime="W_ordinal",
                         custom_weight_order=None, weight_intervals=None, top_k=50, scenario=DEFAULT,
                         excluded_treatments=None, *, allowed_treatments=None, boundary=STRICT, projects_root=None):
    manager = WorkspaceManager(projects_root)
    meta = manager.get_project(project_id)
    cfg, _ = settings(meta, weight_regime=weight_regime, custom_weight_order=custom_weight_order,
                      weight_intervals=weight_intervals)
    changed = (weight_regime != "W_ordinal" or custom_weight_order is not None or weight_intervals is not None
               or scenario != DEFAULT or boundary != STRICT or allowed_treatments is not None or bool(excluded_treatments))
    archived = project_id == ROAD and not (changed or route_ids or segment_ids) and top_k == cfg["top_k"]
    cfg["top_k"] = top_k
    if archived:
        frame = pd.read_csv(MOUNT["decision"]/"smaa_unit_rankings.csv")
        ranks = frame[frame.weight_regime.eq(weight_regime)]
        scope = dict(candidate_pool_size=len(ranks))
    else:
        try:
            pool = decision_pool(manager, meta, cfg, route_ids=route_ids, segment_ids=segment_ids,
                                 allowed_treatments=allowed_treatments, excluded_treatments=excluded_treatments,
                                 scenario=scenario, boundary=boundary, require_area=False)
            scope = _scope(pool)
            reason, missing = "No candidates under the selected scope and screening policy", []
        except (MissingInputs, NoCurrentObservations) as exc:
            scope, reason, missing = dict(candidate_pool_size=0, **exc.coverage), str(exc), exc.fields
        if not scope["candidate_pool_size"]:
            return output(dict(**scope, rankings=[], samples=0, solver_status="skipped_empty_pool",
                               weight_regime=cfg["primary_regime"], diagnostic=reason),
                          reason, mode="live_inference", source="candidate_screening", missing=missing,
                          units="当前候选池为空，未执行 SMAA-2 抽样", counterfactual=changed)
        ranks = live_ranks(pool, cfg).reset_index()
    show = ranks.nsmallest(top_k, "expected_rank") if not ranks.empty else ranks
    regime = cfg["primary_regime"]
    return output(dict(**scope, rankings=records(show), weight_regime=regime,
                       weight_spec=cfg["weight_regimes"][regime], samples=cfg["smaa_samples"], seed=cfg["seed"]),
                  f"{len(ranks)} 个候选参与 SMAA-2 排序，展示 {len(show)} 个。",
                  mode="archived_query" if archived else "live_optimization",
                  source="decision_v3/smaa_unit_rankings.csv" if archived else "run_smaa",
                  units="当前候选池期望名次与前 K 名可接受概率", counterfactual=changed,
                  refs=show.segment_id.tolist() if len(show) else [], dependencies=["Bel_eff", "model_prediction"])


@tool
def analyze_treatment_lcca(project_id, route_ids=None, segment_ids=None, *, route_id=None, segment_id=None,
                           allowed_treatments=None, excluded_treatments=None, cost_basis="hi", discount_rate=None,
                           gamma_green=None, life_case="lo", scenario=DEFAULT, boundary=STRICT, limit=50,
                           projects_root=None):
    manager = WorkspaceManager(projects_root)
    meta = manager.get_project(project_id)
    cfg, catalog = settings(meta)
    if life_case not in ("lo", "hi") or cost_basis not in ("lo", "mid", "hi"):
        raise ValueError("Invalid service-life or cost basis")
    try:
        pool = decision_pool(manager, meta, cfg, route_ids=[route_id] if route_id else route_ids,
                             segment_ids=[segment_id] if segment_id else segment_ids, scenario=scenario,
                             boundary=boundary, allowed_treatments=allowed_treatments,
                             excluded_treatments=excluded_treatments)
    except (MissingInputs, NoCurrentObservations) as exc:
        return output(dict(options=[], option_count=0, priced_unit_count=0, diagnostic=str(exc), solver_status="missing_inputs",
                           **exc.coverage), str(exc), mode="live_inference",
                      source="project_observations", units="缺少计价输入", missing=exc.fields)
    ranks = live_ranks(pool, cfg) if len(pool.candidates) else pd.DataFrame()
    # price_options constructs comparable cashflows and calls compare_life per unit.
    options, rejected = price_options(pool, ranks, cfg, catalog, gamma=gamma_green, discount=discount_rate,
                                      life_case=life_case, cost_basis=cost_basis)
    changed = (discount_rate is not None or gamma_green is not None or life_case != "lo" or cost_basis != "hi"
               or scenario != DEFAULT or boundary != STRICT or bool(excluded_treatments) or allowed_treatments is not None)
    return output(dict(**_scope(pool), options=records(options.head(limit)), option_count=len(options),
                       priced_unit_count=options.segment_id.nunique(),
                       rejected=rejected.reason.value_counts().to_dict(), horizon_years=cfg["horizon_years"]),
                  f"完成 {len(options)} 个工法选项的寿命周期计价。", mode="live_inference",
                  source="project_catalog+price_options", units="元、元/年，单元变动费与施工段进场费分列",
                  uncertainty=PRICE_NOTE, counterfactual=changed, dependencies=["price_options", "compare_life"],
                  refs=options.head(limit).segment_id.unique().tolist())


def _minimum(model, cap):
    if not model.feasible:
        return None, float(model.o.min_length_m.min()) if model.n else None
    windows = [(float(model.cost[model.n+i]+model.cost[list(w)].sum()), float(model.length[list(w)].sum()))
               for i, w in model.windows.items()]
    cost, length = min(windows)
    return float(np.ceil(cost*100/cap - 1e-7)/100), length


def _infeasible(reason, *, minimum=None, length=None, missing=(), counterfactual=False, status="infeasible",
                coverage=None):
    actions = []
    if missing:
        actions.append("补充 " + ", ".join(missing) + "，保留现有观测用于初筛和预测。")
    if minimum is not None:
        actions.append(f"按当前路线限额，最便宜连续施工窗口需要至少 {minimum:,.2f} 元总预算。")
    if status == "solver_failed":
        actions.append("求解器未能认证解，请检查诊断并重试，当前无法判定约束不可行。")
    elif not missing:
        actions.append("复核允许工法、连续窗口、最低施工长度及路线限额，单独核验专项结构。")
    report = InfeasibilityReport(**(coverage or {}), solver_status=status, conflict=reason, minimum_feasible_budget_yuan=minimum,
                                 minimum_length_m=length, missing_fields=list(missing),
                                 relaxation_suggestions=actions,
                                 fallback_tools=["run_deontic_screening", "predict_pavement_performance"])
    return output(report.model_dump(), reason, mode="live_optimization", source="sectional_feasibility",
                  units="元、米，最小非空施工方案", missing=missing, counterfactual=counterfactual)


def _verified_cost(selected, budget, spend, catalog):
    """Reprice every line and count one setup per contiguous, single-method lane section."""
    if not selected.segment_id.is_unique:
        raise ValueError("Repeated treatment on one unit")
    costs = []
    for _, g in selected.groupby("section_id"):
        start = g.iloc[0]
        x = g.start_m.to_numpy()
        y = g.end_m.to_numpy()
        if (len(g[["route_id", "direction", "lane", "treatment_id"]].drop_duplicates()) != 1
                or not np.allclose(x[1:], y[:-1], rtol=0, atol=1e-7)
                or g.is_transition.iloc[[0, -1]].any()
                or (y[-1]-x[0] < start.min_length_m - 1e-6 and not
                    (start.pocket_exempt_allowed and start.physical_pocket
                     and start.corridor_length_m < start.min_length_m - 1e-6))):
            raise ValueError("Invalid lane, method, endpoint, or section length")
        spec = catalog["treatments"][start.treatment_id]
        costs.append(spec["setup_yuan"])
        for row in g.itertuples():
            pre = sum(catalog["pretreatments_per_m2"][k] for k in json.loads(row.pretreatment_codes))
            credit = row.gamma_green * spec.get("rap_credit_per_m2", 0.)
            rate = spec["price_"+row.cost_basis] + pre + sum(catalog["ancillary_per_m2"].values()) - credit
            # Match price_options: multiply the net unit rate once, then round each line to cents.
            costs.append(round(row.area_m2 * rate, 2))
    total = fsum(costs)
    if abs(total-spend) > 1e-6 or total > budget+1e-6:
        raise ValueError("Independent expenditure verification failed")
    return round(abs(total-spend), 2)


def _matched(queue, plan, gap_mode):
    model = queue.model
    row = record(queue, plan, gap_mode)
    best, strategy = max(((queue.greedy(k), k) for k in GREEDY), key=lambda x: (model.value(x[0]), -x[0].spend))
    score = model.value(best)
    if not plan.chosen and score > 0:
        raise RuntimeError("Empty optimum contradicted by a feasible positive-gain plan")
    tight = model.solve(best.spend, fixed=queue.reserve.chosen, route_limit=queue.route_limit) if score > 0 else None
    if score > 0 and tight is None:
        raise RuntimeError("No certified solution at the feasible greedy spend")
    row.update(best_greedy_strategy=strategy, best_greedy_score=score, greedy_spend_yuan=best.spend,
               gain_vs_best_greedy_pct=100*(row[SCORE]/score-1) if score > 0 else None,
               gain_at_greedy_spend_pct=100*(model.value(tight)/score-1) if score > 0 else None)
    return {k: v.item() if isinstance(v, np.generic) else v for k, v in row.items()
            if k not in ("selected_keys", "priority_keys")}


def _workorders(project_id, manager, pool, cfg, boundary):
    ids = pool.candidates.segment_id.tolist()
    planner = package_planner(project_id, manager, segment_ids=ids, boundary=boundary,
                              methods=set(pool.evidence.treatment_id))
    _, orders = planner.solve(cfg["voi_budget_yuan"])
    if not orders:
        return pd.DataFrame(columns=["method", "budget_yuan", "route_id", "segment_id", "start_m", "end_m",
                            "source_record_id", "package_id", "fields", "unit_cost_yuan", "mobilisation_cost_yuan"])
    frame = pd.DataFrame(orders)
    frame["fields"] = frame.fields.map(json.dumps)
    return frame


@tool
def solve_sectional_portfolio(project_id, budget_yuan, route_ids=None, allowed_treatments=None,
                              excluded_treatments=None, route_equity_cap=1.0, safety_policy="mandatory_preempt",
                              safety_budget_cap_ratio=0.35, skid_priority_tilt=0.0, gap_mode=BRIDGE,
                              min_length_override_m=None, cost_basis="hi", bel_eff_threshold=0.0,
                              scenario=DEFAULT, boundary=STRICT, *, segment_ids=None, weight_regime="W_ordinal",
                              custom_weight_order=None, weight_intervals=None, voi_budget_yuan=None,
                              projects_root=None):
    params = dict(locals())
    params.pop("projects_root")
    manager = WorkspaceManager(projects_root)
    meta = manager.get_project(project_id)
    cfg, catalog = settings(meta, weight_regime=weight_regime, custom_weight_order=custom_weight_order,
                            weight_intervals=weight_intervals)
    if cost_basis not in ("lo", "mid", "hi") or safety_policy not in ("mandatory_preempt", "unconstrained_tradeoff"):
        raise ValueError("Invalid cost basis or safety policy")
    changed = (allowed_treatments is not None or bool(excluded_treatments) or scenario != DEFAULT or
               boundary != STRICT or weight_regime != "W_ordinal" or custom_weight_order is not None or
               weight_intervals is not None or route_equity_cap != 1 or safety_policy != cfg["safety"]["primary"] or
               safety_budget_cap_ratio != cfg["safety"]["safety_budget_cap_ratio"] or skid_priority_tilt != 0 or
               min_length_override_m is not None or gap_mode != BRIDGE or cost_basis != cfg["cost_basis"] or
               bel_eff_threshold != 0 or voi_budget_yuan is not None)
    cfg.update(ledger_budget_yuan=budget_yuan, ledger_gap_mode=gap_mode, cost_basis=cost_basis,
               bel_eff_threshold=bel_eff_threshold,
               voi_budget_yuan=cfg["voi_budget_yuan"] if voi_budget_yuan is None else voi_budget_yuan)
    cfg["safety"].update(primary=safety_policy, safety_budget_cap_ratio=safety_budget_cap_ratio)
    cfg["risk"]["skid_weight"] += skid_priority_tilt
    if min_length_override_m is not None:
        for section in ("treatments", "unpriced"):
            for spec in catalog[section].values():
                spec["min_length_m"] = min_length_override_m
    try:
        pool = decision_pool(manager, meta, cfg, route_ids=route_ids, segment_ids=segment_ids,
                             allowed_treatments=allowed_treatments, excluded_treatments=excluded_treatments,
                             scenario=scenario, boundary=boundary, gap_mode=gap_mode)
    except (MissingInputs, NoCurrentObservations, ForecastUnavailable) as exc:
        return _infeasible(str(exc), missing=getattr(exc, "fields", ["valid_annual_forecast"]),
                           status="missing_inputs", coverage=getattr(exc, "coverage", None), counterfactual=changed)
    coverage = dict(pool.coverage, priced_unit_count=0)
    if pool.candidates.empty:
        return _infeasible("No candidates under the selected scope, boundary and anomaly policy",
                           coverage=coverage, counterfactual=changed)
    ranks, = stage_frames("smaa", lambda: (live_ranks(pool, cfg),))
    options, rejected = stage_frames("lcca", lambda: price_options(pool, ranks, cfg, catalog))
    coverage["priced_unit_count"] = options.segment_id.nunique()
    permitted = eligible(options, cfg, regions=cfg["epistemic"]["eligible_regions"], threshold=bel_eff_threshold)
    if permitted.empty:
        if options.empty and rejected.reason.eq("missing_quantity").any():
            return _infeasible("No candidate with a usable quantity", missing=["area_m2"], status="missing_inputs",
                               coverage=coverage, counterfactual=changed)
        if pool.candidates.is_special.all():
            return _infeasible("All candidates require separate structure verification; no ordinary roadbed work",
                               coverage=coverage, counterfactual=changed)
        regions = options.region.value_counts().to_dict() if len(options) else {}
        reason = (f"No eligible priced options: {len(pool.evidence)} evidence rows, {len(options)} priced, "
                  f"regions={regions}, required={cfg['epistemic']['eligible_regions']}, "
                  f"Bel_eff >= {bel_eff_threshold}, rejections={rejected.reason.value_counts().to_dict()}")
        return _infeasible(reason, coverage=coverage, counterfactual=changed)
    minimum = length = None
    try:
        model = SectionalMILP(permitted, cfg["mip_rel_gap"])
        minimum, length = _minimum(model, route_equity_cap)
        if not model.feasible:
            return _infeasible("No contiguous same-method window reaches the required length with real endpoints",
                               length=length, coverage=coverage, counterfactual=changed)
        if budget_yuan < minimum:
            return _infeasible(f"Budget {budget_yuan} below minimum {minimum} at route cap {route_equity_cap}",
                               minimum=minimum, length=length, coverage=coverage, counterfactual=changed)
        queue = SafetyPreemptionQueue(model, budget_yuan, cfg, route_cap=route_equity_cap)
        if queue.reserve is None:
            raise RuntimeError("No certified safety reservation")
        plan = queue.solve()
        if plan is None:
            raise RuntimeError("No certified solution despite an affordable construction window")
        if not plan.chosen and (queue.reserve.chosen or plan.starts or plan.spend or plan.gap is None
                                or not 0 <= plan.gap <= model.gap+1e-9 or model.value(plan) != 0):
            raise RuntimeError("Inconsistent or uncertified empty solution")
        metrics = _matched(queue, plan, gap_mode)
        selected = model.selected(plan)
    except (ValueError, RuntimeError) as exc:
        return _infeasible(f"SectionalMILP: {exc}", minimum=minimum, length=length, coverage=coverage, counterfactual=changed,
                           status="solver_failed")
    selected["priority_commitment"] = selected.index.isin(queue.reserve.chosen)
    error = _verified_cost(selected, budget_yuan, plan.spend, catalog)
    voi, = stage_frames("voi", lambda: (_workorders(project_id, manager, pool, cfg, boundary),))
    feasible = {model.ids[i] for i in model.feasible}
    priced = set(permitted.segment_id)
    unavailable = {s: "no_feasible_contiguous_window" if s in priced else "no_eligible_ordinary_option"
                   for s in pool.candidates.segment_id if s not in feasible}
    metrics.update(**_scope(pool), priced_unit_count=options.segment_id.nunique(),
                   solver_status="optimal" if plan.chosen else "no_positive_gain_empty",
                   recomputed_spend_error=error, spend_yuan=plan.spend,
                   empty_plan=not plan.chosen, bel_eff_threshold=bel_eff_threshold,
                   feasible_candidates=len({model.ids[i] for i in model.feasible if not model.transition[i]}),
                   remaining_yuan=budget_yuan-plan.spend, weight_regime=cfg["primary_regime"],
                   unavailable_units=unavailable, selected_treatments=sorted(selected.treatment_id.unique()),
                   voi_budget_yuan=cfg["voi_budget_yuan"], skid_priority_tilt=skid_priority_tilt,
                   smaa_recomputed=solver_cache.get() is None or "smaa" not in solver_cache.get().reused)
    if not plan.chosen:
        metrics["minimum_feasible_budget_yuan"] = minimum
    saved = save_plan(manager, meta, params, metrics, pool, permitted, (queue, plan, selected), cfg, catalog, voi)
    summary = dict(saved.metrics)
    summary.pop("unavailable_units")
    return output(dict(**summary, plan_id=saved.plan_id, ledgers=saved.ledgers),
                  (f"{saved.plan_id} 选入 {metrics['n_candidates']} 个候选，{metrics['n_sections']} 段，支出 {plan.spend:,.2f} 元。"
                   if plan.chosen else f"{saved.plan_id} 有可行施工窗口，但无正净收益，最优方案支出为零。"),
                  mode="live_optimization", source="SectionalMILP", counterfactual=changed,
                  units="元，路面含进场费，专项和补测单列", refs=[f"{saved.plan_id}/{x}" for x in saved.ledgers],
                  dependencies=["DecisionNetworkAdapter", "run_smaa", "price_options", "eligible",
                                "SafetyPreemptionQueue", "SectionalMILP", "PackagePlanner", "export_ledgers"],
                  uncertainty=PRICE_NOTE)


@tool
def inspect_engineering_ledger(project_id, plan_id="archived", ledger_id="01", *, sheet_name=None,
                               route_id=None, segment_id=None, limit=50, projects_root=None):
    data = ledger_rows(WorkspaceManager(projects_root), project_id, plan_id, ledger_id, sheet_name,
                       route_id, segment_id, limit)
    return output(data, f"{plan_id} 的 {data['ledger']} 共匹配 {data['row_count']} 行。",
                  mode="archived_query", source="decision_v3" if plan_id == "archived" else "project_plan",
                  units="原台账列与工程范围", refs=[f"{plan_id}/{data['ledger']}"])


@tool
def compare_portfolio_plans(project_id, plan_a, plan_b, *, projects_root=None):
    data = diff_plans(WorkspaceManager(projects_root), project_id, plan_a, plan_b)
    return output(data, f"新增 {len(data['added_units'])} 个单元，取消 {len(data['removed_units'])} 个。",
                  mode="live_inference", source="saved_ledgers", units="后方案减前方案，元、风险加权平方米、单元",
                  refs=[plan_a, plan_b], dependencies=["01_design_section_schedule", "02_safety_preemption_ledger"])
