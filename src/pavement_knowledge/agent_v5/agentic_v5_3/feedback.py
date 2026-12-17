"""Read-only explanations of a committed mission, with no model calls or solver replay."""
from itertools import chain

from ..decision_loop_v1.feedback import reuse_receipts
from ..planning_inputs import project_scope
from . import CAPABILITIES
from .verifier import _claim, gap_reasons, model_reason, verify_recommendation

_TOPICS = {
    "funding": {"compute_gap_lower_bound"},
    "models": {"benchmark_decay_models"},
    "recovery": {"run_sensitivity_probe"},
    "requests": {"compute_gap_lower_bound", "trace_unit_samples", "plan_investigation_voi"},
    "mileage": {"compare_candidate_plans"},
    "changes": {"compare_candidate_plans", "trace_unit_samples"},
    "previous": {"compare_candidate_plans"},
    "actions": set(CAPABILITIES),
}


def recall(agent, session, turn, meta):
    m, topic = session.v5_3_mission, turn.review_focus
    turn.stop_reason, turn.evidence_status = "no_evidence", "no_evidence"
    turn.answer = "本次任务没有对应的已核验回执，未重新试排。"
    if m.parameter_version != meta.parameter_version:
        turn.answer = "项目参数已更新。请回复“按上次目标复算”，再核对新结果。"
        return
    if not m.checkpoint:
        return
    scope = project_scope(turn.message, meta, agent.manager)
    routes = [m.goal.route_id] if m.goal.route_id else []
    if (scope.get("route_ids", routes) != routes or scope.get("segment_ids")
            or scope.get("as_of_year", max(meta.years)) != max(meta.years)):
        turn.answer = "所问范围与当前规划不同。请按新范围发起自主决策后再核对。"
        return
    history = agent.store.mission_turns(m)
    source = next(history, None)
    if (not source or source.hitl_checkpoint != m.checkpoint
            or source.candidate_summaries != session.v5_3_candidates):
        return
    # On cache eviction, use the verified checkpoint's candidate summaries. Rebuilding a full
    # preview belongs to the preview endpoint, never to an explanation.
    pool = agent.candidates.open(session, agent.manager, rebuild=False)
    package = source.recommendation
    if package and pool is not None and not verify_recommendation(package, source.receipts, pool, meta).ok:
        raise ValueError("原建议与候选或回执不一致。")
    turn.candidate_summaries = session.v5_3_candidates
    tools = _TOPICS[topic]
    reasons = package.reasons if package else []
    if topic == "models":
        # A variant keeps its parent's selected model but need not repeat the benchmark.
        audit = next(((t, r) for t in chain([source], history) for r in t.receipts
                      if r.tool_name in tools and r.params.get("route_id") == m.goal.route_id
                      and r.result.get("selected") == m.selected_model), None)
        if not audit:
            return
        source, receipt = audit
        reasons = [model_reason(receipt)]
    if topic == "requests" and package:
        tools = tools | {r.tool_name for r in source.receipts
                         if any(a.receipt_id == r.receipt_id for a in package.next_actions)}
    receipts = {r.receipt_id: r for r in source.receipts if r.tool_name in tools}
    if not receipts:
        return
    if topic == "funding":
        cid = m.checkpoint.candidate_id
        reasons = [reason for r in receipts.values() if r.result["candidate_id"] == cid for reason in gap_reasons(r)]
    lines, claims = [], []
    for reason in reasons:
        if not all(c.receipt_id in receipts for c in reason.claims):
            continue
        for c in reason.claims:
            if _claim(receipts[c.receipt_id], c.result_path) != c:
                raise ValueError("历史声明与原回执不一致。")
            claims.append(c.model_copy(update={"execution_mode": "archived_query"}))
        lines.append(f"{reason.summary} [{reason.claims[0].receipt_id}]")
    if topic in ("requests", "actions") and package:
        lines.extend(f"{a.action} [{a.receipt_id}]" for a in package.next_actions if a.receipt_id in receipts)
    if topic == "funding":
        for eid, r in receipts.items():
            if r.result["candidate_id"] != cid:
                continue
            trial = r.result.get("budget_counterfactual")
            if trial and trial.get("exceeded_years"):
                lines.append(f"对照支出超过部分年度限额。总额有结余时，仍需核对各年的实施窗口和上限。 [{eid}]")
            elif not trial:
                lines.append(f"本次没有放宽预算的对照，不能据此把缺口归因于资金。 [{eid}]")
            elif trial["status"] != "tested":
                lines.append(f"{trial['note']} [{eid}]")
    if not lines:
        lines = [f"{r.summary} [{eid}]" for eid, r in receipts.items()]
    if topic == "previous":
        lines.insert(0, "以下只对照本次任务内的候选。")
    reuse_receipts(turn, source, topic, tools)
    turn.claims = claims
    turn.answer = "\n".join(lines)
    turn.stop_reason, turn.evidence_status = "sufficient_evidence", "grounded"
