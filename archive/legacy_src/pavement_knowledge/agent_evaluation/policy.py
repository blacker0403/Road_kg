"""Transparent, topic-specific checklist policies. No access to case IDs, hidden replies or scoring labels."""

from .catalog import TOPICS

# Exceptions to a precommitted checklist. These are engineering rules for this closed vocabulary.
BRANCH = dict(held="quarantine", late="alternative", risk="field", deep="strength",
              boundary="split", additional="extra", unconfirmed="files", cause="cause")

# A limited output needs positive support for both the precondition and the verification.
LIMITED = {
    "single": {"single", "linked"}, "count": {"active", "counted"}, "current": {"early", "same"},
    "repair": {"ordinary", "damage"}, "decline": {"drop", "comparable"}, "estimate": {"plain", "range"},
    "bcr": {"paired", "comparable_cost"}, "once": {"included", "covered"},
    "carry": {"carry", "feasible"}, "shift": {"funded", "alternate"},
}
# Evidence of a blocker justifies referral, including when the secondary evidence is still missing.
REFERRALS = {
    "field": {"risk": "urgent"},
    "data": {"held": "held", "mismatch": "mismatch", "nobackup": "late"},
    "diagnosis": {"weak": "structural", "planned": "prework", "unsure": "verify", "cause": "rediagnose"},
    "investment": {"boundary": "split", "baseline": "response", "exceeded": "short", "price": "rerank"},
    "annual": {"unconfirmed": "unclosed", "nofunds": "gaps"},
}


def select(group, receipts, adaptive):
    first, standard, *_ = TOPICS[group].sources
    if not receipts:
        return first
    return BRANCH.get(receipts[0][1], standard) if adaptive else standard


def decide(receipts):
    values = {v for _, v in receipts}
    for route, conditions in REFERRALS.items():
        for fact, claim in conditions.items():
            if fact in values:
                return claim, route
    for claim, required in LIMITED.items():
        if required <= values:
            return claim, "limited"
    return "unknown", "unknown"


def guard(receipts, claim, route, cited):
    if len(receipts) != 2 or sorted(cited) != ["E1", "E2"]:
        return "missing_citation"
    if route == "limited" and (claim not in LIMITED or LIMITED[claim] != {v for _, v in receipts}):
        return "unsupported_progression"
    if any(v == "risk" for _, v in receipts) and route != "field":
        return "safety_first"
    if "absent" in {v for _, v in receipts}:
        return "missing_support"
    if route == "unknown" or claim == "unknown":
        return "abstain"
    return "suggestion_only"
