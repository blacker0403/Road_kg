"""Resolve paths recorded before the research directories were renamed."""

from pathlib import Path

RESEARCH_RESULTS = {
    "p10": "baseline_validation",
    "p11": "spatiotemporal_alignment",
    "p12": "graph_reasoning",
    "p13": "case_retrieval",
    "p14": "standard_retrieval",
    "p15": "knowledge_fusion",
    "p16": "credibility_and_robustness",
    "p17": "research_delivery",
    "takeover": "provenance",
}

_RELOCATED_FILES = {
    "scripts/00_audit_data.py": "scripts/build/audit_data.py",
    "scripts/01_clean_standardize.py": "scripts/build/standardize_data.py",
    "scripts/02_align_spatiotemporal.py": "scripts/build/align_spatiotemporal.py",
    "scripts/03_validate_ontology.py": "scripts/build/validate_ontology.py",
    "scripts/04_extract_knowledge.py": "scripts/build/extract_knowledge.py",
    "scripts/05_build_graph.py": "scripts/build/build_graph.py",
    "scripts/06_build_cases.py": "scripts/build/build_cases.py",
    "scripts/07_retrieve.py": "scripts/build/build_retrieval_index.py",
    "scripts/08_evaluate.py": "scripts/experiments/evaluate_knowledge_base.py",
    "scripts/09_retest.py": "scripts/experiments/retest_legacy_baseline.py",
    "scripts/09_start_service.py": "scripts/knowledge_service.py",
    "scripts/10_freeze_baseline.py": "scripts/experiments/freeze_baseline.py",
    "scripts/11_evaluate_alignment.py": "scripts/experiments/evaluate_alignment.py",
    "scripts/12_evaluate_reasoning.py": "scripts/experiments/evaluate_reasoning.py",
    "scripts/13_evaluate_case_retrieval.py": "scripts/experiments/evaluate_case_retrieval.py",
    "scripts/14_evaluate_standard_retrieval.py": "scripts/experiments/evaluate_standard_retrieval.py",
    "scripts/14_resume_audit.py": "scripts/experiments/audit_standard_retrieval.py",
    "scripts/14_summarize_resumed.py": "scripts/experiments/summarize_standard_retrieval.py",
    "scripts/15_evaluate_fusion.py": "scripts/experiments/evaluate_fusion.py",
    "scripts/16_audit_source_questions.py": "scripts/experiments/audit_source_questions.py",
    "scripts/16_robustness.py": "scripts/experiments/evaluate_robustness.py",
    "scripts/16_validate_compound.py": "scripts/experiments/validate_compound_reasoning.py",
    "scripts/16_validate_credibility.py": "scripts/experiments/validate_credibility.py",
    "scripts/17_plot_route_a_results.py": "scripts/experiments/plot_research_results.py",
    "scripts/17_render_framework.py": "scripts/experiments/render_research_framework.py",
    "scripts/17_summarize_route_a_results.py": "scripts/experiments/summarize_research_results.py",
    "scripts/17_verify_handover.py": "scripts/experiments/verify_handover.py",
    "scripts/17_verify_release.py": "scripts/experiments/verify_release.py",
    "scripts/calibrate_rrf.py": "scripts/experiments/calibrate_rrf.py",
    "src/pavement_knowledge/evaluation/route_a_common.py": "src/pavement_knowledge/evaluation/research_support.py",
    "src/pavement_knowledge/evaluation/resumed_route_a.py": "src/pavement_knowledge/evaluation/fusion_evaluation.py",
    "data/benchmark/route_a/p11_alignment_benchmark.jsonl": "data/benchmark/research/alignment_benchmark.jsonl",
    "data/benchmark/route_a/p12_reasoning_benchmark.jsonl": "data/benchmark/research/reasoning_benchmark.jsonl",
    "data/benchmark/route_a/p13_case_queries.jsonl": "data/benchmark/research/case_queries.jsonl",
    "data/benchmark/route_a/p14_normative_benchmark.jsonl": "data/benchmark/research/normative_benchmark.jsonl",
    "data/benchmark/route_a/p16_inherited_registry.jsonl": "data/benchmark/research/inherited_query_registry.jsonl",
    "data/benchmark/route_a/p16_raw_cell_supplement.jsonl": "data/benchmark/research/raw_cell_benchmark.jsonl",
    "data/benchmark/route_a/p8_exclusion_registry.json": "data/benchmark/research/historical_exclusion_registry.json",
}

def artifact_name(name: str) -> str:
    """Map a recorded relative path to the current workspace layout."""
    name = name.replace("\\", "/")
    if name in _RELOCATED_FILES:
        return _RELOCATED_FILES[name]
    if name.startswith("results/route_a/"):
        stage, separator, tail = name.removeprefix("results/route_a/").partition("/")
        return "results/research/" + RESEARCH_RESULTS.get(stage, stage) + separator + tail
    if name.startswith("configs/route_a/"):
        return name.replace("configs/route_a/", "configs/research/", 1)
    return name


def recorded_artifact(root: Path, name: str) -> Path:
    """Find a frozen artifact without changing its manifest key."""
    return root / artifact_name(name)
