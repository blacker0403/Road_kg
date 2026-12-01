"""Check inherited evidence and distinguish measured code from the released guard."""
from collections import Counter
import json
import re
import runpy

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.resumed_route_a import inventory, request_for
from pavement_knowledge.evaluation.route_a_common import read_jsonl, sha256_file, write_json
from pavement_knowledge.retrieval.adaptive_fusion import _antecedent


def read(path):
    return json.loads(path.read_text("utf-8"))


def verify():
    root = find_project_root()
    base = root / "results/route_a"
    history = base / "takeover"
    old_module = history / "experiment_code/adaptive_fusion.py"
    old_antecedent = runpy.run_path(str(old_module))["_antecedent"]
    archive = read(history / "inherited_artifact_hashes.json")
    inherited_changes = [path for path, digest in archive.items() if sha256_file(root / path) != digest]
    assert not inherited_changes, inherited_changes

    measured = {}
    for stage in ("p15", "p16"):
        stage_manifest = read(base / stage / "final_manifest.json")
        actual = {name: sha256_file(root / name) for name in stage_manifest["files"]}
        differences = {name: dict(run_sha256=previous, release_sha256=actual[name])
                       for name, previous in stage_manifest["files"].items() if actual[name] != previous}
        module = "src/pavement_knowledge/retrieval/adaptive_fusion.py"
        assert sha256_file(old_module) == stage_manifest["files"][module]
        differences[module]["run_copy"] = old_module.relative_to(root).as_posix()
        measured[stage] = dict(entries=len(actual), live_matches=len(actual)-len(differences),
                               post_run_differences=differences)
        out = read(base / stage / "run_status.json")
        observed = read_jsonl(base / stage / "routing_observations.jsonl")
        assert len(observed) == out["observations"] and all(not r.get("error") for r in observed)
        assert len({r["query_id"] for r in observed}) == out["questions"]

    # The added guard and alternative phrase recognition should not alter this
    # particular frozen request set. Source aggregation is an output-only change.
    candidate_queries = [request_for(q)["text"] for q in inventory(root) if q["task_category"] != "derived_knowledge"]
    differences = []
    for text in candidate_queries:
        years = sorted({int(y) for y in re.findall(r"\b(20\d{2})\s*年", text)})
        for value in (0, 50, 100, None):
            evidence = {} if value is None else {i:"CHECK" for i in ("pci","rqi","rdi","sri")}
            inputs = {i:{"value":value} for i in evidence}
            if _antecedent(text, years, inputs, evidence) != old_antecedent(text, years, inputs, evidence):
                differences.append(text)
    assert not differences, differences

    latest_compound = read(base / "p16/compound_manifest.json")
    assert all(sha256_file(root / p) == h for p, h in latest_compound["code_hashes"].items())
    compound = read_jsonl(base / "p16/compound_observations.jsonl")
    for method in ("fixed", "adaptive"):
        assert all(r["antecedent_match"] and r["branch_match"] for r in compound if r["method"] == method)
    api = read(base / "p17/api_compatibility.json")
    assert len(api["operations"]) == 14 and all(r["http"] == 200 for r in api["operations"])
    assert read(base / "p16/raw_scope_name_check.json")["matched"] == 140
    facts = read_jsonl(base / "p16/raw_cell_observations.jsonl")
    assert len(facts) == 70 and all(r["correct"] for r in facts)
    assert len(read_jsonl(base / "p16/robustness_observations.jsonl")) == 497
    p14 = read(base / "p14/resumed/audit.json")
    assert p14["approved"] == p14["budget_violations"] == p14["scope_violations"] == 0
    log = history / "final_pytest.log"
    pytest = re.search(r"(\d+) passed.*? in ", log.read_text("utf-8"))
    assert pytest and int(pytest.group(1)) >= 93
    source_pdf = base / "p14/resumed/official_source/JTG_5210-2018_MOT.pdf"
    for required in ("research_summary.md", "claim_evidence_matrix.csv", "final_handover.md", "limitations.md",
                     "reproducibility.md", "paper_figure_table_checklist.md", "thesis_chapter_support.md", "engineering_examples.md"):
        assert (base / "p17" / required).stat().st_size > 0
    release = [p for folder in ("src", "configs", "ontology", "scripts", "tests", "app") for p in (root / folder).rglob("*")
               if p.is_file() and "__pycache__" not in p.parts]
    release += [root / name for name in ("uv.lock", "pyproject.toml", "AGENTS.md")]
    release_manifest = dict(commit=None, version_method="SHA-256 snapshotted files; no Git metadata present",
        files={p.relative_to(root).as_posix():sha256_file(p) for p in sorted(release)},
        inherited_verified=len(archive), p15_p16_measured_inputs=measured,
        frozen_requests_checked_for_post_run_guard=len(candidate_queries), changed_antecedent_checks=len(differences),
        additional_note="The public service guard is outside the engine-level E5 comparison. Merged source output adds provenance without affecting ranking.",
        current_compound_counts_by_method=dict(Counter(r["method"] for r in compound)), pytest_passed=int(pytest.group(1)),
        original_standard_pdf_sha256=sha256_file(source_pdf), research_gate="BLOCKED_FRESH_COMPLEX_BENCHMARK")
    write_json(base / "p17/release_manifest.json", release_manifest)
    print(f"Verified {len(archive)} inherited files, {len(candidate_queries)} frozen fusion requests, and {pytest.group(1)} latest passing tests.")


if __name__ == "__main__":
    verify()
