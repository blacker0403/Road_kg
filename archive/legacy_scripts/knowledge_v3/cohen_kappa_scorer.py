"""Unweighted agreement on paired, non-empty categorical ratings. Standard library only."""
import argparse
from collections import Counter
import csv
import json


def score(a, b):
    if a.keys() != b.keys():
        raise ValueError("Mismatched question IDs")
    pairs = [(a[k], b[k]) for k in sorted(a) if a[k] not in ("", None) and b[k] not in ("", None)]
    n = len(pairs)
    matches = sum(x == y for x, y in pairs)
    left, right = Counter(x for x, _ in pairs), Counter(y for _, y in pairs)
    expected = sum(left[x] * right[x] for x in left)
    return dict(n=n, unpaired=len(a)-n, agreement_rate=matches/n if n else None,
                cohen_kappa=(matches*n-expected)/(n*n-expected) if expected != n*n else None)


def read_sheet(path, column):
    with open(path, newline="", encoding="utf-8-sig") as stream:
        result = {}
        for r in csv.DictReader(stream):
            key = r["query_id"].strip()
            value = r[column].strip()
            if not key or key in result or value not in ("", "0", "1", "U"):
                raise ValueError(f"Invalid ID or rating at {key}")
            result[key] = value
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("a")
    parser.add_argument("b")
    parser.add_argument("--column", choices=["rating", "evidence_rating"], default="rating")
    args = parser.parse_args()
    print(json.dumps(score(read_sheet(args.a, args.column), read_sheet(args.b, args.column))))
