"""Exact, inclusive Markdown anchors. Only the file's newline encoding is normalized."""
from pathlib import Path
import re

from pavement_knowledge.knowledge_v3 import SNAPSHOT, read_jsonl, read_yaml

from . import ROOT, RULES

LEVELS = {"mandatory_hard", "conditional_pretreatment", "advisory_soft"}
LOCATOR = re.compile(r"(data/standard/[^/]+\.md)#L([1-9]\d*)(?:-L([1-9]\d*))?")


def check_span(locator, excerpt, root=ROOT):
    match = LOCATOR.fullmatch(locator)
    if not match or not excerpt or not (root / match[1]).is_file():
        return False
    lines = (root / match[1]).read_text(encoding="utf-8-sig").splitlines()
    lo, hi = int(match[2]), int(match[3] or match[2])
    return 1 <= lo <= hi <= len(lines) and excerpt == "\n".join(lines[lo-1:hi])


def audit(rules_path=RULES, root=ROOT):
    doc = read_yaml(Path(rules_path))
    rules = doc["rules"]
    clauses = {c["id"]: c for c in read_jsonl(root / SNAPSHOT / "clauses_v3.jsonl")}
    inherited = read_yaml(root / "ontology/rules/verified_standard_rules_v4.yaml")["rules"]
    old = {r["id"]: r for r in inherited}
    ids = [r["id"] for r in rules]
    references = [r["id"] for r in doc["references"]]
    inventory = (doc["transform_version"] == "knowledge_v4_1" and old.keys() <= set(ids)
                 and len(set(references)) == len(references) and not set(ids).intersection(references)
                 and {"matrix_asphalt", "matrix_cement", "matrix_scope", "alternative_target"} <= set(references)
                 and len(set(ids)) == len(ids) == doc["rule_count"])
    checks = []
    for i, item in enumerate(rules + doc["references"]):
        spans = [item, *item.get("source_spans", [])]
        errors = [s["source_locator"] for s in spans
                  if not check_span(s["source_locator"], s["raw_source_excerpt"], root)]
        if i < len(rules):
            c = clauses.get(item["source_clause_id"])
            # The frozen snapshot includes trailing blank lines on some clauses.
            # Verify the exact text and its first line, without widening the quoted span.
            start = LOCATOR.fullmatch(item["source_locator"])
            if not (c and start and c["review_status"] == "approved"
                    and item["id"] == item.get("rule_id") and item["review_status"] == "active"
                    and item["conditions_ast"]["conditions"]
                    and not item["synthetic"] and item["transform_version"] == doc["transform_version"]
                    and old.get(item["id"], item)["source_clause_id"] == c["id"]
                    and old.get(item["id"], item)["treatment_id"] == item["treatment_id"]
                    and item["standard_version"] == c["standard_code"]
                    and item["valid_from"] == c["valid_from"]
                    and item["source_clause_number"] == c["clause_number"]
                    and item["source_id"] == c["source_id"] and item["standard_id"] == c["standard_id"]
                    and start[1] == c["relative_path"] and int(start[2]) == c["start_line"]
                    and item["raw_source_excerpt"] == c["raw_text"]):
                errors.append("clause_binding")
            if item["id"] in old:
                # Do not silently discard a previous cross-standard justification.
                excerpts = {s["raw_source_excerpt"] for s in spans}
                if any(s["raw_source_excerpt"] not in excerpts for s in old[item["id"]].get("source_spans", [])):
                    errors.append("missing_inherited_span")
            anchors = {s["source_locator"] for s in spans}
            if any(leaf["evidence_locator"] not in anchors for leaf in item["conditions_ast"]["conditions"]
                   if "evidence_locator" in leaf):
                errors.append("condition_binding")
            if item["deontic_level"] not in LEVELS or any(
                    leaf.get("deontic_level") not in LEVELS for leaf in item["conditions_ast"]["conditions"]):
                errors.append("deontic_level")
        checks.append(dict(id=item["id"], passed=not errors, mismatches=errors,
                           locators=[s["source_locator"] for s in spans]))
    failed = [c["id"] for c in checks if not c["passed"]]
    return dict(passed=inventory and not failed, inventory_ok=inventory, rules=len(rules), failed=failed,
                spans=sum(len(c["locators"]) for c in checks), checks=checks,
                mismatches=sum(len(c["mismatches"]) for c in checks))
