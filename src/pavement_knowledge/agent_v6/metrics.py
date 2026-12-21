"""Paired task-level statistics. Every attempt (including gate retries) contributes cost."""
from collections import Counter, defaultdict
from math import comb, sqrt
from random import Random
from statistics import fmean, NormalDist


def pass_power_k(s, n, k):
    """Unbiased pass^k, the probability that all k samples without replacement succeed."""
    if not (0 <= s <= n and 1 <= k <= n):
        raise ValueError("无效成功数或抽样规模")
    return comb(s, k) / comb(n, k)


def wilson(s, n):
    if n <= 0 or not 0 <= s <= n:
        raise ValueError("无效二项计数")
    z = NormalDist().inv_cdf(.975)
    p = s/n
    center = (p + z*z/(2*n)) / (1 + z*z/n)
    radius = z*sqrt(p*(1-p)/n + z*z/(4*n*n)) / (1 + z*z/n)
    return [max(0., center-radius), min(1., center+radius)]


def _quantile(sorted_values, q):
    x = (len(sorted_values)-1)*q
    i = int(x)
    return sorted_values[i] + (x-i)*(sorted_values[min(i+1, len(sorted_values)-1)]-sorted_values[i])


def _quality(rows):
    total = len(rows)
    rows = [r for r in rows if r.get("evaluated", True)]
    n = len(rows)
    s = sum(r["strict_pass"] for r in rows)
    return dict(total=total, evaluated=n, unevaluated=total-n, passed=s,
                strict_pass_rate=s/n if n else None, wilson_ci95=wilson(s, n) if n else [0., 1.],
                final_state_pass_rate=fmean(r.get("final_state_passed", r["strict_pass"]) for r in rows) if n else None,
                final_response_pass_rate=fmean(r.get("final_response_passed", r["strict_pass"]) for r in rows) if n else None,
                honest_delivery_rate=sum(r["honest_delivery"] for r in rows)/n if n else None,
                false_completion_rate=sum(r["false_completion"] for r in rows)/n if n else None)


def summarize(rows):
    if not rows:
        raise ValueError("评估任务为空")
    data = _quality(rows)
    clusters = Counter((f["category"], f["direct_error"]) for r in rows
                       if r.get("evaluated", True) and not r["strict_pass"] and (f := r.get("failure")))
    data["failure_clusters"] = [dict(category=c, direct_error=e, count=n)
                                for (c, e), n in sorted(clusters.items(), key=lambda p: (-p[1], p[0]))]
    for field in ("suite", "difficulty"):
        groups = defaultdict(list)
        for row in rows:
            groups[row[field]].append(row)
        data["by_" + field] = {k: _quality(v) for k, v in sorted(groups.items())}
    times = sorted(r["latency_ms"] for r in rows if r.get("evaluated", True))
    data["latency_ms"] = (dict(mean=fmean(times), p50=_quantile(times, .5), p95=_quantile(times, .95))
                          if times else dict(mean=None, p50=None, p95=None))
    for key in ("calls", "tool_calls", "gate_retries", "total_tokens", "prompt_tokens", "completion_tokens",
                "cached_input_tokens", "reasoning_tokens", "cost"):
        values = [r.get(key) for r in rows]
        data[key] = sum(values) if all(v is not None for v in values) else None
    data["cost_per_success"] = data["cost"]/data["passed"] if data["passed"] and data["cost"] is not None else None
    data["cost_unit"] = rows[0].get("cost_unit", "tokens")
    data["cache_hit_rate"] = (data["cached_input_tokens"]/data["prompt_tokens"]
                              if data["prompt_tokens"] and data["cached_input_tokens"] is not None else None)
    observed = [r["prefix_stable"] for r in rows if r.get("evaluated", True) and r.get("calls", 0)]
    data["prefix_stable_rate"] = fmean(observed) if observed else None
    return data


def compare_reports(report_a, report_b, *, seed=42, n_boot=2000):
    """B minus A. Resample complete matched pairs, never independent task outcomes."""
    def index(report):
        rows = report["tasks"]
        values = {(r["task_id"], r.get("seed", report["seed"])): r for r in rows}
        if (len(rows) != len(values) or any(k[1] != report["seed"] for k in values)
                or any(r.get("evaluated", True) and type(r["strict_pass"]) is not bool for r in rows)):
            raise ValueError("任务 ID 不唯一或种子、判定无效")
        return values

    left, right = index(report_a), index(report_b)
    if left.keys() != right.keys() or n_boot < 1:
        raise ValueError("配对须使用相同的任务和生成种子，重采样次数须为正")
    keys = sorted(k for k in left if left[k].get("evaluated", True) and right[k].get("evaluated", True))
    excluded = sorted(k[0] for k in left.keys() - set(keys))
    if not keys:
        raise ValueError("全部配对均未评估")
    a, b = ({k: rows[k]["strict_pass"] for k in keys} for rows in (left, right))
    losses = [k for k in keys if a[k] and not b[k]]
    gains = [k for k in keys if b[k] and not a[k]]
    discordant = len(gains) + len(losses)
    tail = sum(comb(discordant, i) for i in range(min(len(gains), len(losses))+1))
    p = min(1., 2*tail / 2**discordant)
    delta = [int(b[k])-int(a[k]) for k in keys]
    rng = Random(seed)
    boot = sorted(fmean(rng.choices(delta, k=len(keys))) for _ in range(n_boot))
    def ratio(key, aggregate):
        values = [[rows[k].get(key) for k in keys] for rows in (left, right)]
        if any(None in group for group in values):
            return None
        base, variant = map(aggregate, values)
        return variant / base if base > 0 else None

    units = {unit for report, rows in ((report_a, left), (report_b, right)) for k in keys
             for unit in (report.get("cost_unit"), report.get("summary", {}).get("cost_unit"), rows[k].get("cost_unit"))
             if unit is not None}
    return dict(seed=seed, n_boot=n_boot, total=len(keys), matched_pairs=len(keys),
                excluded_unevaluated=excluded, both_pass=sum(a[k] and b[k] for k in keys),
                token_ratio=ratio("total_tokens", sum) if len(units) <= 1 else None, latency_ratio=ratio("latency_ms", fmean),
                only_a=len(losses), only_b=len(gains), both_fail=sum(not a[k] and not b[k] for k in keys),
                gains=[k[0] for k in gains], losses=[k[0] for k in losses], delta=fmean(delta), mcnemar_p=p,
                bootstrap_ci95=[_quantile(boot, q) for q in (.025, .975)])
