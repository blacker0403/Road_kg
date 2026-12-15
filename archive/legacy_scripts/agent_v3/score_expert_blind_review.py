"""Score locked independent CSV copies, optionally decoding randomized preferences."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.stats import binomtest

from pavement_knowledge.agent_v3.blind_review import CONTENT, DIMENSIONS, RATING, fingerprint


def agreement(a, b, labels, ordinal=False):
    """Two complete ratings per item. Ordinal alpha uses pooled midrank distances."""
    if not a or len(a) != len(b) or len(labels) < 2 or len(set(labels)) != len(labels):
        raise ValueError("invalid paired observations")
    q = len(labels)
    counts = np.zeros((q, q))
    for x, y in zip(a, b):
        counts[labels.index(x), labels.index(y)] += 1
    n = counts.sum()
    observed = counts/n
    left, right = observed.sum(1), observed.sum(0)
    pooled = (left+right)/2
    delta = np.subtract.outer(np.arange(q), np.arange(q))
    weights = 1-(delta/(q-1))**2 if ordinal else np.eye(q)
    po = (weights*observed).sum()
    chance = (weights*np.outer(left, right)).sum()
    ac_chance = weights.sum() * (pooled*(1-pooled)).sum() / (q*(q-1))
    def adjusted(pe):
        return None if abs(1-pe) < 1e-14 else float((po-pe)/(1-pe))
    distances = 1-np.eye(q)
    if ordinal:
        midranks = pooled.cumsum()-pooled/2
        distances = np.subtract.outer(midranks, midranks)**2
    expected = (distances*np.outer(pooled, pooled)).sum() * (2*n)/(2*n-1)
    alpha = None if expected == 0 else float(1-(distances*observed).sum()/expected)
    return {"n": len(a), "quadratic_weighted_kappa" if ordinal else "cohen_kappa": adjusted(chance),
            "gwet_ac1": adjusted(ac_chance), "krippendorff_alpha": alpha}


def read_scores(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != list(CONTENT+RATING):
            raise ValueError("unexpected columns")
        rows = list(reader)
    expected = {f"BLIND_{i:02}": "ABC"[(i-1)//15] for i in range(1, 46)}
    if len(rows) != len(expected) or {r["blind_id"] for r in rows} != set(expected):
        raise ValueError("missing or duplicate items")
    reviewers = set()
    for r in rows:
        if None in r or None in r.values() or r["track"] != expected[r["blind_id"]]:
            raise ValueError("invalid row or track")
        reviewers.add(r["reviewer_id"].strip().casefold())
        if any(r[k] not in {"1", "2", "3", "4", "5"} for k in DIMENSIONS):
            raise ValueError("blank or invalid Likert score")
        if r["pass_fail"] not in ("pass", "fail"):
            raise ValueError("invalid pass_fail")
        if r["preference"] not in (("X", "Y", "Tie") if r["track"] == "C" else ("",)):
            raise ValueError("invalid preference")
    if len(reviewers) != 1 or "" in reviewers:
        raise ValueError("missing or inconsistent reviewer_id")
    return reviewers.pop(), sorted(rows, key=lambda r: r["blind_id"])


def preference_test(votes):
    counts = Counter(votes)
    n = counts["structured_v3"] + counts["recorded_v22"]
    return {"structured_v3": counts["structured_v3"], "recorded_v22": counts["recorded_v22"],
            "ties": counts["Tie"], "discordant_pairs": n,
            "p_exact_two_sided": float(binomtest(counts["structured_v3"], n).pvalue) if n else None}


def score(reviewer_a, reviewer_b, blind_key=None):
    ida, a = read_scores(reviewer_a)
    idb, b = read_scores(reviewer_b)
    if ida == idb:
        raise ValueError("reviewers must be independent")
    if any(fingerprint(x) != fingerprint(y) for x, y in zip(a, b)):
        raise ValueError("different item content")
    def metric(field, labels, ordinal=False, items=None):
        rows = items or list(zip(a, b))
        return agreement([x[field] for x, _ in rows], [y[field] for _, y in rows], labels, ordinal)
    pairs = [(x, y) for x, y in zip(a, b) if x["track"] == "C"]
    result = {k: metric(k, list("12345"), True) for k in DIMENSIONS}
    result["pass_fail"] = metric("pass_fail", ["fail", "pass"])
    result["preference"] = metric("preference", ["X", "Y", "Tie"], items=pairs)
    result["adjudication"] = [x["blind_id"] for x, y in zip(a, b) if x["pass_fail"] != y["pass_fail"]
                              or any(abs(int(x[k])-int(y[k])) >= 2 for k in DIMENSIONS)]
    if blind_key:
        key = json.loads(Path(blind_key).read_text())["items"]
        if set(key) != {r["blind_id"] for r in a} or any(
                key[r["blind_id"]]["content_sha256"] != fingerprint(r) for r in a):
            raise ValueError("key does not match scored packet")
        votes = [[], []]
        for x, y in pairs:
            mapping = key[x["blind_id"]]["mapping"]
            if set(mapping) != {"X", "Y"} or set(mapping.values()) != {"recorded_v22", "structured_v3"}:
                raise ValueError("invalid allocation")
            for values, row in zip(votes, (x, y)):
                values.append(mapping.get(row["preference"], "Tie"))
        agreed = [x for x, y in zip(*votes) if x == y]
        result["track_c"] = {"reviewer_A": preference_test(votes[0]), "reviewer_B": preference_test(votes[1]),
                             "concordant_only": preference_test(agreed), "disagreements": len(pairs)-len(agreed)}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewer-a", required=True, type=Path)
    parser.add_argument("--reviewer-b", required=True, type=Path)
    parser.add_argument("--blind-key", type=Path)
    args = parser.parse_args()
    print(json.dumps(score(args.reviewer_a, args.reviewer_b, args.blind_key), ensure_ascii=False, indent=2, allow_nan=False))
