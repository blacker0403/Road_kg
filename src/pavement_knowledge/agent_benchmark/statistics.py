"""Inference units are paired tasks. Repeated observations stay inside their cluster."""
from collections import defaultdict
from itertools import combinations
from math import comb, isfinite
from random import Random
from statistics import mean


def exact_mcnemar(only_a, only_b):
    if min(only_a, only_b) < 0:
        raise ValueError("negative discordant count")
    n = only_a + only_b
    return min(1.0, 2 * sum(comb(n, k) for k in range(min(only_a, only_b)+1)) / 2**n)


def holm_bonferroni(p_values):
    p = list(p_values)
    if any(not isfinite(v) or not 0 <= v <= 1 for v in p):
        raise ValueError("invalid probability")
    result, prev = [0.] * len(p), 0.
    for i, j in enumerate(sorted(range(len(p)), key=p.__getitem__)):
        prev = result[j] = max(prev, min(1., (len(p)-i)*p[j]))
    return result


def _quantile(values, q):
    if not values:
        return None
    x = sorted(values)
    index = (len(x)-1)*q
    lo = int(index)
    return x[lo] + (index-lo)*(x[min(lo+1, len(x)-1)]-x[lo])


def cluster_paired_bootstrap(deltas, clusters, *, seed=42, n_boot=2000):
    blocks = defaultdict(list)
    for diff, key in zip(deltas, clusters, strict=True):
        blocks[key].append(diff)
    if not blocks or n_boot < 1:
        raise ValueError("nonempty paired sample and positive bootstrap count required")
    units = [(sum(v), len(v)) for v in blocks.values()]
    rng, samples = Random(seed), []
    for _ in range(n_boot):
        sample = rng.choices(units, k=len(units))
        samples.append(sum(x for x, _ in sample)/sum(n for _, n in sample))
    return [_quantile(samples, q) for q in (.025, .975)]


def full_denominator(records, planned_n=None):
    n = len(records) if planned_n is None else planned_n
    if n < len(records) or n < 1:
        raise ValueError("invalid planned denominator")
    evaluated = sum(r.telemetry.evaluated for r in records)
    passed = sum(r.telemetry.evaluated and r.scores.strict_pass for r in records)
    measured = [r.scores.false_completion for r in records if r.scores.false_completion is not None]
    return dict(planned_n=n, evaluated_n=evaluated, unevaluated_n=n-evaluated,
                passed=passed, pass_rate=passed/n, infra_errors=sum(r.telemetry.infra_error for r in records),
                false_completion_measured_n=len(measured), false_completions=sum(measured) if measured else None)


def repeat_metrics(sequences, *, live):
    sequences = [list(seq) for seq in sequences]
    if not sequences or any(len(s) < 2 for s in sequences):
        return {}
    if not live:
        return {"deterministic_replay_consistency": mean(len(set(s)) == 1 for s in sequences)}
    k, = {len(s) for s in sequences}
    return {"k": k, "Pass^k": mean(all(s) for s in sequences), "Pass@k": mean(any(s) for s in sequences),
            "flaky_rate": mean(any(s) and not all(s) for s in sequences)}


def cost_accuracy(records):
    result = full_denominator(records)
    for field in ("prompt_tokens", "cached_tokens", "completion_tokens", "tool_calls"):
        values = [getattr(r.telemetry, field) for r in records]
        known = [v for v in values if v is not None]
        result[field] = sum(known) if len(known) == len(values) else None
        if known and len(known) != len(values):
            result[f"{field}_measured_n"] = len(known)
            result[f"{field}_observed_sum"] = sum(known)
    p, c, g = (result[k] for k in ("prompt_tokens", "cached_tokens", "completion_tokens"))
    wall = [r.telemetry.wall_seconds for r in records if r.telemetry.wall_seconds is not None]
    return result | dict(cache_hit_rate_pct=100*c/p if p and c is not None else None,
        p50_wall_s=_quantile(wall, .5), p95_wall_s=_quantile(wall, .95),
        tokens_per_success=(p+g)/result["passed"] if result["passed"] and None not in (p, g) else None)


def comparison(a, b, pairs, seed, *, task_test=True):
    # (cluster, pass_a, pass_b), including failures on the planned denominator.
    n = len(pairs)
    gains = sum(y and not x for _, x, y in pairs)
    losses = sum(x and not y for _, x, y in pairs)
    delta = [int(y)-int(x) for _, x, y in pairs]
    clusters = [c for c, _, _ in pairs]
    return dict(a=a, b=b, matched_pairs=n, only_a=losses, only_b=gains, delta=sum(delta)/n,
                clusters=len(set(clusters)), mcnemar_p=exact_mcnemar(losses, gains) if task_test else None,
                holm_p=None,
                bootstrap_ci95=cluster_paired_bootstrap(delta, clusters, seed=seed))


def correct_family(rows):
    for row, p in zip(rows, holm_bonferroni(r["mcnemar_p"] for r in rows), strict=True):
        row["holm_p"] = p
    return rows


PAIRED_SUITES = ("tier1_paired_pilot", "tier1_road_dev_regression")


def paired_comparisons(records, seed):
    groups = defaultdict(lambda: defaultdict(dict))
    for r in records:
        # A prespecified first-run pair avoids treating retries as independent trials.
        if r.suite in PAIRED_SUITES and r.run == 1:
            groups[r.suite, r.track][r.arm_id][r.task_id] = r
    families = defaultdict(list)
    for (suite, track), arms in groups.items():
        for a, b in combinations(sorted(arms), 2):
            ka, kb = arms[a], arms[b]
            pairs = [(ka[k].cluster, ka[k].scores.strict_pass, kb[k].scores.strict_pass)
                     for k in sorted(ka.keys() & kb.keys())]
            if pairs:
                # The historical sample deliberately repeats one source cluster. Its tasks are dependent.
                stats = comparison(a, b, pairs, seed, task_test=suite == "tier1_paired_pilot")
                families[suite].append(dict(suite=suite, track=track, run=1,
                                            unmatched=len(ka.keys() ^ kb.keys()), **stats))
    if "tier1_paired_pilot" in families:
        correct_family(families["tier1_paired_pilot"])
    return [row for family in families.values() for row in family]
