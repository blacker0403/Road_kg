"""Rank topical evidence after lexical search and verbatim retrieval."""
from collections import Counter
from difflib import SequenceMatcher
from functools import cache
import re
from unicodedata import normalize

from . import CONFIG, domain_search
from .data_onboarding import SCORES
from .import_fields import ALIASES

_STANDARD = re.compile(r"\b(?:JTG|GB|DB\d*)\s*(?:/\s*T)?\s*[A-Z]?\s*\d{3,5}(?:-\d{1,4})*", re.I | re.ASCII)
_CLAUSE = re.compile(r"(?<![\d.])(?:表\s*|第\s*)?\d+\.\d+(?:\.\d+)+(?![\d.])|(?:第|表)\s*\d+\.\d+(?![\d.])")
_SURFACES = {"沥青", "水泥混凝土"}


def _clean(text):
    return normalize("NFKC", text).replace("—", "-").replace("–", "-").upper().replace("JTG_T", "JTG/T")


@cache
def _treatments():
    return {_clean(name.removeprefix("普通")) for row in domain_search._rows("treatments")
            for name in [row["standard_name"], *row["aliases"]] if len(name) >= 3}


@cache
def _concepts():
    names = {name for row in domain_search._rows("distress") for name in [row["standard_name"], *row["aliases"]]}
    fields = {*SCORES, "pwi_t", "pqi_t", "pssi", "natural_traffic_veh_per_day", "service_age_years",
              "heavy_vehicle_veh_per_day", "safety_recheck", "distress_items", "rut_depth_mm", "tau_crit"}
    names.update(word for key in fields for word in ALIASES[key].split())
    names.update(_SURFACES | {"PSSI", "桥梁", "隧道", "路基"})
    names.update(("抗滑", "决策", "预防养护", "弯沉", "取芯", "旧料", "路面技术状况指数"))
    return _treatments() | {_clean(name) for name in names if len(name) >= 2}


def _clauses(text):
    return {m[0].replace(" ", "").removeprefix("第") for m in _CLAUSE.finditer(_clean(text))}


def _clause(card):
    return _clean(str(card.get("clause_number") or "")).replace(" ", "").split("-")[0]


def clause_body(card):
    """The clause identifier is rendered and checked separately from its verbatim text."""
    return card["text"].strip().removeprefix(card.get("clause_number") or "").removeprefix("## 条文说明").strip()


def _codes(text):
    return {re.sub(r"\s+", "", m[0]) for m in _STANDARD.finditer(_clean(text))}


def citations_match(text, cards):
    """A real receipt does not license a different edition or a different clause."""
    text = _clean(text)
    for match in _STANDARD.finditer(text):
        code = re.sub(r"\s+", "", match[0])
        sources = [c for c in cards if code in _codes(c.get("standard") or "")]
        if not sources:
            return False
        number = re.match(r"[\s》】第]*(表?\s*\d+(?:\.\d+)+)", text[match.end():])
        if number and not any(number[1].replace(" ", "") == str(c.get("clause_number")).split("-")[0]
                              for c in sources):
            return False
    return True


def _scope_mismatch(query, card):
    required, found = _codes(query), _codes(card.get("standard") or "")
    if required and not any(b == a or b.startswith(a+"-") for a in required for b in found):
        return True
    if (numbers := _clauses(query)) and _clause(card) not in numbers:
        return True
    scope = str(card.get("scope") or card.get("applicable_scope") or card.get("text", ""))
    wanted = {s for s in _SURFACES if s in query}
    available = {s for s in _SURFACES if s in scope}
    return bool(wanted and available and wanted.isdisjoint(available))


@cache
def _defined_terms():
    """Bilingual term headings identify short terms such as 灌缝 without a manual vocabulary."""
    heading = re.compile(r"^\s*#*\s*(?:\d+\.)+\d+\s+([\u3400-\u9fff]{2,})(?=\s+[A-Za-z])", re.M)
    cards, _, _ = domain_search._index(False)
    return {m[1] for card in cards.values() if card["kind"] == "normative_clause"
            for m in heading.finditer(card["text"])}


def _subject_phrases(query, cards):
    """Use complete phrases, defined terms, or a common phrase in distinct verified clauses."""
    defined = {term for term in _defined_terms() if term in query}
    parts = re.split(r"[\W\dA-Z_]+|的|有哪些|有什么|是什么|如何|为什么|请问|请查|依据|规范|条款|条文|规定|要求", query)
    phrases = {part for part in parts if len(part) >= 3}
    bodies = {_clean(card["text"]) for card in cards if card.get("anchor_verified")
              and card.get("review_status") in {"approved", "active"} and card.get("standard")}
    if defined or any(p in text for p in phrases for text in bodies):
        return defined | phrases
    # A leading request such as 请给出 can be attached to the subject without a word boundary.
    matches = Counter()
    for text in bodies:
        shared = set()
        for part in phrases:
            match = SequenceMatcher(None, part, text, autojunk=False).find_longest_match()
            if match.size >= 4:
                shared.add(part[match.a:match.a + match.size])
        matches.update(shared)
    return phrases | {term for term, count in matches.items() if count >= 2}


def select_evidence(query, packed):
    """Keep only supported anchors. A verified location alone says nothing about relevance."""
    query = _clean(query)
    terms = {name for name in _concepts() if name in query}
    subjects = terms & _treatments()
    numbers = _clauses(query)
    if not terms and not numbers:
        terms = _subject_phrases(query, packed.get("cards", []))
    accepted, counts = [], Counter()
    for card in packed.get("cards", []):
        text = _clean(card.get("text", ""))
        shared = {name for name in terms if name in text} | (numbers & {_clause(card)})
        if not shared or subjects and subjects.isdisjoint(shared):
            counts["weak_match"] += 1
        elif _scope_mismatch(query, card):
            counts["scope_mismatch"] += 1
        elif (card.get("review_status") not in {"approved", "active"} or card.get("anchor_verified") is not True
              or not card.get("standard") or not card.get("source_locator")
              or card.get("kind") in {"historical_case", "domain_concept", "source_excerpt"}):
            counts["unverified_source"] += 1
        else:
            accepted.append((shared, card))
            counts["relevant_verified"] += 1
    # Prefer directly readable statements on ties. Retain a table when it covers
    # another part of the question, instead of repeating the same topical hit.
    cards, uncovered = [], terms | numbers
    def priority(pair):
        shared, card = pair
        body = card["text"]
        return -len(shared), "|" in body or "<" in body, len(body) > 125

    for shared, card in sorted(accepted, key=priority):
        covered = uncovered & shared
        if covered:
            cards.append(card)
            uncovered -= covered
    status = next((s for s in ("relevant_verified", "scope_mismatch", "unverified_source", "weak_match")
                   if counts[s]), "no_evidence")
    return dict(cards=cards, evidence_status=status, selection_counts=dict(counts),
                verified_anchors=[c["source_locator"] for c in cards])


def search(query, top_k=5, char_budget=CONFIG["pcst"]["char_budget"], include_cases=False):
    if numbers := _clauses(query):
        # Numeric locators are exact keys, easily lost in the lexical top-k.
        cards, _, _ = domain_search._index(include_cases)
        matches = []
        for card in cards.values():
            if _clause(card) not in numbers or _scope_mismatch(query, card):
                continue
            if card.get("source_locator") and domain_search.check_span(card["source_locator"], card["text"]):
                matches.append(dict(card, anchor_verified=True))
        selected = select_evidence(query, {"cards": matches})
        kept = []
        for card in selected["cards"]:
            if len(kept) < top_k and len(card["text"]) <= char_budget:
                kept.append(card)
                char_budget -= len(card["text"])
        return select_evidence(query, {"cards": kept})
    return select_evidence(query, domain_search.search(query, top_k, char_budget, include_cases))
