"""Replay only the P8 defects and strict-as-of probes through the repaired runtime."""

import json

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.benchmark_builder import digest, jsonl, read_jsonl
from pavement_knowledge.evaluation.retrieval_eval import (
    evaluate_engineering,
    evaluate_strict_engineering,
)
from pavement_knowledge.evaluation.rule_eval import assess
from pavement_knowledge.reasoning.rule_engine import infer
from pavement_knowledge.retrieval.fusion import Retrieval


def run(root):
    bench = root / "data/benchmark"
    source = bench / "benchmark.jsonl"
    frozen = json.loads((bench / "split_manifest.json").read_text("utf8"))
    if digest(source) != frozen["benchmark_sha256"]:
        raise ValueError("P8 benchmark no longer matches its manifest")
    previous = root / "results/evaluation/observations.jsonl"
    original = {
        (r["query_id"], r["task"]): r
        for r in read_jsonl(previous)
        if r["task"] in ("rule", "facts", "availability")
    }
    output = []
    service = Retrieval(root)
    try:
        for q in read_jsonl(source):
            identifier = q["query_id"]
            kind = q["question_type"]
            if kind == "rule":
                result = infer(
                    q["treatment_id"],
                    q["inputs"],
                    service.rules,
                    service.fields,
                    qualification=service.settings["rule_qualification"],
                )
                item = assess(q, {"rule_trace": [result]}, service.index.clauses)
                item.update(previous=original[identifier, "rule"]["predicted"])
            elif kind == "multi_hop":
                item = evaluate_engineering(service, q, 10)
                item["previous_exact_path"] = original[identifier, "facts"][
                    "exact_path"
                ]
            elif kind == "strict_engineering":
                item = evaluate_strict_engineering(service, q, 10)
            else:
                continue
            output.append(
                item
                | {"query_id": identifier, "question_type": kind, "split": q["split"]}
            )
    finally:
        service.close()
    summary = {
        "benchmark_sha256": digest(source),
        "baseline_observations_sha256": digest(previous),
    }
    for split in ("dev", "test"):
        rules = [
            r for r in output if r["question_type"] == "rule" and r["split"] == split
        ]
        summary[f"rules_{split}"] = dict(
            total=len(rules),
            before=sum(r["previous"] == r["expected"] for r in rules),
            after=sum(r["predicted"] == r["expected"] for r in rules),
            false_applicable=sum(
                r["predicted"] == "applicable" and r["expected"] != "applicable"
                for r in rules
            ),
        )
    graph = [r for r in output if r["question_type"] == "multi_hop"]
    summary["multi_hop"] = dict(
        total=len(graph),
        before=sum(r["previous_exact_path"] for r in graph),
        after=sum(r["exact_path"] for r in graph),
        graph_unavailable=sum(r["graph_status"] == "service_error" for r in graph),
    )
    strict = [r for r in output if r["question_type"] == "strict_engineering"]
    summary["strict_engineering"] = dict(
        total=len(strict),
        abstentions=sum(r["appropriate_abstention"] for r in strict),
        leaked_records=sum(r["leaked"] for r in strict),
    )
    out = root / "results/delivery"
    out.mkdir(parents=True, exist_ok=True)
    (out / "p9_regression.jsonl").write_text(jsonl(output), "utf8")
    (out / "p9_regression_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", "utf8"
    )
    print(json.dumps(summary, indent=2))
    return (
        any(
            summary[k]["after"] != summary[k]["total"]
            for k in ("rules_dev", "rules_test", "multi_hop")
        )
        or summary["strict_engineering"]["abstentions"] != len(strict)
        or bool(summary["strict_engineering"]["leaked_records"])
    )


if __name__ == "__main__":
    raise SystemExit(int(run(find_project_root())))
