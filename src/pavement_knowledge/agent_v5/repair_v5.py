"""Bounded claim repair. The original rejection is retained after every successful recheck."""
import re

from .engineering_state import Reply, Verification
from .receipt_audit import OOD, VERSION, has_ood
from .config_v5 import CONFIG
from .llm_client_v5 import LLMBudgetExceeded, LLMError, compact_receipt, sanitize_message
from .state_v5 import resolve_claim
from .tracing_v5 import rejection_codes
from .verifier_v5 import CITE

_SLOT = re.compile(r"\{\{(\d+)\}\}")
_QUANTITY = re.compile(r"(预算|支出|余额|结余|施工段|单元数)([\s:：为共约=]*)(\d[\d,]*(?:\.\d+)?)\s*(万元?|元|段|个)")
_FIELDS = {"预算": "budget_yuan", "支出": "spend_yuan", "余额": "remaining_yuan", "结余": "remaining_yuan",
           "施工段": "n_sections", "单元数": "unit_count"}


def fill_claims(draft, receipts):
    """Resolve {{i}} from the current result. Unplaced slots are shown as labelled facts."""
    answer, claims = draft.answer.strip(), []
    visible = {r.receipt_id: compact_receipt(r)["claim_paths"] for r in receipts} if draft.claims else {}
    for i, slot in enumerate(draft.claims):
        path = slot.result_path.removeprefix("result.").replace("[", ".").replace("]", "")
        if path not in visible.get(slot.receipt_id, ()):
            raise ValueError("invalid_claim_binding")
        claim = resolve_claim(slot, receipts)
        claims.append(claim)
        token = "{{" + str(i) + "}}"
        text = f"{claim.value}{claim.unit or ''} [{claim.receipt_id}]"
        if token in answer:
            answer = answer.replace(token, text)
        else:
            answer += f"\n{sanitize_message(slot.label)} {text}"
    if _SLOT.search(answer) or not answer:
        raise ValueError("invalid_claim_binding")
    return Reply(answer=answer, claims=claims)


def _patch(text, receipts):
    evidence = {r.receipt_id: r for r in receipts}

    def supported_group(match):
        # Only prune redundant markers at the same citation site. An orphan
        # stays invalid through localization, including on a second repair.
        valid = [eid for eid in CITE.findall(match[0]) if eid in evidence]
        return " ".join(f"[{eid}]" for eid in valid) if valid else match[0]

    text = re.sub(r"\[E\d+\](?:[ \t]*\[E\d+\])*", supported_group, text).strip()
    ids = set(CITE.findall(text))
    if len(ids) == 1 and ids <= evidence.keys():
        r = evidence[ids.pop()]

        def replace(match):
            field = _FIELDS[match[1]]
            value = r.result.get(field)
            if type(value) not in (float, int):
                return match[0]
            unit = "元" if field.endswith("_yuan") else match[4]
            return f"{match[1]}{match[2]}{value}{unit}"

        text = _QUANTITY.sub(replace, text)
        if (pid := r.result.get("plan_id")) and not VERSION.search(text):
            text = f"{pid} {text}"
    if OOD not in text and any(has_ood(r.result) for r in receipts):
        text += f"\n{OOD}，外推需结合当地检测复核。"
    return text


def _localize(text, receipts, verify):
    keep, rejected = [], []
    for part in re.split(r"(?<=[。！？])\s*|\n+", text):
        if not part.strip():
            continue
        if verify(_patch(part, receipts), []).ok and not _SLOT.search(part):
            if CITE.search(part):
                keep.append(part)
        else:
            rejected.append(part)
    return "\n".join(keep), "\n".join(rejected)


def repair_draft(turn, draft, local, verify, client, *, raise_on_budget=False):
    """Return only a verified reply. Local findings remain independent of the model's explanation."""
    def accept(reply, status, source, outcome):
        paragraphs = dict.fromkeys(p.strip() for answer in (reply.answer, local.answer)
                                   for p in answer.split("\n\n") if p.strip())
        combined = Reply(answer="\n\n".join(paragraphs), claims=reply.claims + local.claims)
        check = verify(combined.answer, combined.claims)
        if check.ok:
            turn.draft_status, turn.final_source, turn.repair_outcome = status, source, outcome
            return combined, check
        if not turn.draft_rejections:
            turn.draft_rejections = rejection_codes(check.errors)
        return None

    try:
        raw = fill_claims(draft, turn.receipts)
        check = verify(raw.answer, raw.claims)
    except (ValueError, LLMError):
        raw = Reply(answer=draft.answer)
        check = Verification(ok=False, errors=["invalid_claim_binding"])
    if check.ok:
        result = accept(raw, "accepted_raw", "model_raw", "not_needed")
        if result:
            return result
    if not check.ok:
        turn.draft_rejections = rejection_codes(check.errors)
    patched = _patch(raw.answer, turn.receipts)
    if patched and not _SLOT.search(patched) and patched != raw.answer and "invalid_claim_binding" not in turn.draft_rejections:
        result = accept(Reply(answer=patched, claims=raw.claims), "accepted_deterministic_repair",
                        "model_repaired", "deterministic")
        if result:
            return result
    keep, fragment = _localize(patched, turn.receipts, verify)
    if client.mode == "live" and CONFIG["max_repair_attempts"] and not turn.repair_attempts:
        try:
            turn.repair_attempts = 1
            fixed = client.repair_claims(turn, fragment or patched, turn.draft_rejections)
            reply = fill_claims(fixed, turn.receipts)
            reply.answer = _patch("\n".join(filter(None, (keep, reply.answer))), turn.receipts)
            result = accept(reply, "accepted_llm_repair", "model_repaired", "llm")
            if result:
                return result
        except (LLMError, ValueError) as exc:
            if raise_on_budget and isinstance(exc, LLMBudgetExceeded):
                raise
            if isinstance(exc, LLMError) and not keep:
                raise
    if keep:
        partial = Reply(answer=keep + "\n其余缺少支持的陈述已移除，相关结论待核。")
        result = accept(partial, "partial_degraded", "model_partial", "partial")
        if result:
            return result
    turn.repair_outcome = "failed"
    return None
