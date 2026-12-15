"""Immutable inputs and deterministic, version-local Phase B research artifacts."""
import json
from importlib.metadata import version
from pathlib import Path

import numpy as np

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import published_path, release_path, relocated, verify_archived_manifests
from . import CFG, CONFIG, META, ROOT

RELEASES = ["data/benchmark/knowledge_v3_unexposed/manifest.json", "data/prediction_v2/panel_manifest_v2.json",
            *[f"results/research/{d}/manifest.json" for d in (
                "knowledge_v3", "knowledge_v4_1", "prediction_v2", "prediction_v3", "markov_5yr_v2",
                "decision_v2", "agent_v3")]]


def hashes(paths, root=ROOT):
    return {str(f.relative_to(root)): sha256(f) for f in sorted(set(paths))}


def code_hashes():
    return hashes([CONFIG, CONFIG.with_name("forecast_primitives.yaml"),
                   ROOT/"src/pavement_knowledge/prediction_v3_2/evidence.py",
                   ROOT/"src/pavement_knowledge/prediction_v3_2/__init__.py",
                   ROOT/"configs/prediction_v3_2/stage1.yaml",
                   *(p for p in (ROOT/"src/pavement_knowledge/core").glob("*.py") if p.name != "manifests.py"),
                   ROOT/"scripts/prediction_v3_1/run_pred_v3_1_experiments.py",
                   *sorted((ROOT/"src/pavement_knowledge/prediction_v3_1").glob("*.py"))])


def protect():
    core = verify_archived_manifests(ROOT)
    if not core["all_intact"]:
        raise RuntimeError(core)
    releases, frontend = {}, {}
    for path in RELEASES:
        file = relocated(ROOT, path)
        doc = json.loads(file.read_text())
        maps = [doc[k] for k in ("inputs_sha256", "code_sha256", "outputs_sha256", "sha256") if k in doc]
        entries = {k: v for part in maps or [doc] for k, v in part.items()}
        for k, v in entries.items():
            actual = published_path(ROOT, k) if path == "results/research/knowledge_v4_1/manifest.json" else release_path(ROOT, k)
            if not actual.is_file() and "/" not in k:
                actual = file.parent/k
            if sha256(actual) != v:
                raise RuntimeError(f"Release drift: {path} / {k}")
            if path == RELEASES[0] and k.startswith("app/"):
                frontend[k] = v
        releases[path] = dict(checked=len(entries), sha256=sha256(file), drift=[])
    if len(frontend) != 5:
        raise RuntimeError("Incomplete frontend seal")
    inputs = [relocated(ROOT, name) for name in ("databases/pavement_knowledge.duckdb", "uv.lock", "pyproject.toml",
              "configs/prediction_v2/pred_v2.yaml", "configs/prediction_v2/markov_5yr_v2.yaml",
              "configs/prediction/markov_5yr_v1.yaml", "src/pavement_knowledge/audits/manifest_guard.py",
              "results/research/performance_prediction/pred_s4_delivery/segment_trajectories_2020_2025.parquet")]
    for folder in ("data/raw", "data/standard", "data/prediction", "data/prediction_v2", "data/prediction_v3",
                   "src/pavement_knowledge/prediction", "src/pavement_knowledge/prediction_v2",
                   "src/pavement_knowledge/prediction_v3", "src/pavement_knowledge/knowledge_v4_1",
                   "results/research/prediction_v3", "results/research/markov_5yr_v2"):
        inputs.extend(p for p in relocated(ROOT, folder).rglob("*")
                      if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store")
    return dict(core=core, additional=releases, frontend=frontend, inputs_sha256=hashes(inputs), drift=[])


def write_json(path, data):
    def cast(x):
        if isinstance(x, np.generic):
            return x.item()
        raise TypeError(type(x))

    path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2,
                               allow_nan=False, default=cast)+"\n", encoding="utf-8")


class Artifacts:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.out = self.root/"results/research/prediction_v3_1"
        self.data = self.root/"data/prediction_v3_1"
        for folder in [self.out, self.data]:
            folder.mkdir(parents=True, exist_ok=True)

    def table(self, name, frame, *, data=False, parquet=False):
        path = (self.data if data else self.out)/(name+(".parquet" if parquet else ".csv"))
        if not set(META) <= set(frame):
            frame = frame.assign(**META)
        if not frame.knowledge_kind.eq("model_prediction").all() or not frame.advisory_only.all():
            raise ValueError("Predictions must carry the advisory contract")
        if parquet:
            frame.to_parquet(path, index=False, compression="zstd", engine="pyarrow")
        else:
            frame.to_csv(path, index=False, float_format="%.12g", lineterminator="\n")

    def outputs(self):
        return hashes([p for folder in [self.data, self.out] for p in folder.iterdir()
                       if p.is_file() and not p.name.startswith(".") and p.name != "manifest.json"], self.root)

    def manifest(self, protected, *, reproduced):
        return dict(phase="B", version="prediction_v3_1", markov_version="markov_5yr_v2_1",
                    seed=CFG["seed"], protected=protected, code_sha256=code_hashes(),
                    tests_sha256=hashes((ROOT/"tests/prediction_v3_1").glob("*.py")),
                    outputs_sha256=self.outputs(), drift=[], external_calls=0,
                    byte_reproducibility={"verified": reproduced, "independent_builds": 2 if reproduced else 1},
                    environment={p: version(p) for p in ["pandas", "pyarrow", "numpy", "scipy", "scikit-learn",
                                                         "catboost", "duckdb", "pyyaml"]}, **META)
