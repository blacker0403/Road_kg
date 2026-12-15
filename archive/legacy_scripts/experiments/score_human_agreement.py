"""Score two independently completed sets of labels on the blind audit sheet."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import json
from pathlib import Path

LABELS = ("pass", "fail", "uncertain")


def score_human_agreement(rows):
    items = list(rows)
    keys = {r["blind_id"].strip() for r in items}
    if "" in keys or len(keys) != len(items):
        raise ValueError("Blank or duplicate blind_id")
    pairs = []
    reviewers = [set(), set()]
    for row in items:
        labels = [row[f"reviewer_{side}_label"].strip().lower() for side in (1, 2)]
        for i, label in enumerate(labels):
            if label and label not in LABELS:
                raise ValueError(f"{row['blind_id']}: unknown label {label!r}")
            if label:
                name = row[f"reviewer_{i + 1}_id"].strip()
                if not name:
                    raise ValueError(f"{row['blind_id']}: reviewer ID required with a label")
                reviewers[i].add(name)
        if all(labels):
            pairs.append(tuple(labels))
    if len(reviewers[0]) > 1 or len(reviewers[1]) > 1 or reviewers[0] & reviewers[1]:
        raise ValueError("Two distinct reviewers, one per column, are required for Cohen's kappa")
    counts = Counter(pairs)
    n = len(pairs)
    agrees = sum(counts[x, x] for x in LABELS)
    marg1 = Counter(a for a, _ in pairs)
    marg2 = Counter(b for _, b in pairs)
    chance = sum(marg1[x] * marg2[x] for x in LABELS)
    return {
        "items": len(items), "paired_labels": n, "pending_items": len(items) - n,
        "agreements": agrees, "raw_agreement": agrees / n if n else None,
        "expected_agreement": chance / n**2 if n else None,
        "cohens_kappa": (agrees * n - chance) / (n**2 - chance) if n and chance != n**2 else None,
        "confusion_matrix": {a: {b: counts[a, b] for b in LABELS} for a in LABELS},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sheet", type=Path)
    args = parser.parse_args()
    with args.sheet.open(encoding="utf-8-sig", newline="") as handle:
        print(json.dumps(score_human_agreement(csv.DictReader(handle)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
