"""Post-return methods. No ratings, keys or historical answers are loaded at import time."""
from collections import Counter, defaultdict
import json
from pathlib import Path

import numpy as np
from scipy.stats import rankdata

from . import OUT
from .blind_cases import LABEL, PAIR
from .blind_pack import TAB, identity_hash, input_names, read_tables


def agreement(x, y):
    """Linear/quadratic Cohen kappa and ordinal alpha on complete two-rater pairs."""
    scores = np.asarray([x, y], float)
    if (scores.ndim != 2 or not scores.size or not np.isin(scores, np.arange(1, 6)).all()):
        raise ValueError("Two complete, paired 1–5 rating arrays are required")
    a, b = scores.astype(int)-1
    table = np.zeros((5, 5))
    np.add.at(table, (a, b), 1)
    n = table.sum()
    independent = np.outer(table.sum(1), table.sum(0))/n**2
    pooled = table.sum(0)+table.sum(1)
    # Ordinal distances are squared differences of pooled category midranks.
    mid = np.cumsum(pooled)-pooled/2
    ordered_pairs = (np.outer(pooled, pooled)-np.diag(pooled))/(2*n*(2*n-1))

    def coefficient(values, power, chance):
        distance = np.abs(np.subtract.outer(values, values))**power
        expected = (chance*distance).sum()
        return float(1-(distance*table).sum()/n/expected) if expected else None

    return dict(n=int(n), kappa_quadratic=coefficient(np.arange(5), 2, independent),
                kappa_linear=coefficient(np.arange(5), 1, independent),
                alpha_ordinal=coefficient(mid, 2, ordered_pairs))


def signed_rank(differences):
    """Exact conditional two-sided Wilcoxon by subset sums of twice the midranks (ties allowed)."""
    d = np.asarray(differences, float)
    if d.ndim != 1 or not d.size or not np.isfinite(d).all():
        raise ValueError("Finite within-pair differences required")
    v = d[d != 0]
    ranks = np.rint(2*rankdata(np.abs(v), method="average")).astype(int)
    positive, total = int(ranks[v > 0].sum()), int(ranks.sum())
    counts = [1]+[0]*total
    bound = 0
    for rank in ranks.tolist():
        for i in range(bound, -1, -1):
            counts[i+rank] += counts[i]
        bound += rank
    extreme = sum(count for i, count in enumerate(counts) if abs(2*i-total) >= abs(2*positive-total))
    return dict(n_pairs=len(d), nonzero=len(v), ties_zero=int(len(d)-len(v)), w_plus=positive/2,
                w_minus=(total-positive)/2, wilcoxon_statistic=min(positive, total-positive)/2,
                wilcoxon_p_value=extreme/(2**len(v)), rank_biserial=(2*positive-total)/total if total else None)


def _returns(path, cfg, track):
    if Path(path).resolve().is_relative_to((OUT/"blind_pack").resolve()):
        raise ValueError("Master forms cannot be used as expert returns")
    tables = read_tables(path)
    if len(tables) != 2 or tables[0][0] != TAB:
        raise ValueError("Missing scoring or evidence sheet")
    header, *rows = tables[0][1]
    spec = cfg[track]
    dimensions = spec["dimensions"]
    fields = input_names(cfg, track)
    if len(set(header)) != len(header) or not set([PAIR, LABEL, *fields]) <= set(header) or not rows:
        raise ValueError("Invalid rating columns")
    scores, choices = {}, {}
    for cells in rows:
        r = dict(zip(header, cells, strict=True))
        pair, label = r[PAIR], r[LABEL]
        if not pair or label not in spec["labels"] or (pair, label) in scores:
            raise ValueError("Anonymous identity missing, repeated or invalid")
        values = [r[k] for k in dimensions]
        if any(type(v) not in (int, float) or v not in range(1, 6) for v in values):
            raise ValueError("Incomplete or invalid ratings. No key accessed.")
        scores[pair, label] = np.array(values, float)
        choice = r[cfg["preference"]]
        if choice is not None:
            if (label != spec["labels"][0] or pair in choices
                    or choice not in spec["labels"]+cfg["preference_extra"]):
                raise ValueError("Preference must be recorded once on the first row")
            choices[pair] = choice
        attribution = r[cfg["other_inputs"][0]]
        if attribution is not None and attribution not in cfg["error_options"]:
            raise ValueError("Unknown error category")
    if set(scores) != {(p, label) for p, _ in scores for label in spec["labels"]}:
        raise ValueError("Missing member of anonymous pair")
    return scores, choices, identity_hash(tables, fields)


def analyze(first, second, key_file, track, cfg, *, confirmed=False):
    """Only after human authorization and validation of both returns may the key be read."""
    if not confirmed or Path(first).samefile(second):
        raise ValueError("Two separately returned files and explicit post-rating confirmation required")
    a, ca, ha = _returns(first, cfg, track)
    b, cb, hb = _returns(second, cfg, track)
    if ha != hb or a.keys() != b.keys():
        raise ValueError("Raters reviewed different evidence or identities")
    vault = json.loads(Path(key_file).read_text(encoding="utf-8"))
    key = vault["tracks"][track]
    pairs, systems = key["pairs"], key["systems"]
    if (vault["status"] != "sealed_until_both_independent_returns" or ha != key["identity_sha256"]
            or set(pairs) != {p for p, _ in a} or systems != cfg[track]["systems"]):
        raise ValueError("Returned files do not match this sealed design")
    labels = cfg[track]["labels"]
    diffs, by_route = [], defaultdict(list)
    for pair, metadata in pairs.items():
        mapping = metadata["mapping"]
        if set(mapping) != set(labels) or set(mapping.values()) != set(systems):
            raise ValueError("Non-bijective permutation")
        means = {s: (a[pair, label]+b[pair, label])/2 for label, s in mapping.items()}
        diff = means[systems[1]]-means[systems[0]]
        diffs.append(diff)
        if track == "track_b":
            by_route[metadata["route_id"]].append(diff)
    result = {}
    for j, dim in enumerate(cfg[track]["dimensions"]):
        item = dict(agreement=agreement([a[k][j] for k in a], [b[k][j] for k in a]),
                    paired=signed_rank(np.asarray(diffs)[:, j]))
        if by_route:
            item["route_sensitivity"] = signed_rank([np.mean(g, axis=0)[j] for g in by_route.values()])
        result[dim] = item
    votes = Counter(pairs[p]["mapping"].get(choice, choice) for r in [ca, cb] for p, choice in r.items())
    return dict(track=track, contrast=f"{systems[1]} - {systems[0]}", dimensions=result, preferences=dict(votes),
                method_note="Agreement uses matched anonymous rows. Wilcoxon uses one mean difference per pair, "
                            "zero differences excluded, exact sign distribution with tied midranks. "
                            "Undefined coefficients are null. Two-sided exploratory p-values, unadjusted. "
                            "Route sensitivity averages within route before ranking.")
