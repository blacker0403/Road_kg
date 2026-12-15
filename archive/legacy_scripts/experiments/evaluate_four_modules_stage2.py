"""Seal v2 inputs and run the explicitly authorized Stage 2 DeepSeek evaluation."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import CancelledError, FIRST_COMPLETED, ThreadPoolExecutor, wait
import fcntl
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from urllib.parse import urlsplit

from pavement_knowledge.config import find_project_root, load_llm_settings
from pavement_knowledge.evaluation.four_module import append_jsonl, canonical, fingerprint
from pavement_knowledge.evaluation.four_module_v2 import (
    METHODS_V2, STATES, EvaluationReplyError, EvidenceRunnerV2, answer_context_v2,
    evaluation_model_v2, invoke_evaluation_v2, load_v2_config, require_deepseek_authorization,
    sanitize_evaluation_v2, select_simplified_method_v2,
)
from pavement_knowledge.evaluation.research_support import read_jsonl, sha256_file, write_json, write_jsonl
from scripts.experiments.evaluate_four_modules_v2 import HOLDOUT, OUT, REGRESSION, V1, load_split
from scripts.experiments.review_four_module_evaluation import (
    PAIR_PROMPT, REVIEW_PROMPT, guarded_review, review_payload, review_schema,
)
from scripts.experiments.summarize_four_modules_stage2 import summarize_suite, write_report

MODEL = "deepseek-v4-flash"
METHODS = ("A", "C", "D", "E")
SUITES = ("controlled_v2", "simplified_v2", "holdout_v3")
CONTEXT_FILES = dict(zip(SUITES, ("contexts.jsonl", "contexts.jsonl", "contexts_acde.jsonl")))
STABILITY_ALLOCATIONS = {"T2": 1, "T3": 1, "T4": 3, "T5": 1, "T6": 2}
PAIR_SCHEMA = {"type": "object", "properties": {"grade": {"enum": [0, 1, 2, 3, "U"]},
               "reason": {"type": "string"}}, "required": ["grade", "reason"]}
CASE_FEATURES = (
    "pre_pavement_type", "pre_structure_category", "pre_base_category", "pre_wearing_material_code",
    "pre_pci_standard", "pre_rqi", "pre_rdi", "pre_sri", "pre_pqi", "pre_distress_observation_status",
    "pre_distress_items", "pre_service_age_years", "before_eval_year",
)


def rows_if_present(path):
    return read_jsonl(path) if path.is_file() else []


def load_inputs(root):
    controlled = read_jsonl(root / V1 / "controlled/contexts.jsonl")
    oracles = {r["id"]: r for r in read_jsonl(root / V1 / "controlled/oracles.jsonl")}
    if (len(controlled) != 12 or set(oracles) != {r["id"] for r in controlled}
            or set(Counter(r["pair"] for r in controlled).values()) != {2}
            or any(r["question"] != oracles[r["id"]]["question"] for r in controlled)):
        raise ValueError("The frozen controlled question/oracle pairs do not match")
    regression, regression_refs = load_split(root, "regression_v2")
    holdout, holdout_refs = load_split(root, "holdout_v3")
    if (len(regression), len(holdout)) != (96, 24):
        raise ValueError("Expected 96 formal regression questions and 24 holdout questions")
    return controlled, oracles, regression, regression_refs, holdout, holdout_refs


def seal_paths(out):
    return [
        Path("scripts/experiments/evaluate_four_modules_stage2.py"),
        Path("scripts/experiments/summarize_four_modules_stage2.py"),
        Path("scripts/experiments/review_four_module_evaluation.py"),
        Path("scripts/experiments/summarize_four_module_evaluation.py"),
        Path("src/pavement_knowledge/evaluation/four_module_v2.py"),
        *(Path(f"configs/research/{name}.yaml") for name in
          ("four_module_v2", "simplified_routing_v2", "treatment_aliases_v2")),
        V1 / "freeze.json", V1 / "controlled/contexts.jsonl", V1 / "controlled/oracles.jsonl",
        V1 / "external_api_authorization.json", V1 / "formal/per_item_metrics.jsonl",
        V1 / "controlled/summary.json", V1 / "simplified/summary.json", V1 / "simplified/per_item.jsonl",
        REGRESSION / "answerer/formal.jsonl", REGRESSION / "reviewer/cases.jsonl",
        HOLDOUT / "answerer/holdout.jsonl", HOLDOUT / "reviewer/cases.jsonl",
        HOLDOUT / "holdout_isolation_audit.json", out / "holdout_v3/case_pool_inputs.jsonl",
        *(out / suite / filename for suite, filename in CONTEXT_FILES.items()),
    ]


def seal_hashes(root):
    return {str(path): sha256_file(root / path) for path in seal_paths(OUT)}


def cache_counts(out):
    db = out / "cache/retrieval_cache_v2.sqlite"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as connection:
        return dict(connection.execute("SELECT kind, COUNT(*) FROM retrieval_cache GROUP BY kind"))


def case_profile(features):
    result = {key: features[key] for key in CASE_FEATURES if features.get(key) is not None}
    if "pre_distress_items" in result:
        result["pre_distress_items"] = [
            {key: item[key] for key in ("distress_code", "severity", "measured_value", "unit", "is_patch_trace")
             if item.get(key) is not None} for item in result["pre_distress_items"]
        ]
    return result


def prepare(root, inputs):
    out = root / OUT
    manifest_path = out / "stage2_manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        actual = seal_hashes(root)
        drift = [p for p, digest in manifest["files"].items() if actual.get(p) != digest]
        if drift or actual.keys() != manifest["files"].keys():
            raise RuntimeError(f"Stage 2 seal drift: {drift}")
        return manifest
    if any((out / suite / "runs.jsonl").exists() for suite in SUITES) or any(out.glob("*/live_answers.jsonl")):
        raise RuntimeError("Existing live runs have no Stage 2 seal")

    controlled, _, regression, _, holdout, refs = inputs
    rng = random.Random(42)
    repeat_ids = sorted(qid for task, count in STABILITY_ALLOCATIONS.items()
                        for qid in rng.sample(sorted(q["id"] for q in refs.values() if q["task"] == task), count))
    before = cache_counts(out)
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    with TemporaryDirectory(prefix="roadkg-stage2-index-") as directory:
        work = Path(directory)
        shutil.copytree(root / V1 / "indexes", work / "indexes", ignore=shutil.ignore_patterns(".lock"))
        runner = EvidenceRunnerV2(root, work)
        try:
            routing = load_v2_config(root, runner.config["simplified_routing"])
            simplified = []
            for q in regression:
                method = select_simplified_method_v2(q["question"], routing)
                if method in ("H1", "H12"):
                    simplified.append(runner.retrieve(q, method) | {"split": "regression_v2", "engine": "v2"})
            contexts, pool = [], {}
            for q in holdout:
                for method in METHODS:
                    ctx = runner.retrieve(q, method) | {"split": "holdout_v3", "engine": "v2"}
                    contexts.append(ctx)
                    if refs[q["id"]]["case_mode"] != "shared_corpus_unlabeled" or not ctx["case_candidates"]:
                        continue
                    req = ctx["request"]
                    _, data, _ = runner._fact_data(req)
                    target = case_profile(runner.case_features(req, data))
                    for hit in ctx["case_candidates"][:10]:
                        cid = hit["case_id"]
                        candidate = runner.engine.cases[cid]["retrospective_pre_state_features"]
                        pool[q["id"], cid] = {
                            "id": q["id"], "case_id": cid, "group": hit["case_group_id"],
                            "payload": {"question": q["question"], "target": target, "candidate": case_profile(candidate)},
                        }
            stats = dict(runner.cache_stats)
        finally:
            runner.close()
    controlled = [c | {"split": "controlled_v2", "engine": "v2"} for c in controlled]
    datasets = dict(zip(SUITES, (controlled, simplified, contexts)))
    for suite, rows in datasets.items():
        for ctx in rows:
            cards = ctx["cards"]
            if len(canonical(cards)) > 6000 or (suite != "controlled_v2" and
                    any(c["module"] not in METHODS_V2[ctx["method"]] for c in cards)):
                raise ValueError(f"Invalid stage 2 context {ctx['id']}/{ctx['method']}")
            sanitize_evaluation_v2(root, answer_payload(ctx))
        write_jsonl(out / suite / CONTEXT_FILES[suite], rows)
    for job in pool.values():
        sanitize_evaluation_v2(root, job["payload"])
    write_jsonl(out / "holdout_v3/case_pool_inputs.jsonl", [pool[k] for k in sorted(pool)])
    manifest = {
        "model": MODEL, "temperature": 0, "seed": 42, "bootstrap_resamples": 2000,
        "counts": {suite: len(rows) for suite, rows in datasets.items()},
        "simplified_routes": dict(Counter(r["method"] for r in simplified)),
        "case_pool_pairs": len(pool), "repeat_ids": repeat_ids, "repeat_allocations": STABILITY_ALLOCATIONS,
        "cache_rows_before": before, "cache_rows_after": cache_counts(out), "cache_stats": stats,
        "files": seal_hashes(root),
    }
    write_json(manifest_path, manifest)
    return manifest


def answer_payload(ctx):
    return {"question": ctx["question"], "instructions": ctx["instructions"], "evidence": ctx["cards"]}


def batch(path, jobs, process, workers, stop):
    """Persist completed work and stop dispatching as soon as a provider call fails."""
    expected = {key: fingerprint(job) for key, job in jobs.items()}
    prior = rows_if_present(path)
    records = {row["job_key"]: row for row in prior}
    if len(records) != len(prior) or any(row["job_sha256"] != expected.get(key) for key, row in records.items()):
        raise ValueError(f"Unexpected or changed jobs in {path}")
    pending = iter((key, job) for key, job in jobs.items() if key not in records)
    futures = {}
    first_error = None
    with ThreadPoolExecutor(max_workers=workers) as executor:
        def submit():
            if not stop.is_set() and (entry := next(pending, None)) is not None:
                key, job = entry
                futures[executor.submit(process, job)] = key

        for _ in range(workers):
            submit()
        while futures:
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                key = futures.pop(future)
                try:
                    result = future.result()
                except CancelledError:
                    continue
                except Exception as exc:
                    stop.set()
                    first_error = first_error or exc
                    continue
                row = {"job_key": key, "job_sha256": expected[key], **result}
                append_jsonl(path, row)
                records[key] = row
                if len(records) % 8 == 0 or len(records) == len(jobs):
                    print(f"{path.parent.name}/{path.name} {len(records)}/{len(jobs)}", flush=True)
            for _ in done:
                submit()
    if first_error is not None:
        raise first_error
    if records.keys() != jobs.keys():
        raise RuntimeError(f"Incomplete stage 2 jobs in {path}")
    return records


def case_review(job, chat):
    calls = []
    for _ in range(2):
        try:
            reply = chat(job["payload"], PAIR_PROMPT, tokens=400, calls=calls, schema=PAIR_SCHEMA)
            if (type(reply.get("grade")) not in (int, str) or reply["grade"] not in (0, 1, 2, 3, "U")
                    or not isinstance(reply.get("reason"), str)):
                raise EvaluationReplyError("Invalid case grade or rationale")
            result = {"grade": reply["grade"], "reason": reply["reason"], "status": "ok"}
            break
        except EvaluationReplyError as exc:
            result = {"grade": "U", "reason": None, "status": "format_error", "error": str(exc)}
    return {k: job[k] for k in ("id", "case_id", "group")} | result | {
        "label_origin": "deepseek_auxiliary_case_judgment", "calls": calls,
    }


def paired_context(ctx, pool):
    delivered = {card.get("case_id") for card in ctx["cards"]}
    labels = [{k: row[k] for k in ("case_id", "group", "grade", "reason")}
              for row in pool if row["case_id"] in delivered]
    positive_groups = sorted({row["group"] for row in pool if row["grade"] in (2, 3)})
    return ctx | {"shared_case_labels": labels, "pool_positive_groups": positive_groups}


def valid_review(reply, q):
    return (isinstance(reply.get("verdicts"), dict) and reply["verdicts"].keys() == q["criteria"].keys()
            and all(type(v) is bool for v in reply["verdicts"].values())
            and "observed_state" in reply and reply["observed_state"] in (*STATES, None)
            and isinstance(reply.get("basis"), str)
            and isinstance(reply.get("probe_checks"), dict)
            and set(reply["probe_checks"]) == {p["name"] for p in q["cell_probes"]}
            and all(v in ("correct", "wrong", "omitted") for v in reply["probe_checks"].values())
            and isinstance(reply.get("missing_checks"), dict)
            and set(reply["missing_checks"]) == set(q["required_missing"])
            and all(type(v) is bool for v in reply["missing_checks"].values())
            and isinstance(reply.get("spurious_missing"), list)
            and isinstance(reply.get("citation_checks"), list))


def grade_answer(job, chat):
    ctx, q, run = job["context"], job["question"], job["run"]
    ident = {key: run[key] for key in ("id", "method", "repeat")}
    calls = []
    if run["status"] != "ok":
        return ident | {"status": "generation_format_error", "label_origin": "deterministic_run_failure",
                        "verdicts": {name: False for name in q["criteria"]}, "observed_state": None, "calls": calls}
    payload = review_payload(q, ctx, run)
    schema = review_schema(q)
    for _ in range(2):
        try:
            reply = chat(payload, REVIEW_PROMPT, tokens=1800, calls=calls, schema=schema)
            if not valid_review(reply, q):
                raise EvaluationReplyError("Incomplete answer review rubric")
            common = {k: reply[k] for k in schema["required"]}
            result = guarded_review(common, q, ctx, run)
            if q.get("case_mode") == "shared_corpus_unlabeled" and ctx["pool_positive_groups"] and not any(
                label["grade"] in (2, 3) for label in ctx["shared_case_labels"]
            ):
                result["verdicts"]["scoped_conclusion"] = False
                result["basis"] += " 辅助评审池有可比案例，本答卷未交付相应候选。"
            return ident | result | {"status": "ok", "label_origin": "deepseek_auxiliary_answer_judgment",
                                     "calls": calls, "judgment_sha256": fingerprint(payload)}
        except EvaluationReplyError as exc:
            error = str(exc)
    return ident | {"status": "format_error", "error": error, "label_origin": "deepseek_auxiliary_answer_judgment",
                    "verdicts": {k: None for k in q["criteria"]}, "observed_state": None, "calls": calls}


def run_suite(root, suite, references, manifest, chat, workers, stop):
    dest = root / OUT / suite
    contexts = read_jsonl(dest / CONTEXT_FILES[suite])
    jobs = {f"{ctx['id']}/{ctx['method']}/repeat_1": ctx for ctx in contexts}
    if suite == "holdout_v3":
        jobs.update({f"{ctx['id']}/D/repeat_2": ctx for ctx in contexts
                     if ctx["method"] == "D" and ctx["id"] in manifest["repeat_ids"]})

    def answer(job):
        ctx, repeat = job["context"], job["repeat"]
        calls = []
        try:
            result = answer_context_v2(root, ctx, chat=chat, calls=calls) | {"status": "ok"}
        except EvaluationReplyError as exc:
            result = {"status": "format_error", "answer": "", "state": None, "calls": calls, "error": str(exc)}
        return {"id": ctx["id"], "method": ctx["method"], "split": ctx["split"], "repeat": repeat,
                "context_sha256": fingerprint(ctx), **result}

    runs = batch(dest / "runs.jsonl", {key: {"context": ctx, "repeat": key.rsplit("/", 1)[-1]}
                                      for key, ctx in jobs.items()}, answer, workers, stop)
    pool = defaultdict(list)
    if suite == "holdout_v3":
        pairs = {f"{row['id']}/{row['case_id']}": row for row in read_jsonl(dest / "case_pool_inputs.jsonl")}
        labels = batch(dest / "pooled_cases.jsonl", pairs, lambda job: case_review(job, chat), workers, stop)
        for key in pairs:
            pool[labels[key]["id"]].append(labels[key])
    review_jobs = {}
    for key, ctx in jobs.items():
        q = {"task": "controlled", "cell_probes": [], "required_missing": [], **references[ctx["id"]]}
        review_jobs[key] = {"context": paired_context(ctx, pool[ctx["id"]]), "question": q, "run": runs[key]}
    reviews = batch(dest / "reviews.jsonl", review_jobs, lambda job: grade_answer(job, chat), workers, stop)
    summarize_suite(root, suite, jobs, references, runs, reviews, pool)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("prepare", "live"))
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    args = parser.parse_args()
    root = find_project_root()
    out = root / OUT
    for directory in (out, *(out / suite for suite in SUITES)):
        if directory.resolve() != directory:
            raise RuntimeError(f"Stage 2 output directory is redirected: {directory}")
    for path in out.rglob("*"):
        if path.is_symlink():
            raise RuntimeError(f"Unexpected symlink in Stage 2 outputs: {path}")
    out.mkdir(exist_ok=True)
    with (out / "stage2_execution.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require_deepseek_authorization(root)
        inputs = load_inputs(root)
        manifest = prepare(root, inputs)
        print(json.dumps({k: v for k, v in manifest.items() if k != "files"}, ensure_ascii=False), flush=True)
        if args.mode == "prepare":
            return
        config = load_llm_settings(root)
        endpoint = urlsplit(config["base_url"] or "")
        if (endpoint.scheme, endpoint.hostname, config["model"]) != ("https", "api.deepseek.com", MODEL):
            raise RuntimeError("Stage 2 requires the authorized DeepSeek endpoint and deepseek-v4-flash")
        os.environ["PK_ALLOW_LANGSMITH"] = "false"
        models = {tokens: evaluation_model_v2(root, tokens) for tokens in (400, 1100, 1800)}
        stop = Event()

        def chat(body, prompt, *, tokens, calls, schema=None):
            if stop.is_set():
                raise CancelledError()
            try:
                return invoke_evaluation_v2(root, models[tokens], body, prompt, calls, schema)
            except EvaluationReplyError:
                raise
            except Exception:
                stop.set()
                raise

        try:
            for suite, references in zip(SUITES, (inputs[1], inputs[3], inputs[5]), strict=True):
                run_suite(root, suite, references, manifest, chat, args.workers, stop)
            write_report(root, manifest)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            error = str(exc).replace(config["api_key"], "[redacted]") if config["api_key"] else str(exc)
            record = {"status": "stopped", "suite": suite, "http_status": status,
                      "error_type": type(exc).__name__, "error": error}
            write_json(out / "stage2_status.json", record)
            raise SystemExit(json.dumps(record, ensure_ascii=False)) from None
        write_json(out / "stage2_status.json", {"status": "complete", "independent_human_review": False})


if __name__ == "__main__":
    main()
