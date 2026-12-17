"""Bind prose only where it asserts an engineering quantity."""
from math import isclose
import re

from . import receipt_audit as audit_rules
from .planning_inputs import SEARCH
from .schemas import ToolReceipt
from .engineering_state import Verification
from .synthesis import LAYERS
from .evidence_selector import citations_match, clause_body
from .state_v5 import GroundedClaimV5, resolve_claim

OOD = audit_rules.OOD
CITE = audit_rules.CITE
_MODE = re.compile("|".join(sorted(audit_rules.MODES)))
_NEGATION = re.compile(r"(?:非|不是|不曾|没有|未|不)(?:采用|使用|调用|执行|依据|通过|进行|运行)?\s*$", re.I)
_UNIT = re.compile(r"\s*(亿元?|元|分·公里·年|公里·年|分(?!析)|公里|千米|米|km\b|m\b|平方米|m²|年|"
                   r"(?:个|条)?(?:运营|施工|候选|安全复核|过渡|需求)?(?:单元|路段|区段|段|候选)|"
                   r"项(?=工程|工法|候选|费用)|名|行)",
                   re.I | re.ASCII)
_METRIC = re.compile(r"(PCI|RQI|PBI|SRI|RDI|PQI|PWI|PSSI|预算|费用|支出|余额|结余|单元|施工段|降幅|恢复率|概率|"
                     r"rho|ρ|[¥￥]|期望名次|计价|覆盖|合计|总长|长度)\s*(?:标准|中位数|均值|得分|数量|总数)?"
                     r"[\s:：=≈为约共至到有是达]*$", re.I)
_RHO = re.compile(r"(?:rho|ρ)\s*(?:[=:：≈]|为)?\s*[-+.]?\d", re.I)
_INTS = {"施工段": "n_sections", "段": "n_sections", "候选": "n_candidates",
         "安全复核单元": "safety_covered", "过渡单元": "n_transitions"}
_MONEY = {"预算": "budget_yuan", "支出": "spend_yuan", "余额": "remaining_yuan", "结余": "remaining_yuan"}
_LAYER_NAMES = {label: field for field, label in LAYERS.items()} | {"路面单元": "units"}
_VERSION = re.compile(r"plan_v\d+", re.I | re.ASCII)
_COMPACT_SCORE = re.compile(r"\b(PCI|RQI|PBI|SRI|RDI|PQI|PWI|PSSI)(?=\d)", re.I | re.ASCII)
_OUTLINE = re.compile(r"(?:^|[\n；;：:])\s*(?:\d+[、)）]|\d+\.(?!\d)|[（(]\d+[）)])"
                      r"|第\s*\d+\s*[章节步]|(?:分为?|共|按)\s*\d+\s*(?:个步骤|步)(?!长)"
                      r"|(?:从|有|比较)\s*\d+\s*(?:个方面|个角度|个维度|项建议|种方法)")


def _mode_view(text):
    def replace(match):
        prefix = text[:match.start()].rstrip(" \t‘“\"'**" + chr(96))
        return "（否定提及）" if _NEGATION.search(prefix) else match[0]
    return _MODE.sub(replace, text)


def _quantity(text, match):
    raw, suffix = match.groups()
    metric = _METRIC.search(text[:match.start()])
    unit = _UNIT.match(text, match.end())
    label = metric[1].lower() if metric else ""
    unit = suffix or (unit[1].lower() if unit else "")
    if not unit:
        tail = text[match.end():].lstrip().removeprefix("条").removeprefix("个").lstrip()
        unit = next((name for name in _LAYER_NAMES if tail.startswith(name)), "")
    if unit == "年" and not (len(raw) == 4 or label):
        return None
    if not (unit or label):
        return None
    scale = {"万": 10000, "万元": 10000, "亿": 1e8, "亿元": 1e8, "公里": 1000, "千米": 1000,
             "km": 1000, "%": .01, "％": .01}.get(unit, 1)
    return label, unit, float(raw.replace(",", ""))*scale


def _numeric_view(text):
    """Only structural outline markers are exempt. Unknown quantities still require evidence."""
    text = _COMPACT_SCORE.sub(r"\1 ", text)
    text = _OUTLINE.sub(lambda m: re.sub(r"\d+", "序", m[0]), text)

    def replace(match):
        quantity = _quantity(text, match)
        if not quantity:
            return match[0]
        _, unit, value = quantity
        if unit in {"公里", "千米", "km", "亿", "亿元"}:
            return str(value)
        return match[0]
    return audit_rules.NUMBER.sub(replace, text)


def _numeric_fields(data):
    if isinstance(data, dict):
        for key, value in data.items():
            if type(value) in (int, float):
                yield key.lower(), value
            else:
                yield from _numeric_fields(value)
    elif isinstance(data, list):
        for row in data:
            yield from _numeric_fields(row)


def _targets(label, unit, data):
    """Avoid accepting a section count as a length or a budget as actual expenditure."""
    if unit == "公里·年" and "decision_review" in data:
        review = data["decision_review"]
        return [(review["base"] or {}).get("passed_km_year"), (review["final"] or {}).get("passed_km_year"),
                (review["final"] or {}).get("shortfall_km_year"), review["envelope"]["min_gap_km_year"],
                review["delta"].get("shortfall_km_year"), *(q.get("at_stake_km_year") for q in review["requests"])]
    if unit == "分·公里·年" and "decision_review" in data:
        review = data["decision_review"]
        return [review["delta"].get("mean_gap_score_km_year"),review["delta"].get("score_km_year"),
                (review.get("recovery_test") or {}).get("fixed_gain")]
    if unit in ("公里·年", "分·公里·年") and "alternatives" in data:
        row = next((x for x in data["alternatives"] if x["strategy"] == data["strategy"]), {})
        return [row.get("shortfall_km_year")] if unit == "公里·年" else [
            row.get("improvement_per_wan"), row.get("score_km_year")]
    if label in _MONEY and _MONEY[label] in data:
        return [data[_MONEY[label]]]
    name = unit.removeprefix("个").removeprefix("条")
    field = _INTS.get(name)
    if field in data:
        return [data[field]]
    if name in _LAYER_NAMES and "layer_counts" in data:
        counts = [data["layer_counts"].get(_LAYER_NAMES[name])]
        if name == "单元":
            counts.extend(v for key, v in _numeric_fields(data.get("v3_2_evidence")) if key == "neighbor_n")
        return counts
    if name in {"单元", "运营单元", "路面单元"} or label == "单元":
        counts = [data[k] for k in ("unit_count", "scope_unit_count", "candidate_pool_size", "tested_units",
                                      "l1_inspection_count", "located_unit_count", "priced_unit_count") if k in data]
        counts.extend(len(data[k]) for k in ("added_units", "removed_units") if k in data)
        if "decision_review" in data:
            counts.extend(q["units"] for q in data["decision_review"]["requests"])
            changes = data["decision_review"].get("changes") or {}
            counts.append(changes.get("total"))
            counts.extend(x["units"] for x in changes.get("examples",[]))
        return counts or None
    if unit in {"km", "m", "米", "千米", "公里"}:
        if "readiness" in data:
            return [data["readiness"]["default_width_m"]]
        return [data[k] for k in ("length_m", "total_length_m") if k in data] or None
    # A year can introduce a list of scores. Its unit takes precedence over a
    # preceding metric name, and the receipt audit still checks the date.
    if unit != "年" and label in {"pci", "rqi", "pbi", "sri", "rdi", "pqi", "pwi", "pssi"}:
        if "indicators" in data:
            return [data["indicators"].get(label.upper(), {}).get("mean")]
        return [v for k, v in _numeric_fields(data) if label in k and "prob" not in k and "year" not in k
                or label == "pci" and k in {"y0", "x_mean", "x0_mean"}]
    return None


def _field_errors(text, receipt_id, data):
    text = _COMPACT_SCORE.sub(r"\1 ", text)
    for match in audit_rules.NUMBER.finditer(text):
        quantity = _quantity(text, match)
        if not quantity:
            continue
        label, unit, value = quantity
        targets = _targets(label, unit, data)
        digits = len(match[1].partition(".")[2])
        tol = .5*10**-digits if digits else 1e-7
        if targets is not None and not any(type(v) in (float, int) and isclose(v, value, abs_tol=tol, rel_tol=1e-12)
                               for v in targets):
            yield f"{receipt_id}:numeric_mismatch:{match[1]}"


def _sparse(receipt):
    intervention = (receipt.result.get("v3_2_preview") or {}).get("intervention")
    return isinstance(intervention, dict) and intervention.get("applied_rho") is None


def verify_answer(answer, receipts=(), claims=(), *, active_plan_id=None, project_id=None, plan_registry=None,
                  manager=None, input_data_version=None, model_direct=False):
    """Use the same structural verifier for local, original, repaired and partial replies."""
    try:
        answer = _VERSION.sub(lambda m: m[0].lower(), answer)
        receipts = [ToolReceipt.model_validate(r.model_dump() if isinstance(r, ToolReceipt) else r)
                    for r in receipts]
        resolved = [resolve_claim(c, receipts) if isinstance(c, GroundedClaimV5) else c for c in claims]
    except ValueError as exc:
        return Verification(ok=False, errors=["invalid_claim_binding" if str(exc) == "invalid_claim_binding"
                                                else "invalid_receipt"])
    by_id = {r.receipt_id: r for r in receipts}
    try:
        # The receipt audit removes clause IDs before matching verbatim text. Use the same
        # body displayed by the renderer, keeping the original receipt for provenance.
        audit = []
        for r in receipts:
            if r.tool_name == SEARCH:
                cards = [c | {"text": clause_body(c)} for c in r.result["cards"]]
                r = r.model_copy(update={"result": r.result | {"cards": cards}})
            audit.append(r)
        check = audit_rules.verify_answer(_numeric_view(_mode_view(answer)), audit, resolved,
                                 active_plan_id=active_plan_id, project_id=project_id,
                                 plan_registry=plan_registry, manager=manager)
        errors = check.errors
        versions = set(_VERSION.findall(answer))
        if (model_direct or plan_registry is not None) and not versions <= (plan_registry or {}).keys():
            errors.append("plan_version")
        for r in receipts:
            if input_data_version and r.tool_name != SEARCH and r.input_data_version != input_data_version:
                errors.append(f"{r.receipt_id}:receipt_binding")
            if r.tool_name == SEARCH and r.receipt_id in CITE.findall(answer):
                if (r.result.get("evidence_status") != "relevant_verified" or not r.evidence_refs
                        or not r.result.get("cards") or any(
                            c.get("anchor_verified") is not True or c.get("review_status") not in {"approved", "active"}
                            or c.get("source_locator") not in r.evidence_refs for c in r.result["cards"])):
                    errors.append("unsupported_citation")
        for eid, span in audit_rules._cited_spans(answer):
            if r := by_id.get(eid):
                if not citations_match(span, r.result.get("cards", [])):
                    errors.append("unsupported_citation")
                errors.extend(_field_errors(span, eid, r.result))
                if _sparse(r) and _RHO.search(span):
                    errors.append(f"{eid}:ungrounded_sparse_intervention_effect")
        for line in answer.splitlines():
            if CITE.search(line):
                continue
            if not citations_match(line, ()):
                errors.append("unsupported_citation")
            if not receipts:
                if model_direct and audit_rules.NUMBER.search(_numeric_view(line.replace("SMAA-2", ""))):
                    plan = (plan_registry or {}).get(active_plan_id)
                    if not plan or active_plan_id not in audit_rules.VERSION.findall(line):
                        errors.append("unbound_quantity")
                    else:
                        errors.extend(_field_errors(line, active_plan_id, plan.metrics))
                continue
            if any(_sparse(r) for r in receipts) and _RHO.search(line):
                errors.append("ungrounded_sparse_intervention_effect")
            view = _numeric_view(line)
            if audit_rules.NUMBER.search(view) and not (active_plan_id and active_plan_id in line):
                if len(receipts) == 1:
                    errors.extend(f"{receipts[0].receipt_id}:numeric_mismatch:{n}"
                                  for n in audit_rules._bound_numbers(view, receipts[0].result))
                    errors.extend(_field_errors(line, receipts[0].receipt_id, receipts[0].result))
                else:
                    errors.append("unbound_quantity")
        if re.search(r"\[E0\d*\]", answer):
            errors.append("unknown_receipt")
    except (IndexError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return Verification(ok=False, errors=["invalid_receipt"])
    return Verification(ok=not errors, errors=list(dict.fromkeys(errors)), warnings=check.warnings)
