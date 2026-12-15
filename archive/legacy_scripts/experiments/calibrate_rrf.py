"""Calibrate the Demo's unfiltered Top-8 hybrid ranking against frozen P8 qrels."""

import json
from math import log

import numpy as np

from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.evaluation.benchmark_builder import digest, jsonl, read_jsonl
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.query_parser import parse
from pavement_knowledge.retrieval.text import encode

TOP_K = 8


def sigmoid(log_odds):
    return 1 / (1 + np.exp(-np.clip(log_odds, -50, 50)))


def fit(scores, labels):
    """Two-parameter Platt scaling, with unit L2 penalty on the standardized slope."""
    center, scale = scores.mean(), scores.std()
    if not scale or not 0 < labels.mean() < 1:
        raise ValueError("Calibration requires varied scores and both label values.")
    x = np.column_stack([np.ones(len(scores)), (scores - center) / scale])
    rate = labels.mean()
    beta = np.array([log(rate / (1 - rate)), 0.0])
    penalty = np.diag([0.0, 1.0])
    for _ in range(60):
        predicted = sigmoid(x @ beta)
        gradient = x.T @ (predicted - labels) + penalty @ beta
        hessian = x.T @ (x * (predicted * (1 - predicted))[:, None]) + penalty
        step = np.linalg.solve(hessian, gradient)
        beta -= step
        if np.max(np.abs(step)) < 1e-9:
            break
    if beta[1] < 0:
        beta = np.array([log(rate / (1 - rate)), 0.0])
    return dict(
        intercept=float(beta[0]),
        slope=float(beta[1]),
        score_center=float(center),
        score_scale=float(scale),
        score_min=float(scores.min()),
        score_max=float(scores.max()),
    )


def evaluate(rows, model, prevalence):
    scores = np.array([row["rrf"] for row in rows])
    in_range = (scores >= model["score_min"]) & (scores <= model["score_max"])
    expected = np.array([row["label"] for row in rows])[in_range]
    probabilities = sigmoid(
        model["intercept"]
        + model["slope"] * (scores - model["score_center"]) / model["score_scale"]
    )
    for row, probability, supported in zip(rows, probabilities, in_range):
        row["probability"] = float(probability) if supported else None
    estimated = probabilities[in_range]
    if not len(expected):
        raise ValueError("No held-out scores covered by the calibration range.")
    bands = []
    for low, high in zip([0, 0.1, 0.2, 0.3, 0.5], [0.1, 0.2, 0.3, 0.5, 1.001]):
        positions = (estimated >= low) & (estimated < high)
        if positions.any():
            bands.append(
                dict(
                    low=low,
                    high=min(1, high),
                    n=int(positions.sum()),
                    predicted=float(estimated[positions].mean()),
                    observed=float(expected[positions].mean()),
                )
            )
    log_loss = -(expected * np.log(estimated) + (1 - expected) * np.log1p(-estimated))
    return dict(
        questions=len({row["query_id"] for row in rows}),
        candidates=len(rows),
        positives=sum(row["label"] for row in rows),
        in_range=len(expected),
        in_range_positives=int(expected.sum()),
        brier=float(np.mean((estimated - expected) ** 2)),
        constant_brier=float(np.mean((prevalence - expected) ** 2)),
        log_loss=float(log_loss.mean()),
        reliability=bands,
    )


def main():
    root = find_project_root()
    cfg = load_config(root=root)
    benchmark = root / cfg.paths.benchmark_dir / "benchmark.jsonl"
    freeze = json.loads(benchmark.with_name("split_manifest.json").read_text("utf8"))
    if digest(benchmark) != freeze["benchmark_sha256"]:
        raise ValueError(
            "Frozen P8 question and relevance labels failed integrity check."
        )
    questions = [
        q
        for q in read_jsonl(benchmark)
        if q["question_type"] == "normative"
        and q["knowledge_time_mode"] == "retrospective"
        and not q.get("as_of_date")
        and not q.get("standard")
    ]
    retrieval = Retrieval(root)
    try:
        queries = []
        for question in questions:
            text = question["question"]
            parsed = parse(
                text, retrieval.routes, retrieval.taxonomy, retrieval.concepts
            )
            if not parsed["years"]:
                queries.append(question)
        texts = [q["question"] for q in queries]
        retrieval.index.cache.update(
            zip(texts, encode(texts, retrieval.settings["embedding"]))
        )
        rows = {"dev": [], "test": []}
        for q in queries:
            # Replay with the Demo's scope and budget, independent of the original P8 ranker outputs.
            ranked = retrieval.index.search(q["question"], limit=TOP_K)
            for position, item in enumerate(ranked, 1):
                rows[q["split"]].append(
                    dict(
                        query_id=q["query_id"],
                        split=q["split"],
                        rank=position,
                        clause_id=item["id"],
                        rrf=item["rrf"],
                        label=int(q["qrels"].get(item["id"], 0) > 0),
                    )
                )
    finally:
        retrieval.close()

    dev, test = rows["dev"], rows["test"]
    labels = np.array([row["label"] for row in dev])
    model = fit(np.array([row["rrf"] for row in dev]), labels)
    result = dict(
        target="p8_annotated_relevance",
        query_scope="retrospective/exact default filters/top-8",
        method="platt_scaling_l2_1",
        benchmark_sha256=digest(benchmark),
        index_manifest_sha256=digest(
            root / cfg.paths.retrieval_index_dir / "manifest.json"
        ),
        standards_sha256=digest(root / cfg.paths.processed_dir / "standards.jsonl"),
        model=model,
        dev=evaluate(dev, model, labels.mean()),
        test=evaluate(test, model, labels.mean()),
    )
    output = root / "results/delivery"
    output.mkdir(parents=True, exist_ok=True)
    (output / "rrf_calibration_predictions.jsonl").write_bytes(
        jsonl(dev + test).encode("utf8")
    )
    (output / "rrf_calibration.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf8"
    )
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
