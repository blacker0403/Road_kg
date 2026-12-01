"""Aggregate saved P8 observations without querying a model or database."""

import csv
from collections import Counter, defaultdict
import json

import numpy as np

from .benchmark_builder import jsonl
from .metrics import ranking_values, summarize
from .rule_eval import confusion

SYSTEMS = (
    "R2_hybrid",
    "R3_plus_kg",
    "R4_plus_case",
    "R5_plus_kg_case",
    "R6_plus_rules",
)


def write_csv(path, records):
    keys = list(dict.fromkeys(key for row in records for key in row))
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        table = csv.DictWriter(handle, keys)
        table.writeheader()
        table.writerows(records)


def group_key(question):
    return question.get("spatial_eval_block_id") or question["engineering_group_id"]


def settings_rows(aggregate, settings):
    return [
        row
        | {
            "settings": json.dumps(
                settings[row["method"].removeprefix("frozen_")], sort_keys=True
            )
        }
        for row in aggregate
    ]


def score_rankings(obs, q, observe, cutoffs, catalogue):
    task, method = obs["task"], obs["method"]
    ranked = obs["ranked"]
    scope = ["all"]
    if task == "text":
        ids = [x["id"] for x in ranked]
    else:
        ids = [x["case_id"] for x in ranked]
        if task == "case":
            scope += [
                q["case_level"],
                "cross_road" if q["cross_road"] else "within_partition",
            ]
    ratings = ranking_values(ids, q["qrels"], cutoffs)
    relevant_groups = {}
    if task != "text":
        for identity, grade in q["qrels"].items():
            group = catalogue[identity]
            relevant_groups[group] = max(relevant_groups.get(group, 0), grade)
    for k in cutoffs:
        more = {}
        if task != "text":
            top = ranked[:k]
            groups = [r["case_group_id"] for r in top]
            judged = set(q["judged_ids"])
            more = dict(
                unique_engineering_groups=len(set(groups)),
                group_recall=(
                    len(set(groups) & relevant_groups.keys()) / len(relevant_groups)
                    if relevant_groups
                    else None
                ),
                judged_return_fraction=(
                    sum(r["case_id"] in judged for r in top) / len(top) if top else None
                ),
                low_quality_return_fraction=(
                    sum(r["grade"] in ("C", "D") for r in top) / len(top)
                    if top
                    else None
                ),
                mean_return_coverage=(
                    sum(r["coverage"] for r in top) / len(top) if top else None
                ),
            )
        for view in scope:
            for name, value in (ratings[k] | more).items():
                observe(q, task, method, name, value, k=k, scope=view)
    if obs.get("availability_match") is not None:
        observe(q, task, method, "edition_gate_correct", obs["availability_match"])
    if task != "text":
        observe(q, task, method, "scope_violations", len(obs["scope_violations"]))
        if not q["qrels"]:
            observe(q, task, method, "returned_on_no_positive", bool(ids))
    observe(q, task, method, "returned_count", len(ids))


def fusion_observations(questions, observations, observe):
    lookup = {(r["task"], r["method"], r["query_id"]): r for r in observations}
    for identity, q in questions.items():
        if q["knowledge_time_mode"] == "strict_as_of":
            continue
        category = q["question_type"]
        base = set()
        kg = set()
        cases = set()
        rules = set()
        use_graph = True
        if category == "normative":
            text = lookup["text", "R2_hybrid", identity]
            graph = lookup["kg_normative", "P7_kg", identity]
            base.update(r["id"] for r in text["ranked"])
            kg.update(graph["reached_clauses"])
            use_graph = graph["status"] != "service_error"
            requirements = [{key} for key in q["evidence_ids"]]
        elif category == "case":
            row = lookup["case", "C5_all", identity]
            if not q["qrels"]:
                continue
            cases.update(r["case_id"] for r in row["ranked"])
            requirements = [set(q["qrels"])]
        elif category == "rule":
            row = lookup["rule", "R6_rules", identity]
            base.update(row["text_clause_ids"])
            kg.update(row["graph"]["reached_clauses"])
            use_graph = row["graph"]["status"] != "service_error"
            rules.update(r["clause_id"] for r in row["checked"] if r["source_correct"])
            if row["predicted"] == row["expected"]:
                rules.add("correct_application_state")
            requirements = [set(q["evidence_ids"]), {"correct_application_state"}]
        else:
            row = lookup["facts", "P7_structured_plus_graph", identity]
            base.update(row["evidence_found"])
            requirements = [{key} for key in q["evidence_ids"]]
            if category == "multi_hop":
                use_graph = row["graph_status"] != "service_error"
                if row["exact_path"]:
                    kg.add("exact_source_path")
                requirements.append({"exact_source_path"})
        needed = len(requirements)
        for method, matched in zip(
            SYSTEMS,
            (
                base,
                base | kg,
                base | cases,
                base | kg | cases,
                base | kg | cases | rules,
            ),
        ):
            can_assess = use_graph or (
                method not in {"R3_plus_kg", "R5_plus_kg_case", "R6_plus_rules"}
            )
            hits = sum(bool(keys.intersection(matched)) for keys in requirements)
            for scope in ("all", category):
                observe(
                    q,
                    "fusion",
                    method,
                    "evidence_coverage",
                    hits / needed if can_assess else None,
                    scope=scope,
                )
                observe(
                    q,
                    "fusion",
                    method,
                    "complete_task",
                    hits == needed if can_assess else None,
                    scope=scope,
                )


def inspect_errors(obs, q, cutoff):
    task, method = obs["task"], obs["method"]
    failure = None
    if task == "text" and method == "R2_hybrid":
        if obs.get("availability_match") is False:
            failure = "edition_availability_mismatch"
        elif q["qrels"] and not set(q["qrels"]).intersection(
            r["id"] for r in obs["ranked"]
        ):
            failure = "no_annotated_clause_in_top_k"
    elif task == "facts":
        if not obs["correct"]:
            failure = "fact_or_entity_mismatch"
        elif q["question_type"] == "multi_hop" and not obs["exact_path"]:
            failure = "exact_provenance_path_missing"
    elif task == "rule" and obs["predicted"] != obs["expected"]:
        failure = (
            "necessary_condition_bypassed"
            if obs["predicted"] == "applicable" and obs["expected"] == "not_applicable"
            else "rule_state_mismatch"
        )
    elif task == "availability" and not obs["appropriate_abstention"]:
        failure = "strict_engineering_gate_failure"
    elif task == "case" and method == "C5_all":
        if obs["scope_violations"]:
            failure = "case_scope_violation"
        elif q["qrels"] and not set(q["qrels"]).intersection(
            r["case_id"] for r in obs["ranked"]
        ):
            failure = "no_reference_case_in_top_k"
        elif not q["qrels"] and obs["ranked"]:
            failure = "positive_unverified_in_reference_pool"
    if failure:
        return {
            "query_id": q["query_id"],
            "task": task,
            "split": q["split"],
            "knowledge_time_mode": q["knowledge_time_mode"],
            "failure": failure,
            "question": q["question"],
            "expected": q["answer"],
            "method": method,
            "top_k": cutoff,
            "evidence_locators": q.get("evidence_locators", [q.get("source_locator")]),
            "reasoning": q.get("reasoning"),
            "observation": obs,
        }
    return None


def aggregate(root, out, questions, observations, manifest, catalogue):
    values = defaultdict(list)

    def observe(q, task, method, metric, value, k=None, scope="all"):
        key = (task, method, q["split"], q["knowledge_time_mode"], scope, metric, k)
        values[key].append((group_key(q), value))

    evaluation = manifest["evaluation"]
    cutoffs = evaluation["top_k"]
    cutoff = max(cutoffs)
    errors = []
    rule_groups = defaultdict(list)
    for obs in observations:
        q = questions[obs["query_id"]]
        task, method = obs["task"], obs["method"]
        if "ranked" in obs:
            score_rankings(obs, q, observe, cutoffs, catalogue)
        if task != "kg_normative":
            observe(q, task, method, "duration_ms", obs["duration_ms"])
        if task == "facts":
            observe(
                q,
                task,
                method,
                "exact_answer",
                obs["correct"],
                scope=q["question_type"],
            )
            if q["question_type"] == "multi_hop":
                observe(
                    q,
                    task,
                    method,
                    "exact_path",
                    (
                        obs["exact_path"]
                        if obs["graph_status"] != "service_error"
                        else None
                    ),
                    scope="multi_hop",
                )
        elif task == "rule":
            rule_groups[q["split"]].append(obs)
            observe(q, task, method, "accuracy", obs["predicted"] == obs["expected"])
        elif task == "availability":
            observe(
                q,
                task,
                method,
                "abstained_and_explained",
                obs["appropriate_abstention"],
                scope=q["strict_context"],
            )
            observe(
                q,
                task,
                method,
                "engineering_records_returned",
                obs["leaked"],
                scope=q["strict_context"],
            )
        failure = inspect_errors(obs, q, cutoff)
        if failure:
            errors.append(failure)
    fusion_observations(questions, observations, observe)
    records = []
    columns = ["task", "method", "split", "knowledge_time_mode", "scope", "metric", "k"]
    for key, outcomes in sorted(values.items()):
        task, _, _, _, scope, metric, _ = key
        stats = summarize(
            outcomes,
            evaluation["bootstrap_repeats"],
            evaluation["seed"],
            bootstrap=task != "sensitivity_dev"
            and metric != "duration_ms"
            and scope == "all",
        )
        values_only = [x[1] for x in outcomes if x[1] is not None]
        p95 = (
            float(np.quantile(values_only, 0.95))
            if values_only and metric == "duration_ms"
            else None
        )
        records.append(
            dict(zip(columns, key)) | {"questions": len(outcomes), **stats, "p95": p95}
        )
    rules = {split: confusion(rows) for split, rows in sorted(rule_groups.items())}
    for split in sorted(rules):
        for metric in (
            "macro_f1",
            "evidence_precision",
            "necessary_condition_bypass",
            "unknown_allowed",
        ):
            summary = rules[split]
            denominator = (
                summary["link_count"]
                if metric == "evidence_precision"
                else (
                    summary["blocker_probes"]
                    if metric == "necessary_condition_bypass"
                    else (
                        summary["states"]["insufficient_information"]["support"]
                        if metric == "unknown_allowed"
                        else summary["observed"]
                    )
                )
            )
            records.append(
                dict(
                    task="rule",
                    method="R6_rules",
                    split=split,
                    knowledge_time_mode="retrospective",
                    scope="all",
                    metric=metric,
                    questions=summary["observed"],
                    n=denominator,
                    mean=summary[metric],
                )
            )
    write_csv(out / "metrics.csv", records)
    ablation = [r for r in records if r["task"] == "case"]
    write_csv(
        out / "ablation_results.csv",
        settings_rows(ablation, manifest["variants"]["ablation"]),
    )
    sensitivity = [r for r in records if r["task"].startswith("sensitivity_")]
    write_csv(
        out / "sensitivity_results.csv",
        settings_rows(sensitivity, manifest["variants"]["sensitivity"]),
    )
    (out / "rule_confusion.json").write_text(
        json.dumps(rules, ensure_ascii=False, indent=2) + "\n", "utf8"
    )
    (out / "error_cases.jsonl").write_bytes(jsonl(errors).encode("utf8"))
    errors_count = Counter((r["split"], r["task"], r["failure"]) for r in errors)
    write_csv(
        out / "error_counts.csv",
        [
            dict(split=s, task=t, failure=f, count=n)
            for (s, t, f), n in sorted(errors_count.items())
        ],
    )
    from .plot_results import plot_all

    plot_all(root, out, records, rules, errors, manifest)
