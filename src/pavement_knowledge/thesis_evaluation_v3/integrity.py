"""Transitive release checks. Hash opaque keys as files, never deserialize their contents."""
from importlib.metadata import version
import json
from pathlib import Path
import platform
import shutil

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import ARCHIVED_SEALS, mainline_lock, published_path, relocated, verify_mainline
from pavement_knowledge.decision_v3 import load_config
from pavement_knowledge.prediction_v3_1.integrity import hashes, write_json
from pavement_knowledge.research_v3_ui.audit import seals
from . import A, B, BLIND_CONFIG, C, CONFIG, D, D2, K4, OUT, P3, ROOT, protocol
from .blind_pack import verify_blank

UNEXPOSED = "data/benchmark/knowledge_v3_unexposed/manifest.json"
NAME = "thesis_evaluation_v3"
# These directory inventories were sealed in full by the original experiment.
RELEASE_DIRS = (A, B, C, D, K4, P3, D2, ROOT/"data/raw", ROOT/"data/standard",
                ROOT/"archive/legacy_data/prediction_v3", ROOT/"data/prediction_v3_1",
                ROOT/"archive/legacy_src/pavement_knowledge/knowledge_v4",
                ROOT/"archive/legacy_src/pavement_knowledge/prediction_v3")
EXECUTE = ("PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 "
           "OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 "
           "MPLCONFIGDIR=/private/tmp/roadkg-mpl .venv/bin/python -B "
           "scripts/thesis_evaluation_v3/run_thesis_evaluation_v3.py --verify-replay")


def files(folder):
    return [p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store"]


def _check(base, entries):
    drift = []
    for k, value in entries.items():
        path = published_path(ROOT, k) if base == ROOT else base/k
        if not path.is_file() or sha256(path) != value:
            drift.append(k)
    if drift:
        raise RuntimeError(f"Seal drift in {base.name}: {drift}")
    return len(entries)


def protected():
    manifest = D/"manifest.json"
    if sha256(manifest) != protocol()["phase_d_manifest_sha256"]:
        raise RuntimeError("Phase D trust anchor changed")
    doc = json.loads(manifest.read_text())
    chain = seals(doc["protected"]["before_sha256"], published=True)
    if doc["drift"] or doc["protected"]["drift"] or chain != doc["protected"]:
        raise RuntimeError("Upstream release evidence differs from Phase D")
    count = _check(ROOT, doc["code_sha256"])+_check(D, doc["outputs_sha256"])
    chain[D.name] = dict(checked=count, sha256=sha256(manifest), drift=[])
    return chain


def snapshot():
    cfg = load_config()
    sources = [relocated(ROOT, p) for p in (*ARCHIVED_SEALS, UNEXPOSED, "uv.lock", "pyproject.toml",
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
    for module in ("core", "knowledge_v4_1", "prediction_v3_1",
                   "decision_v3", "research_v3_ui"):
        sources.extend(files(ROOT/"src/pavement_knowledge"/module))
    for base in (*RELEASE_DIRS, ROOT/"data/operational_inputs", ROOT/"configs/decision_v3",
                 ROOT/"configs/knowledge_v4_1", ROOT/"configs/prediction_v3_1", ROOT/"configs/research_v3_ui"):
        sources.extend(files(base))
    # The lock pins this release. Including the lock's trust anchor would create a digest cycle.
    sources.remove(ROOT/"src/pavement_knowledge/core/manifests.py")
    code = [CONFIG, BLIND_CONFIG, *files(Path(__file__).parent), *files(ROOT/"scripts"/NAME), *files(ROOT/"tests"/NAME)]
    return dict(protected=protected(), blind_pack=frozen_pack(), inputs_sha256=hashes(sources), code_sha256=hashes(code))


def frozen_pack():
    """The coordinator's pack is a read-only baseline. Hash the opaque key without opening it as JSON."""
    manifest = ROOT/"archive/pre_remediation_20261215/thesis_evaluation_v3/manifest.json"
    config = protocol()
    if sha256(manifest) != config["frozen_expert_manifest_sha256"]:
        raise RuntimeError("Frozen expert baseline manifest drift")
    baseline = json.loads(manifest.read_text())
    expected = {k: v for k, v in baseline["outputs_sha256"].items() if k.startswith("blind_pack/")}
    if not expected or hashes(files(OUT/"blind_pack"), OUT) != expected:
        raise RuntimeError("Frozen expert pack drift")
    checks = verify_blank(OUT/"blind_pack", config["blind"])
    if checks != baseline["blind_pack"]["checks"]:
        raise RuntimeError("Expert workbook identity changed")
    return dict(status="awaiting_two_independent_engineers", human_ratings=0, checks=checks,
                baseline="pre_remediation_20261215", files_sha256=expected)


def inventory(folder):
    return hashes((p for p in files(folder) if p != folder/"manifest.json"
                   and not p.is_relative_to(folder/"blind_pack")), folder)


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
    doc = dict(phase="E", version=NAME, command=EXECUTE, drift=[], external_calls=0, llm_calls=0,
        dialogue_evaluation=False, seed=protocol()["statistics"]["seed"],
        environment=dict(python=platform.python_version(), **{k: version(k) for k in packages}),
        byte_reproducibility=dict(independent_builds=2, identical=True, verified=True, artifacts=len(outputs)),
        outputs_sha256=outputs, statistical_rows=len(tests), **state)
    write_json(folder/"manifest.json", doc)


def verify(folder=OUT):
    manifest = folder/"manifest.json"
    expected = mainline_lock(ROOT)["artifacts"][str((OUT/"manifest.json").relative_to(ROOT))]
    if sha256(manifest) != expected:
        raise RuntimeError(f"Phase E manifest digest differs from the registered release: {manifest}")
    doc = json.loads(manifest.read_text())
    current = verify_mainline(ROOT)
    chain = protected()
    for key in ("inputs_sha256", "code_sha256"):
        _check(ROOT, doc[key])
    registered = {relocated(ROOT, name) for name in doc["inputs_sha256"]}
    unlisted = {p for base in RELEASE_DIRS for p in files(base)} - registered
    if unlisted:
        raise RuntimeError(f"Unregistered Phase E inputs: {sorted(unlisted)}")
    if (doc["phase"] != "E" or doc["drift"] or doc["outputs_sha256"] != inventory(folder)
            or doc["external_calls"] or doc["llm_calls"] or doc["dialogue_evaluation"]
            or doc["blind_pack"]["human_ratings"] or not doc["byte_reproducibility"]["verified"]
            or chain != doc["protected"]
            or doc["blind_pack"] != frozen_pack()):
        raise RuntimeError("Phase E manifest, source inventory or blank pack drift")
    sizes = {k: len(doc[k]) for k in ("inputs_sha256", "code_sha256", "outputs_sha256")}
    return dict(phase="E", mainline=current, checked=sum(sizes.values()), sizes=sizes, drift=[], sha256=expected,
                upstream={k: chain[k]["checked"] for k in (A.name, B.name, C.name, D.name)},
                f0={k: v["checked"] for k, v in chain["core"].items()},
                unexposed=chain["additional"][UNEXPOSED]["checked"])


def publish(folder, stage=None):
    """Stage a new release independently, or compare the replay with the registered release."""
    pack = folder/"blind_pack"
    if pack.exists() or pack.is_symlink():
        raise ValueError("A Phase E build must not contain a blind pack")
    doc = json.loads((folder/"manifest.json").read_text())
    if doc["blind_pack"] != frozen_pack() or doc["outputs_sha256"] != inventory(folder):
        raise RuntimeError("Staged release drift")
    if stage is not None:
        target = stage/OUT.relative_to(ROOT)
        shutil.copytree(folder, target)
        if inventory(target) != doc["outputs_sha256"] or sha256(target/"manifest.json") != sha256(folder/"manifest.json"):
            raise RuntimeError("Staged copy differs from replay")
        return dict(phase="E", sha256=sha256(target/"manifest.json"), drift=[],
                    byte_reproducibility=doc["byte_reproducibility"], blind_pack=doc["blind_pack"]["baseline"])
    if inventory(OUT) != inventory(folder) or sha256(OUT/"manifest.json") != sha256(folder/"manifest.json"):
        raise FileExistsError("Existing Phase E release differs. Use --out for independent staging.")
    return verify()
