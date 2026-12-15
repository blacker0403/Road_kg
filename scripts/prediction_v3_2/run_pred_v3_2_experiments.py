"""Rebuild isolated Stage 1 evidence, lock, replay, simulate, test and publish checksums."""
import argparse
from dataclasses import asdict
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import mainline_lock, release_path, verify_archived_manifests
from pavement_knowledge.core.staging import parse_replay_args
from pavement_knowledge.prediction_v3_2 import CFG, CONFIG, DATA, DB, META, OP, OUT, PANEL, ROOT, TRAJECTORIES
from pavement_knowledge.prediction_v3_2.baselines import INPUTS
from pavement_knowledge.prediction_v3_2.cases import ANNUAL, FIVE, case_tables
from pavement_knowledge.prediction_v3_2.evidence import AUDIT, build_evidence
from pavement_knowledge.prediction_v3_2.intervention_model import CATALOGUE, build_registry, descriptive_support
from pavement_knowledge.prediction_v3_2.observation_model import GRID, quality_review
from pavement_knowledge.prediction_v3_2.synthetic import synthetic_validation
from pavement_knowledge.prediction_v3_2.validation import MAIN, operational, run_forward, score_locked, sensitivity

EXTRA = ROOT/"archive/legacy_data/benchmark/knowledge_v3_unexposed/manifest.json"
TESTS = ROOT/"tests/prediction_v3_2"
SOURCE = ROOT/"src/pavement_knowledge"


def protect():
    core = verify_archived_manifests(Path("."))
    extra = json.loads(EXTRA.read_text())
    entries = {**extra["inputs_sha256"], **extra["outputs_sha256"]}
    drift = []
    for name, digest in entries.items():
        path = release_path(ROOT, name)
        if sha256(path) != digest:
            drift.append(name)
    if not core["all_intact"] or drift:
        raise RuntimeError((core, drift))
    return dict(core=core, unexposed=dict(checked=len(entries), drift=drift, sha256=sha256(EXTRA)))


def hashes(paths, root=ROOT):
    return {str(p.relative_to(root)): sha256(p) for p in sorted(set(paths))}


def write(path, obj):
    def convert(x):
        if isinstance(x, np.ndarray):
            return x.tolist()
        if isinstance(x, np.generic):
            return x.item()
        raise TypeError(type(x))
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False, default=convert)+"\n")


def parquet(data, name, frame):
    path = data/(name+".parquet")
    if "knowledge_kind" not in frame:
        frame = frame.assign(**META)
    frame.to_parquet(path, index=False, compression="zstd")
    return path


def write_manifest(stage, before, seals, code_sha, files):
    # Stage 1 does not rerun the integration study. Preserve its registered source
    # digests without claiming that its acceptance files were produced here.
    published = OUT / "manifest.json"
    expected = mainline_lock(ROOT)["artifacts"][str(published.relative_to(ROOT))]
    if sha256(published) != expected:
        raise RuntimeError("Diagnostic release manifest changed")
    stage2 = json.loads(published.read_text())["stage2_code_sha256"]
    write(stage / OUT.relative_to(ROOT) / "manifest.json", dict(**META, stage=1, seed=CFG["seed"], external_calls=0, protected=before,
          inputs_sha256=seals, code_sha256=code_sha, stage2_code_sha256=stage2,
          outputs_sha256=hashes(files, stage), drift=[],
          environment={k: version(k) for k in ("pandas", "numpy", "scipy", "scikit-learn", "duckdb",
                                                "pyarrow", "catboost", "matplotlib", "pytest", "openpyxl")}))


def main():
    stage = parse_replay_args(argparse.ArgumentParser(description=__doc__)).out
    data, out = stage / DATA.relative_to(ROOT), stage / OUT.relative_to(ROOT)
    if Path.cwd() != ROOT or os.environ.get("MPLCONFIGDIR") != "/private/tmp/roadkg-mpl":
        raise ValueError("Run at repository root with the Stage 1 MPLCONFIGDIR")
    before = protect()
    data.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    print("Reading measurement quality and rebuilding evidence", flush=True)
    tables = quality_review()
    pairs, links, summaries = build_evidence()
    tables.update(summaries)
    inputs = [*INPUTS, OP, ANNUAL, FIVE, DB, PANEL, TRAJECTORIES, CATALOGUE, *AUDIT.glob("*.parquet"),
              *[ROOT/k for k in tables["patch_headers"].source_path], *(ROOT/"data/standard").rglob("*.md"),
              ROOT/"uv.lock", ROOT/"environments/agent/uv.lock", ROOT/"archive/legacy_docs/prediction_v3_2_codex_prompt.md",
              ROOT/"archive/legacy_docs/antigravity_pci_forecast_prompt.md", AUDIT/"核查报告.md",
              ROOT/"archive/legacy_src/pavement_knowledge/prediction/models/markov_chain.py",
              ROOT/"archive/legacy_src/pavement_knowledge/audits/manifest_guard.py"]
    for folder in ("prediction_v2", "prediction_v3"):
        inputs.extend((ROOT/"archive/legacy_src/pavement_knowledge"/folder).glob("*.py"))
    for folder in ("prediction_v3_1", "core"):
        inputs.extend(f for f in (SOURCE/folder).glob("*.py") if f.name != "manifests.py")
    code = [Path(__file__).resolve(), CONFIG, *(SOURCE/"prediction_v3_2").glob("*.py"), *TESTS.glob("*.py")]
    seals = hashes(inputs)
    code_sha = hashes(code)
    registry = build_registry(pairs, links)
    # The original panel remains the source of auxiliary modeling columns.
    evidence_fields = ["panel_row_id", "segment_id", "route_id", "direction_code", "lane_code",
                       "start_stake_m", "end_stake_m", "as_of_year", "after_eval_year", "input_mode",
                       "source_record_id", "target_source_record_id", "pci_standard_t", "target_pci_standard_t1",
                       "target_delta_pci_standard", "sri_t", "target_sri_t1", "spatial_block_id"]
    columns = [*evidence_fields, *pairs.columns[pairs.columns.get_loc("pci_inspection_id_t"):]]
    files = [parquet(data, "annual_evidence", pairs[columns]), parquet(data, "treatment_registry", registry)]
    forecasts, tables_forward, ledger, fitted, parameters = run_forward(pairs, registry)
    tables.update(tables_forward)
    files.extend([parquet(data, "censoring_by_cutoff", ledger), parquet(data, "forward_predictions", forecasts)])
    m, obs, tr = fitted
    model_path = data/"model.json"
    write(model_path, dict(**META, decay=asdict(m), observation=asdict(obs), intervention=tr, config=CFG,
                           fitted_variants=parameters, latest_training_label=CFG["cutoff"], primary=MAIN))
    files.append(model_path)
    frozen_files = files[-3:]
    locked = hashes(frozen_files, stage) | hashes([CONFIG])
    lock = out/"selection_lock.json"
    write(lock, dict(**META, primary=MAIN, config=CFG, code_sha256=code_sha,
                     frozen_sha256=locked, latest_label=CFG["cutoff"],
                     test_status="exploratory_post_unsealing", tuning_on_2025=False))
    files.append(lock)
    print("Locked. Joining measured outcomes and scoring", flush=True)
    tables.update(score_locked(forecasts, pairs))
    del forecasts
    tables["treatment_descriptive_2025"] = descriptive_support(registry)
    tables["synthetic_recovery"] = synthetic_validation()
    base, mass, network, checks = operational(pairs, fitted)
    tables.update(checks)
    files.extend([parquet(data, "operational_2025", network), parquet(data, "origin_posterior",
                 base.assign(grid_mass=list(mass), grid_step=GRID[1]-GRID[0]))])
    print("Propagating locked sensitivity variants", flush=True)
    bounds, sensitivity_tables = sensitivity(pairs, parameters, network)
    files.append(parquet(data, "assumption_envelope", bounds))
    tables.update(sensitivity_tables)
    examples, receipts = case_tables(pairs, base, mass, network, fitted)
    examples["guangyun_comparison"] = examples["guangyun_comparison"].merge(
        bounds[["segment_id", "target_year", "x_mean_min", "x_mean_max", "y_mean_min", "y_mean_max"]],
        on=["segment_id", "target_year"], validate="1:1")
    tables.update(examples)
    write(out/"treatment_receipts.json", dict(**META, requests=receipts))
    files.append(out/"treatment_receipts.json")
    for name, table in tables.items():
        path = out/(name+".csv")
        table.assign(**META).to_csv(path, index=False, float_format="%.12g")
        files.append(path)
    print("Rendering figures and checking regressions", flush=True)
    from pavement_knowledge.prediction_v3_2.reporting import render
    args = [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider",
            "--basetemp=/private/tmp/roadkg-slim", "--tb=short", "-W", "error::FutureWarning", "tests/prediction_v3_2"]
    tests = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           env={**os.environ, "ROADKG_V32_TEST_DATA": str(data)})
    print(tests.stdout, flush=True)
    tests.check_returncode()
    (out/"pytest.txt").write_text(tests.stdout)
    files.append(out/"pytest.txt")
    files.extend(render(tables, base, network, registry, fitted, tests.stdout.strip().splitlines()[-1], before, out))
    if (before != protect() or hashes(inputs) != seals or code_sha != hashes(code) or
            (hashes(frozen_files, stage) | hashes([CONFIG])) != locked):
        raise RuntimeError("Protected baseline, model lock, inputs or source changed during build")
    write_manifest(stage, before, seals, code_sha, files)
    print(f"Complete: {len(files)} artifacts, {len(network):,} forecasts, zero drift.", flush=True)


if __name__ == "__main__":
    main()
