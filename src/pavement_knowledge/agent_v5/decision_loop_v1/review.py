"""One ephemeral decision task, with a bounded action policy and a verifiable result."""
import json
from collections import Counter, defaultdict
from dataclasses import replace

from pavement_knowledge.core.hashing import digest
from pavement_knowledge.decision_v3 import load_catalog

from ..library_allocation import PlanningTimeout, Program, optimize, sections
from ..portfolio_v2.choices import snapshot
from .diagnosis import diagnose, evidence_requests, exposure, supply
from .exchange import Exchange, objective
from .runtime import report

MAX_SWEEPS = 3


def compare_passed(paths, original, assessments):
    """Reconstruct the ordinary plan before capping each group's credit at its target."""
    scores = paths.scores[:, 1:].copy()
    for i, offer in original.items():
        scores[i] += offer.effect
    for old, new in zip(paths.assessments(scores), assessments, strict=True):
        if (old["group"], old["year"], old["evaluated_m"]) != (new["group"], new["year"], new["evaluated_m"]):
            raise ValueError("两轮的道路分组、年份或有效评定长度不同，不能比较。")
        new["original_passed_m"] = old["passed_m"]
    return tuple(sum(row[key] for row in assessments)/1000 for key in ("original_passed_m", "passed_m"))


def priced_example(option, catalog, basis):
    """Record the assumptions actually used for the curve, independent of later project edits."""
    spec = catalog["treatments"][option["id"]]
    extra = sum(catalog["ancillary_per_m2"].values())
    preparation = sum(catalog["pretreatments_per_m2"][code] for code in option["pretreatment"])
    return option | dict(cost_basis=basis, unit_price=spec["price_"+basis], ancillary=extra,
                         preparation=preparation, price_proxy=spec.get("price_proxy"),
                         life_years=spec["life_years"][0], life_source=spec["life_source"],
                         recovery_pci=spec["recovery"]["pci"], recovery_source=spec["recovery_source"])


def _fixed_effects(paths, offers):
    """Evaluate a fixed selection under the same changed recovery assumption on both sides."""
    scores = paths.scores[:, 1:].copy()
    gain = 0.
    for offer in offers:
        scores[offer.index] += offer.effect
        gain += offer.effect.sum()*paths.length[offer.index]/1000
    targets = list(paths.assessments(scores))
    return dict(score_km_year=float(gain),
                shortfall_km_year=sum((r["gap_pp"] or 0.)*r["evaluated_m"]/1e5 for r in targets),
                mean_gap_score_km_year=sum((r["mean_gap"] or 0.)*r["evaluated_m"]/1000 for r in targets))


def recovery_reference(tid, catalog, policy, references):
    """Only use the interval associated with the exact effect used by the solver."""
    spec = catalog["treatments"][tid]
    local = policy.effects.get(tid)
    reference = references.get(tid, {})
    if (reference.get("recovery_ci") and not (local and "pci" in local.recovery)
            and tid not in policy.scenarios and spec.get("recovery_ci") == reference["recovery_ci"]
            and reference["recovery_ci"][0] < spec["recovery"]["pci"] == reference["recovery"]["pci"]):
        return reference


def recovery_test(review, chosen, paths, offers, rows, catalog, params, total, caps, *, treatment_id=None):
    """Stress the largest net increase with a catalog interval, then let the same objective reselect."""
    before = Counter(o.method for o in review.original.values())
    after = Counter(o.method for s in chosen for o in s.members)
    policy = params.planning
    references = load_catalog()["treatments"]
    for tid, extra in (after-before).most_common():
        if treatment_id is not None and tid != treatment_id:
            continue
        if reference := recovery_reference(tid, catalog, policy, references):
            spec = catalog["treatments"][tid]
            break
    else:
        return None
    report("正在核对新增采用较多的工法，按已有 PCI 恢复区间下限重新比选…")
    low = spec["recovery_ci"][0]
    variant = spec | dict(recovery=spec["recovery"] | dict(pci=low))
    def change(o):
        return replace(o, effect=paths.effect(o.index,o.period,variant)) if o.method==tid else o
    result = dict(treatment_id=tid, name=spec["name"], source=reference["recovery_source"],
                  configured=spec["recovery"]["pci"], lower=low, extra=extra,
                  original_count=before[tid], proposed_count=after[tid],
                  fixed_original=_fixed_effects(paths,(change(o) for o in review.original.values())),
                  fixed_proposed=_fixed_effects(paths,(change(o) for s in chosen for o in s.members)),
                  reselection=None)
    result["fixed_gain"] = result["fixed_proposed"]["score_km_year"]-result["fixed_original"]["score_km_year"]
    # Recovery affects benefit and threshold crossings. Screening, prices and eligibility are unchanged.
    pool = list(sections((change(o) for o in offers),rows,catalog,paths))
    trial = Review(review.priority, funding_check=False)
    trial.observe(paths,pool)
    if review.hold_spending:
        total = review.base["spend_yuan"]
    try:
        selected, _, status = optimize(pool,paths,total,caps,params,rows,catalog,review=trial)
    except PlanningTimeout:
        return result | dict(issue="下限情景求解超时，仅列原组合的效果对照。")
    if not trial.final:
        return result | dict(issue=status["solver_status"])
    result["reselection"] = trial.final | dict(count=sum(o.method==tid for s in selected for o in s.members))
    return result


def _budget_test(p, chosen, current, priority_groups, floor, hold_cap=None):
    """Give every unit enough money for its most expensive offer. Keep all other constraints."""
    costs = [defaultdict(int) for _ in p.caps]
    for o in p.options:
        amounts = costs[o.period]
        amounts[o.offer.index] = max(amounts[o.offer.index], o.cents+o.setup)
    caps = [sum(group.values())/100 for group in costs]
    if (all(a <= b for a,b in zip(caps,p.caps)) and (p.total is None or sum(caps) <= p.total)
            and (hold_cap is None or sum(caps) <= hold_cap)):
        return dict(status="redundant", identified=False, note="各期和总额足以覆盖候选费用上界。")
    relaxed = Program(p.options, p.paths, None, caps, p.policy, p.impacts)
    if relaxed.network:
        relaxed.network.feasible.append((chosen, current))
    try:
        ids = relaxed.solve("credit", floor if priority_groups else 0., priority_groups=priority_groups)
    except PlanningTimeout:
        return dict(status="unresolved", identified=False, note="资金对照求解超时，保留已核验的原限额方案。")
    if ids is None:
        return dict(status="unresolved", identified=False, note="资金对照未找到可核实的组合。")
    trial = relaxed.summarize(ids)
    if relaxed.network:
        search = Exchange(relaxed, floor if priority_groups else 0., 0., priority_groups)
        for _ in range(MAX_SWEEPS):
            proposal, moves, _, _ = search.sweep(ids, trial)
            if not moves:
                break
            ids, trial = proposal, relaxed.summarize(proposal)
    years = [y for y,x,cap in zip(p.paths.years, trial["annual_spend_yuan"],p.caps) if x > cap+.001]
    excess = p.total is not None and trial["spend_yuan"] > p.total+.001
    improvement = current["shortfall_km_year"]-trial["shortfall_km_year"]
    mean = current["mean_gap_score_km_year"]-trial["mean_gap_score_km_year"]
    # Only an improvement outside the actual limit is evidence of a financing tradeoff.
    improved = improvement > 1e-7 or abs(improvement) <= 1e-7 and mean > 1e-7
    # The accepted combination itself remains feasible in the relaxed experiment.
    if not improved:
        trial, years, excess, improvement, mean = current, [], False, 0., 0.
    exceeds_hold = hold_cap is not None and trial["spend_yuan"] > hold_cap+.001
    return dict(status="tested", identified=bool(improved and (years or excess or exceeds_hold)), exceeded_years=years,
                exceeded_total=excess, exceeded_hold=exceeds_hold, spend_yuan=trial["spend_yuan"], gap_reduction_km_year=improvement,
                mean_reduction_score_km_year=mean, shortfall_km_year=trial["shortfall_km_year"],
                mean_gap_score_km_year=trial["mean_gap_score_km_year"], annual_spend_yuan=trial["annual_spend_yuan"],
                note="仅在诊断中移除资金上限。其他条件相同，结果不参加推荐和入库。")


def _step(action, reason, accepted, metrics, **details):
    return dict(action=action, reason=reason, accepted=accepted,
                **{k:metrics[k] for k in ("spend_yuan","pv_yuan","shortfall_km_year","mean_gap_score_km_year",
                                            "score_km_year","service","net_benefit_yuan","carbon_t")}, **details)


class Review:
    """Observe the ordinary plan before choosing which hypothesis to test."""
    def __init__(self, priority="network", hold_spending=False, *, funding_check=True):
        self.priority = priority
        self.hold_spending = hold_spending
        self.funding_check = funding_check
        self.sensitivity = None
        self.steps = []
        self.base = self.final = self.probe = None
        self.stop = "尚无可供调整的资金组合，先核对限制条件。"

    def observe(self, paths, options):
        report("正在核算每个分组能补足的里程，生成同约束试排…")
        self.envelope = supply(paths, options)

    def refine(self, p, ids, floor, required, *, exchange=True, reprioritize=True):
        strategy = p.policy.strategy
        self.cost_basis = p.policy.cost_basis
        report("正在复核目标缺口，比较不同工法与施工年份…")
        base = self.base = p.summarize(ids)
        self.original = {p.options[i].offer.index:p.options[i].offer for i in ids}
        self.steps.append(_step("baseline", "按同一模型、范围和项目约束取得一次普通试排。", None, base))
        groups = {g for g,r in p.paths.targets.items()
                  if r.get("target_group") == "高速公路" and r["target_percent"] is not None
                  and any(x["group"] == g for x in self.envelope["groups"])} if self.priority == "expressway" else set()
        def rank(chosen, result):
            return (-p.priority_credit(chosen, groups) if groups else 0., *objective(strategy, result))
        def attempt(action, reason, proposal, **details):
            nonlocal ids, base
            tested = p.summarize(proposal)
            accepted = bool(rank(proposal, tested) < rank(ids, base))
            if accepted:
                ids, base = proposal, tested
            self.steps.append(_step(action, reason, accepted, tested, **details))
            return accepted

        if self.priority == "expressway" and reprioritize:
            if strategy != "quality":
                raise ValueError("分级优先与达标目标配合使用。")
            if groups:
                self.base["priority_closed_km_year"] = p.priority_credit(ids,groups)/1000
                trial = (Program(p.options, p.paths, base["spend_yuan"], p.caps, p.policy, p.impacts)
                         if self.hold_spending else p)
                try:
                    proposal = trial.solve("credit", floor, priority_groups=groups)
                    reason = "未找到满足全网改善下限的高速优先组合。"
                except PlanningTimeout:
                    proposal = None
                    reason = "高速优先对照未在时限内求解，保留已核验的全网方案。"
                if proposal is not None:
                    attempt("priority", "在全网达标改善下限内先补高速公路路率缺口。", proposal,
                            priority_closed_km_year=p.priority_credit(proposal,groups)/1000)
                else:
                    self.steps.append(_step("priority", reason, False, base))
            else:
                self.steps.append(_step("priority", "当前范围没有可单独评价的高速公路，保留原分组。", False, base))

        credit_floor = floor if strategy != "quality" or groups else 0.
        score_floor = required if strategy not in ("quality","performance") else 0.
        if not exchange:
            self.stop = "仅执行本轮指定的优先顺序，不做局部调整。"
        elif not p.network:
            self.stop = "本次整数规划已按选定目标求解，无需用同一组条件重复搜索。"
        elif not ids:
            self.stop = "本轮没有可调整的施工段。"
        else:
            search = Exchange(p, credit_floor, score_floor, groups)
            if not self.hold_spending and strategy in ("quality","performance") and not groups and base["spend_yuan"] < search.total/100:
                proposed, moves, tested, added = search.sweep(ids, base, spending_cap=base["spend_yuan"])
                attempt("same_spend", "先把总支出封顶在原试排金额，检验不增加投资还能改善多少。", proposed,
                        moves=moves, tested=tested, reserve_units=added)
            for _ in range(MAX_SWEEPS):
                reason = ("路率仍有可改善空间，优先复核缺口集中的施工年度和工法。"
                          if strategy == "quality" and base["shortfall_km_year"] > (self.envelope["min_gap_km_year"] or 0.)+1e-7
                          else "保持路率缺口不扩大，复核均值缺口和进场费用。" if strategy == "quality"
                          else "保持项目改善下限，按本轮效益目标复核工法与实施年。")
                proposed, moves, tested, added = search.sweep(ids, base,
                    spending_cap=self.base["spend_yuan"] if self.hold_spending else None)
                if not attempt("exchange", reason, proposed, moves=moves, tested=tested, reserve_units=added):
                    self.stop = "再换工法或施工年未得到更优的可行组合，保留已核验结果。"
                    break
            else:
                self.stop = "已达到本次局部搜索轮数上限，保留通过复核的最佳组合。"
        self.final = p.summarize(ids)
        if (self.hold_spending and self.final["spend_yuan"] > self.base["spend_yuan"]
                or self.final["closed_km_year"]*1000+1e-5 < credit_floor
                or self.final["score_km_year"]+1e-5 < score_floor):
            raise ValueError("调整后未满足原项目改善下限。")
        if groups:
            self.final["priority_closed_km_year"] = p.priority_credit(ids,groups)/1000
        if self.funding_check and strategy == "quality" and (
                self.final["shortfall_km_year"] > (self.envelope["min_gap_km_year"] or 0.)+1e-7
                or self.final["mean_gap_score_km_year"] > (self.envelope["min_mean_gap_score_km_year"] or 0.)+1e-7):
            report("正在单独检验资金限制，核对年度支出和连续施工条件…")
            self.probe = _budget_test(p, ids, self.final, groups, floor,
                                      self.base["spend_yuan"] if self.hold_spending else None)
        return ids

    def changes(self, demands, graph, paths, catalog):
        """Bind each edit to its original engineering unit, before rows are sorted for display."""
        if not self.final:
            return None
        groups = defaultdict(list)
        counts = dict(added=0, removed=0, revised=0)
        for i, r in demands.items():
            original = self.original.get(i)
            prior, year = (original.method,paths.years[original.period]) if original else (None,None)
            method = r["method_id"] if r["status"]=="拟安排" else None
            current = r["year"] if method else None
            name = graph[prior]["scenario"]["name"] if prior else None
            if (prior,year) == (method,current):
                action = "保持原安排" if prior else "未安排"
            else:
                kind = "added" if not prior else "removed" if not method else "revised"
                counts[kind] += 1
                action = {"added":"补入计划","removed":"转入储备","revised":"调整年度或工法"}[kind]
                groups[prior,year,method,current].append(i)
            r.update(original_method_id=prior, original_method=name, original_year=year, decision_change=action)
        examples = []
        for (old,y,new,t), items in sorted(groups.items(), key=lambda x:-len(x[1]))[:5]:
            i = items[0]
            row = demands[i]
            sample = {k:row[k] for k in ("route_id","segment_id","start_m","end_m","direction_code","lane_code","area_m2","area_source",
                                         "source_locator","origin_pci","start_score","baseline_path","pci_path")}
            original = snapshot(self.original[i], paths, catalog) if old else None
            latest = next(o for o in row["options"] if o["id"]==new) if new else None
            sample.update(original=priced_example(original,catalog,self.cost_basis) if original else None,
                          proposed=priced_example(latest,catalog,self.cost_basis) if latest else None)
            examples.append(dict(before=graph[old]["name"] if old else None, original_year=y,
                                 after=graph[new]["name"] if new else None, year=t, units=len(items), sample=sample))
        return dict(**counts, total=sum(counts.values()), examples=examples)

    def finish(self, schedule, rows, graph, demands, paths, comparison, catalog):
        bound = exposure(paths, demands, schedule["assessments"])
        requests = evidence_requests(rows, graph, self.priority, bound)
        diagnosis = diagnose(schedule, comparison, self.envelope, self.final, self.probe)
        if self.final:
            if (self.final["spend_yuan"] != schedule["spend_yuan"]
                    or self.final["annual_spend_yuan"] != [r["spend_yuan"] for r in schedule["years"]]):
                raise ValueError("回算明细与调整建议资金不一致。")
            if not self.envelope["unassessed"]:
                final_gap = sum((a["gap_pp"] or 0.)*a["evaluated_m"]/100000 for a in schedule["assessments"])
                mean_gap = sum((a["mean_gap"] or 0.)*a["evaluated_m"]/1000 for a in schedule["assessments"])
                if (abs(final_gap-self.final["shortfall_km_year"]) > 1e-5
                        or abs(mean_gap-self.final["mean_gap_score_km_year"]) > 1e-5):
                    raise ValueError("逐组复核的路率或均值缺口与试排不一致。")
        caps = [y["cap_yuan"] for y in schedule["years"]]
        limits = [x for x in [schedule["total_yuan"], sum(caps) if None not in caps else None] if x is not None]
        budget = min(limits) if limits else None
        remaining = round(budget-schedule["spend_yuan"],2) if budget is not None and self.final else None
        delta = {}
        if self.final:
            self.base["passed_km_year"], self.final["passed_km_year"] = compare_passed(
                paths, self.original, schedule["assessments"])
            for k in ("passed_km_year","shortfall_km_year","mean_gap_score_km_year","pv_yuan","spend_yuan","score_km_year",
                      "carbon_t","net_benefit_yuan","service","priority_closed_km_year"):
                if self.final.get(k) is not None and self.base.get(k) is not None:
                    delta[k] = self.final[k]-self.base[k]
        return dict(version="decision_loop_v1", priority=self.priority, hold_spending=self.hold_spending,
                    base=self.base, final=self.final, recovery_test=self.sensitivity,
                    delta=delta, steps=self.steps, stop=self.stop, envelope=self.envelope,
                    funding_test=self.probe, diagnosis=diagnosis, requests=requests, changes=self.changes(demands,graph,paths,catalog),
                    budget_yuan=budget, remaining_yuan=remaining,
                    accepted=sum(s["accepted"] is True for s in self.steps))


def signature(summary, rows):
    """Bind any later workbench preview to the exact project, objectives, and per-unit decisions."""
    fields = ("project_id","parameter_version","data_version","horizon","route_id","metric","decay_model",
              "strategy","investment_yuan","origin","counts","scheduled_sections","spend_yuan")
    review = summary.get("decision_review") or {}
    data = [summary.get(k) for k in fields] + [review.get(k) for k in ("priority","hold_spending")]
    data.extend([summary["parameters"], summary["assessments"], summary["years"], review.get("changes")])
    if review.get("recovery_test"):
        data.append(review["recovery_test"])
    if "candidate_constraints" in summary:
        data.append(summary["candidate_constraints"])
    data.append([(r["segment_id"],r["year"],r["status"],r.get("method_id"),r.get("section"),
                  r.get("original_year"),r.get("original_method_id"),round(100*(r.get("allocated_yuan") or 0.))) for r in rows])
    return digest(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",",":")))
