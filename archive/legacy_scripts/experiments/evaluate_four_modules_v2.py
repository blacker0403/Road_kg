"""Compare full-channel evidence offline, or explicitly run Stage 2 DeepSeek answering."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import shutil
from statistics import mean
import sys
from tempfile import TemporaryDirectory

from pavement_knowledge.config import find_project_root, load_retrieval_settings
from pavement_knowledge.evaluation.four_module import EvidenceRunner, append_jsonl, fingerprint
from pavement_knowledge.evaluation.four_module_v2 import (
    EvidenceRunnerV2, answer_context_v2, load_v2_config, select_simplified_method_v2,
)
from pavement_knowledge.evaluation.research_support import read_jsonl, sha256_file, write_json, write_jsonl
from pavement_knowledge.retrieval.normative_index_v2 import load_v2_normative_corpus

V1 = Path("results/research/four_module_evaluation")
OUT = Path("results/research/four_module_evaluation_v2")
REGRESSION = Path("data/benchmark/four_modules_v2")
HOLDOUT = Path("data/benchmark/four_modules_v3_holdout")
SPLITS = {"regression_v2": (REGRESSION, "formal"), "holdout_v3": (HOLDOUT, "holdout")}


def load_split(root, name):
    pack, split = SPLITS[name]
    questions = read_jsonl(root / pack / "answerer" / f"{split}.jsonl")
    case_file = root / pack / "reviewer/cases.jsonl"
    references = {q["id"]: q for q in read_jsonl(case_file) if q["split"] == split}
    if len(questions) != len(references) or {q["id"] for q in questions} != references.keys():
        raise ValueError(f"Invalid answerer/reviewer split {split}")
    for q in questions:
        if q["question"] != references[q["id"]]["question"] or set(q) != {"id", "question", "instructions"}:
            raise ValueError(f"Invalid public question {q['id']}")
    if name == "holdout_v3":
        audit = json.loads((root / pack / "holdout_isolation_audit.json").read_text("utf-8"))
        if not audit["checks_passed"] or sha256_file(case_file) != audit["reviewer_sha256"]:
            raise ValueError("v3 holdout references failed the provenance seal")
        for inventory in audit["inventories"].values():
            if sha256_file(root / inventory["path"]) != inventory["sha256"]:
                raise ValueError(f"Holdout exclusion registry changed: {inventory['path']}")
    return questions, references


def legacy_route(question):
    if not re.search(r"K\s*\d+\+", question) or re.search("案例|其他工程|相似|跨路段", question):
        return None
    terms = "规范|JTG|设计|措施|处治|施工|专项|验算|委托|频率|计划|工单|工程量|成因"
    return "H12" if re.search(terms, question) else "H1"


def routing_counts(questions, decisions):
    by_task = {}
    for task in sorted({q["task"] for q in questions.values()}):
        ids = [key for key, q in questions.items() if q["task"] == task]
        by_task[task] = {
            "H1": sum(decisions[key] == "H1" for key in ids),
            "H12": sum(decisions[key] == "H12" for key in ids),
            "misrouted_to_H1": sum(decisions[key] == "H1" and any(
                n["判分角色"] == "必要命题" for n in questions[key]["clauses"]
            ) for key in ids),
        }
    missed = [key for key, q in questions.items() if decisions[key] == "H1"
              and any(n["判分角色"] == "必要命题" for n in q["clauses"])]
    over_routed = [key for key, q in questions.items()
                   if decisions[key] == "H12" and q["task"] == "T3" and q["source_rows"]
                   and not q["clauses"] and q.get("case_mode") in (None, "none")]
    return {"decisions": dict(Counter(v or "outside_simplified_scope" for v in decisions.values())),
            "misrouted_to_H1": len(missed), "T3_without_normative_reference_to_H12": len(over_routed),
            "misrouted_to_H1_ids": sorted(missed), "T3_without_normative_reference_to_H12_ids": sorted(over_routed),
            "by_task": by_task}


def compare(contexts, questions, clauses, decisions):
    per_item = []
    for ctx in contexts:
        q = questions[ctx["id"]]
        cards = ctx["cards"]
        sources = {c.get("source_id") for c in cards if c["module"] == 1} - {None}
        expected = {r["源记录"] for r in q["source_rows"]}
        needed = [n for n in q["clauses"] if n["判分角色"] == "必要命题"]

        def coverage(ids):
            delivered = {(clauses[cid]["standard_code"], clauses[cid]["clause_number"])
                         for cid in ids if cid in clauses and clauses[cid]["clause_type"] != "commentary"}
            return sum(any((n["版本"].replace("—", "-"), number) in delivered
                           for number in n["条款"]) for n in needed)

        kinds = Counter(c["kind"] for c in cards if c["module"] == 3)
        per_item.append({"id": q["id"], "task": q["task"], "fact_hits": len(sources & expected),
                         "fact_references": len(expected), "missing_fact_sources": sorted(expected - sources),
                         "clause_hits_delivered": coverage(c.get("clause_id") for c in cards),
                         "clause_hits_top10": coverage(c["id"] for c in ctx["clause_candidates"][:10]),
                         "clause_references": len(needed), "chars": ctx["evidence_chars"],
                         "module_3_cards": dict(kinds), "routing": decisions[q["id"]]})
    total = len(per_item)

    def recall(numerator, denominator, subset=per_item):
        rows = [r for r in subset if r[denominator]]
        hits, targets = sum(r[numerator] for r in rows), sum(r[denominator] for r in rows)
        return {"questions": len(rows), "hits": hits, "references": targets,
                "macro": mean(r[numerator] / r[denominator] for r in rows) if rows else None,
                "micro": hits / targets if targets else None}

    populated = sum(bool(r["module_3_cards"]) for r in per_item)
    return {
        "questions": total,
        "fact_source_recall": recall("fact_hits", "fact_references"),
        "clause_coverage": recall("clause_hits_delivered", "clause_references"),
        "clause_recall10": recall("clause_hits_top10", "clause_references"),
        "alignment": {"semantic_delivered": recall("fact_hits", "fact_references",
                                                   [r for r in per_item if r["task"] == "T3"])},
        "average_evidence_chars": mean(r["chars"] for r in per_item),
        "near_cap_ge_5500": sum(r["chars"] >= 5500 for r in per_item),
        "near_cap_fact_questions_ge_5500": sum(r["chars"] >= 5500 and r["fact_references"] > 0 for r in per_item),
        "maximum_evidence_chars": max(r["chars"] for r in per_item),
        "module_3": {"non_empty": populated, "rate": populated / total,
                     "approved_rule_questions": sum("approved_rule" in r["module_3_cards"] for r in per_item),
                     "derived_rule_questions": sum("derived_knowledge_rule" in r["module_3_cards"] for r in per_item),
                     "approved_graph_edges": max(c["approved_edges"] for c in contexts)},
        "simplified_routing": routing_counts(questions, decisions),
        "per_question": per_item,
    }


def build_contexts(runner, questions, split, engine, output):
    contexts = []
    for n, q in enumerate(questions, 1):
        ctx = runner.retrieve(q, "D")
        contexts.append(ctx | {"split": split, "engine": engine})
        if n == 1 or n % 12 == 0 or n == len(questions):
            print(f"{split} {engine} D contexts {n}/{len(questions)}", flush=True)
    write_jsonl(output, contexts)
    return contexts


def offline(root):
    out = root / OUT
    old = root / V1
    splits = {name: load_split(root, name) for name in SPLITS}
    _, normative = load_v2_normative_corpus(root)
    clauses = {c["id"]: c for c in normative}
    cfg = load_v2_config(root)
    policy = load_v2_config(root, cfg["simplified_routing"])
    settings = load_retrieval_settings(root)
    report = {
        "mode": "offline", "interpreter": sys.executable, "python_version": sys.version.split()[0],
        "method": "D", "external_answer_calls": 0, "max_evidence_chars": cfg["evidence_budget"],
        "v1_comparator": {"regression_v2": "frozen formal D contexts", "holdout_v3": "local v1 D replay"},
        "retrieval": {"embedding": Path(settings["embedding"]["model"]).name,
                      "reranker": Path(settings["reranker"]["model"]).name if settings["reranker"]["enabled"] else None},
        "definitions": {
            "recall": "Macro averages per-question hits/references; micro divides total hits by total references.",
            "clause": "Required proposition hit by a non-commentary clause with matching standard and clause number. "
                      "This is locator coverage; text sufficiency is not scored.",
            "routing": "H1 miss = required normative reference. T3 routed to H12 with sources and no normative "
                       "or case references is reported as a conservative routing proxy.",
        },
        "splits": {},
    }
    frozen_contexts = [c for c in read_jsonl(old / "formal/contexts.jsonl") if c["method"] == "D"]
    if {c["id"] for c in frozen_contexts} != set(splits["regression_v2"][1]) or len(frozen_contexts) != 96:
        raise ValueError("Frozen full-channel v1 contexts do not match the 96-question set")
    legacy_simplified = {c["id"]: c["method"] for c in read_jsonl(old / "simplified/contexts.jsonl")}
    # The local model workers may use only installed weights in offline mode.
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    with TemporaryDirectory(prefix="roadkg-four-module-v2-") as temporary:
        work = Path(temporary)
        shutil.copytree(old / "indexes", work / "indexes", ignore=shutil.ignore_patterns(".lock"))
        runner = EvidenceRunnerV2(root, work)
        try:
            current = {name: build_contexts(runner, public, name, "v2", out / name / "contexts.jsonl")
                       for name, (public, _) in splits.items()}
        finally:
            runner.close()
        runner = EvidenceRunner(root, work)
        try:
            legacy_holdout = build_contexts(runner, splits["holdout_v3"][0], "holdout_v3", "v1",
                                            out / "holdout_v3/v1_contexts.jsonl")
        finally:
            runner.close()
    for name, legacy in (("regression_v2", frozen_contexts), ("holdout_v3", legacy_holdout)):
        public, ref = splits[name]
        old_decisions = {q["id"]: legacy_simplified.get(q["id"]) if name == "regression_v2"
                         else legacy_route(q["question"]) for q in public}
        new_decisions = {q["id"]: select_simplified_method_v2(q["question"], policy) for q in public}
        report["splits"][name] = {"v1": compare(legacy, ref, clauses, old_decisions),
                                  "v2": compare(current[name], ref, clauses, new_decisions)}
    simple = json.loads((old / "alignment_source_summary.json").read_text("utf-8"))["stake_year_only"]
    report["splits"]["regression_v2"]["stake_year_only_alignment"] = simple
    write_json(out / "offline_regression_comparison.json", report)
    summary = {name: {version: {k: v for k, v in values.items() if k != "per_question"}
                      for version, values in split.items() if version in {"v1", "v2"}}
               for name, split in report["splits"].items()}
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def live(root, split):
    public, _ = load_split(root, split)
    contexts_file = root / OUT / split / "contexts.jsonl"
    contexts = read_jsonl(contexts_file)
    if [(c["id"], c["question"]) for c in contexts] != [(q["id"], q["question"]) for q in public]:
        raise ValueError("Run offline to prepare matching full-channel v2 contexts")
    dest = root / OUT / split / "live_answers.jsonl"
    previous = {r["id"]: r["context_sha256"] for r in read_jsonl(dest)} if dest.is_file() else {}
    for ctx in contexts:
        key = ctx["id"]
        sha = fingerprint(ctx)
        if ctx["split"] != split or ctx["engine"] != "v2" or ctx["method"] != "D":
            raise ValueError("Invalid v2 live context")
        if key in previous and previous[key] != sha:
            raise ValueError(f"Changed context for an existing Stage 2 answer: {key}")
    for ctx in contexts:
        if ctx["id"] not in previous:
            append_jsonl(dest, {"id": ctx["id"], "split": split, "method": "D",
                                "context_sha256": fingerprint(ctx), **answer_context_v2(root, ctx)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("offline", "live"))
    parser.add_argument("--split", choices=SPLITS, help="Required with explicit Stage 2 live mode")
    args = parser.parse_args()
    root = find_project_root()
    if args.mode == "offline":
        offline(root)
    elif args.split:
        live(root, args.split)
    else:
        parser.error("--mode live requires --split")


if __name__ == "__main__":
    main()
