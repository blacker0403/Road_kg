"""Atomic, advisory-only operations on one regional project and one mission."""
from collections import Counter
from dataclasses import dataclass

from pavement_knowledge.decision_v3 import load_catalog

from ..decision_loop_v1.diagnosis import evidence_requests, exposure, supply
from ..decision_loop_v1.models import audit
from ..decision_loop_v1.review import Review, _budget_test, recovery_reference, recovery_test
from ..decision_loop_v1.tools import treatment_gap
from ..evidence_selector import search
from ..library_allocation import allowances, materialize, optimize, sections
from ..library_scenarios import scenario
from ..portfolio_v2.knowledge import regional_catalog
from ..project_parameters import pricing_geometry
from ..regional_assessment import assessment
from ..regional_library import Prepared, assemble, prepare
from ..registry import output, tool
from ..tools_knowledge import optimize_combinatorial_voi, screening_engine
from ..workspace_manager import WorkspaceManager, json_value, select_rows
from .candidate_store import CandidateStore
from .schemas import DELTA_UNITS, IMPACT_METRICS, IMPACT_UNITS


def _project(project_id, root):
    manager = WorkspaceManager(root)
    return manager, manager.get_project(project_id)


def _result(meta, data, message, units, *dependencies, mode="live_inference", refs=(), missing=()):
    return output(json_value(data), message, mode=mode, source="project_parquet", units=units,
                  refs=[meta.source_sha256 or meta.data_version, *refs], dependencies=dependencies,
                  missing=missing, counterfactual=mode == "counterfactual")


@tool
def read_project_parameters(project_id, library_years=5, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    p = meta.parameters
    policy = p.planning
    total, caps = allowances(p, library_years)
    saved = (manager.project_dir(project_id) / "parameters.json").is_file()
    values = dict(budget_yuan=total, annual_yuan=caps, width_m=p.width_m, target_percent=policy.target_percent,
                  metric=policy.metric, strategy=policy.strategy, decay_model=policy.decay_model,
                  maintain_current=policy.maintain_current, voi_budget_yuan=p.voi_budget_yuan)
    status = {k: "confirmed" if saved else "default" for k in values}
    for key in ("budget_yuan", "width_m", "voi_budget_yuan"):
        status[key] = "missing" if values[key] is None else "confirmed"
    if not saved and p.width_m == type(p)().width_m:
        status["width_m"] = "default"
    if policy.target_percent is None:
        status["target_percent"] = "default"
    elif not saved:
        status["target_percent"] = "confirmed"
    funded = total is not None or any(v is not None for v in caps)
    status["annual_yuan"] = "confirmed" if funded else "missing"
    missing = [k for k, v in status.items() if v == "missing"]
    confirmed = saved or all(status[k] == "confirmed" for k in ("width_m", "target_percent"))
    data = dict(parameter_version=meta.parameter_version, parameters=values, classification=status,
                confirmed=[k for k, v in status.items() if v == "confirmed"],
                defaults=[k for k, v in status.items() if v == "default"], missing=missing,
                human_saved=saved, budget_available=funded, key_parameters_confirmed=confirmed and funded)
    return _result(meta, data, "已读取当前项目参数和版本。", "项目设置，金额为元，宽度为米，目标为百分比。",
                   "project_parameters", mode="archived_query", missing=missing)


@tool
def audit_data_readiness(project_id, route_id=None, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    data = assessment(manager, meta, route_id=route_id, readiness=True)
    ready = data["readiness"]
    data["levels"] = dict(L1=ready["ranking"], L2=ready["pricing"], L3="须现场核验施工条件")
    return _result(meta, data, f"已核查 {data['unit_count']} 个单元的筛查与计价字段。", "按单元核查字段覆盖，不推定可施工。",
                   "regional_assessment", mode="archived_query", missing=ready["missing"])


@tool
def profile_network_condition(project_id, route_id=None, as_of_year=None, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    data = assessment(manager, meta, route_id=route_id, as_of_year=as_of_year)
    result = {k: data[k] for k in ("as_of_year", "unit_count", "route_count", "indicators", "grades", "quality_rates")
              if k in data}
    return _result(meta, result, f"已按检测年统计 {data['unit_count']} 个单元。", "实测分值按有效单元等权，路率按有效里程。",
                   "regional_assessment", mode="archived_query")


@tool
def benchmark_decay_models(project_id, route_id=None, decay_model=None, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    data = audit(manager, meta, route_id, decay_model)
    return _result(meta, data, f"按共同样本回看 {len(data['windows'])} 期，选用{data['model_name']}。",
                   "PCI 误差为分，按起报年截断。", "rolling_origin", "paired_model_losses")


@tool
def project_no_maintenance_baseline(project_id, library_years=5, route_id=None, metric=None, decay_model=None,
                                    *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    policy = meta.parameters.planning
    policy = policy.model_copy(update=dict(metric=metric or policy.metric, decay_model=decay_model or policy.decay_model))
    frame = select_rows(manager.units(project_id), [route_id] if route_id else None).reset_index(drop=True)
    if frame.empty:
        raise ValueError("起报年没有该路线的检测记录。")
    cfg, _ = regional_catalog(meta, screening_engine(meta))
    paths = scenario(manager, meta, pricing_geometry(frame, meta.parameters.width_m), library_years, cfg, policy)
    data = dict(knowledge_kind="model_prediction", origin=max(meta.years), metric=policy.metric,
                decay_model=policy.decay_model, projected_units=paths.support["projected_units"],
                static_comparison=paths.support["static_comparison"],
                assessments=list(paths.assessments(paths.scores[:, 1:])))
    return _result(meta, data, "已核对无新增养护情景的逐年路率。", "按组、年和有效评定长度计算。", "library_scenarios")


@tool
def query_normative_evidence(project_id, query, top_k=3, *, projects_root=None):
    _, meta = _project(project_id, projects_root)
    found = search(query, top_k, 6000, include_cases=False)
    anchors = [{k: c.get(k) for k in ("standard", "clause_number", "source_locator", "review_status", "anchor_verified")}
               for c in found["cards"] if c.get("anchor_verified")]
    data = dict(anchors=anchors, anchor_count=len(anchors), evidence_status=found["evidence_status"])
    return _result(meta, data, f"找到 {len(anchors)} 处可回查的条文锚点。", "本地逐字核验，只列条款位置。",
                   "approved_clause_graph", "check_span", refs=found["verified_anchors"])


@tool
def plan_investigation_voi(project_id, route_id=None, voi_budget_yuan=None, *, projects_root=None):
    _, meta = _project(project_id, projects_root)
    budget = meta.parameters.voi_budget_yuan if voi_budget_yuan is None else voi_budget_yuan
    result = optimize_combinatorial_voi(project_id, route_ids=[route_id] if route_id else None,
                                        budget_yuan=budget or 0., projects_root=projects_root)
    data = {k: v for k, v in result.result.items() if k not in ("l1_inspections", "l1_missing_by_field", "workorders")}
    data.update(budget_confirmed=budget is not None, examples=result.result["workorders"][:3])
    return _result(meta, data, result.summary if budget is not None else "补测预算待录入，已列五指标缺项，未分配资金。",
                   result.unit_and_scope, "PackagePlanner.solve", mode="live_optimization",
                   missing=[*result.missing_fields, *([] if budget is not None else ["voi_budget_yuan"])])


@dataclass
class _Trial:
    """One screened matrix and a selection. Exchange starts with exactly these IDs."""
    prepared: Prepared
    pool: list
    priority: str
    problem: object = None
    ids: list | None = None
    floor: float = 0.
    required: float = 0.
    chosen: list | None = None
    result: dict | None = None
    hold_spending: bool = False

    def refine(self, problem, ids, floor, required):
        self.problem, self.floor, self.required = problem, floor, required
        if self.priority == "expressway":
            review = Review(self.priority, self.hold_spending, funding_check=False)
            review.observe(problem.paths, problem.options)
            ids = review.refine(problem, ids, floor, required, exchange=False)
        self.ids = ids
        return ids


def _selection(rows):
    return {r["segment_id"]: (r["method_id"], r["year"]) for r in rows if r["status"] == "拟安排"}


def _record(store, trial, allocation, kind, *, base_candidate_id=None, excluded_treatments=(),
            hold_spending_of=None, ceiling=None):
    prepared = trial.prepared
    trial.chosen, _, trial.result = allocation
    summary, rows = assemble(prepared, allocation=(trial.pool, *allocation))
    if ceiling is not None:
        summary["total_yuan"] = ceiling
        if summary["spend_yuan"] > ceiling + .001:
            raise ValueError("试算支出超过指定上限。")
    constraints = dict(priority=trial.priority, excluded_treatments=list(excluded_treatments),
                       hold_spending_of=hold_spending_of, base_candidate_id=base_candidate_id)
    summary["candidate_constraints"] = constraints
    row = next((a for a in summary["alternatives"] if a["strategy"] == summary["strategy"] and a["available"]), {})
    metrics = {k: row.get(k) for k in ("pv_yuan", "score_km_year", "shortfall_km_year",
                                       "mean_gap_score_km_year", "improvement_per_wan", *IMPACT_UNITS)}
    passed = [a["passed_m"] for a in summary["assessments"] if a["evaluated_m"]]
    counts = Counter(k for k, _ in _selection(rows).values())
    refs = load_catalog()["treatments"]
    probe = [k for k, _ in counts.most_common() if recovery_reference(
        k, prepared.catalog, prepared.meta.parameters.planning, refs)]
    fields = {k: summary[k] for k in ("horizon", "metric", "strategy", "decay_model", "investment_yuan", "selected_available",
                                      "solver_status", "demand_count", "scheduled_sections", "spend_yuan", "limitations")}
    title = {"baseline": "原约束试排", "exchange": "局部调整", "variant": "约束对照"}[kind]
    if kind == "variant":
        title = ("排除工法" if excluded_treatments else "原支出封顶" if hold_spending_of else
                 "高速优先" if trial.priority == "expressway" else "投资额对照")
    card = store.put(summary, rows, kind=kind, title=title, pending_count=summary["counts"].get("待核", 0),
                     funded_units=sum(counts.values()), passed_km_year=sum(passed)/1000 if passed else None,
                     treatment_counts=dict(counts), probe_treatments=probe, metric_units=IMPACT_UNITS,
                     **constraints, **fields, **metrics)
    store.trials[card.candidate_id] = trial
    return card


def _solve(store, manager, meta, kind, *, base_candidate_id=None, investment_yuan=None,
           excluded_treatments=(), priority=None, hold_spending_of=None):
    mission = store.mission
    goal = mission.goal
    priority = priority or goal.priority
    if priority == "expressway" and goal.strategy != "quality":
        raise ValueError("高速优先仅适用于达标目标。")
    investment_yuan = goal.investment_yuan if investment_yuan is None else investment_yuan
    prepared = prepare(manager, meta, goal.library_years, goal.route_id, metric=goal.metric, strategy=goal.strategy,
                       investment_yuan=investment_yuan, decay_model=mission.selected_model or goal.decay_model,
                       excluded_treatments=excluded_treatments)
    if set(excluded_treatments) - prepared.graph.keys():
        raise ValueError("排除的工法不在本项目对策库中。")
    params = prepared.meta.parameters
    pool = list(sections(prepared.offers, prepared.rows, prepared.catalog, prepared.paths))
    trial = _Trial(prepared, pool, priority, hold_spending=goal.hold_spending)
    total, caps = allowances(params, goal.library_years)
    if hold_spending_of:
        limit = store.get(hold_spending_of).card.spend_yuan
        total = min(total, limit) if total is not None else limit
    selection = optimize(pool, prepared.paths, total, caps, params, prepared.rows, prepared.catalog, review=trial)
    return _record(store, trial, selection, kind, base_candidate_id=base_candidate_id, excluded_treatments=excluded_treatments,
                   hold_spending_of=hold_spending_of, ceiling=total)


def _trial(store, manager, cid):
    if cid not in store.trials:
        # A cached preview deliberately has no live optimization matrix. Rebuild and check the seal.
        rebuilt = CandidateStore(store.mission)
        for card in store.summaries():
            restore(rebuilt, manager, card)
            if card.candidate_id == cid:
                break
        store.trials.update(rebuilt.trials)
    return store.trials[cid]


def _exchange(store, manager, base_candidate_id):
    base = store.get(base_candidate_id).card
    previous = _trial(store, manager, base_candidate_id)
    prepared, p = previous.prepared, previous.problem
    if p is None or previous.ids is None:
        raise ValueError("当前只有需求清单，尚无可交换的组合。")
    review = Review(base.priority, store.mission.goal.hold_spending, funding_check=False)
    review.observe(p.paths, p.options)
    ids = review.refine(p, previous.ids, previous.floor, previous.required, reprioritize=False)
    trial = _Trial(prepared, p.options, base.priority, p, ids, previous.floor, previous.required)
    result = previous.result.copy()
    result["alternatives"] = [a | p.summarize(ids) if a["strategy"] == p.policy.strategy else a
                              for a in previous.result["alternatives"]]
    allocation = (*materialize(p.options, ids, prepared.rows, prepared.catalog, p.policy, p.paths), result)
    return _record(store, trial, allocation, "exchange", base_candidate_id=base_candidate_id,
                   excluded_treatments=base.excluded_treatments, hold_spending_of=base.hold_spending_of, ceiling=p.total)


def restore(store, manager, card):
    meta = manager.get_project(store.mission.project_id)
    store.check(meta)
    if card.kind == "exchange":
        restored = _exchange(store, manager, card.base_candidate_id)
    else:
        restored = _solve(store, manager, meta, card.kind, base_candidate_id=card.base_candidate_id,
                          priority=card.priority, investment_yuan=card.investment_yuan,
                          hold_spending_of=card.hold_spending_of, excluded_treatments=card.excluded_treatments)
    # V5.3 checkpoints sealed before impact metrics were carried on the card.
    if not card.metric_units:
        restored = restored.model_copy(update={"metric_units": {}, **dict.fromkeys(IMPACT_UNITS)})
    if restored != card:
        raise ValueError("复算与已核验的候选不一致，请重新规划。")


def _candidate(meta, card, dependency):
    return _result(meta, card.model_dump(), f"{card.candidate_id} · {card.title}，{card.solver_status}。",
                   "网级试算，金额为元，改善量为分·公里·年。", dependency, mode="live_optimization")


@tool
def generate_baseline_program(project_id, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    store = CandidateStore.current(meta)
    if len(store):
        raise ValueError("任务已有基准方案。")
    return _candidate(meta, _solve(store, manager, meta, "baseline"), "regional_library_v2")


@tool
def optimize_program_exchange(project_id, base_candidate_id, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    return _candidate(meta, _exchange(CandidateStore.current(meta), manager, base_candidate_id), "Exchange.sweep")


@tool
def solve_constrained_variant(project_id, base_candidate_id, hold_spending_of=None, excluded_treatments=None,
                              priority=None, investment_yuan=None, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    store = CandidateStore.current(meta)
    base = store.get(base_candidate_id).card
    if not any((hold_spending_of, excluded_treatments, priority, investment_yuan)):
        raise ValueError("请选择一项明确的对照约束。")
    known = store.get(base_candidate_id).preview[0]["method_evidence"]
    exclude = set(base.excluded_treatments)
    for tid in excluded_treatments or []:
        key = tid.replace("-", "_").upper()
        match = next((k for k in (tid, key, "TRT_"+key) if k in known), None)
        if not match:
            raise ValueError("无法识别待排除工法。")
        exclude.add(match)
    card = _solve(store, manager, meta, "variant", base_candidate_id=base_candidate_id,
                  hold_spending_of=hold_spending_of or base.hold_spending_of, priority=priority or base.priority,
                  investment_yuan=investment_yuan or base.investment_yuan, excluded_treatments=sorted(exclude))
    return _candidate(meta, card, "regional_library_v2")


def _delta(a, b):
    return None if a is None or b is None else b-a


def _comparison(base, alternative):
    def groups(item):
        return {(row["group"], row["year"]): row for row in item.preview[0]["assessments"]}
    before, after = groups(base), groups(alternative)
    if before.keys() != after.keys():
        raise ValueError("分组或年份不同，不能合并比较。")
    a, b = base.card, alternative.card
    comparable = a.selected_available and b.selected_available
    annual = []
    for (group, year), prior in before.items():
        following = after[group, year]
        if (prior["evaluated_m"], prior["cutoff"]) != (following["evaluated_m"], following["cutoff"]):
            raise ValueError("有效里程或评价口径不同。")
        delta = following["passed_m"]-prior["passed_m"] if comparable and prior["evaluated_m"] else None
        annual.append(dict(group=group, year=year, evaluated_m=prior["evaluated_m"], passed_m_delta=delta))
    result = dict(candidate_id=b.candidate_id, annual_passed_mileage_delta=annual, metric_units=DELTA_UNITS)
    if not comparable:
        # An unpriced demand register has no financial, engineering or treatment baseline.
        return result | dict.fromkeys(("spend_delta_yuan", "passed_delta_km_year", "efficiency_delta",
            "score_delta_km_year", "changed_group_years", "changed_units", "treatment_switches", *DELTA_UNITS))
    old, new = _selection(base.preview[1]), _selection(alternative.preview[1])
    switches = Counter((old.get(k, (None, None)), new.get(k, (None, None))) for k in old.keys() | new.keys()
                       if old.get(k) != new.get(k))
    for field, delta, _, _ in IMPACT_METRICS.values():
        result[delta] = _delta(getattr(a, field), getattr(b, field))
    return dict(**result,
                changed_group_years=sum(bool(row["passed_m_delta"]) for row in annual),
                spend_delta_yuan=round(b.spend_yuan-a.spend_yuan, 2),
                passed_delta_km_year=_delta(a.passed_km_year, b.passed_km_year),
                efficiency_delta=_delta(a.improvement_per_wan, b.improvement_per_wan),
                score_delta_km_year=_delta(a.score_km_year, b.score_km_year),
                changed_units=sum(switches.values()), treatment_switches=[
                    dict(before=source, after=target, before_year=y, after_year=t, units=n)
                    for ((source, y), (target, t)), n in sorted(switches.items(), key=lambda pair: (-pair[1], str(pair[0])))])


def comparison_result(store, candidate_ids, candidate_id=None):
    if (candidate_id is None) == (candidate_ids is None):
        raise ValueError("请选择单个候选复核或多个候选对照。")
    if candidate_id is not None:
        candidate_ids = [candidate_id]
    if len(set(candidate_ids)) != len(candidate_ids):
        raise ValueError("请对照不同候选。")
    group = [store.get(cid) for cid in candidate_ids]
    return dict(base_candidate_id=candidate_ids[0], candidates=[item.card.model_dump() for item in group],
                comparisons=[_comparison(group[0], item) for item in group[1:]])


@tool
def compare_candidate_plans(project_id, candidate_ids=None, candidate_id=None, *, projects_root=None):
    _, meta = _project(project_id, projects_root)
    data = comparison_result(CandidateStore.current(meta), candidate_ids, candidate_id)
    message = f"已复核候选 {candidate_id} 的原始摘要。" if candidate_id else f"已按道路组和年度对照 {len(candidate_ids)} 个候选。"
    return _result(meta, data, message,
                   "后者减首个候选。达标里程为米，费用为元，效率为每万元现值的分·公里·年。", "regional_library_v2")


@tool
def compute_gap_lower_bound(project_id, candidate_id, include_budget_counterfactual=False, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    store = CandidateStore.current(meta)
    candidate = store.get(candidate_id)
    if include_budget_counterfactual and candidate.card.strategy != "quality":
        raise ValueError("放宽预算的对照仅适用于优先达标目标。")
    summary, rows = candidate.preview
    trial = _trial(store, manager, candidate_id)
    prepared, p = trial.prepared, trial.problem
    paths = prepared.paths
    envelope = supply(paths, trial.pool)
    lookup = {row["segment_id"]: row for row in rows}
    demands = {i: lookup[r["segment_id"]] for i, r in prepared.demands.items()}
    bound = exposure(paths, demands, summary["assessments"])
    ranked = evidence_requests(rows, prepared.graph, trial.priority, bound)
    relaxed = None
    if include_budget_counterfactual and p is not None and trial.ids is not None:
        groups = {g for g, r in paths.targets.items() if trial.priority == "expressway"
                  and r.get("target_group") == "高速公路" and r["target_percent"] is not None}
        relaxed = _budget_test(p, trial.ids, p.summarize(trial.ids), groups, trial.floor,
                               candidate.card.spend_yuan if store.mission.goal.hold_spending else None)
    data = dict(candidate_id=candidate_id, is_counterfactual=True, **envelope, budget_counterfactual=relaxed,
                missing_price=[r for r in ranked if r["kind"] == "parameters"],
                survey_gap=[r for r in ranked if r["kind"] == "survey"])
    return _result(meta, data, "已核对缺口下界，分列计价缺项与调查需求。", "公里·年，乐观下界仅适用于当前供给。",
                   "supply", "evidence_requests", mode="counterfactual")


@tool
def run_sensitivity_probe(project_id, candidate_id, treatment_id, assumption="recovery_lower",
                          base_candidate_id=None, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    store = CandidateStore.current(meta)
    card = store.get(candidate_id).card
    trial = _trial(store, manager, candidate_id)
    prepared, p = trial.prepared, trial.problem
    key = treatment_id.replace("-", "_").upper()
    tid = treatment_id if treatment_id in card.treatment_counts else key if key.startswith("TRT_") else "TRT_" + key
    data = dict(candidate_id=candidate_id, base_candidate_id=base_candidate_id, treatment_id=tid,
                assumption=assumption, is_counterfactual=True, available=False, gain_drop_fraction=None,
                reselection_count=None, fixed_gain=None)
    review = Review(card.priority, funding_check=False)
    review.original = {}
    original_gain = 0.
    if base_candidate_id:
        base = store.get(base_candidate_id).card
        control = _trial(store, manager, base_candidate_id)
        review.original = {o.index: o for s in control.chosen for o in s.members}
        original_gain = base.score_km_year
    if p and tid in card.probe_treatments and original_gain is not None:
        if store.mission.goal.hold_spending and card.base_candidate_id:
            review.hold_spending = True
            review.base = dict(spend_yuan=store.get(card.base_candidate_id).card.spend_yuan)
        probe = recovery_test(review, trial.chosen, p.paths, prepared.offers, prepared.rows, prepared.catalog,
                              prepared.meta.parameters, p.total, p.caps, treatment_id=tid)
        if probe:
            gain = card.score_km_year - original_gain
            drop = gain-probe["fixed_gain"]
            data.update(probe, available=True, original_gain=gain, fixed_gain_drop=drop,
                        gain_drop_fraction=drop/gain if gain > 1e-9 else None,
                        reselection_count=(probe["reselection"] or {}).get("count"))
    message = "已按恢复区间下限核算固定计划和重新比选结果。" if data["available"] else "没有与该增量匹配的恢复区间，未假设效果。"
    return _result(meta, data, message, "固定计划改善量为分·公里·年，重新比选采用量为单元数。",
                   "recovery_test", refs=[data["source"]] if data["available"] else [], mode="counterfactual")


@tool
def trace_unit_samples(project_id, candidate_id, focus, sample_count=1, base_candidate_id=None, *, projects_root=None):
    manager, meta = _project(project_id, projects_root)
    store = CandidateStore.current(meta)
    candidate = store.get(candidate_id)
    summary, rows = candidate.preview
    if focus == "changed_unit":
        base_id = base_candidate_id or candidate.card.base_candidate_id
        if not base_id:
            raise ValueError("变更追溯需要原候选。")
        original, proposed = _selection(store.get(base_id).preview[1]), _selection(rows)
        selected = [r for r in rows if original.get(r["segment_id"]) != proposed.get(r["segment_id"])]
    elif focus == "missing_price":
        selected = [r for r in rows if r["status"] == "待核" and r["unpriced_ids"]]
    else:
        selected = [r for r in rows if r["status"] == "待核" and (r["pending"] or r["investigation_ids"])]
    samples, refs = [], []
    for row in selected[:sample_count]:
        sid = row["segment_id"]
        year = row["year"] if row["status"] == "拟安排" else row["comparison_year"] or row["demand_year"]
        receipt = treatment_gap(manager, meta, sid, year, summary["horizon"], summary["metric"],
                                summary["decay_model"], excluded_treatments=candidate.card.excluded_treatments)
        item = receipt["result"] | dict(original_distress=row["distress_quantities"], pending=row["pending"])
        if focus == "changed_unit":
            item.update(before=original.get(sid), after=proposed.get(sid))
        samples.append(item)
        refs.extend(receipt["evidence_refs"])
    return _result(meta, dict(candidate_id=candidate_id, focus=focus, sample_count=len(samples), samples=samples),
                   f"已回查 {len(samples)} 个符合条件的原表单元。", "单元原表位置、病害量、规则与条件性调查项。",
                   "portfolio_v2.preview", "check_span", refs=list(dict.fromkeys(refs)))
