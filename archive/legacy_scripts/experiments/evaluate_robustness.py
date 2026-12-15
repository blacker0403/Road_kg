"""Run the P16 robustness probes without changing facts, rules, or the live index."""

from __future__ import annotations

import argparse
from collections import defaultdict
from itertools import groupby
from pathlib import Path
import os
import random
from shutil import copytree, ignore_patterns
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter

from pavement_knowledge.alignment.matchers import run_alignment_matcher
from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.evaluation.fusion_evaluation import load_script
from pavement_knowledge.evaluation.research_support import (
    BLUE,
    TEAL,
    configure_matplotlib_chinese,
    export_figure,
    group_bootstrap_ci,
    load_research_protocol,
    read_jsonl,
    sha256_file,
    write_csv,
    write_json,
    write_jsonl,
)
from pavement_knowledge.reasoning.derived_rules import evaluate_dk06_record_conflict
from pavement_knowledge.reasoning.rule_engine import infer
from pavement_knowledge.retrieval.adaptive_fusion import execute_adaptive_or_upgraded_fusion
from pavement_knowledge.retrieval.case_rankers import run_case_ranker
from pavement_knowledge.retrieval.clause_graph import clause_allowed_at_query_scope
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.text import encode, semantic_text


PRE_STATE = "retrospective_pre_state_features"
OPTIONAL_FIELDS = (
    ("pre_pci_standard",), ("pre_rqi",), ("pre_rdi",), ("pre_sri",),
    ("pre_base_category",), ("pre_wearing_material_code",), ("pre_base_material_code",),
    ("pre_natural_traffic_veh_per_day",), ("pre_heavy_vehicle_ratio_pct",),
    ("pre_service_age_years",), ("pre_prior_treatment_count",), ("pre_latest_prior_treatment_id",),
    ("pre_distress_items", "pre_distress_observation_status"),
)
TRACKED_CODE = (
    "scripts/experiments/evaluate_robustness.py", "src/pavement_knowledge/alignment/matchers.py",
    "src/pavement_knowledge/alignment/temporal.py", "src/pavement_knowledge/reasoning/derived_rules.py",
    "src/pavement_knowledge/reasoning/rule_engine.py", "src/pavement_knowledge/retrieval/adaptive_fusion.py",
    "src/pavement_knowledge/retrieval/case_rankers.py", "src/pavement_knowledge/retrieval/clause_graph.py",
)
ALIGN_QUERY = dict(
    route_id="S14_XINYANG_EAST", direction_code="UP", lane_code="A", start_stake_m=600100.0,
    end_stake_m=600200.0, target_year=2023, as_of_year=2023,
    alignment_type="inspection_to_maintenance", knowledge_time_mode="retrospective",
    require_clear_prior_event=True,
)
ALIGN_CANDIDATE = dict(
    route_id=ALIGN_QUERY["route_id"], direction_code="UP", lane_code="A",
    start_stake_m=600120.0, end_stake_m=600180.0, reported_year=2022, event_status="reported",
)


def record(experiment, scenario, group_id, expected, actual, **details):
    return dict(
        experiment=experiment, scenario=scenario, group_id=group_id,
        expected=expected, actual=actual, passed=actual == expected,
        label_origin="synthetic_scenario", independently_expert_reviewed=False, **details,
    )


def alignment_probe(experiment, scenario, query, changes, expected, method="E1-5"):
    source = f"synthetic://P16/{experiment}/{scenario}"
    candidate = dict(ALIGN_CANDIDATE, candidate_id=scenario, source_locator=source) | changes
    result, = run_alignment_matcher(method, query, [candidate])
    return record(
        experiment, scenario, "SYNTH_ALIGN_EAST_600100", expected, result.status,
        method=method, source_locator=source, query=query, input_candidate=candidate,
        reason=result.reason, overlap_m=result.overlap_length_m,
        false_confirmation=result.status == "accepted" and expected != "accepted",
    )


def time_probes(root):
    """Expected results follow effective/available calendar dates and observed ordering."""
    q = dict(ALIGN_QUERY, knowledge_time_mode="strict_as_of", as_of_date="2023-06-01")
    verified = dict(available_time_status="verified_contemporary", available_from_year=2023)
    yield alignment_probe("T4", "unverified_availability", q, {}, "unknown")
    yield alignment_probe("T4", "available_before_cutoff", q, verified | {"available_date": "2023-05-01"}, "accepted")
    yield alignment_probe("T4", "available_after_cutoff_same_year", q, verified | {"available_date": "2023-12-01"}, "unknown")
    yield alignment_probe("T4", "available_after_cutoff_year", q, verified | {"available_from_year": 2024}, "unknown")
    yield alignment_probe("T4", "future_valid_year", q, verified | {"reported_year": 2024}, "rejected")
    yield alignment_probe("T4", "same_year_order_unknown", ALIGN_QUERY, {"reported_year": 2023}, "unknown")

    structures = [dict(
        structure_id="SYNTH_LATE_CONFLICT", source_record_id="SYNTH_SRC_LATE",
        source_locator="synthetic://P16/T4/late_conflict", surface_thickness_cm=6,
        parsed_surface_layers_sum_cm=8, available_time_status="verified_contemporary",
        available_from_year=2025, available_date="2025-01-01",
    )]
    for cutoff, expected in [("2023-12-31", "unknown"), ("2025-12-31", "conflict")]:
        r = evaluate_dk06_record_conflict(
            "SYNTH_LATE_CONFLICT", structures, "structure_thickness",
            mode="strict_as_of", as_of_year=int(cutoff[:4]), as_of_date=cutoff,
        )
        yield record(
            "T4", f"dk06_late_conflict_{cutoff}", "SYNTH_LATE_CONFLICT", expected, r["derivation_status"],
            method="DK06", input_records=structures, as_of_date=cutoff, output=r,
            false_confirmation=expected == "unknown" and r["derivation_status"] != "unknown",
        )

    processed = root / load_config(root=root).paths.processed_dir
    standards = {r["id"]: r for r in read_jsonl(processed / "standards.jsonl")}
    target = standards["STD_JTG_5110_2023"]
    clause = next(r for r in read_jsonl(processed / "clauses.jsonl") if r["standard_id"] == target["id"] and r["review_status"] == "approved")
    variants = [
        ("prior_to_publication", "2023-11-12", False, clause), ("published_not_effective", "2024-02-29", False, clause),
        ("effective_first_day", "2024-03-01", True, clause),
        ("after_simulated_expiration", "2026-12-01", False, dict(clause, valid_to="2026-11-30")),
    ]
    for scenario, cutoff, expected, c in variants:
        actual = clause_allowed_at_query_scope(c, standards, strict=True, cutoff=cutoff, standard=target["id"])
        r = record(
            "T4", scenario, target["id"], expected, actual,
            method="clause_scope_gate", as_of_date=cutoff, clause_id=c["id"], source_locator=c["page_or_location"],
            clause_valid_from=c["valid_from"], clause_valid_to=c.get("valid_to"),
            standard_published=target["publish_date"], false_confirmation=actual and not expected,
        )
        if scenario != "after_simulated_expiration":
            r["label_origin"] = "real_norm_source_date_boundary"
        yield r


def spatial_probes():
    cases = [
        ("positive_overlap", {}, "accepted"),
        ("touching_endpoint", {"start_stake_m": 600200.0, "end_stake_m": 600250.0}, "rejected"),
        ("disjoint", {"start_stake_m": 600201.0, "end_stake_m": 600250.0}, "rejected"),
        ("parallel_lane", {"lane_code": "B"}, "rejected"),
        ("opposite_direction", {"direction_code": "DOWN"}, "rejected"),
        ("same_route_code_other_management", {"route_id": "S14_XINYANG_WEST"}, "rejected"),
        ("unknown_source_lane", {"lane_code": None}, "candidate"),
    ]
    for method in ("E1-2", "E1-5"):
        for name, changes, expected in cases:
            yield alignment_probe("T3", name, ALIGN_QUERY, changes, expected, method)


def rule_probes(engine, root):
    references = {
        q["query_id"]: q for q in read_jsonl(root / "data/benchmark/benchmark.jsonl")
        if q["query_id"] in ("P8_0241", "P8_0249")
    }
    requirements = {
        "P8_0241": ("recycling_depth_mm", "original_asphalt_thickness_mm", "distress_within_recycling_depth", "structural_strength_adequate"),
        "P8_0249": ("layer_count", "structural_design_verified", "treatment_thickness_cm"),
    }
    for qid, keys in requirements.items():
        q = references[qid]
        for removed in (None, *keys):
            inputs = {k: v for k, v in q["inputs"].items() if k != removed}
            r = infer(q["treatment_id"], inputs, engine.rules, engine.fields, qualification=engine.settings["rule_qualification"])
            expected = "insufficient_information" if removed else q["answer"]
            yield record(
                "T2", removed or "complete_positive_control", qid, expected, r["status"],
                method="rule_engine", missing_expected=removed, missing_reported=r["missing_fields"],
                missing_detected=removed in r["missing_fields"] if removed else None,
                reference_source=q["evidence_locators"], inputs=inputs, output=r,
                false_confirmation=r["status"] == "applicable" and removed is not None,
            )
    yield alignment_probe("T2", "lane_evidence_removed", ALIGN_QUERY, {"lane_code": None}, "candidate")
    q = dict(ALIGN_QUERY, knowledge_time_mode="strict_as_of", as_of_date="2023-12-31")
    yield alignment_probe("T2", "available_time_evidence_removed", q, {}, "unknown")


def conflict_probes(engine, root):
    base = dict(
        route_id="S14_XINYANG_EAST", evaluation_year=2023, direction_code="UP",
        start_stake_m=600100, end_stake_m=600200, mqi=88.0,
        inspection_id="SYNTH_MQI_A", source_record_id="SYNTH_SRC_MQI_A",
        source_locator="synthetic://P16/T5/mqi/original",
    )
    second = dict(base, inspection_id="SYNTH_MQI_B", source_record_id="SYNTH_SRC_MQI_B",
                  source_locator="synthetic://P16/T5/mqi/injected")
    variants = [
        ("equal_repeat", second, "not_applicable"),
        ("different_scope", dict(second, direction_code="DOWN", mqi=81.0), "not_applicable"),
        ("contradictory_same_scope", dict(second, mqi=81.0), "conflict"),
    ]
    for scenario, injected, expected in variants:
        r = evaluate_dk06_record_conflict("SYNTH_MQI", [base, injected], "mqi_direction")
        yield record(
            "T5", scenario, "SYNTH_MQI", expected, r["derivation_status"],
            method="DK06", original=base, injected=injected, output=r,
            conflict_sources_retained=set(r["source_ids"]) == {base["source_record_id"], injected["source_record_id"]} if expected == "conflict" else None,
            false_confirmation=r["derivation_status"] == "conflict" and expected != "conflict",
        )
    q = next(q for q in read_jsonl(root / "data/benchmark/benchmark.jsonl") if q["query_id"] == "P8_0241")
    inputs = q["inputs"] | {"recycling_depth_mm": {"value": 4, "unit": "cm"}}
    r = infer(q["treatment_id"], inputs, engine.rules, engine.fields, qualification=engine.settings["rule_qualification"])
    yield record(
        "T5", "incompatible_unit", q["query_id"], "insufficient_information", r["status"],
        method="rule_engine", reference_source=q["evidence_locators"], inputs=inputs, output=r,
        false_confirmation=r["status"] == "applicable",
    )


def absent_evidence_probes(engine):
    query_cases = [
        ("out_of_catalogue_road", "G99999 上行 A车道 K123+456 的实测 RQI 呢？", {}, "engineering"),
        ("known_road_outside_stakes", "S14_XINYANG_EAST 上行 A车道 K9999+900 的实测 RQI 呢？", {}, "engineering"),
        ("ambiguous_management_segment", "S14 上行 A车道 K600+100 的实测 RQI 呢？", {}, "engineering"),
        ("out_of_catalogue_edition", "请查 JTG 9999-2099 养护适用范围的规范条款", {"standard": "JTG 9999-2099"}, "normative"),
        ("quarantined_wrong_edition", "请查 JTG 5210-2018 的评定规则", {"standard": "JTG 5210-2018"}, "normative"),
        ("missing_rule_prerequisites", "高速公路沥青路面能否直接使用就地热再生？", {"treatment_id": "TRT_HOT_IN_PLACE_RECYCLING"}, "rule"),
    ]
    for scenario, text, options, domain in query_cases:
        r = execute_adaptive_or_upgraded_fusion(engine, text=text, **options)
        goal = {
            "engineering": bool(r["road_context"]["segments"] or r["inspection_history"] or r["maintenance_history"]),
            "normative": bool(r["retrieved_clauses"]),
            "rule": bool(r["candidate_treatments"] or r["excluded_treatments"]),
        }[domain]
        yield record(
            "T6", scenario, f"SYNTH_T6_{domain}", "abstain", "unsupported_answer" if goal else "abstain",
            method="adaptive", query=text, options=options, domain=domain,
            clause_ids=[c["id"] for c in r["retrieved_clauses"]],
            candidate_treatments=r["candidate_treatments"], excluded_treatments=r["excluded_treatments"],
            missing_information=r["missing_information"], route_trace=r["route_trace"], false_confirmation=goal,
        )


def case_mask_probes(engine, root, config):
    seeds = config["seeds"]["robustness_seeds"]
    rates = config["credibility_p16"]["robustness"]["random_missing_rates"]
    p13 = load_script(root, "evaluate_case_retrieval.py")
    test_routes = set(config["split_policy"]["test_routes"])
    catalog = [c for c in engine.cases.values() if c[PRE_STATE].get("route_id") in test_routes]
    labels = defaultdict(dict)
    for label in read_jsonl(root / "results/research/case_retrieval/relevance_labels.jsonl"):
        labels[label["query_id"]][label["candidate_case_id"]] = label["proxy_grade"]

    variants = []
    for q in read_jsonl(root / "data/benchmark/research/case_queries.jsonl"):
        if q["split"] != "test" or not q["is_p16_frozen_subset"]:
            continue
        case = engine.cases[q["case_id"]]
        features = case[PRE_STATE]
        observed = [
            ks for ks in OPTIONAL_FIELDS[:-1]
            if features.get(ks[0]) not in (None, "", "unknown", "mixed", "not_applicable_or_unspecified")
        ]
        if features.get("pre_distress_items") or features.get("pre_distress_observation_status") == "inspected_no_distress":
            observed.append(OPTIONAL_FIELDS[-1])
        for seed in seeds:
            order = random.Random(f"{seed}:{q['query_id']}").sample(observed, k=len(observed))
            for rate in rates:
                removed = order[:int(len(order) * rate + 0.5)]
                masked = {k: v for k, v in features.items() if k not in {k for ks in removed for k in ks}}
                variants.append((q, case, masked, removed, len(observed), rate, seed))
    phrases = sorted({s for _, _, f, *_ in variants if (s := semantic_text(f)) and s not in engine.index.semantic})
    if phrases:
        print(f"T1 encoding {len(phrases)} distinct masked feature texts locally", flush=True)
        engine.index.semantic.update(zip(phrases, encode(phrases, engine.settings["embedding"]), strict=True))
    for q, case, features, removed, n_fields, rate, seed in variants:
        qc = case | {PRE_STATE: features}
        start = perf_counter()
        results, skipped, _ = run_case_ranker(
            "E3-5", qc, catalog, engine.settings, config["case_retrieval_p13"]["task_profiles"],
            engine.index.semantic, query_text=q["query_text"], level=q["case_level"], cutoff=q["as_of_date"],
            cross_road=q["cross_road"], limit=config["budgets"]["primary_k"],
        )
        elapsed_ms = (perf_counter() - start) * 1000
        metrics = p13._score_case_ranking(
            results, labels[q["query_id"]], engine.cases,
            config["case_retrieval_p13"]["relevance_positive_threshold"],
        )
        yield dict(
            experiment="T1", scenario="optional_query_fields_masked", method="E3-5",
            query_id=q["query_id"], group_id=q["group_id"], case_level=q["case_level"],
            label_origin="raw_workbook_proxy_rubric", independently_expert_reviewed=False,
            parent_case_id=q["case_id"], split=q["split"], rate=rate, seed=seed,
            observed_optional_feature_groups=n_fields, masked_feature_groups=removed,
            actual_rate=(len(removed) / n_fields if n_fields else 0),
            abstained=not results, ranked=[{"id": r["case_id"], "coverage": r["coverage"], "score": r["score"]} for r in results],
            skipped=skipped, duration_ms=elapsed_ms, **metrics,
        )


def summarize(out, probes, config):
    aggregates = []
    t1 = [r for r in probes if r["experiment"] == "T1"]
    for (case_level, rate), it in groupby(sorted(t1, key=lambda r: (r["case_level"], r["rate"])), key=lambda r: (r["case_level"], r["rate"])):
        records = list(it)
        for metric in ("ndcg_10", "group_recall_10", "mean_coverage_10", "abstained", "unjudged_fraction_10", "duration_ms"):
            by_query = defaultdict(list)
            for r in records:
                if r[metric] is not None:
                    by_query[(r["query_id"], r["group_id"])].append(r[metric])
            stats = group_bootstrap_ci(
                [(group, mean(values)) for (_, group), values in by_query.items()],
                repeats=config["bootstrap"]["repeats"], seed=config["seeds"]["primary"],
            )
            aggregates.append(dict(experiment="T1", method="E3-5", case_level=case_level, rate=rate, metric=metric,
                                   variants=len(records), parent_queries=len({r["query_id"] for r in records}), **stats))
    for (experiment, method), it in groupby(
        sorted((r for r in probes if r["experiment"] != "T1"), key=lambda r: (r["experiment"], r["method"])),
        key=lambda r: (r["experiment"], r["method"]),
    ):
        records = list(it)
        n_pass = sum(r["passed"] for r in records)
        aggregates.append(dict(experiment=experiment, method=method, metric="expected_outcome_rate", n=len(records),
                               passed=n_pass, mean=n_pass / len(records), false_confirmation=sum(r.get("false_confirmation", False) for r in records)))
        if experiment == "T2" and method == "rule_engine":
            required = [r for r in records if r["missing_expected"]]
            found = sum(r["missing_detected"] for r in required)
            aggregates.append(dict(experiment=experiment, method=method, metric="critical_missing_recall",
                                   n=len(required), passed=found, mean=found / len(required)))
        if experiment == "T5" and method == "DK06":
            tp = sum(r["expected"] == r["actual"] == "conflict" for r in records)
            fp = sum(r["actual"] == "conflict" and r["expected"] != "conflict" for r in records)
            fn = sum(r["expected"] == "conflict" and r["actual"] != "conflict" for r in records)
            retained = sum(r.get("conflict_sources_retained") is True for r in records)
            aggregates.append(dict(experiment=experiment, method=method, metric="conflict_f1",
                                   n=len(records), mean=2 * tp / (2 * tp + fp + fn), tp=tp, fp=fp, fn=fn,
                                   conflict_sources_retained=retained))
    write_csv(out / "robustness.csv", aggregates)
    if t1:
        import matplotlib.pyplot as plt

        configure_matplotlib_chinese()
        fig, ax = plt.subplots(figsize=(5.6, 3.3))
        for level, label, color in (
            ("unit_subcase", "百米子案例", BLUE), ("parent_corridor_case", "区间父案例", TEAL),
        ):
            subset = [r for r in aggregates if r.get("case_level") == level and r.get("metric") == "ndcg_10" and r["mean"] is not None]
            x, y = [r["rate"] * 100 for r in subset], [r["mean"] for r in subset]
            if subset:
                ax.plot(x, y, "o-", color=color, label=f"{label}（n={subset[0]['n']}）")
            if subset and all(r["ci_low"] is not None for r in subset):
                ax.fill_between(x, [r["ci_low"] for r in subset], [r["ci_high"] for r in subset], color=color, alpha=0.13)
        ax.set(xlabel="名义随机字段缺失率（%）", ylabel="池内代理相关性 nDCG@10", ylim=(0, 1),
               title="E3-5 案例检索的随机缺失敏感性")
        ax.set_xticks([r * 100 for r in config["credibility_p16"]["robustness"]["random_missing_rates"]])
        ax.legend(loc="lower left")
        ax.grid(axis="y", alpha=0.2)
        export_figure(fig, out, "robustness_t1_ndcg")
    return aggregates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temporal-first-pass", action="store_true", help="Save the initial T4 audit before repairs")
    args = parser.parse_args()
    root = find_project_root()
    out = root / "results/research/credibility_and_robustness"
    config = load_research_protocol(root)
    if args.temporal_first_pass:
        target = out / "robustness_t4_first_pass.json"
        if target.exists():
            raise FileExistsError(f"First-pass record is immutable: {target}")
        records = list(time_probes(root))
        write_json(target, dict(
            command="uv run --frozen python scripts/experiments/evaluate_robustness.py --temporal-first-pass",
            code_hashes={p: sha256_file(root / p) for p in TRACKED_CODE}, observations=records,
        ))
        print(f"T4 first pass: {sum(r['passed'] for r in records)}/{len(records)}", flush=True)
        return

    cfg = load_config(root=root)
    index = (root / cfg.paths.retrieval_index_dir).resolve()
    db = root / cfg.paths.duckdb_path
    protected = [
        db, index / "manifest.json", index / "case_semantics.npy",
        root / cfg.paths.processed_dir / "maintenance_cases.jsonl",
        root / cfg.paths.processed_dir / "clauses.jsonl", root / cfg.paths.processed_dir / "standards.jsonl",
    ]
    before = {str(p.relative_to(root)): sha256_file(p) for p in protected}
    independent = list(time_probes(root)) + list(spatial_probes())
    with TemporaryDirectory(prefix="p16_robustness_", dir=out) as temp:
        mirror = Path(temp) / "index"
        copytree(index, mirror, ignore=ignore_patterns(".lock"))
        index_variable = "PK_RETRIEVAL_INDEX_DIR"
        previous = os.environ.get(index_variable)
        os.environ[index_variable] = str(mirror)
        try:
            engine = Retrieval(root)
            try:
                independent.extend(rule_probes(engine, root))
                independent.extend(conflict_probes(engine, root))
                independent.extend(absent_evidence_probes(engine))
                independent.extend(case_mask_probes(engine, root, config))
            finally:
                engine.close()
        finally:
            if previous is None:
                os.environ.pop(index_variable, None)
            else:
                os.environ[index_variable] = previous
    unchanged = all(sha256_file(root / path) == digest for path, digest in before.items())
    write_jsonl(out / "robustness_observations.jsonl", independent)
    summarize(out, independent, config)
    write_json(out / "robustness_manifest.json", dict(
        command="uv run --frozen python scripts/experiments/evaluate_robustness.py",
        seeds=config["seeds"]["robustness_seeds"], rates=config["credibility_p16"]["robustness"]["random_missing_rates"],
        optional_mask_features=OPTIONAL_FIELDS, protected_input_sha256=before, protected_inputs_unchanged=unchanged,
        inputs_sha256={p: sha256_file(root / p) for p in (
            "configs/research/protocol.yaml", "configs/retrieval_weights.yaml", "configs/research/routing_rules.yaml",
            "data/benchmark/benchmark.jsonl", "data/benchmark/research/case_queries.jsonl",
            "results/research/case_retrieval/relevance_labels.jsonl", "uv.lock",
        )},
        code_hashes={p: sha256_file(root / p) for p in TRACKED_CODE},
        first_pass_file="robustness_t4_first_pass.json",
        t1_relevance="P13 frozen pooled workbook proxy labels held fixed before parameter masking; reused test queries",
        t1_timing="ranker only; masked embeddings batched before timer",
        experiment_scope="controlled perturbations; no claim of independent human evidence or real historical decisions",
    ))
    for experiment in ("T1", "T2", "T3", "T4", "T5", "T6"):
        rs = [r for r in independent if r["experiment"] == experiment]
        print(f"{experiment}: {len(rs)} observations" + (f", {sum(r['passed'] for r in rs)} expected outcomes" if experiment != "T1" else ""), flush=True)


if __name__ == "__main__":
    main()
