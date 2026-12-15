"""P8 experiment entry point. Recompute all metrics from stored observations."""

from collections import defaultdict
from importlib.metadata import version
import json
import os
import platform
import subprocess
from time import perf_counter

import yaml

from pavement_knowledge.config import load_config
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.text import encode

from . import ablation_study, sensitivity_analysis
from .benchmark_builder import digest, jsonl, read_jsonl
from .case_retrieval_eval import run_cases
from .graph_quality_eval import evaluate_graph
from .retrieval_eval import (
    evaluate_engineering,
    evaluate_strict_engineering,
    evaluate_text,
    normative_graph,
)
from .rule_eval import assess, replay_input_contract
from .summarize_results import aggregate


def save_json(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", "utf8")


def selection_params(settings):
    return dict(
        weights=settings["case_weights"],
        coverage_threshold=settings["case_policy"]["minimum_coverage"],
        coverage_exponent=settings["case_policy"]["coverage_power"],
        incompatible=settings["case_policy"]["incompatible"],
        eligible_grades=settings["case_policy"]["allowed_grades"],
    )


def case_runs(service, questions, evaluation, split_groups, out):
    cases = [q for q in questions.values() if q["question_type"] == "case"]
    dev, test = [[q for q in cases if q["split"] == split] for split in ("dev", "test")]
    k = max(evaluation["top_k"])
    sweep = dict(sensitivity_analysis.candidates(service.settings, evaluation))
    settings = {
        "sensitivity": {name: selection_params(spec) for name, spec in sweep.items()}
    }
    dev_records = {}
    for name, spec in sweep.items():
        dev_records[name] = run_cases(service, dev, split_groups, spec, k=k)
    selected, dev_scores = sensitivity_analysis.select(dev_records, questions, k)
    best = {
        "method": selected,
        "selection_metric": f"spatial_block_macro_ndcg_at_{k}",
        "dev_scores": dev_scores,
        "frozen_settings": selection_params(sweep[selected]),
        "frozen_before_test": True,
    }
    save_json(out / "frozen_case_settings.json", best)
    print(f"Case sensitivity evaluated on dev. Frozen for test: {selected}", flush=True)
    observations = [
        row | dict(task="sensitivity_dev", method=name)
        for name, batch in dev_records.items()
        for row in batch
    ]
    observations += [
        row | dict(task="sensitivity_test", method="frozen_" + selected)
        for row in run_cases(service, test, split_groups, sweep[selected], k=k)
    ]
    variants = ablation_study.plans(service.settings)
    settings["ablation"] = {
        name: selection_params(spec) | {"deduplication": dedup}
        for name, (spec, dedup) in variants.items()
    }
    for name, (spec, dedup) in variants.items():
        observations += [
            row | dict(task="case", method=name)
            for row in run_cases(
                service, cases, split_groups, spec, deduplicate=dedup, k=k
            )
        ]
    return observations, settings


def rewarm_text(service, questions):
    texts = {
        q.get("search_text", q["question"])
        for q in questions.values()
        if q["question_type"]
        in ("normative", "maintenance_event", "missing_conflict", "rule")
    }
    keys = sorted(texts)
    start = perf_counter()
    vectors = encode(keys, service.index.cfg["embedding"])
    service.index.cache.update(zip(keys, vectors))
    return dict(
        encoded_queries=len(keys), cold_batch_ms=(perf_counter() - start) * 1000
    )


def normalized_graph(graph, clauses):
    return dict(
        status=graph["status"],
        reached_clauses=sorted(
            {
                node
                for path in graph["paths"]
                for node in path["nodes"]
                if node in clauses
            }
        ),
    )


def other_runs(service, questions, limit):
    text = [q for q in questions.values() if q["question_type"] == "normative"]
    observations = list(evaluate_text(service, text, limit))
    print(f"Text rankings collected for {len(text)} questions", flush=True)
    for q in questions.values():
        kind = q["question_type"]
        if kind == "case":
            continue
        if kind == "normative":
            if q["knowledge_time_mode"] == "retrospective":
                start = perf_counter()
                evidence = normalized_graph(
                    normative_graph(service, q, limit), service.index.clauses
                )
                observations.append(
                    dict(
                        query_id=q["query_id"],
                        task="kg_normative",
                        method="P7_kg",
                        **evidence,
                        duration_ms=(perf_counter() - start) * 1000,
                    )
                )
        elif kind == "rule":
            start = perf_counter()
            result = service.query(
                q["question"],
                as_of_date=q["as_of_date"],
                treatment_id=q["treatment_id"],
                inputs=q["inputs"],
                limit=limit,
            )
            elapsed = (perf_counter() - start) * 1000
            graph = normalized_graph(result["graph"], service.index.clauses)
            judgment = assess(q, result, service.index.clauses)
            observations.append(
                dict(
                    query_id=q["query_id"],
                    task="rule",
                    method="R6_rules",
                    duration_ms=elapsed,
                    **judgment,
                    graph=graph,
                    text_clause_ids=[x["id"] for x in result["retrieved_clauses"]],
                )
            )
        elif kind == "strict_engineering":
            observations.append(evaluate_strict_engineering(service, q, limit))
        else:
            observations.append(evaluate_engineering(service, q, limit))
    return observations


def validate_scope(questions, observations, groups, settings, index):
    expected = {q["query_id"] for q in questions.values()}
    seen = {o["query_id"] for o in observations}
    if seen != expected:
        raise ValueError(
            f"observation coverage differs from benchmark: {expected ^ seen}"
        )
    identities = [(o["task"], o["method"], o["query_id"]) for o in observations]
    if len(identities) != len(set(identities)):
        raise ValueError("duplicate experiment observation")
    for o in observations:
        q = questions[o["query_id"]]
        if o["task"] == "sensitivity_dev" and q["split"] != "dev":
            raise ValueError("test observation in development sweep")
        if o["task"] == "sensitivity_test" and q["split"] != "test":
            raise ValueError("development observation in held-out test")
    if set(groups["dev"]).intersection(groups["test"]):
        raise ValueError("overlapping road splits")
    if max(settings["top_k"]) > index["split"]["candidates"]:
        raise ValueError("requested K exceeds depth of frozen text index")


def runtime(service, project):
    embedding = service.settings["embedding"]
    try:
        details = subprocess.check_output(
            [
                embedding["python"],
                "-c",
                "import json,torch,transformers; print(json.dumps(dict(torch=torch.__version__, "
                "transformers=transformers.__version__, cuda=torch.version.cuda, "
                "device=torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'cpu')))",
            ],
            text=True,
            timeout=25,
        )
        details = json.loads(details)
    except (OSError, subprocess.SubprocessError, ValueError):
        details = {"status": "runtime_probe_unavailable"}
    return dict(
        platform=platform.platform(),
        processor=os.environ.get("PROCESSOR_IDENTIFIER", platform.processor()),
        python=platform.python_version(),
        project_version=project.project.version,
        packages={
            key: version(key)
            for key in (
                "numpy",
                "duckdb",
                "neo4j",
                "qdrant-client",
                "rank-bm25",
                "matplotlib",
            )
        },
        embedding_runtime=details,
        thread_env={
            key: os.getenv(key)
            for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "PYTHONHASHSEED")
        },
    )


def run(root, *, recompute=False, output=None):
    project = load_config(root=root)
    bench = root / project.paths.benchmark_dir
    out = root / (output or "results/evaluation")
    if (
        not recompute
        and project.project.phase == "P9"
        and out.resolve() == (root / "results/evaluation").resolve()
    ):
        raise ValueError(
            "Preserve the P8 baseline. Pass --output results/evaluation_replay for a new run."
        )
    out.mkdir(parents=True, exist_ok=True)
    freeze = json.loads((bench / "split_manifest.json").read_text("utf8"))
    benchmark_file = bench / "benchmark.jsonl"
    if digest(benchmark_file) != freeze["benchmark_sha256"]:
        raise ValueError("Benchmark hash differs from the fixed split manifest")
    questions = {q["query_id"]: q for q in read_jsonl(benchmark_file)}
    members = defaultdict(list)
    for route, split in freeze["route_split"].items():
        members[split].append(route)
    for split, ids in freeze["items"].items():
        if set(ids) != {
            q["query_id"] for q in questions.values() if q["split"] == split
        }:
            raise ValueError(f"Mismatch between questions and frozen split {split}")
    raw_results = out / "observations.jsonl"
    run_manifest = out / "run_manifest.json"
    catalogue_file = out / "case_catalogue.json"
    if recompute:
        recorded = json.loads(run_manifest.read_text("utf8"))
        if (
            recorded["benchmark_sha256"] != freeze["benchmark_sha256"]
            or recorded["observations_sha256"] != digest(raw_results)
            or recorded["case_catalogue_sha256"] != digest(catalogue_file)
        ):
            raise ValueError("Frozen benchmark or saved observations were modified")
        observations = read_jsonl(raw_results)
    else:
        for relative, expected in freeze["source_sha256"].items():
            if digest(root / relative) != expected:
                raise ValueError(f"Frozen source changed: {relative}")
        evaluation = yaml.safe_load(
            (root / "configs/evaluation.yaml").read_text("utf8")
        )
        index = json.loads(
            (root / project.paths.retrieval_index_dir / "manifest.json").read_text(
                "utf8"
            )
        )
        service = Retrieval(root)
        started = perf_counter()
        try:
            observations, variants = case_runs(
                service, questions, evaluation, members, out
            )
            print(
                "Case ablations collected; running text, fact and rule queries",
                flush=True,
            )
            timing = rewarm_text(service, questions)
            observations += other_runs(service, questions, max(evaluation["top_k"]))
            environment = runtime(service, project)
            save_json(
                catalogue_file,
                {key: c["case_group_id"] for key, c in service.cases.items()},
            )
            diagnostic = replay_input_contract(service, questions, observations)
            (out / "rule_contract_replay.jsonl").write_bytes(
                jsonl(diagnostic).encode("utf8")
            )
        finally:
            service.close()
        evaluate_graph(root, out, evaluation["seed"])
        validate_scope(questions, observations, members, evaluation, index)
        raw_results.write_bytes(jsonl(observations).encode("utf8"))
        recorded = dict(
            benchmark_sha256=freeze["benchmark_sha256"],
            observations_sha256=digest(raw_results),
            case_catalogue_sha256=digest(catalogue_file),
            duckdb_sha256=digest(root / project.paths.duckdb_path),
            retrieval_configuration_sha256=digest(
                root / "configs/retrieval_weights.yaml"
            ),
            index=index,
            evaluation=evaluation,
            variants=variants,
            environment=environment,
            timing=timing | {"total_seconds": perf_counter() - started},
        )
        save_json(run_manifest, recorded)
    validate_scope(
        questions, observations, members, recorded["evaluation"], recorded["index"]
    )
    catalogue = json.loads(catalogue_file.read_text("utf8"))
    aggregate(root, out, questions, observations, recorded, catalogue)
    print(f"P8 observations={len(observations)} questions={len(questions)}", flush=True)
