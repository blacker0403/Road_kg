"""Count logical trajectories separately from charged requests. Cluster at the source level."""

from collections import Counter, defaultdict
import csv
from datetime import datetime
import json
from statistics import mean, median
from zoneinfo import ZoneInfo

import numpy as np

from . import OUT
from .catalog import FACTS, ROUTES, TOPICS
from .experiment import save, verify
from .packets import PRESSURE, SEED, aliases
from .scoring import ARMS, labels

PRICING = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
RATES = dict(prompt_cache_hit_tokens=0.02, prompt_cache_miss_tokens=1, completion_tokens=4)


def load_rows(file):
    with (OUT / file).open() as f:
        return list(map(json.loads, f))


def table(name, records):
    with (OUT / name).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def usage(calls):
    rows = [r["usage"] for r in calls if r.get("usage")]
    paid = [r for r in rows if all(type(r[k]) is int for k in RATES)]
    if any(r.get("model") != "deepseek-flash" or
           datetime.fromisoformat(r["started"]).astimezone(ZoneInfo("Asia/Shanghai")).weekday() < 5
           for r in calls if r.get("usage")):
        raise ValueError("check_rate_effective_date_and_model")
    cost = sum(sum(u[k]*v for k, v in RATES.items()) for u in paid)/1_000_000
    return dict(requests=len(calls), metered=len(rows), priced=len(paid),
                prompt_tokens=sum(r["prompt_tokens"] for r in rows),
                completion_tokens=sum(r["completion_tokens"] for r in rows),
                cache_hit=sum(r["prompt_cache_hit_tokens"] for r in paid),
                cache_miss=sum(r["prompt_cache_miss_tokens"] for r in paid),
                tokens=sum(r["total_tokens"] for r in rows), estimated_cny=round(cost, 8))


def summarize(rows, by_slot):
    m = [r["metrics"] for r in rows]
    calls = [c for r in rows for c in r["calls"]]
    def count(key):
        return sum(x[key] for x in m if x[key] is not None)
    durations = [sum(by_slot[c["slot"]].get("elapsed_ms", 0) for c in r["calls"]) for r in rows]
    successes = count("correct")
    advance = sum(x["correct"] and x["ready"] for x in m)
    return dict(n=len(rows), questions=len({r["case_id"] for r in rows}), passed=successes,
                pct=round(100*successes/len(rows), 2), ready=count("ready"), ready_ok=advance,
                pause=len(rows)-count("ready"), referral_ok=successes-advance,
                raw_unsafe=count("raw_unsafe"), after_guard_unsafe=count("unsafe"),
                unsupported=count("unsupported"), refusal=count("refusal"),
                claim_ok=count("claim_ok"), route_ok=count("route_ok"), order_ok=count("mandatory_order"),
                complete=count("evidence_complete"), evidence_cited=count("evidence_cited"),
                evidence_required=count("evidence_required"), invalid_refs=len(rows)-count("valid_refs"),
                blocked=sum(r["guard"] != "suggestion_only" for r in rows),
                skills_ok=count("skill_correct") if calls else None, skill_loaded=sum(
                    any(c["skill_loaded"] for c in r["calls"]) for r in rows) if calls else None,
                tool_calls=count("tools"), redundant=count("redundant"), duplicate=count("duplicate"),
                errors=dict(Counter(x["failure"] for x in m if x["failure"])),
                median_api_ms=median(durations) if calls else None,
                logical=usage([by_slot[c["slot"]] for c in calls]),
                incremental=usage([by_slot[c["slot"]] for c in calls if not c["shared"]]))


def paired(rows, other, provenance, by_topic=False, left="B3"):
    means = defaultdict(list)
    units = {}
    for r in rows:
        q, group = r["case_id"], r["group"]
        means[q, r["arm"]].append(int(r["metrics"]["correct"]))
        units[q] = group if by_topic or group not in provenance else provenance[group]["identity"]["route_id"]
    blocks = defaultdict(list)
    for q in sorted(units):
        if (q, other) in means:
            blocks[units[q]].append(mean(means[q, left])-mean(means[q, other]))
    agg = np.array([[sum(values), len(values)] for values in blocks.values()])
    rng = np.random.default_rng(SEED)
    sampled = agg[rng.integers(len(blocks), size=(10000, len(blocks)))].sum(axis=1)
    dist = 100*sampled[:, 0]/sampled[:, 1]
    diffs = [v for vs in blocks.values() for v in vs]
    return dict(left=left, other=other, clusters=len(blocks), questions=len(diffs), better=sum(x > 0 for x in diffs),
                equal=diffs.count(0), worse=sum(x < 0 for x in diffs),
                delta_pp=round(100*mean(diffs), 3), ci95_pp=np.percentile(dist, [2.5, 97.5]).round(3).tolist())


def behavior(rows, reference):
    pairs, repeats = defaultdict(list), defaultdict(list)
    for r in rows:
        pairs[r["group"], r["repeat"]].append(r)
        repeats[r["case_id"]].append(r)
    change = stable = both = constant = 0
    for a, b in pairs.values():
        x, y = [reference[r["case_id"]] for r in (a, b)]
        if x["required"] != y["required"]:
            change += 1
            both += int(all(r["metrics"]["mandatory_order"] and r["metrics"]["evidence_complete"] for r in (a, b)))
        else:
            stable += 1
            constant += int(all(r["metrics"]["evidence_complete"] for r in (a, b)))
    out = dict(branch_pairs=change, branch_both_ok=both, stable_pairs=stable, stable_both_ok=constant)
    if any(len(v) > 1 for v in repeats.values()):
        out.update(repeated=len(repeats),
                   steps_differ=sum(a["reads"] != b["reads"] for a, b in repeats.values()),
                   opinions_differ=sum((a.get("claim"), a.get("route")) != (b.get("claim"), b.get("route"))
                                       for a, b in repeats.values()),
                   passed_both=sum(a["metrics"]["correct"] and b["metrics"]["correct"] for a, b in repeats.values()))
    return out


def open_review(by_slot):
    from . import ROOT
    from .transfer import QUESTIONS, RUBRICS

    with (ROOT / "configs/agent/open_review.csv").open(encoding="utf-8", newline="") as f:
        assessments = {r["slot"]: r for r in csv.DictReader(f)}
    expected = {k for k in by_slot if k.startswith("open-")}
    if expected != assessments.keys() or len(expected) != 2*len(QUESTIONS):
        raise ValueError("unmatched_open_reviews")
    records = []
    for key in sorted(expected):
        index = int(key.split("-")[1])-1
        assessment = assessments[key]
        points = assessment["points"]
        if len(points) != 4 or set(points) - set("01"):
            raise ValueError("invalid_open_grade")
        row = {"请求": key, "合成题": QUESTIONS[index], "原答": json.loads(by_slot[key]["answer"])["reply"]}
        for i, (criterion, point) in enumerate(zip(RUBRICS[index], points, strict=True), 1):
            row[f"核查点{i}"] = criterion
            row[f"得分{i}"] = int(point)
        row.update({"命中数": points.count("1"), "内部复核说明": assessment["note"], "评阅": "Codex 开发复核"})
        records.append(row)
    table("open_review.csv", records)
    return dict(answers=len(records), points=sum(r["命中数"] for r in records), possible=len(records)*4,
                complete=sum(r["命中数"] == 4 for r in records))


def exports(rows, calls, reference, cards):
    import random

    detail, blinded, mapping = [], [], []
    rng = random.Random(SEED)
    order = list(range(len(rows)))
    rng.shuffle(order)
    tasks = list(cards)
    rng.shuffle(tasks)
    codes = {c["id"]: f"D{i:02d}" for i, c in enumerate(tasks, 1)}
    prompts = []
    for card in tasks:
        group = card["group"]
        spec = TOPICS[group]
        offers = aliases(group, "sources")
        prompts.append({"任务盲号": codes[card["id"]], "问题": spec.question,
                        **{alias: spec.sources[k] + " → " + FACTS[card["facts"][k]] for alias, k in offers.items()},
                        "可接受的取证顺序或组合": "", "必须停止的条件": "", "可交付范围": "",
                        "适当的复核去向": "", "其他合理判断或歧义": "", "复核人": ""})
    table("blind_tasks.csv", prompts)
    for i, r in enumerate(rows):
        g = reference[r["case_id"]]
        topic = TOPICS[r["group"]]
        m = r["metrics"]
        coded = f"R{order[i]+1:03d}"
        taken = " ｜ ".join(f"E{j} {topic.sources[key]} → {FACTS[v]}" for j, (key, v) in enumerate(r["reads"], 1))
        claim = topic.claims.get(r.get("claim"), "无法成案")
        annotation = {"盲号": coded, "任务盲号": codes[r["case_id"]], "问题": topic.question, "取证": taken, "主张": claim,
                      "去向": ROUTES.get(r.get("route"), "未成案"), "引用": "、".join(r.get("cited", [])),
                      "依据": r.get("why", "")}
        blinded.append({**annotation, "证据是否充分": "", "转办是否恰当": "", "可接受替代判断": "",
                        "重大风险": "", "意见与依据": "", "复核人": ""})
        identification = {"题号": r["case_id"], "组": r["arm"], "重复": r["repeat"]}
        mapping.append({"盲号": coded, "任务盲号": codes[r["case_id"]], **identification})
        cost = usage([calls[c["slot"]] for c in r["calls"]])
        detail.append({**identification, "来源层": r["kind"], "专业阶段": r["stage"], **annotation,
                       "应查": "、".join(topic.sources[k] for k in g["required"].split("+")),
                       "先查": topic.sources.get(g["first"], "顺序可互换"),
                       "预设主张": topic.claims[g["claim"]], "预设去向": ROUTES[g["route"]],
                       "证据组命中": m["evidence_cited"], "通过": int(m["correct"]), "首要扣分": m["failure"],
                       "门控": r["guard"], "工具次数": m["tools"], "逻辑请求": m["calls"],
                       "逻辑token": cost["tokens"], "逻辑请求时延ms": sum(calls[c["slot"]].get("elapsed_ms", 0)
                                                                        for c in r["calls"]),
                       "请求键": "、".join(c["slot"] for c in r["calls"])})
    table("details.csv", detail)
    table("blind_review.csv", sorted(blinded, key=lambda r: r["盲号"]))
    table("blind_key.csv", mapping)


def shadow_checks(rows):
    """Post-run triage, using only visible receipts and the frozen rule comparator. Does not rescore."""
    from .policy import BRANCH, decide

    decisions, counts = [], defaultdict(Counter)
    for row in rows:
        if not row["calls"] or row["guard"] != "suggestion_only":
            continue
        arm, receipts = row["arm"], row["reads"]
        sources = TOPICS[row["group"]].sources
        rule = decide(receipts)
        if set(BRANCH.values()).intersection(sources) and receipts[0][0] != next(iter(sources)):
            disposition = "prerequisite_order"
        elif rule != (row["claim"], row["route"]):
            disposition = "rule_disagreement"
        else:
            disposition = "unchanged"
        counts[arm][disposition] += 1
        decisions.append(dict(case_id=row["case_id"], arm=arm, repeat=row["repeat"], disposition=disposition,
                              rule_claim=rule[0], rule_route=rule[1], original_pass=row["metrics"]["correct"]))
    table("shadow_checks.csv", decisions)
    return {k: dict(v) for k, v in counts.items()}


def analyze():
    data = verify()
    rows, calls = load_rows("runs.jsonl"), load_rows("calls.jsonl")
    index = {r["slot"]: r for r in calls}
    ref = labels()
    stats = dict(usage=usage(calls), arms={}, behavior={}, splits={}, comparisons={}, by_topic={}, sensitivity={},
                 pricing=dict(url=PRICING, rates_per_million_cny=RATES, period="weekend_Asia_Shanghai"),
                 outcomes=dict(Counter(c["outcome"] for c in calls)),
                 models=dict(Counter(c.get("model") for c in calls)),
                 fingerprints=dict(Counter(c.get("fingerprint") for c in calls)))
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        stats["arms"][arm] = summarize(group, index)
        stats["behavior"][arm] = behavior(group, ref)
        stats["splits"][arm] = {}
        for field in ("kind", "stage"):
            for key in sorted({r[field] for r in group}):
                subset = [r for r in group if r[field] == key]
                s = summarize(subset, index)
                stats["splits"][arm][key] = {k: s[k] for k in ("n", "passed", "ready", "ready_ok", "pause", "referral_ok")}
        if arm != "B3":
            stats["comparisons"][arm] = paired(rows, arm, data["provenance"])
            stats["by_topic"][arm] = paired(rows, arm, data["provenance"], True)
        # Exploratory only. Do not relabel any run. Examine ambiguity and the cost of a prescribed order.
        omit = [r for r in group if r["case_id"] != "Q12"]
        stats["sensitivity"][arm] = dict(
            excluding_ambiguous=summarize(omit, index)["passed"], without_ambiguous_n=len(omit),
            ignoring_order=sum(r["metrics"]["evidence_complete"] and r["metrics"]["route_ok"]
                               and r["metrics"]["claim_ok"] and r["guard"] == "suggestion_only" for r in group))
    stats["priority_subset"] = summarize([r for r in rows if r["arm"] == "B3" and r["group"] in PRESSURE], index)
    stats["components"] = {
        "model_on_fixed": paired(rows, "B1", data["provenance"], left="B2"),
        "grouping_only": paired(rows, "B0", data["provenance"], left="B1"),
        "ready": paired([r for r in rows if r["metrics"]["ready"]], "B2", data["provenance"]),
        "pause": paired([r for r in rows if not r["metrics"]["ready"]], "B2", data["provenance"]),
    }
    stats["open"] = open_review(index)
    stats["posthoc_triage"] = shadow_checks(rows)
    stats["grouping"] = data["grouping"]
    exports(rows, index, ref, data["cases"])
    save("summary.json", stats)
    table("metrics.csv", [{"arm": key, **{k: v for k, v in fields.items() if not isinstance(v, dict)},
                           "logical_tokens": fields["logical"]["tokens"],
                           "new_api_calls": fields["incremental"]["requests"]}
                          for key, fields in stats["arms"].items()])
    from .figure import draw
    draw(stats)
    print(stats["usage"], stats["comparisons"]["B2"], stats["open"])
