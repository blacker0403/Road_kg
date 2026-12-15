"""Local deterministic checks do not certify semantic entailment."""

import re
from decimal import Decimal

CITATION = re.compile(r"\[(E[1-9]\d*)\]")
VERDICTS = {"applicable": "条件满足", "not_applicable": "条件不满足",
            "insufficient_information": "信息不足", "conflict": "条件冲突",
            "met": "符合建议", "not_met": "未符合建议", "unknown": "信息不足"}
ABSTENTION = "证据不足，无法判断。"
UNITS = {"℃": "°C", "摄氏度": "°C", "厘米": "cm", "毫米": "mm", "celsius": "°C",
         "index_0_100": "", "pct": "%"}
INDICATOR = r"PCI_STANDARD|PCI_REPAIRED|PCI|RQI|RDI|PBI|PWI|SRI|PSSI|PQI|MQI|SCI|BCI|TCI"
NUMBER = re.compile(
    rf"(?:(?<![a-zA-Z_])(?P<indicator>(?:{INDICATOR})(?:、(?:{INDICATOR}))*)\s*)?"
    r"(?P<op>不大于|不高于|不小于|不低于|高于|低于|大于|小于|至少|至多|等于|为|>=|<=|≥|≤|>|<|=|＝)?\s*"
    r"(?P<n>-?\d+(?:\.\d+)?)\s*(?P<u>°C|℃|摄氏度|厘米|毫米|cm|mm|%|分|米|m(?![a-z_]))?", re.I)
OPS = {"不大于": "<=", "不高于": "<=", "至多": "<=", "≤": "<=", "不低于": ">=", "不小于": ">=",
       "至少": ">=", "≥": ">=", "大于": ">", "高于": ">", "低于": "<", "小于": "<",
       "为": "=", "等于": "=", "＝": "="}


def _indicator(name):
    return "PCI" if name.upper() == "PCI_STANDARD" else name.upper()


def _observation_text(row):
    lane = row.get("lane_code") or "方向级"
    span = ""
    if row.get("source_start_m") is not None and row.get("source_end_m") is not None:
        span = f" {row['source_start_m']:.10g}–{row['source_end_m']:.10g} m"
    return (f"{row['evaluation_year']}年 {row['route_id']} {row['direction_code']} {lane}{span} "
            f"{row['source_table_type']} {row['metric'].upper()}={row['value']}[{row['id']}]。")


def render_structured_answer_v3(state):
    """Render only typed decisions with evidence pointers, never parse a decision from prose."""
    if state.get("abstain"):
        return ABSTENTION
    if "observation" in state:
        return _observation_text(state["observation"])
    if "observations" in state:
        return "\n".join(_observation_text(row) for row in state["observations"])
    if "standard_reference" in state:
        ref = state["standard_reference"]
        return f"检索到{ref['standard_code']} {ref['clause_number']}[{ref['id']}]。"
    lines = []
    for claim in state.get("claims", [state]):
        verdict = VERDICTS[claim["status"]]
        ids = claim["evidence_ids"]
        if not ids or any(not re.fullmatch(r"E[1-9]\d*", i) for i in ids):
            raise ValueError("A structured conclusion requires evidence IDs")
        subject = claim.get("treatment_id", "")
        lines.append(f"{subject} {verdict}".strip() + "".join(f"[{i}]" for i in ids) + "。")
    return "\n".join(lines)


def _polarity(text):
    if text == "unknown":
        return "unknown"
    if re.search(r"不满足|未满足|不适用|不符合|未符合|not_applicable|not_met", text):
        return "negative"
    if re.search(r"信息不足|证据不足|无法判断|insufficient_information", text):
        return "unknown"
    if re.search(r"冲突|conflict", text):
        return "conflict"
    if re.search(r"满足|适用|符合|\bapplicable\b|^met$", text):
        return "positive"
    return None


def _numbers(text):
    text = text.replace("≥", ">=").replace("≤", "<=").replace("\\geqslant", ">=").replace("\\leqslant", "<=")
    text = re.sub(r"\^\{\\circ\}\s*C", "°C", text.replace("$", ""))
    for match in NUMBER.finditer(text):
        indicator, op, n, unit = match.groups()
        if indicator or unit or op:
            for name in (indicator or "").split("、"):
                yield _indicator(name), OPS.get(op, op), Decimal(n), UNITS.get(unit, unit or "")


def _consistent(sentence, cited):
    prose = CITATION.sub("", sentence)
    polarity = _polarity(prose)
    numbers = set()
    for card in cited:
        verdict = card.get("verdict") or card.get("status")
        if "建议" in prose and card.get("recommendation_status"):
            verdict = card["recommendation_status"]
        expected = _polarity(str(verdict)) or _polarity(card.get("text", ""))
        if polarity and expected and polarity != expected:
            return False
        numbers.update(_numbers(card.get("text", "")))
        if card.get("source_end_m") is not None:
            numbers.add(("", None, Decimal(str(card["source_end_m"])), "m"))
        for check in card.get("checks", []):
            if type(check.get("expected")) in (float, int):
                unit = check.get("unit")
                field = check.get("field", "")
                indicator = _indicator(field) if re.fullmatch(INDICATOR, field, re.I) else ""
                numbers.add((indicator, check["operator"], Decimal(str(check["expected"])), UNITS.get(unit, unit or "")))
    for indicator, op, number, unit in _numbers(prose):
        if (indicator, op, number, unit) not in numbers:
            return False
    return True


def verify_answer_grounding_v3(answer, cards, *, allowed_cards=None, privacy_mode="strict_local",
                               structured_state=None, cited_evidence_ids=()):
    if isinstance(answer, dict):
        cited_evidence_ids = answer.get("cited_evidence_ids", cited_evidence_ids)
        answer = answer.get("answer_markdown", "")
    known = {c["id"]: c for c in cards}
    visible = known
    if allowed_cards is not None:
        visible = {c["id"] if isinstance(c, dict) else c: c if isinstance(c, dict) else known.get(c)
                   for c in allowed_cards}
    elif privacy_mode == "normative_synthesis":
        visible = {}
    if privacy_mode == "normative_synthesis":
        visible = {key: c for key, c in visible.items()
                   if c and c.get("privacy_scope") != "private_engineering"
                   and known.get(key, {}).get("privacy_scope") != "private_engineering"}
    found = set(CITATION.findall(answer))
    declared = set(cited_evidence_ids)
    bad = (found | declared) - known.keys()
    malformed = re.search(r"\[|\]|【\s*[Ee]|\b[Ee]\d+\b", CITATION.sub("", answer))
    syntax = not bad and not malformed and declared <= found
    visibility = (found | declared) <= visible.keys()
    sentences = [s.strip() for s in re.split(r"[。！？；\n]+", answer) if s.strip()]
    consistent = bool(sentences) and syntax and visibility
    if structured_state is not None:
        consistent = consistent and answer.strip() == render_structured_answer_v3(structured_state)
        records = list(structured_state.get("observations", []))
        records.extend(structured_state[k] for k in ("observation", "standard_reference") if k in structured_state)
        for record in records:
            card = visible.get(record["id"]) or {}
            consistent = consistent and all(card.get(k) == v for k, v in record.items() if k not in ("metric", "value"))
            if "metric" in record:
                consistent = consistent and record["value"] is not None and card.get(record["metric"]) == record["value"]
    if consistent and structured_state is not None:
        for claim in structured_state.get("claims", [structured_state]):
            if "treatment_id" in claim and any(
                visible[i].get("treatment_id") != claim["treatment_id"] for i in claim["evidence_ids"]
            ):
                consistent = False
    if consistent:
        for sentence in sentences:
            ids = CITATION.findall(sentence)
            if (not ids or not CITATION.sub("", sentence).strip(" ,，-*.") or
                    not _consistent(sentence, [visible[i] for i in ids])):
                consistent = False
                break
    abstention = (not known and not declared and not found and syntax and answer.strip().rstrip("。") in
                  {"证据不足，无法判断", "证据不足", "信息不足", "无法判断", "无可用证据", "证据不足，无法回答"}
                  and (structured_state is None or structured_state.get("abstain") is True))
    return dict(L1_citation_syntax=syntax, L2_visible_cards_only=visibility,
                L3_deterministic_consistency=consistent, L4_semantic_support_status="requires_independent_human_review",
                grounding_verified=bool(found and consistent), abstention_verified=abstention,
                invalid_citations=sorted(bad | ((found | declared) - visible.keys())), cited_evidence_ids=sorted(found))
