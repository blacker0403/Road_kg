from collections import Counter
import json

import pytest

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.benchmark_builder import digest, read_jsonl
from pavement_knowledge.evaluation.metrics import ranking_values, summarize
from pavement_knowledge.evaluation.rule_eval import confusion
from pavement_knowledge.evaluation.sensitivity_analysis import select


def test_rankings_use_cutoff_grade_and_no_positive_denominators():
    result = ranking_values(["b", "missing", "a", "a"], {"a": 2, "b": 1}, [1, 3, 10])
    assert result[1]["precision"] == 1
    assert result[1]["recall"] == 0.5
    assert result[1]["ndcg"] == pytest.approx(1 / 3)
    assert result[3]["recall"] == 1
    assert result[10]["precision"] == 0.2
    assert ranking_values(["missing"], {}, [10])[10]["ndcg"] is None


def test_bootstrap_keeps_clusters_intact_and_replays_seed():
    cases = [("first", 1), ("first", 1), ("other", 0), ("other", None)]
    one = summarize(cases, 1000, 20261201)
    assert one == summarize(cases, 1000, 20261201)
    assert one["n"] == 3 and one["groups"] == 2
    assert one["mean"] == pytest.approx(2 / 3)
    assert one["ci_low"] == 0 and one["ci_high"] == 1
    assert summarize([("same", 1), ("same", 1)], 1000, 1)["ci_low"] is None


def test_rule_confusion_exposes_false_applicable_probes():
    inputs = [
        dict(
            expected="not_applicable", predicted="applicable", links=1, verified_links=1
        ),
        dict(
            expected="insufficient_information",
            predicted="unanswered",
            links=1,
            verified_links=0,
        ),
        dict(expected="applicable", predicted="applicable", links=1, verified_links=1),
    ]
    output = confusion(inputs)
    assert output["observed"] == 3
    assert output["necessary_condition_bypass"] == 1
    assert output["accuracy"] == pytest.approx(1 / 3)
    assert output["evidence_precision"] == pytest.approx(2 / 3)


def test_dev_only_selector_uses_spatial_blocks_and_prefers_default_on_ties():
    questions = {
        "dev1": {"qrels": {"x": 2}, "spatial_eval_block_id": "B1"},
        "dev2": {"qrels": {"x": 2}, "spatial_eval_block_id": "B1"},
        "dev3": {"qrels": {"y": 2}, "spatial_eval_block_id": "B2"},
    }
    base = [
        {"query_id": "dev1", "ranked": [{"case_id": "x"}]},
        {"query_id": "dev2", "ranked": [{"case_id": "x"}]},
        {"query_id": "dev3", "ranked": []},
    ]
    method, scores = select({"default": base, "alternate": base}, questions, 10)
    assert method == "default" and scores["default"] == 0.5


def test_fixed_evidence_split_and_asof_observations():
    root = find_project_root()
    bench = root / "data/benchmark"
    results = root / "results/evaluation"
    manifest = json.loads((bench / "split_manifest.json").read_text("utf8"))
    assert digest(bench / "benchmark.jsonl") == manifest["benchmark_sha256"]
    rows = {q["query_id"]: q for q in read_jsonl(bench / "benchmark.jsonl")}
    for field in ("case_groups", "spatial_blocks", "items"):
        assert set(manifest[field]["dev"]).isdisjoint(manifest[field]["test"])
    assert set(rows) == set(manifest["items"]["dev"]) | set(manifest["items"]["test"])
    assert len([r for r in rows.values() if r.get("paired_raw_evidence")]) >= 10
    assert all(
        r["as_of_date"]
        for r in rows.values()
        if r["knowledge_time_mode"] == "strict_as_of"
    )
    actual = read_jsonl(results / "observations.jsonl")
    for item in actual:
        kind = item["task"]
        q = rows[item["query_id"]]
        if kind.startswith("sensitivity_"):
            assert q["split"] == kind.removeprefix("sensitivity_")
        if kind == "availability":
            assert q["knowledge_time_mode"] == "strict_as_of" and q["qrels"] == {}
    summary = Counter(r["task"] for r in actual)
    assert summary["availability"] > 0 and summary["rule"] > 0
