"""Source-bound supplementary checks of conditional rule gating."""
from collections import Counter
from dataclasses import asdict
import operator
import os
from pathlib import Path
from shutil import copytree, ignore_patterns
from tempfile import TemporaryDirectory

from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.evaluation.research_support import sha256_file, write_csv, write_json, write_jsonl
from pavement_knowledge.ingestion.locator import fetch_excel_cell
from pavement_knowledge.retrieval.adaptive_fusion import execute_adaptive_or_upgraded_fusion
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.text import encode


ANCHORS = (
    ("XINBO_2025", "G0422_XINBO_DOWN_B_885800_885900", 2025,
     "data/raw/新博/新博路面评定结果汇总PQI-2025.xlsx#sheet=路面评定结果汇总!V1572"),
    ("YUNLUO_2023", "S51_YUNLUO_UP_A_36400_36500", 2023,
     "data/raw/云罗/云罗路面评定结果汇总PQI-2023.xlsx#sheet=路面评定结果汇总!V830"),
)
RULE_SOURCE = "data/standard/JTG 5142-2019 公路沥青路面养护技术规范.md"
RULE_REFERENCES = [f"{RULE_SOURCE}#L1129-L1133", f"{RULE_SOURCE}#L690-L696"]
TREATMENT = "TRT_MICRO_SURFACING"
OPS = {">=": operator.ge, ">": operator.gt, "=": operator.eq, "<": operator.lt, "<=": operator.le}
METHODS = ("legacy", "fixed", "adaptive")


def make_probes(root):
    source = (root / RULE_SOURCE).read_text("utf-8").splitlines()
    if not source[1128:1133] or not source[689:696]:
        raise ValueError("Normative source locations changed")
    for anchor_id, segment_id, year, locator in ANCHORS:
        cell = fetch_excel_cell(root, locator)
        rdi = float(cell.value)
        prefix = f"请查{year}年档案的路面RDI并给出来源。"
        suffix = "，能否按所给假设工况校核普通微表处的适用性？"
        complete = {
            "highway_grade": "expressway", "pavement_type": "asphalt",
            "maintenance_stage": "general_maintenance",
            "pci": {"value": 92.0, "unit": "index_0_100"},
            "rqi": {"value": 93.0, "unit": "index_0_100"},
            "untreated_severe_crack_or_pothole": False,
        }
        variants = [
            ("pass_with_margin", ">=", 95.0, 12.0, None),
            ("equality_then_exclude", "=", rdi, 35.0, None),
            ("inclusive_but_depth_missing", ">=", rdi, None, None),
            ("strict_greater_at_equality", ">", rdi, 12.0, None),
            ("less_than", "<", 95.0, 12.0, None),
            ("less_or_equal", "<=", 95.0, 35.0, None),
            ("site_condition_unverified", None, None, 12.0, "现场出现车辙"),
            ("word_comparator_unhandled", None, None, 12.0, f"{year}年RDI达到95分"),
            ("historical_availability_unknown", ">=", 95.0, 12.0, "strict"),
            ("supplied_index_without_cell_provenance", ">=", 95.0, 12.0, "manual"),
            ("chained_unverifiable_antecedent", None, None, 12.0, f"{year}年RDI>=95分，且现场出现车辙"),
        ]
        for name, op, value, depth, special in variants:
            inputs = dict(complete)
            if depth is not None:
                inputs["rut_depth_mm"] = {"value": depth, "unit": "mm"}
            if special == "manual":
                inputs["rdi"] = {"value": 99.9, "unit": "index_0_100"}
            strict = special == "strict"
            if op:
                expression = f"{year}年RDI{op}{value:.2f}分"
            else:
                expression = special
            # Clause 8.4.1: explicit hypothetical PCI/RQI both meet 85. Table 6.4.6:
            # no ordinary filling at >30 mm. A missing depth leaves exclusion unresolved.
            conditional_rule = (
                "insufficient_information" if depth is None else
                "not_applicable" if depth > 30 else "applicable"
            )
            if not op or strict or special == "manual":
                expected_antecedent = "unknown"
            else:
                expected_antecedent = "verified_true" if OPS[op](rdi, value) else "verified_false"
            expected_visible_rule = {
                "verified_true": conditional_rule, "verified_false": "not_executed",
                "unknown": "insufficient_information",
            }[expected_antecedent]
            yield dict(
                probe_id=f"{anchor_id}:{name}", group_id=anchor_id, scenario=name,
                label_origin="raw_archive_RDI_with_synthetic_condition_and_rule_inputs",
                source_cell=asdict(cell), source_sha256=sha256_file(root / cell.relative_path),
                expected_antecedent=expected_antecedent, expected_rule_status=expected_visible_rule,
                expected_conditional_rule_status=conditional_rule if expected_antecedent == "unknown" else None,
                rule_references=RULE_REFERENCES, rule_source_sha256=sha256_file(root / RULE_SOURCE),
                request=dict(
                    text=f"{prefix}如果{expression}{suffix}", segment_id=segment_id,
                    treatment_id=TREATMENT, inputs=inputs, standard="JTG 5142-2019", hops=1, limit=5,
                    as_of_date=f"{year}-12-31",
                    knowledge_time_mode="strict_as_of" if strict else "retrospective",
                ),
            )


def observe(engine, reference, method):
    request = reference["request"]
    if method == "legacy":
        context = engine.query(**request)
    else:
        context = execute_adaptive_or_upgraded_fusion(
            engine, **request, retrieval_strategy=method,
            deduplicate_and_quota_protect=method == "adaptive",
        )
    route = context.get("route_trace", {})
    antecedent = route.get("conditional_antecedent_status", "unreported")
    antecedent_id = route.get("conditional_antecedent_inspection_id")
    verified_raw_source = any(
        obs["inspection_id"] == antecedent_id
        and obs.get("rdi") == reference["source_cell"]["value"]
        and obs.get("source_locator", "").rsplit("!", 1)[0] == reference["source_cell"]["locator"].rsplit("!", 1)[0]
        for obs in context["inspection_history"]
    )
    rule = next((r for r in context["rule_trace"] if r["treatment_id"] == TREATMENT), {})
    actual_rule = rule.get("status", "not_executed")
    inner = rule.get("conditional_status")
    expected = reference["expected_antecedent"]
    expected_inner = reference["expected_conditional_rule_status"]
    unsupported_confirmation = expected == "unknown" and actual_rule in ("applicable", "not_applicable", "conflict")
    return dict(
        method=method, probe_id=reference["probe_id"], group_id=reference["group_id"],
        expected_antecedent=expected, actual_antecedent=antecedent,
        evidence_inspection_id=antecedent_id, antecedent_source_matches_raw=verified_raw_source,
        antecedent_match=antecedent == expected and (expected == "unknown" or verified_raw_source),
        expected_rule_status=reference["expected_rule_status"], actual_rule_status=actual_rule,
        branch_match=actual_rule == reference["expected_rule_status"],
        expected_conditional_rule_status=expected_inner, actual_conditional_rule_status=inner,
        conditional_status_match=(inner == expected_inner) if expected_inner is not None and method != "legacy" else None,
        unsupported_confirmation=unsupported_confirmation,
        false_antecedent_rule_executed=expected == "verified_false" and bool(rule),
        rule_clauses=rule.get("rules", []), missing_information=context["missing_information"],
        graph_status=context["graph"]["status"], route_trace=route,
    )


def main():
    root = find_project_root()
    output = root / "results/research/credibility_and_robustness"
    output.mkdir(parents=True, exist_ok=True)
    replay_names = ("compound_probes.jsonl", "compound_observations.jsonl", "compound_comparison.csv", "compound_manifest.json")
    if any((output / name).exists() for name in replay_names):
        archive = output / "previous_runs"
        previous = archive / f"compound_{len(list(archive.glob('compound_*'))) + 1:03d}"
        previous.mkdir(parents=True)
        for name in replay_names:
            if (output / name).exists():
                (output / name).rename(previous / name)
    probes = list(make_probes(root))
    write_jsonl(output / "compound_probes.jsonl", probes)
    code = {p: sha256_file(root / p) for p in (
        "scripts/experiments/validate_compound_reasoning.py", "src/pavement_knowledge/retrieval/adaptive_fusion.py",
        "src/pavement_knowledge/retrieval/fusion.py", "configs/research/routing_rules.yaml",
        "configs/retrieval_weights.yaml", "uv.lock",
    )}
    index = root / load_config(root=root).paths.retrieval_index_dir
    observations = []
    with TemporaryDirectory(prefix="compound_", dir=output) as temp:
        mirror = output / temp / "index"
        copytree(index, mirror, ignore=ignore_patterns(".lock"))
        old_index = os.environ.get("PK_RETRIEVAL_INDEX_DIR")
        os.environ["PK_RETRIEVAL_INDEX_DIR"] = str(mirror)
        try:
            engine = Retrieval(root)
            try:
                texts = sorted({p["request"]["text"] for p in probes})
                engine.index.cache.update(zip(texts, encode(texts, engine.settings["embedding"]), strict=True))
                for i, probe in enumerate(probes):
                    rotated = METHODS[i % len(METHODS):] + METHODS[:i % len(METHODS)]
                    observations.extend(observe(engine, probe, method) for method in rotated)
                    print(f"compound {i+1}/{len(probes)} {probe['probe_id']}", flush=True)
            finally:
                engine.close()
        finally:
            if old_index is None:
                os.environ.pop("PK_RETRIEVAL_INDEX_DIR", None)
            else:
                os.environ["PK_RETRIEVAL_INDEX_DIR"] = old_index
    write_jsonl(output / "compound_observations.jsonl", observations)
    stats = []
    for method in METHODS:
        for expected in ("verified_true", "verified_false", "unknown"):
            rows = [r for r in observations if r["method"] == method and r["expected_antecedent"] == expected]
            stats.append(dict(
                method=method, antecedent_stratum=expected, n=len(rows),
                antecedent_matches=sum(r["antecedent_match"] for r in rows) if method != "legacy" else None,
                branch_matches=sum(r["branch_match"] for r in rows),
                conditional_status_matches=sum(r["conditional_status_match"] is True for r in rows) if method != "legacy" and expected == "unknown" else None,
                unsupported_confirmations=sum(r["unsupported_confirmation"] for r in rows),
                false_antecedent_rule_executions=sum(r["false_antecedent_rule_executed"] for r in rows),
            ))
    write_csv(output / "compound_comparison.csv", stats)
    write_json(output / "compound_manifest.json", dict(
        command="uv run --frozen python scripts/experiments/validate_compound_reasoning.py", observations=len(observations), groups=len(ANCHORS),
        signed_denominators=dict(Counter(p["expected_antecedent"] for p in probes)),
        code_hashes=code, benchmark_sha256=sha256_file(output / "compound_probes.jsonl"),
        scope="supplementary controlled replay using two audited retrospective RDI cells and hypothetical rule inputs",
    ))
    for row in stats:
        print(row, flush=True)


if __name__ == "__main__":
    main()
