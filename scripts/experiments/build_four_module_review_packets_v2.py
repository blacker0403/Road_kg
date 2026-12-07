"""Build the unsigned relation-review CSV and the blinded 24-answer review sheet."""
from __future__ import annotations

from collections import Counter
import csv
from functools import lru_cache
import json
from pathlib import Path
import random
import re

import yaml

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.four_module import canonical
from pavement_knowledge.evaluation.research_support import read_jsonl
from pavement_knowledge.retrieval.clause_graph import build_and_audit_clause_edges
from pavement_knowledge.retrieval.normative_index_v2 import load_v2_normative_corpus

OUT = Path("results/research/four_module_evaluation_v2/human_review_packets")
V1 = Path("results/research/four_module_evaluation")
BENCHMARK = Path("data/benchmark/four_modules_v2/reviewer/cases.jsonl")


def _write_review_csv(path, items):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(items[0]))
        writer.writeheader()
        writer.writerows(items)


def edge_packet(root, questions, target=42):
    edges, _ = build_and_audit_clause_edges(root)
    _, corpus = load_v2_normative_corpus(root)
    v2 = {c["id"]: c for c in corpus}
    frozen = {c["id"]: c for c in read_jsonl(root / "data/processed/clauses.jsonl")}
    eligible = []
    for edge in edges:
        if edge["review_status"] != "pending" or edge["candidate_audit_status"] != "approved":
            continue
        if edge["relation_type"] not in {"REFERENCES", "REQUIRES", "EXCLUDES", "CONFLICTS_WITH", "DEFINES"}:
            continue
        ends = [edge["from_clause_id"], edge["to_clause_id"]]
        if all(cid in v2 and all(v2[cid][key] == frozen[cid][key] for key in
                                 ("standard_id", "clause_number", "start_line", "end_line"))
               for cid in ends):
            eligible.append(edge)
    emphasis = Counter(cid for q in questions if q["task"] in {"T2", "T4", "T6"}
                       for clause in q["clauses"] for cid in clause["索引ID"])
    rule_targets = {r["source_clause_id"] for r in yaml.safe_load(
        (root / "ontology/rules/verified_standard_rules.yaml").read_text("utf-8")
    )["rules"] if r["review_status"] == "active" and r["synthetic"] is False}

    def priority(edge):
        a, b = edge["from_clause_id"], edge["to_clause_id"]
        return (edge["audit_method"] != "line_verified_normative_rule_and_conflict_curation",
                -(emphasis[a] + emphasis[b] + 3 * ((a in rule_targets) + (b in rule_targets))),
                edge["audit_method"] == "paired_table_to_host_clause_verified",
                edge["edge_id"])

    chosen = sorted(eligible, key=priority)[:target]
    if len(chosen) != target:
        raise ValueError("Review packet lacks enough local, source-bound candidates")
    @lru_cache(maxsize=None)
    def lines(path):
        return (root / path).read_text("utf-8-sig").splitlines()

    def passage(locator):
        file, first, last = re.fullmatch(r"(.+)#L(\d+)(?:-L(\d+))?(?: \(p\.\d+\))?", locator).groups()
        return "\n".join(lines(file)[int(first) - 1:int(last or first)]).strip()

    packet = []
    for edge in chosen:
        row = {"source_kind": "deterministic_or_curated", **{k: edge[k] for k in (
            "edge_id", "from_clause_id", "from_standard", "from_clause_number", "relation_type")},
            "to_id": edge["to_clause_id"], **{k: edge[k] for k in (
                "to_standard", "to_clause_number", "evidence_locator", "matched_excerpt",
                "evidence_sha256", "review_status")}, "decision": ""}
        target_locator = frozen[edge["to_clause_id"]]["page_or_location"]
        a, b = passage(row["evidence_locator"]), passage(target_locator)
        if not a or not b or row["decision"] or row["review_status"] != "pending":
            raise ValueError(f"Invalid evidence or prior decision: {row['edge_id']}")
        packet.append(row | {"target_evidence_locator": target_locator,
                            "verbatim_from_excerpt": a, "verbatim_to_excerpt": b})
    return packet


def blind_sheet(root, questions):
    frozen = root / V1
    selection = json.loads((frozen / "codex_audit_sample.json").read_text("utf-8"))
    sample = [(r["id"], method) for r in selection["sample"] for method in r["methods"]]
    random.Random(selection["seed"]).shuffle(sample)
    contexts = {(r["id"], r["method"]): r for r in read_jsonl(frozen / "formal/contexts.jsonl")
                if (r["id"], r["method"]) in sample}
    answers = {(r["id"], r["method"]): r for r in read_jsonl(frozen / "formal/runs.jsonl")
               if (r["id"], r["method"]) in sample}
    rubric = {q["id"]: q for q in questions}
    result = []
    for n, key in enumerate(sample, 1):
        ctx, run, q = contexts[key], answers[key], rubric[key[0]]
        evidence = [{k: card[k] for k in ("id", "kind", "locator", "source_id", "standard",
                                         "clause_id", "clause_number", "case_id", "text") if k in card}
                    for card in ctx["cards"]]
        workbook_cells = [{k: r[k] for k in ("文件", "表", "行", "单元格")} for r in q["source_rows"]]
        clause_locs = [{k: r[k] for k in ("文件", "行段", "版本", "条款")} for r in q["clauses"]]
        result.append({
            "blind_id": f"BR{n:02}", "task": q["task"], "question": q["question"],
            "answer": run.get("answer") or "", "answer_state": run.get("state") or "",
            "evidence_index": canonical(evidence), "archive_cells": canonical(workbook_cells),
            "standard_lines": canonical(clause_locs), "rubric": canonical(q["criteria"]),
            "reviewer_1_id": "", "reviewer_1_label": "", "reviewer_1_note": "",
            "reviewer_2_id": "", "reviewer_2_label": "", "reviewer_2_note": "",
        })
    if Counter(r["task"] for r in result) != {f"T{n}": 4 for n in range(1, 7)}:
        raise ValueError("Blind audit must have four answer items per task")
    return result


def main():
    root = find_project_root()
    out = root / OUT
    out.mkdir(parents=True, exist_ok=True)
    questions = read_jsonl(root / BENCHMARK)
    edges = edge_packet(root, questions)
    ratings = blind_sheet(root, questions)
    _write_review_csv(out / "priority_clause_edges_for_human_review.csv", edges)
    _write_review_csv(out / "human_double_review_sheet.csv", ratings)
    print(json.dumps({"pending_edges": len(edges), "edge_types": dict(Counter(r["relation_type"] for r in edges)),
                      "blind_items": len(ratings), "items_by_task": dict(Counter(r["task"] for r in ratings)),
                      "human_decisions_entered": 0}))


if __name__ == "__main__":
    main()
