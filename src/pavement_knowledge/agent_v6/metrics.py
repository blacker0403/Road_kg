"""Paired task-level statistics. Every attempt (including gate retries) contributes cost."""
from collections import Counter, defaultdict
from math import comb, sqrt
from random import Random
from statistics import fmean, NormalDist


def pass_power_k(s, n, k):
    """Unbiased pass^k, the probability that all k samples without replacement succeed."""
    if any(type(v) is not int for v in (s, n, k)) or not (0 <= s <= n and 1 <= k <= n):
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


def _collaboration_cost(rows):
    roles = defaultdict(Counter)
    for row in rows:
        for role, usage in row.get("role_usage", {}).items():
            roles[role].update(usage)
    return dict(coordinator_peak_prompt_tokens=max((r.get("coordinator_peak_prompt_tokens", 0) for r in rows), default=0),
                role_usage={role: dict(usage) for role, usage in sorted(roles.items())})


def summarize(rows):
    if not rows:
        raise ValueError("评估任务为空")
    data = _quality(rows) | _collaboration_cost(rows)
    data.update(infra_errors=sum(bool(r.get("infra_error")) for r in rows),
                privacy_breaches=sum(r.get("privacy_breaches", 0) for r in rows),
                activated_experience_ids=sorted({k for r in rows for k in r.get("activated_experience_ids", [])}),
                policy_versions=sorted({r["policy_version"] for r in rows if r.get("policy_version")}),
                experience_versions=sorted({r["experience_version"] for r in rows if r.get("experience_version")}))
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
                coordinator_peak_ratio=ratio("coordinator_peak_prompt_tokens", fmean) if len(units) <= 1 else None,
                paired_usage={arm: _collaboration_cost([values[k] for k in keys])
                              for arm, values in (("a", left), ("b", right))},
                only_a=len(losses), only_b=len(gains), both_fail=sum(not a[k] and not b[k] for k in keys),
                gains=[k[0] for k in gains], losses=[k[0] for k in losses], delta=fmean(delta), mcnemar_p=p,
                bootstrap_ci95=[_quantile(boot, q) for q in (.025, .975)])


def pass_at_k(s, n, k):
    """At least one success. Subtract integer counts before dividing, even for very rare hits."""
    if any(type(v) is not int for v in (s, n, k)) or not (0 <= s <= n and 1 <= k <= n):
        raise ValueError("无效成功数或抽样规模")
    total = comb(n, k)
    return (total - comb(n - s, k)) / total


def summarize_multi_run(run_reports, k_values=(1, 2, 3)):
    """Estimate per question first. Unattempted samples never enter the denominator."""
    runs, ks = list(run_reports), tuple(k_values)
    if not runs or not ks or any(type(k) is not int or k < 1 for k in ks) or len(set(ks)) != len(ks):
        raise ValueError("运行批次或抽样规模无效")
    snapshots = [r["work_directory"] for r in runs if r.get("work_directory")]
    if len(snapshots) != len(set(snapshots)):
        raise ValueError("重复使用了同一运行快照")
    for key in ("suite", "mode", "flags_sha256", "seed"):
        if len({r.get(key) for r in runs}) > 1:
            raise ValueError("重复采样须对齐实验条件和题目种子")
    observations = defaultdict(list)
    for report in runs:
        rows = report["tasks"]
        ids = {r["task_id"] for r in rows}
        if not rows or len(ids) != len(rows) or observations and ids != observations.keys():
            raise ValueError("多跑题号不一致或重复")
        for row in rows:
            if row.get("evaluated", True) and type(row["strict_pass"]) is not bool:
                raise ValueError("无效的逐题判定")
            observations[row["task_id"]].append(row)
    functions = {"pass_power_k": pass_power_k, "pass_at_k": pass_at_k}
    tasks = []
    for task_id, rows in sorted(observations.items()):
        if len({(r["suite"], r["difficulty"]) for r in rows}) != 1:
            raise ValueError("同题分层不一致")
        results = [r["strict_pass"] for r in rows if r.get("evaluated", True)]
        s, n = sum(results), len(results)
        estimates = {name: {str(k): fn(s, n, k) if k <= n else None for k in ks} for name, fn in functions.items()}
        tasks.append(dict(task_id=task_id, suite=rows[0]["suite"], difficulty=rows[0]["difficulty"], n=n, s=s,
                          **estimates))

    def macro(items):
        def mean(key, k):
            values = [r[key][str(k)] for r in items if r["n"] >= k]
            return fmean(values) if values else None
        return {"eligible_tasks": {str(k): sum(t["n"] >= k for t in items) for k in ks},
                **{key: {str(k): mean(key, k) for k in ks} for key in functions}}

    out = dict(runs=len(runs), tasks=tasks, flaky_tasks=[t["task_id"] for t in tasks if 0 < t["s"] < t["n"]],
               unevaluated=sum(len(runs)-t["n"] for t in tasks), **macro(tasks))
    for group in ("suite", "difficulty"):
        out["by_" + group] = {v: macro([t for t in tasks if t[group] == v]) for v in sorted({t[group] for t in tasks})}
    attempts = [r for values in observations.values() for r in values]
    units = {r.get("cost_unit", "tokens") for r in attempts}
    if len(units) != 1:
        raise ValueError("不能混合不同成本单位")
    out["cost_unit"] = units.pop()
    out.update(_collaboration_cost(attempts))
    # Runtime cost includes all physical model calls, including gate retries. Separate
    # charges are additive only when reported as incremental (e.g. a remote job charge).
    costs = [r.get("cost") for r in attempts] + [r.get(k, 0) for r in attempts
              for k in ("retry_cost", "cancelled_job_cost", "judge_cost")]
    out["total_cost"] = None if None in costs else sum(costs)
    for key in ("calls", "gate_retries", "cancelled_jobs", "cancelled_job_ms", "judge_calls"):
        out[key] = sum(r.get(key, 0) for r in attempts)
    return out
