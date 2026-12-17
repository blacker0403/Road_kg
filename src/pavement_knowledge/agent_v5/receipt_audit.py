"""Bind structured values, cited numbers and costs without interpreting discussion prose."""
from collections import Counter
from math import fsum, isclose, isfinite
import re

from pydantic import ValidationError

from .capability_gate import CAPABILITIES
from .decision_loop_v1 import TOOLS as REVIEW_TOOLS
from .plan_ledgers import read_ledger
from .planning_inputs import STAGES
from .schemas import ToolReceipt, TypedClaim
from .engineering_state import Verification

OOD = "HIGH_UNSEEN_ROUTE_MODE"
CITE = re.compile(r"\[(E[1-9]\d*)\]")
VERSION = re.compile(r"plan_v[1-9]\d*")
NUMBER = re.compile(r"(?<![\w.])([-+]?\d+(?:,\d{3})*(?:\.\d+)?)(?:\s*(万元?|[%％]))?", re.ASCII)
MODES = {mode for spec in CAPABILITIES.values() for mode in spec[1:]}
SOURCE_MODES = {"phase_a_matrix": "archived_query", "decision_v3/smaa_unit_rankings.csv": "archived_query",
                "run_smaa": "live_optimization", "candidate_screening": "live_inference"}
AMOUNTS = {"预算": "budget_yuan", "支出": "spend_yuan", "余": "remaining_yuan"}
PQI_VALUE = re.compile(r"PQI\s*[=≈：:为]?\s*\d", re.I)
SPARSE_EFFECT = re.compile(
    r"(?:恢复率|恢复量|恢复至|净增|可提升|提升至|提高至|改善至|恢复幅度|增幅)[^\n。；;]{0,16}?(?:\d+(?:\.\d+)?)\s*(?:分|%)?"
)


def resolve_path(result, path):
    node = result
    for key in path.removeprefix("result.").replace("[", ".").replace("]", "").split("."):
        node = node[int(key)] if isinstance(node, list) and key.isdecimal() else node[key]
    return node


def _leaves(value):
    if isinstance(value, (list, dict)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _leaves(item)
    else:
        yield value


def has_ood(data):
    if data.get("ood_warnings", {}).get(OOD) or data.get("ood_warning_level") == OOD:
        return True
    return any(row.get("ood_warning_level") == OOD for key in ("annual", "forecasts", "rows")
               if isinstance(data.get(key), list) for row in data[key])


def _close(a, b):
    return type(a) in (int, float) and type(b) in (int, float) and isfinite(a) and isfinite(b) and abs(a-b) < 1e-4


def _section_ok(row):
    var, setup = row.get("var_cost_yuan"), row.get("setup_yuan")
    return all(type(v) in (int, float) and v >= 0 for v in (var, setup)) and _close(var + setup, row.get("total_cost_yuan"))


def check_costs(metrics, sections=None):
    budget, spend = metrics.get("budget_yuan"), metrics.get("spend_yuan")
    if (not all(type(n) in (int, float) and isfinite(n) for n in (budget, spend))
            or not 0 <= spend <= budget or not _section_ok(metrics) or not _close(spend, metrics.get("total_cost_yuan"))):
        return False
    if "remaining_yuan" in metrics and not _close(budget - spend, metrics["remaining_yuan"]):
        return False
    if sections is None:
        return True
    return (len(sections) == metrics.get("n_sections", len(sections)) and all(map(_section_ok, sections))
            and all(_close(fsum(row[k] for row in sections), metrics[k])
                    for k in ("var_cost_yuan", "setup_yuan", "total_cost_yuan")))


def _bound_numbers(text, data):
    numbers = {v for v in _leaves(data) if type(v) in (int, float)}
    numbers.update(Counter(data.get("cancellation_reasons", {}).values()).values())
    for name in ("removed_units", "added_units", "decisions", "method_changed_units", "workorders"):
        if name in data:
            numbers.add(len(data[name]))
    text = text.replace("SMAA-2", "")
    for key in ("ledger", "plan_id", "plan_a", "plan_b"):
        if data.get(key):
            text = text.replace(data[key], "")
    identifiers = {row["segment_id"] for key in ("decisions", "forecasts", "annual", "rapid_decay", "rankings",
                   "options", "units") if isinstance(data.get(key), list) for row in data[key]
                   if isinstance(row, dict) and row.get("segment_id")}
    if "catalogue" in data:
        # Product designations such as OGFC-10 are identifiers, not engineering quantities.
        from .portfolio_v2.knowledge import concepts
        identifiers.update(concepts()[r["id"]]["standard_name"] for r in data["catalogue"]["rows"]
                           if r["id"] in concepts())
    if isinstance(data.get("v3_2_preview"), dict):
        if data["v3_2_preview"].get("segment_id"):
            identifiers.add(data["v3_2_preview"]["segment_id"])
        if data["v3_2_preview"].get("route_id"):
            identifiers.add(data["v3_2_preview"]["route_id"])
        iv = data["v3_2_preview"].get("intervention")
        if isinstance(iv, dict) and iv.get("routes"):
            identifiers.add(iv["routes"])
            for part in str(iv["routes"]).split("|"):
                if "=" in part:
                    identifiers.add(part.split("=", 1)[0])
    if isinstance(data.get("v3_2_evidence"), dict) and data["v3_2_evidence"].get("segment_id"):
        identifiers.add(data["v3_2_evidence"]["segment_id"])
    for sid in sorted(identifiers, key=len, reverse=True):
        text = text.replace(sid, "")
    if "cards" in data:
        for card in data["cards"]:
            if card.get("anchor_verified"):
                for field in ("standard", "clause_number", "text"):
                    text = text.replace(str(card.get(field) or ""), "")
    for match in NUMBER.finditer(text):
        token, unit = match.groups()
        raw = token.replace(",", "")
        scale = .01 if unit in ("%", "％") else 10000 if unit else 1
        digits = len(raw.split(".")[1]) if "." in raw else 0
        tol = .5 * 10**-digits * scale if digits or scale == .01 else 1e-7
        prefix = text[:match.start()].rstrip(" :=：为")
        key = next((key for label, key in AMOUNTS.items() if key in data and prefix.endswith(label)), None)
        currency = scale == 10000 or text[match.end():].lstrip().startswith("元")
        candidates = [data[key]] if key and currency else numbers
        if not any(type(n) in (int, float) and isclose(float(raw)*scale, n, abs_tol=tol, rel_tol=1e-12)
                   for n in candidates):
            yield token


def _cited_spans(answer):
    """Associate each number with its own prefix or suffix citation, including multi-source lines."""
    for line in answer.splitlines():
        markers = list(CITE.finditer(line))
        if not markers:
            continue
        if len(markers) == 1:
            yield markers[0][1], CITE.sub("", line)
            continue
        suffix = NUMBER.search(line[:markers[0].start()])
        for i, match in enumerate(markers):
            start = markers[i-1].end() if i else 0
            end = markers[i+1].start() if i+1 < len(markers) else len(line)
            yield match[1], line[start:match.start()] if suffix else line[match.end():end]


def verify_answer(answer, receipts=(), claims=(), *, active_plan_id=None, project_id=None,
                  plan_registry=None, manager=None):
    errors, warnings, evidence, pci_only, sparse_no_effect = [], [], {}, set(), set()
    for raw in receipts:
        try:
            r = ToolReceipt.model_validate(raw.model_dump() if isinstance(raw, ToolReceipt) else raw)
        except ValidationError:
            errors.append("invalid_receipt")
            continue
        eid, d = r.receipt_id, r.result
        if r.tool_name in REVIEW_TOOLS:
            from .decision_loop_v1.audit import valid
            try:
                if not valid(r, evidence.values()):
                    errors.append(f"{eid}:receipt_binding")
            except (KeyError, IndexError, TypeError, ValueError):
                errors.append(f"{eid}:invalid_receipt")
        if eid in evidence or (project_id and project_id != r.project_id) or r.params.get("project_id", r.project_id) != r.project_id:
            errors.append(f"{eid}:receipt_binding")
        evidence[eid] = r
        # Tool capabilities describe production of the result. Claims describe the current read.
        original = r.source_execution_mode or r.execution_mode
        if ((r.reused and (r.tool_name not in STAGES and r.tool_name not in REVIEW_TOOLS or r.params.get("overrides"))) or
                original not in CAPABILITIES.get(r.tool_name, ())[1:] or
                original != SOURCE_MODES.get(r.data_source, original) or
                (d.get("solver_status") == "skipped_empty_pool" and original != "live_inference") or
                (r.data_source == "reviewed_rules+project_observations" and
                 original != (r.params.get("execution_mode") or "live_inference"))):
            errors.append(f"{eid}:execution_mode")
        rows = d.get("forecasts", []) + d.get("annual", [])
        v32 = d.get("v3_2_preview")
        if (
            d.get("input_mode") == "pci_fallback"
            or (rows and all(x.get("input_mode") == "pci_fallback" for x in rows))
            or (isinstance(v32, dict) and v32.get("pqi") is None)
        ):
            pci_only.add(eid)
        if isinstance(v32, dict) and isinstance(v32.get("intervention"), dict) and v32["intervention"].get("applied_rho") is None:
            sparse_no_effect.add(eid)
        if any(row.get("input_mode") == "pci_fallback" and any(row.get(k) is not None for k in ("pqi", "pqi_q50"))
               for row in [*rows, d]):
            errors.append(f"{eid}:pci_fallback_pqi")
        if any(row.get("region") == "NEG" and row.get("advisory_deviations") and row.get("obstacles") == []
               for row in d.get("decisions", [])):
            errors.append(f"{eid}:advisory_not_negative")
        if has_ood(d) and OOD not in answer:
            errors.append(f"{eid}:ood_warning_missing")
        if (r.uncertainty.get("L2_verification_pending") or d.get("partial_l1")
                or any(row.get("l2_missing") for row in d.get("decisions", []))):
            if "L1" not in answer or "VOI" not in answer.upper():
                warnings.append(f"{eid}:retain_L1_and_VoI")
        if r.tool_name == "solve_sectional_portfolio" and d.get("plan_id"):
            pid, sections = d["plan_id"], d.get("sections")
            if manager:
                try:
                    frame, _, snapshot = read_ledger(manager, r.project_id, pid, "01")
                    sections = frame.to_dict("records")
                    if not snapshot or snapshot.params != r.params or snapshot.ledgers != d.get("ledgers") or any(
                            d.get(k) != v for k, v in snapshot.metrics.items() if k != "unavailable_units"):
                        errors.append(f"{eid}:snapshot_mismatch")
                except (OSError, ValueError):
                    errors.append(f"{eid}:ledger_binding")
            if not check_costs(d, sections) or not _close(d.get("budget_yuan"), r.params.get("budget_yuan")):
                errors.append(f"{eid}:budget_or_section_arithmetic")
            if plan_registry is not None:
                plan = plan_registry.get(pid)
                if not plan or plan.project_id != r.project_id or any(
                        d.get(k) != v for k, v in plan.metrics.items() if k != "unavailable_units"):
                    errors.append(f"{eid}:plan_version")
        if r.tool_name == "inspect_engineering_ledger" and str(d.get("ledger", "")).startswith("01_"):
            if not all(map(_section_ok, d["rows"])):
                errors.append(f"{eid}:section_arithmetic")
        if r.tool_name == "inspect_engineering_ledger" and str(d.get("ledger", "")).startswith("06_"):
            rows = d.get("rows", [])
            if len(rows) >= 3 and "方案值" in rows[0]:
                budget, spend, balance = (row.get("方案值") for row in rows[:3])
                plan = (plan_registry or {}).get(d["plan_id"])
                if (not all(type(x) in (int, float) and x >= 0 for x in (budget, spend, balance))
                        or not _close(budget - spend, balance) or plan and
                        (budget != plan.metrics["budget_yuan"] or spend != plan.metrics["spend_yuan"])):
                    errors.append(f"{eid}:budget_arithmetic")

    for raw in claims:
        try:
            claim = TypedClaim.model_validate(raw.model_dump() if isinstance(raw, TypedClaim) else raw)
            r = evidence[claim.receipt_id]
            actual = resolve_path(r.result, claim.result_path)
            if (type(actual) is bool) != (type(claim.value) is bool) or actual != claim.value:
                errors.append(f"{claim.receipt_id}:claim_value")
            if claim.execution_mode != r.execution_mode or claim.is_counterfactual != r.is_counterfactual:
                errors.append(f"{claim.receipt_id}:execution_mode")
            if not set(claim.evidence_refs).issubset(r.evidence_refs):
                errors.append(f"{claim.receipt_id}:evidence_refs")
            if r.result.get("plan_id") and active_plan_id and r.result["plan_id"] != active_plan_id:
                errors.append(f"{claim.receipt_id}:inactive_plan")
        except (ValidationError, KeyError, TypeError, IndexError, ValueError):
            errors.append("invalid_claim_binding")

    diffs = [r.result for r in evidence.values() if r.tool_name == "compare_portfolio_plans"]
    if pci_only and any(PQI_VALUE.search(line) and not CITE.search(line) for line in answer.splitlines()):
        errors.append("pci_fallback_pqi")
    if sparse_no_effect and any(SPARSE_EFFECT.search(line) and not CITE.search(line) for line in answer.splitlines()):
        errors.append("ungrounded_sparse_intervention_effect")
    versions = set(VERSION.findall(answer))
    if versions and (len(versions) > 1 or (active_plan_id and active_plan_id not in versions)):
        if not any(versions <= {d["plan_a"], d["plan_b"]} for d in diffs):
            errors.append("mixed_plan_versions")
    if active_plan_id and active_plan_id in versions and not diffs:
        active = (plan_registry or {}).get(active_plan_id)
        metrics = active.metrics if active else next(
            (r.result for r in evidence.values() if r.result.get("plan_id") == active_plan_id), None)
        for line in answer.splitlines():
            if metrics and active_plan_id in line and not CITE.search(line):
                errors.extend(f"{active_plan_id}:numeric_mismatch:{n}" for n in _bound_numbers(line, metrics))
    for eid, text in _cited_spans(answer):
        if eid not in evidence:
            errors.append("unknown_receipt")
            continue
        r = evidence[eid]
        d = r.result
        mentioned = set(VERSION.findall(text))
        if any(m in text and r.execution_mode != m for m in MODES):
            errors.append("execution_mode_mismatch")
        if "plan_id" in d and d["plan_id"] != active_plan_id and active_plan_id and not diffs:
            errors.append("inactive_plan")
        if "plan_id" in d and mentioned and mentioned != {d["plan_id"]}:
            errors.append("plan_label_mismatch")
        if "plan_a" in d and len(mentioned) == 1:
            d = d["before" if d["plan_a"] in mentioned else "after"]
        if ("decisions" in d and re.search(r"(?:^\s*|\bregion\s*[=:]\s*)NEG\b", text) and
                not any(x["region"] == "NEG" for x in d["decisions"])):
            errors.append("advisory_not_negative")
        if eid in pci_only and PQI_VALUE.search(text):
            errors.append("pci_fallback_pqi")
        if eid in sparse_no_effect and SPARSE_EFFECT.search(text):
            errors.append(f"{eid}:ungrounded_sparse_intervention_effect")
        errors.extend(f"{eid}:numeric_mismatch:{n}" for n in _bound_numbers(text, d))
    return Verification(ok=not errors, errors=list(dict.fromkeys(errors)), warnings=warnings)
