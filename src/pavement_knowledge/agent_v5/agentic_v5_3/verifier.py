"""Bind every displayed reason to typed values from this turn, including counterfactual labels."""
from math import isclose

from ..engineering_state import Verification
from ..receipt_audit import resolve_path
from ..schemas import TypedClaim
from . import CAPABILITIES, CANDIDATE_TOOLS
from .schemas import (DELTA_UNITS, IMPACT_METRICS, IMPACT_UNITS, AgentStepDecision, GroundedReason,
                      NextEngineeringAction, RecommendationPackage, RejectedAlternative)
from .skills import load_skill

UNITS = {"spend_yuan": "元", "funded_units": "个单元", "pending_count": "个单元", "demand_count": "个单元",
         "shortfall_km_year": "公里·年", "passed_km_year": "公里·年", "min_gap_km_year": "公里·年",
         "improvement_per_wan": "分·公里·年/万元", "score_km_year": "分·公里·年",
         "gain_drop_fraction": "比例", "latest_count": "个单元", "sample_count": "个单元",
         "gap_reduction_km_year": "公里·年", "mean_reduction_score_km_year": "分·公里·年",
         "reselection_count": "个单元", "spend_delta_yuan": "元", "passed_delta_km_year": "公里·年",
         "changed_group_years": "组次", "anchor_count": "处", "tested_units": "个单元",
         **IMPACT_UNITS, **DELTA_UNITS}
WARNING = "高敏感性：按恢复区间下限复算，固定计划改善增量缩水超过 50%。请核对地区养护前后实测。"


def bound_receipt(r, mission, action=None):
    """One scope and provenance check for execution, recommendation and later recall."""
    return (r.tool_name in CAPABILITIES and r.execution_mode in CAPABILITIES[r.tool_name][1:]
            and not r.reused and r.is_counterfactual == (r.execution_mode == "counterfactual")
            and r.project_id == r.params.get("project_id") == mission.project_id
            and r.input_data_version == r.applicable_scope.get("data_version") == mission.data_version
            and r.applicable_scope.get("parameter_version") == mission.parameter_version
            and r.params.get("route_id", mission.goal.route_id) == mission.goal.route_id
            and r.params.get("library_years", mission.goal.library_years) == mission.goal.library_years
            and (action is None or r.tool_name == action.tool and action.params.items() <= r.params.items()))


def _claim(receipt, path):
    value = resolve_path(receipt.result, path)
    key = path.split(".")[-1]
    if key not in UNITS or type(value) not in (int, float):
        raise ValueError("不可引用空值或非量化结果。")
    return TypedClaim(receipt_id=receipt.receipt_id, result_path=path, value=value, unit=UNITS[key],
                      execution_mode=receipt.execution_mode, is_counterfactual=receipt.is_counterfactual,
                      evidence_refs=receipt.evidence_refs[:2])


def sensitive(receipts):
    methods = set()
    for r in receipts:
        if r.tool_name != "run_sensitivity_probe":
            continue
        d = r.result
        drop = d.get("gain_drop_fraction")
        if d.get("available"):
            gain = d["original_gain"]
            fixed = d["fixed_proposed"]["score_km_year"] - d["fixed_original"]["score_km_year"]
            if (not isclose(d["fixed_gain"], fixed, abs_tol=1e-8)
                    or not isclose(d["fixed_gain_drop"], gain-fixed, abs_tol=1e-8)
                    or (gain > 1e-9 and (drop is None or not isclose(drop, (gain-fixed)/gain, abs_tol=1e-9)))
                    or (gain <= 1e-9 and drop is not None)
                    or d["reselection_count"] != (d["reselection"] or {}).get("count")):
                raise ValueError("固定计划改善量与敏感性回执不一致。")
        elif any(d.get(k) is not None for k in (
                "lower", "configured", "original_gain", "fixed_original", "fixed_proposed", "fixed_gain",
                "fixed_gain_drop", "gain_drop_fraction", "reselection", "reselection_count")):
            raise ValueError("敏感性试验不可用时不得给出效果或重选结果。")
        if drop is not None and drop > .5:
            methods.add(d["treatment_id"])
    return sorted(methods)


def _bindings(receipts):
    bindings = {}
    for r in receipts:
        if r.tool_name in CANDIDATE_TOOLS:
            bindings[r.result["candidate_id"]] = (r, "")
        elif r.tool_name == "compare_candidate_plans":
            for i, c in enumerate(r.result["candidates"]):
                bindings.setdefault(c["candidate_id"], (r, f"candidates.{i}."))
    return bindings


def _candidate_reason(card, binding):
    r, prefix = binding
    if card.selected_available:
        text = f"试排覆盖 {card.funded_units:,} 个单元，支出 {card.spend_yuan:,.2f} 元。"
        paths = ["funded_units", "spend_yuan"]
        if metric := IMPACT_METRICS.get(card.strategy):
            field, _, label, unit = metric
            value = getattr(card, field)
            if value is not None:
                text += f"{label}为 {value:,.3f} {unit}。"
                paths.append(field)
            elif card.funded_units:
                raise ValueError("已安排的方案缺少所选目标的核算结果。")
    else:
        text = f"保留 {card.demand_count:,} 个网级需求，{card.solver_status}。"
        paths = ["demand_count"]
    return GroundedReason(summary=text, claims=[_claim(r, prefix + k) for k in paths])


def model_reason(receipt):
    d = receipt.result
    sample = f"最近一期回看有 {d['latest_count']:,} 个共同实测单元。" if d["latest_count"] else "没有可回看的共同实测样本。"
    return GroundedReason(summary=f"选用{d['model_name']}。{sample}{d['reason']}",
                          claims=[_claim(receipt, "latest_count")])


def gap_reasons(receipt):
    reasons, d = [], receipt.result
    trial = d.get("budget_counterfactual") or {}
    if trial.get("status") == "tested":
        gap, mean = trial["gap_reduction_km_year"], trial["mean_reduction_score_km_year"]
        text = (f"仅放宽资金限制时，路率缺口减少量为 {gap:,.3f} 公里·年，均值缺口减少量为 "
                f"{mean:,.3f} 分·公里·年。")
        text += "该对照超出原限额，仅用于诊断。" if trial["identified"] else "该对照未证实资金是瓶颈。"
        reasons.append(GroundedReason(summary=text, claims=[_claim(receipt, "budget_counterfactual."+key)
            for key in ("gap_reduction_km_year", "mean_reduction_score_km_year")]))
    if d.get("min_gap_km_year") is not None:
        reasons.append(GroundedReason(summary=f"当前工法和有效里程下，路率缺口的乐观下界为 "
            f"{d['min_gap_km_year']:,.3f} 公里·年。实际施工还受跨年互斥等约束。",
            claims=[_claim(receipt, "min_gap_km_year")]))
    return reasons


def synthesize(decision, store, receipts):
    cid = decision.recommended_candidate_id
    card = store.get(cid).card
    bindings = _bindings(receipts)
    if cid not in bindings:
        raise ValueError("推荐前须取得本轮候选回执。")
    reasons = [_candidate_reason(card, bindings[cid])]
    r, prefix = bindings[cid]
    if card.shortfall_km_year is not None:
        text = f"逐组逐年核算后，路率缺口为 {card.shortfall_km_year:,.3f} 公里·年。"
        claims = [_claim(r, prefix + "shortfall_km_year")]
        if card.improvement_per_wan is not None:
            text += f"每万元费用现值对应改善 {card.improvement_per_wan:,.3f} 分·公里·年。"
            claims.append(_claim(r, prefix + "improvement_per_wan"))
        reasons.append(GroundedReason(summary=text, claims=claims))
    rejected = []
    for other in store.summaries():
        if other.candidate_id == cid:
            continue
        if other.candidate_id not in bindings:
            raise ValueError("备选缺少本轮可核验回执，请先比较。")
        reason = _candidate_reason(other, bindings[other.candidate_id])
        if other.selected_available and card.selected_available:
            if other.excluded_treatments != card.excluded_treatments:
                reason.summary += "两版采用的工法限制不同。"
            elif metric := IMPACT_METRICS.get(card.strategy):
                reason.summary += f"本轮按{metric[2]}对照两版试排。"
            elif (card.shortfall_km_year, card.mean_gap_score_km_year, card.spend_yuan) == (
                    other.shortfall_km_year, other.mean_gap_score_km_year, other.spend_yuan):
                reason.summary += "路率、均值缺口和名义支出相同，保留作对照。"
            elif other.spend_yuan > card.spend_yuan:
                reason.summary += "这版需要更多名义支出。"
            else:
                reason.summary += "结合本轮目标，对照支出与改善量后保留为备选。"
        rejected.append(RejectedAlternative(candidate_id=other.candidate_id, reason=reason))
    requested = decision.reason_receipt_ids
    if set(requested) - {r.receipt_id for r in receipts}:
        raise ValueError("推荐引用了本轮不存在的回执。")
    actions = []
    for receipt in sorted(receipts, key=lambda item: item.receipt_id not in requested):
        d, name = receipt.result, receipt.tool_name
        if name == "compute_gap_lower_bound" and d["candidate_id"] == cid:
            reasons.extend(gap_reasons(receipt))
            for kind in ("missing_price", "survey_gap"):
                if items := d.get(kind):
                    first = items[0]
                    actions.append(NextEngineeringAction(level="L2", receipt_id=receipt.receipt_id,
                        action=f"核查{first['name']}涉及的单元，优先补齐" + "、".join(first["fields"]) + "。"))
        elif name == "benchmark_decay_models":
            reasons.append(model_reason(receipt))
        elif name == "run_sensitivity_probe" and d.get("gain_drop_fraction") is not None:
            text = f"{d['candidate_id']} 的{d['name']}按恢复下限复算，固定计划改善增量的降幅为 {d['gain_drop_fraction']:.1%}。"
            claims = [_claim(receipt, "gain_drop_fraction")]
            if d.get("reselection_count") is not None:
                text += f"重新比选后，该工法用于 {d['reselection_count']:,} 个单元。"
                claims.append(_claim(receipt, "reselection_count"))
            reasons.append(GroundedReason(summary=text, claims=claims))
        elif name == "compare_candidate_plans":
            for i, change in enumerate(d["comparisons"]):
                if cid not in {change["candidate_id"], d["base_candidate_id"]}:
                    continue
                path = f"comparisons.{i}."
                if change["spend_delta_yuan"] is None:
                    text = f"{change['candidate_id']} 与 {d['base_candidate_id']} 中有方案仅列需求，无法比较支出或改善量。"
                    reasons.append(GroundedReason(summary=text, claims=[
                        _claim(receipt, f"candidates.{j}.demand_count") for j in (0, i+1)]))
                    continue
                text = (f"{change['candidate_id']} 相比 {d['base_candidate_id']}，支出变化 "
                        f"{change['spend_delta_yuan']:+,.2f} 元。")
                claims = [_claim(receipt, path+"spend_delta_yuan")]
                if change["passed_delta_km_year"] is not None:
                    text += (f"达标里程合计变化 {change['passed_delta_km_year']:+,.3f} 公里·年，"
                             f"涉及 {change['changed_group_years']} 个分组年度。")
                    claims.extend(_claim(receipt, path+k) for k in ("passed_delta_km_year","changed_group_years"))
                if metric := IMPACT_METRICS.get(card.strategy):
                    _, delta, label, unit = metric
                    if change[delta] is not None:
                        text += f"{label}变化 {change[delta]:+,.3f} {unit}。"
                        claims.append(_claim(receipt, path+delta))
                reasons.append(GroundedReason(summary=text, claims=claims))
        elif name in {"trace_unit_samples", "query_normative_evidence", "plan_investigation_voi"}:
            key = {"trace_unit_samples": "sample_count", "query_normative_evidence": "anchor_count",
                   "plan_investigation_voi": "tested_units"}[name]
            if d.get(key):
                reasons.append(GroundedReason(summary=receipt.summary, claims=[_claim(receipt, key)]))
    if not actions:
        actions.append(NextEngineeringAction(level="L2", receipt_id=r.receipt_id,
            action="核对施工段计量、工法适用条件与本地报价。" if card.selected_available else
                   "按项目库待核原因补齐同口径指标和工法计价依据后复算。"))
    high = sorted(set(store.mission.high_sensitivity) | set(sensitive(receipts)))
    disclosures = [v for skill in dict.fromkeys([*store.mission.active_skills, "recommendation_synthesis"])
                   for v in load_skill(skill).mandatory_disclosures]
    return RecommendationPackage(recommended_candidate_id=cid, parameter_version=store.mission.parameter_version,
            reason_receipt_ids=requested, reasons=reasons[:8], rejected_alternatives=rejected, next_actions=actions, high_sensitivity=high,
            warnings=([WARNING] if high else []) + card.limitations, disclosures=list(dict.fromkeys(disclosures)))


def verify_recommendation(package, receipts, store, meta):
    errors = []
    try:
        store.check(meta)
        if package.parameter_version != meta.parameter_version:
            errors.append("parameter_version")
        evidence = {r.receipt_id: r for r in receipts}
        if len(evidence) != len(receipts):
            errors.append("duplicate_receipt")
        for r in receipts:
            if not bound_receipt(r, store.mission):
                errors.append("receipt_binding")
            if r.tool_name in CANDIDATE_TOOLS:
                if r.result != store.get(r.result["candidate_id"]).card.model_dump():
                    errors.append("candidate_binding")
            elif r.tool_name == "compare_candidate_plans":
                from .tools import comparison_result
                if r.result != comparison_result(store, r.params.get("candidate_ids"), r.params.get("candidate_id")):
                    errors.append("comparison_binding")
        cid = package.recommended_candidate_id
        picked = store.get(cid)
        if (picked.card.is_counterfactual or picked.preview[0].get("is_counterfactual")
                or picked.card.parameter_version != meta.parameter_version or cid not in _bindings(receipts)):
            errors.append("candidate_binding")
        alternatives = [a.candidate_id for a in package.rejected_alternatives]
        if len(set(alternatives)) != len(alternatives) or set(alternatives) != store.entries.keys() - {cid}:
            errors.append("alternative_binding")
        high = set(sensitive(receipts)) | set(store.mission.high_sensitivity)
        if high != set(package.high_sensitivity) or high and WARNING not in package.warnings:
            errors.append("high_sensitivity_warning")
        for reason in [*package.reasons, *(a.reason for a in package.rejected_alternatives)]:
            for claim in reason.claims:
                exact = _claim(evidence[claim.receipt_id], claim.result_path)
                if exact != claim or type(exact.value) is not type(claim.value):
                    errors.append("claim_binding")
        if any(a.receipt_id not in evidence for a in package.next_actions):
            errors.append("action_binding")
        # A numerically valid claim from a different candidate must not justify this recommendation.
        decision = AgentStepDecision(action="submit_recommendation", recommended_candidate_id=cid,
                                     reason_receipt_ids=package.reason_receipt_ids)
        if package != synthesize(decision, store, receipts):
            errors.append("reason_binding")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        errors.append("invalid_recommendation")
    return Verification(ok=not errors, errors=list(dict.fromkeys(errors)))
