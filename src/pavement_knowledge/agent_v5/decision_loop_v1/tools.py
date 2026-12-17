"""Advisory-only operations used by a regional decision turn."""
from ..portfolio_v2.knowledge import condition_sets, distress_index, graph_catalog
from ..portfolio_v2.preview import compare
from ..regional_library import build
from ..registry import output, tool
from ..workspace_manager import WorkspaceManager, json_value
from .models import audit
from .review import Review, signature
from .runtime import active, report


@tool
def review_forecast_models(project_id, route_id=None, decay_model=None, *, projects_root=None):
    manager = WorkspaceManager(projects_root)
    meta = manager.get_project(project_id)
    report("正在用相同实测样本回看衰减模型，核对两期预测误差…")
    data = audit(manager, meta, route_id, decay_model)
    return output(json_value(data), f"回看了 {len(data['windows'])} 期，选择{data['model_name']}。",
                  mode="live_inference", source="project_parquet", units="共同样本单元等权，PCI 误差为分。",
                  refs=[meta.source_sha256 or meta.data_version],
                  dependencies=["regional_forecast.hindcast","rolling_origin","paired_model_losses"])


def calculate(manager, meta, *, library_years, route_id, metric, strategy, investment_yuan, decay_model,
              priority, hold_spending):
    if priority == "expressway" and (strategy or meta.parameters.planning.strategy) != "quality":
        raise ValueError("高速优先需使用达标优先目标。")
    review = Review(priority, hold_spending)
    report("正在结合规范、工法库和逐年路况，为各单元筛选同年可比方案…")
    summary, rows = build(manager, meta, library_years, route_id, metric=metric, strategy=strategy,
                          investment_yuan=investment_yuan, decay_model=decay_model, review=review)
    summary["selection_digest"] = signature(summary, rows)
    return summary, rows


@tool
def adapt_maintenance_program(project_id, library_years=5, route_id=None, metric=None, strategy=None,
                              investment_yuan=None, decay_model=None, priority="network", hold_spending=False,
                              *, projects_root=None):
    manager = WorkspaceManager(projects_root)
    meta = manager.get_project(project_id)
    summary, rows = calculate(manager, meta, library_years=library_years, route_id=route_id, metric=metric,
                              strategy=strategy, investment_yuan=investment_yuan, decay_model=decay_model,
                              priority=priority, hold_spending=hold_spending)
    if run := active.get():
        run.preview = summary, rows
    review = summary["decision_review"]
    data = {k:summary[k] for k in (
        "project_id","data_version","parameter_version","model","knowledge_kind","forecast_kind",
        "origin","horizon","metric","decay_model","route_id","investment_yuan","strategy","selected_available",
        "solver_status","total_yuan","spend_yuan","scheduled_sections","demand_count","counts","comparison",
        "unit_count","limitations","alternatives","years","decision_review","selection_digest")}
    data.update(algorithm=summary.get("algorithm"),issue=summary.get("issue"),
                pending_count=summary["counts"].get("待核",0), model_name=summary["support"]["model_name"],
                static_comparison=summary["support"]["static_comparison"],
                missing_factors=summary.get("missing_factors",{}), support_units=summary["support"]["score_units"],
                retention_percent=summary["parameters"]["planning"]["retention_percent"],
                enforce_targets=summary["parameters"]["planning"]["enforce_targets"],
                carbon_cap_t=summary["parameters"]["planning"]["carbon_cap_t"])
    fields = ("group","year","target_percent","percent","gap_pp","evaluated_m",
              "passed_m","target_mean","mean","mean_gap","coverage_percent")
    if review["final"]:
        fields += ("original_passed_m",)
    data["targets"] = [{k:a[k] for k in fields} for a in summary["assessments"]]
    refs = [meta.source_sha256 or meta.data_version, *summary["references"]]
    for example in (review["changes"] or {}).get("examples",[]):
        for key in ("original","proposed"):
            if option := example["sample"][key]:
                refs.extend(option[k] for k in ("unit_price_source","life_source","recovery_source"))
    if review["recovery_test"]:
        refs.append(review["recovery_test"]["source"])
    return output(data, review["diagnosis"]["summary"], mode="live_optimization", source="project_parquet",
                  units="元、公里·年、分·公里·年。网级建议，未保存项目库。",
                  refs=list(dict.fromkeys(refs)),
                  dependencies=["regional_library_v2","verified_standard_rules_v4_1","supply_bound",
                                *([data["algorithm"]] if data["algorithm"] else []),
                                *dict.fromkeys(step["action"] for step in review["steps"])],
                  uncertainty={"price_basis":"参考单价和项目输入", "causal_effect":False,
                               "optimality":"启发式可行解" if data["algorithm"]=="network_search" else "按求解状态核对"})


@tool
def investigate_treatment_gap(project_id, segment_id, evaluation_year, library_years=5, metric=None,
                              decay_model=None, treatment_id=None, *, projects_root=None):
    """Re-screen the selected example from its original row, not from the aggregated count."""
    manager = WorkspaceManager(projects_root)
    meta = manager.get_project(project_id)
    return treatment_gap(manager, meta, segment_id, evaluation_year, library_years, metric, decay_model, treatment_id)


def treatment_gap(manager, meta, segment_id, evaluation_year, library_years, metric, decay_model,
                  treatment_id=None, *, excluded_treatments=()):
    report("正在回查待核单元的原表位置、病害记录和工法适用条款…")
    if metric:
        params = meta.parameters
        policy = params.planning.model_copy(update={"metric":metric})
        meta = meta.model_copy(update={"parameters":params.model_copy(update={"planning":policy})})
    view = compare(manager, meta, segment_id, year=evaluation_year, decay_model=decay_model, horizon=library_years,
                   excluded_treatments=excluded_treatments)
    graph = graph_catalog(meta)
    methods = [m for m in view["methods"] if m["state"] not in ("仅作假设", "已排除")]
    if treatment_id and not any(m["id"] == treatment_id and m["state"] == "待补参数" for m in methods):
        raise ValueError("该单元在指定年份没有这项待补参数工法。")
    methods.sort(key=lambda m: m["id"] != treatment_id)
    evidence, refs = [], []
    for m in methods:
        node = graph[m["id"]]
        rules = [{k:r[k] for k in ("standard","clause","rule_id","clause_id","locator","source")}
                 for r in node["rules"]]
        refs.extend(r["source"] for r in rules)
        evidence.append(dict(id=m["id"], name=m["name"], state=m["state"], family=m["family"],
                             pending=m.get("missing_labels",[]), rules=rules, estimate_yuan=m.get("estimate_yuan"),
                             price_source=(node["scenario"] or {}).get("price_source"),
                             disease_links=[r["distress"] for r in m.get("distress_links",[])]))
    data = {k:view[k] for k in ("year","metric","decay_model","segment_id","source_locator","current_pci",
                              "trigger","basis_year","category","decision_unit","pending","investigation_ids")}
    # Investigation references explain what to check. They are never accepted as priced alternatives.
    distress = [{k:r[k] for k in ("distress_id","name","unit","quantity")} for r in view["distress"] if r["units"]]
    conditions = [row for row in condition_sets() if row["id"] in view["investigation_ids"]]
    causes = {}
    for item in distress:
        node = distress_index().get(item["distress_id"],{})
        for cause in node.get("causes",[]):
            causes.setdefault(cause["locator"],dict(**cause,symptoms=[]))["symptoms"].append(item["name"])
    data.update(methods=evidence, treatment_id=treatment_id, verified_rules=len(set(refs)),
                recorded_distress=distress, survey_options=conditions, possible_causes=list(causes.values()),
                note="病因和附录中的备选需经现场调查确认。不同条件下的工法不能合并计数。")
    refs.extend(row["locator"] for row in conditions)
    refs.extend(causes)
    return output(json_value(data),f"已核对{view['category']}的原始评定单元、同年工法与调查条件。",mode="live_inference",
                  source="project_parquet", units="单个评定单元，金额为元，病害按原始单位。",
                  refs=[meta.data_version, *dict.fromkeys(refs)],
                  dependencies=["portfolio_v2.preview","approved_clause_graph","check_span"])
