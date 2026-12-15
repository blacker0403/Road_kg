"""Transitive release checks. Hash opaque keys as files, never deserialize their contents."""
from importlib.metadata import version
import json
from pathlib import Path
import platform
import shutil
import subprocess

from pavement_knowledge.audits.manifest_guard import PROTECTED, sha256
from pavement_knowledge.decision_v3 import load_config
from pavement_knowledge.prediction_v3_1.integrity import hashes, write_json
from pavement_knowledge.research_v3_ui.audit import seals
from . import A, B, C, CONFIG, D, D2, K4, OUT, P3, ROOT, protocol
from .blind_pack import RUNTIME, sheet_tools, verify_blank

UNEXPOSED = "data/benchmark/knowledge_v3_unexposed/manifest.json"
NAME = "thesis_evaluation_v3"
EXECUTE = ("PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 "
           "OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 "
           "environments/agent/.venv/bin/python -W error::FutureWarning "
           "scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-replay")


def files(folder):
    return [p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store"]


def _check(base, entries):
    drift = [k for k, value in entries.items() if not (base/k).is_file() or sha256(base/k) != value]
    if drift:
        raise RuntimeError(f"Seal drift in {base.name}: {drift}")
    return len(entries)


def protected():
    manifest = D/"manifest.json"
    if sha256(manifest) != protocol()["phase_d_manifest_sha256"]:
        raise RuntimeError("Phase D trust anchor changed")
    doc = json.loads(manifest.read_text())
    chain = seals(doc["protected"]["before_sha256"])
    if doc["drift"] or doc["protected"]["drift"] or chain != doc["protected"]:
        raise RuntimeError("Upstream release evidence differs from Phase D")
    count = _check(ROOT, doc["code_sha256"])+_check(D, doc["outputs_sha256"])
    chain[D.name] = dict(checked=count, sha256=sha256(manifest), drift=[])
    return chain


def snapshot():
    cfg = load_config()
    sources = [ROOT/p for p in (*PROTECTED, UNEXPOSED, "uv.lock", "environments/agent/uv.lock",
               "databases/pavement_knowledge.duckdb", "data/processed/routes.parquet",
               "data/prediction_v2/asphalt_panel_v2.parquet", "data/benchmark/knowledge_v4_unexposed/questions_v4.jsonl",
               "data/benchmark/four_modules_v2/answerer/formal.jsonl",
               "results/research/knowledge_v3/pure_increment_vs_budget_ablation.csv",
               "results/research/knowledge_v3/active_rules_v3.json",
               "src/pavement_knowledge/knowledge_v3/rule_registry_v3.py",
               "src/pavement_knowledge/agent/preventive.py", "src/pavement_knowledge/agent/economics.py",
               "src/pavement_knowledge/reasoning/rule_engine.py", "src/pavement_knowledge/audits/manifest_guard.py",
               "src/pavement_knowledge/prediction_v2/models_v2.py",
               "scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py", "configs/knowledge_v4/rule_layers.yaml",
               "ontology/rules/verified_standard_rules_v4_1.yaml", "ontology/rules/verified_standard_rules_v4.yaml")]
    sources += [ROOT/cfg["local"]["h1"]/"units.jsonl", ROOT/cfg["local"]["h2"]/"manifest.json",
                ROOT/cfg["local"]["h3"]/"options.csv", ROOT/cfg["local"]["observations"]]
    for module in ("knowledge_v4", "knowledge_v4_1", "prediction_v3", "prediction_v3_1",
                   "decision_v3", "research_v3_ui"):
        sources.extend(files(ROOT/"src/pavement_knowledge"/module))
    for base in (A, B, C, D, K4, P3, D2, ROOT/"data/raw", ROOT/"data/standard", ROOT/"data/prediction_v3",
                 ROOT/"data/prediction_v3_1", ROOT/"configs/decision_v3", ROOT/"configs/knowledge_v4_1",
                 ROOT/"configs/prediction_v3_1", ROOT/"configs/research_v3_ui"):
        sources.extend(files(base))
    code = [CONFIG, *files(Path(__file__).parent), *files(ROOT/"scripts"/NAME), *files(ROOT/"tests"/NAME)]
    return dict(protected=protected(), inputs_sha256=hashes(sources), code_sha256=hashes(code))


def inventory(folder):
    return hashes((p for p in files(folder) if p != folder/"manifest.json"), folder)


def seal(folder, state, replay):
    outputs = inventory(folder)
    if outputs != replay:
        differences = sorted(k for k in outputs.keys() | replay.keys() if outputs.get(k) != replay.get(k))
        raise RuntimeError(f"Non-reproducible artifacts: {differences}")
    tests = json.loads((folder/"statistical_tests.json").read_text())["tests"]
    paths = {s for row in tests for s in row["source_artifact"].split(" | ")}
    signed = set(state["inputs_sha256"]) | set(state["code_sha256"])
    if paths-signed:
        raise RuntimeError(f"Unsealed statistical inputs: {sorted(paths-signed)}")
    packages = ["numpy", "pandas", "scipy", "scikit-learn", "catboost", "matplotlib", "pyarrow", "openpyxl", "lxml",
                "fastapi", "httpx", "pillow", "PyYAML"]
    builder = json.loads((RUNTIME/"node_modules/@oai/artifact-tool/package.json").read_text())
    runtime = dict(node=subprocess.check_output([RUNTIME/"bin/node", "--version"], text=True).strip(),
                   artifact_tool=builder["version"], spreadsheet_tools=sheet_tools().parents[2].name)
    doc = dict(phase="E", version=NAME, command=EXECUTE, drift=[], external_calls=0, llm_calls=0,
        dialogue_evaluation=False, seed=protocol()["statistics"]["seed"],
        environment=dict(python=platform.python_version(), **runtime, **{k: version(k) for k in packages}),
        byte_reproducibility=dict(independent_builds=2, identical=True, verified=True, artifacts=len(outputs)),
        blind_pack=dict(status="awaiting_two_independent_engineers", human_ratings=0,
                        checks=verify_blank(folder/"blind_pack", protocol()["blind"])),
        outputs_sha256=outputs, statistical_rows=len(tests), **state)
    write_json(folder/"manifest.json", doc)


def verify(folder=OUT):
    doc = json.loads((folder/"manifest.json").read_text())
    state = snapshot()
    if (doc["phase"] != "E" or doc["drift"] or doc["outputs_sha256"] != inventory(folder)
            or doc["external_calls"] or doc["llm_calls"] or doc["dialogue_evaluation"]
            or doc["blind_pack"]["human_ratings"] or not doc["byte_reproducibility"]["verified"]
            or any(doc[k] != v for k, v in state.items())
            or doc["blind_pack"]["checks"] != verify_blank(folder/"blind_pack", protocol()["blind"])):
        raise RuntimeError("Phase E manifest, source inventory or blank pack drift")
    sizes = {k: len(doc[k]) for k in ("inputs_sha256", "code_sha256", "outputs_sha256")}
    return dict(phase="E", checked=sum(sizes.values()), sizes=sizes, drift=[], sha256=sha256(folder/"manifest.json"),
                upstream={k: state["protected"][k]["checked"] for k in (A.name, B.name, C.name, D.name)},
                f0={k: v["checked"] for k, v in state["protected"]["core"].items()},
                unexposed=state["protected"]["additional"][UNEXPOSED]["checked"])


def publish(folder):
    """A repeated build cannot replace a master template, a key or a returned rating."""
    if OUT.exists():
        before = inventory(OUT)
        if before != inventory(folder):
            raise FileExistsError("A different Phase E release already exists. Nothing was overwritten.")
        if sha256(OUT/"manifest.json") != sha256(folder/"manifest.json"):
            raise FileExistsError("Existing Phase E manifest differs. Nothing was overwritten.")
    else:
        shutil.copytree(folder, OUT)
    return verify()
