"""Export pending clause edges for human review and apply verified receipts to ontology/clause_edge_reviews.jsonl."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from pavement_knowledge.config import find_project_root
from pavement_knowledge.retrieval.clause_graph import build_and_audit_clause_edges
from pavement_knowledge.retrieval.normative_index_v2 import load_v2_normative_corpus


def export_review_table(root: Path, output_csv: Path) -> dict[str, Any]:
    edges, _ = build_and_audit_clause_edges(root)
    pending = [e for e in edges if e.get("review_status") != "approved"]

    llm_path = root / "results/standard_graph/llm_candidate_edges.jsonl"
    llm_edges = (
        [json.loads(ln) for ln in llm_path.read_text("utf-8").splitlines() if ln.strip()]
        if llm_path.is_file()
        else []
    )

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "source_kind",
        "edge_id",
        "from_clause_id",
        "from_standard",
        "from_clause_number",
        "relation_type",
        "to_id",
        "to_standard",
        "to_clause_number",
        "evidence_locator",
        "matched_excerpt",
        "evidence_sha256",
        "review_status",
        "decision",
    ]
    with output_csv.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for e in pending:
            writer.writerow(
                {
                    "source_kind": "deterministic_or_curated",
                    "edge_id": e["edge_id"],
                    "from_clause_id": e["from_clause_id"],
                    "from_standard": e["from_standard"],
                    "from_clause_number": e["from_clause_number"],
                    "relation_type": e["relation_type"],
                    "to_id": e["to_clause_id"],
                    "to_standard": e["to_standard"],
                    "to_clause_number": e["to_clause_number"],
                    "evidence_locator": e["evidence_locator"],
                    "matched_excerpt": e["matched_excerpt"],
                    "evidence_sha256": e["evidence_sha256"],
                    "review_status": e["review_status"],
                    "decision": "",
                }
            )
        for e in llm_edges:
            writer.writerow(
                {
                    "source_kind": "llm_candidate",
                    "edge_id": e["edge_id"],
                    "from_clause_id": e["from_clause_id"],
                    "from_standard": e["from_standard"],
                    "from_clause_number": e["from_clause_number"],
                    "relation_type": e["relation_type"],
                    "to_id": e["to_id"],
                    "to_standard": e["to_standard"],
                    "to_clause_number": e["to_clause_number"],
                    "evidence_locator": e["evidence_locator"],
                    "matched_excerpt": e["verbatim_quote"],
                    "evidence_sha256": e["evidence_sha256"],
                    "review_status": e["review_status"],
                    "decision": "",
                }
            )
    return {
        "output_csv": str(output_csv),
        "deterministic_pending": len(pending),
        "llm_pending": len(llm_edges),
    }


def apply_review_receipts(root: Path, input_csv: Path, reviewer_id: str) -> dict[str, Any]:
    if not reviewer_id.strip():
        raise ValueError("reviewer_id is required")
    _, clauses = load_v2_normative_corpus(root)
    clause_by_id = {c["id"]: c for c in clauses}

    review_file = root / "ontology/clause_edge_reviews.jsonl"
    existing: dict[str, dict[str, Any]] = {}
    if review_file.is_file():
        for ln in review_file.read_text("utf-8").splitlines():
            if ln.strip():
                rec = json.loads(ln)
                existing[rec["edge_id"]] = rec

    applied = 0
    rejected = 0
    skipped = 0
    now = datetime.now(timezone.utc).isoformat()
    with input_csv.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            decision = (row.get("decision") or "").strip().lower()
            if decision not in {"approve", "approved", "reject", "rejected"}:
                skipped += 1
                continue
            status = "approved" if decision in {"approve", "approved"} else "rejected"
            from_clause = clause_by_id.get(row["from_clause_id"])
            if not from_clause:
                rejected += 1
                continue
            receipt = {
                "edge_id": row["edge_id"],
                "source_kind": row.get("source_kind", "unknown"),
                "from_clause_id": row["from_clause_id"],
                "to_id": row["to_id"],
                "relation_type": row["relation_type"],
                "evidence_sha256": row["evidence_sha256"],
                "review_status": status,
                "reviewer_kind": "human",
                "reviewer_id": reviewer_id.strip(),
                "reviewed_at": now,
                "receipt_sha256": hashlib.sha256(
                    f"{row['edge_id']}|{row['evidence_sha256']}|{status}|{reviewer_id}".encode("utf-8")
                ).hexdigest(),
            }
            existing[row["edge_id"]] = receipt
            applied += 1

    review_file.parent.mkdir(parents=True, exist_ok=True)
    review_file.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in existing.values()),
        encoding="utf-8",
    )
    return {"review_file": str(review_file), "applied": applied, "skipped": skipped, "invalid_source": rejected}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="Export pending edges to CSV for human review")
    exp.add_argument(
        "--output",
        type=Path,
        default=Path("results/standard_graph/unified_edge_review.csv"),
    )
    app = sub.add_parser("apply", help="Apply human review CSV decisions to ontology/clause_edge_reviews.jsonl")
    app.add_argument("input_csv", type=Path)
    app.add_argument("--reviewer", required=True)
    args = parser.parse_args()

    root = find_project_root()
    if args.command == "export":
        out = args.output if args.output.is_absolute() else (root / args.output)
        print(json.dumps(export_review_table(root, out), ensure_ascii=False, indent=2))
    else:
        inp = args.input_csv if args.input_csv.is_absolute() else (root / args.input_csv)
        print(json.dumps(apply_review_receipts(root, inp, args.reviewer), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
