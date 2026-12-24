"""The full ledger lives in SessionState. Its bounded XML view favours current results."""
from html import escape
from hashlib import sha256

from .guardrails import (KNOWLEDGE_TIERS, empty_inventory, empty_lookup, inventory_citation, inventory_matches,
                         knowledge_matches, measured_matches, measured_target_hit, supports_delivery, valid_read_basis)
from .schemas import LedgerEntry, ScopeBinding, SessionState


def refresh(state: SessionState, artifacts, *, latest_year=None) -> SessionState:
    binding = (state.project_id, state.data_version, state.parameter_version)
    scope = state.active_scope
    job_digest = scope.with_default_cutoff(latest_year).digest
    ledger = []
    newer = set()
    job_scopes = {m.key_metrics["job_id"]: m.scope_digest for m in artifacts if "job_id" in m.key_metrics}
    for item in reversed(artifacts):
        if (item.session_id != state.session_id or
                (item.project_id, item.data_version, item.parameter_version) != binding):
            raise ValueError("会话绑定与成果版本不符")
        kind = item.artifact_kind
        actual = ScopeBinding(**item.scope_summary)
        citation_only = False
        if not valid_read_basis(item):
            match = False
        elif kind in {"cell_trace", "comparison"}:
            match = True
        elif kind in KNOWLEDGE_TIERS:
            match = knowledge_matches(item, scope)
        elif kind == "measured_query":
            match = measured_matches(actual, scope, metrics=item.key_metrics)
            if (not match and not state.scope_bound and kind not in state.required and item.created_turn == state.turn
                    and item.tool_name == "query_measured_records" and "subagent_binding_digest" not in item.key_metrics):
                citation_only = match = measured_matches(actual, scope, explore=True, metrics=item.key_metrics)
        elif kind == "inventory":
            match = inventory_matches(actual, scope, item.key_metrics)
            if not state.scope_bound and not state.required and (not match or item.status == "empty"):
                citation_only = match = inventory_citation(item, scope, state.turn)
        elif kind in {"forecast", "plan", "screening", "readiness"}:
            match = actual.commission() == scope.commission()
            if kind in {"forecast", "plan"}:
                match &= actual.constraints(kind) == state.scope_for(kind).constraints(kind)
        else:
            match = item.scope_digest == scope.digest
        if item.tool_name == "submit_background_job":
            match = item.scope_digest == job_digest
        parents = item.key_metrics.get("parent_job_ids", ())
        if parents:
            match &= all(job_scopes.get(jid) == job_digest for jid in parents)
        status = item.status
        valid = (item.row_count > 0 and status in ("complete", "partial")
                 and supports_delivery(kind, item.knowledge_kind)) or empty_lookup(item, state.required)
        if kind == "inventory" and citation_only:
            valid |= empty_inventory(item, open_chat=True, turn=state.turn)
        metrics = item.key_metrics
        if kind == "measured_query" and kind in state.required:
            valid &= measured_target_hit(metrics, scope.metric)
        if kind == "forecast":
            valid = (valid and item.knowledge_kind == "model_prediction"
                     and metrics.get("valid_values", 0) > 0)
        if kind in {"forecast", "plan"}:
            years = metrics.get("horizon_years")
            valid &= years == actual.horizon_years
            if kind in state.required and state.requested_horizon:
                valid &= years == state.requested_horizon
        if not match and kind in newer:
            status = "superseded"
        if match and valid and not citation_only:
            newer.add(kind)
        summary = f"{kind} {item.row_count} 行"
        if kind == "forecast":
            summary += f"，有效预测 {metrics.get('valid_values', 0)} 个"
        ledger.append(LedgerEntry(artifact_id=item.artifact_id, artifact_kind=kind,
                                  created_turn=item.created_turn, scope_match=match, status=status,
                                  row_count=item.row_count, summary=summary, citation_only=citation_only and match and valid,
                                  deliverable=match and valid and (not citation_only or item.artifact_id in state.validated_artifact_ids),
                                  stale_for_active_scope=bool(item.tool_name == "submit_background_job" or parents) and not match))
    state.artifact_ledger = ledger[::-1]
    state.missing_deliverables = [k for k in state.required if k not in newer]
    return state


def _short(text, limit=22):
    value = escape(str(text))
    return value if len(value.encode()) <= limit else "#" + sha256(value.encode()).hexdigest()[:10]


def render_status(state: SessionState, *, finalize=False) -> str:
    """220 UTF-8 bytes also bounds token count for byte-fallback Qwen/DeepSeek."""
    scope = state.active_scope
    signals = []
    if finalize or state.step >= state.max_steps - 1 or state.max_tool_calls_per_turn - state.tool_calls <= 2:
        signals.append("FINALIZE")
    if state.backend == "closed_scenario":
        signals.append("SCENARIO")
    version = "/".join(_short(v) for v in (state.project_id, state.data_version, state.parameter_version))
    flags = f"RO {version} t{state.turn} step={state.step}/{state.max_steps} calls={state.tool_calls}/{state.max_tool_calls_per_turn}"
    inherit = scope.inherited_from_turn
    flags += f" scope={scope.digest[:8]}" + (f"@{inherit}" if inherit else "")
    gaps = ",".join(state.missing_deliverables) or "-"
    flags += f" need={_short(gaps, 26)}"
    skills = ",".join(s.split("_")[0] for s in state.loaded_skills) or "-"
    parts = [flags, "skills=" + _short(skills, 32)]
    counts = []
    if state.active_jobs or state.completed_jobs:
        counts.append(f"jobs={state.active_jobs}r/{state.completed_jobs}d")
    if state.pending_hitl:
        counts.append(f"hitl={state.pending_hitl}p")
    if getattr(state, "active_subagents", 0):
        counts.append(f"sub={state.active_subagents}")
    if getattr(state, "active_review_round", 0):
        counts.append(f"rev={state.active_review_round}")
    parts.extend(counts)
    def xml():
        return "<agent_status>" + " ".join([*parts, *signals]) + "</agent_status>"
    if len(xml().encode()) > 220:
        parts = [f"RO {_short(version, 10)} t{state.turn} step={state.step} calls={state.tool_calls}",
                 f"scope={scope.digest[:8]}@{inherit or 0} need={_short(gaps)} skills={_short(skills)}", *counts]
    if len(xml().encode()) > 220:
        parts = [f"RO scope={scope.digest[:8]}", *map(_short, counts)]
    details = [f"{k}={escape(str(v))}" for k, v in scope.summary().items()]
    items = [f"{r.artifact_id}:{r.artifact_kind}:{r.status}:{int(r.scope_match)}:{r.row_count}"
             for r in reversed(state.artifact_ledger)]
    for part in [*items[:1], *details, *items[1:]]:
        if len(xml().encode()) + 1 + len(part.encode()) <= 220:
            parts.append(part)
    return xml()
