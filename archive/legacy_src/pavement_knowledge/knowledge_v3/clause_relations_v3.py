"""Receipts attest to source evidence. Contradictions require a separate scope check."""

from hashlib import sha256
from itertools import combinations
import json
import re

from pavement_knowledge.retrieval.clause_graph import build_and_audit_clause_edges

from . import ROOT, read_jsonl

STATIC_RELATIONS = {"REFERENCES", "REQUIRES", "EXCLUDES", "DEFINES",
                    "HAS_DIFFERENT_THRESHOLD", "APPLIES_UNDER", "SUPERSEDES"}
DIMENSIONS = ("highway_grade", "pavement_type", "maintenance_stage", "indicator_caliber")


def build_clause_relations_v3(clauses, root=ROOT):
    reviews = {r["edge_id"]: r for r in read_jsonl(root / "ontology/clause_edge_reviews.jsonl")
               if r["review_status"] == "approved"}
    candidates, _ = build_and_audit_clause_edges(root)
    by_id = {c["id"]: c for c in clauses}
    result = []
    for edge in candidates:
        left, right = by_id.get(edge["from_clause_id"]), by_id.get(edge["to_clause_id"])
        if not left or not right:
            continue
        # A legacy ID alone is insufficient after the formula boundary repair.
        evidence = [left["raw_text"], right["raw_text"], edge["relation_type"], edge["matched_excerpt"]]
        if sha256(json.dumps(evidence, ensure_ascii=False).encode()).hexdigest() != edge["evidence_sha256"]:
            continue
        kind = edge["relation_type"]
        item = dict(edge, original_relation_type=kind)
        if edge["review_status"] == "approved":
            receipt = reviews[edge["edge_id"]]
            if (receipt["from_clause_id"], receipt["to_id"], receipt["relation_type"]) != (
                left["id"], right["id"], kind
            ):
                raise ValueError(f"Receipt target mismatch: {edge['edge_id']}")
            item["review_receipt"] = receipt
        if kind == "CONFLICTS_WITH":
            item["relation_type"] = "HAS_DIFFERENT_THRESHOLD"
            for side, clause in (("from", left), ("to", right)):
                stage = {"JTG/T 5142-01-2021": "preventive",
                         "JTG 5142-2019": "general_maintenance"}[clause["standard_code"]]
                item[f"{side}_scope"] = {"maintenance_stage": stage}
                clause["maintenance_stage"] = stage
        elif kind == "SUPPLEMENTS":
            item["relation_type"] = "REFERENCES"
        if item["relation_type"] not in STATIC_RELATIONS:
            raise ValueError(kind)
        result.append(item)
    if {e["edge_id"] for e in result if e["review_status"] == "approved"} != reviews.keys():
        raise ValueError("Reviewed edge missing or evidence drifted")
    # Additional exact references in the guarded corpus have no human receipt.
    numbered = {}
    for c in clauses:
        numbered.setdefault((c["standard_id"], c["clause_number"]), []).append(c)
    seen = {(e["from_clause_id"], e["to_clause_id"], e["relation_type"]) for e in result}
    for c in clauses:
        for match in re.finditer(r"表\s*\d+\.\d+\.\d+(?:-\d+)?|第\s*(\d+\.\d+\.\d+)\s*条", c["raw_text"]):
            number = match[1] or re.sub(r"\s+", "", match[0])
            for target in numbered.get((c["standard_id"], number), []):
                key = c["id"], target["id"], "REFERENCES"
                if key in seen or key[0] == key[1]:
                    continue
                seen.add(key)
                result.append(dict(edge_id="V3_" + sha256("|".join(key).encode()).hexdigest()[:20],
                                   from_clause_id=key[0], to_clause_id=key[1], relation_type=key[2],
                                   review_status="pending", evidence_locator=c["source_locator"],
                                   matched_excerpt=match[0]))
    return result


def _incompatible(a, b):
    """A stricter lower bound alone does not make two requirements impossible."""
    if a.get("unit") != b.get("unit") or a.get("field") != b.get("field"):
        return False
    x, y = a.get("value"), b.get("value")
    if x is None or y is None:
        return False
    op, other = a.get("operator", "="), b.get("operator", "=")
    if op == other == "=":
        return x != y
    if op == "!=" or other == "!=":
        return {op, other} == {"=", "!="} and x == y
    if type(x) not in (int, float) or type(y) not in (int, float):
        return False
    for low, high, l_op, h_op in ((x, y, op, other), (y, x, other, op)):
        if l_op in (">", ">=", "=") and h_op in ("<", "<=", "="):
            return low > high or (low == high and (l_op == ">" or h_op == "<"))
    return False


def derive_clause_conflicts(clauses, query_scope):
    cutoff = query_scope.get("effective_as_of_date") or query_scope.get("as_of_date")
    active = []
    for clause in clauses:
        scope = {**clause, **clause.get("scope", {})}
        if scope.get("review_status", "approved") not in ("approved", "active"):
            continue
        start, end = scope.get("valid_from"), scope.get("valid_to") or "9999-12-31"
        if not start or not cutoff or not start <= cutoff <= end:
            continue
        if all(scope.get(k) and scope[k] == query_scope.get(k, scope[k]) for k in DIMENSIONS):
            active.append(scope)
    conflicts = []
    for a, b in combinations(active, 2):
        if any(a[k] != b[k] for k in DIMENSIONS) or a.get("treatment_id") != b.get("treatment_id"):
            continue
        left, right = a["clause_id"], b["clause_id"]
        if left == right:
            continue
        for x in a.get("requirements", [a.get("requirement", a)]):
            for y in b.get("requirements", [b.get("requirement", b)]):
                if _incompatible(x, y):
                    conflicts.append(dict(relation_type="CONFLICTS_WITH", from_clause_id=left,
                                          to_clause_id=right, scope={k: a[k] for k in DIMENSIONS},
                                          requirements=[x, y], as_of_date=cutoff))
    return conflicts
