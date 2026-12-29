"""Resolve frozen repository-relative names without importing historical packages."""

import json
import re
from functools import cache
from pathlib import Path

from .hashing import sha256

PRED = "results/research/performance_prediction"
S1, S2, S3, S4, MARKOV = (
    f"{PRED}/{stage}/manifest.json" for stage in (
        "pred_s1_validation", "pred_s2_neural", "pred_s3_locked_test", "pred_s4_delivery", "markov_5yr_planning"
    )
)
ARCHIVED_SEALS = (
    "results/research/four_module_evaluation/freeze.json",
    "results/research/four_module_evaluation_v2/stage2_manifest.json",
    "results/research/four_module_evaluation/assessment_code_manifest.json",
    "data/prediction/panel_manifest_v1.json",
    S1, S2, S3, S4, MARKOV,
)
# F0 trust anchor. Its inputs pin the other eight manifests.
MARKOV_SHA256 = "e40a91f24ee2d68e8a4359b4f0a2b121c9db23a9fcea697b0742ff8da4e57b7d"


LOCK = "configs/agent_v6/releases/workbench_planning_availability_20261229_sha256.json"
LOCK_SHA256 = "e1941d2fdc1822d50b079a546de1b74b157ce0b3a2e68a60af9d79cf6e956fd8"


def mainline_lock(root):
    path = root / LOCK
    if sha256(path) != LOCK_SHA256:
        raise RuntimeError("Mainline inventory seal changed")
    return json.loads(path.read_text())


def _moves(root):
    path = root / "archive/relocations.json"
    if sha256(path) != "0192878402ead22a46841a9c50208a0eca7737e9e1dabdf2312fd2ea8ce75f56":
        raise RuntimeError("Archive relocation map changed")
    return json.loads(path.read_text())


def relocated(root, name):
    """Resolve a moved file or subtree by its recorded prefix, never by basename."""
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Not a project-relative name: {name}")
    moves = _moves(root)
    for prefix in (path, *path.parents):
        if str(prefix) in moves:
            return root / moves[str(prefix)] / path.relative_to(prefix)
    return root / path


def published_path(root, name):
    """Resolve immutable release inputs independently of the active runtime."""
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Not a project-relative name: {name}")
    pins = mainline_lock(root)["artifacts"]
    migration = Path("archive/pre_agent_v5_standalone_20261216")
    for original in (Path("archive/pre_unification_20261215") / path,
                     migration / (str(path) + ".snapshot"), migration / path,
                     Path("archive/pre_agent_v5_segment_20261216") / (str(path) + ".snapshot")):
        if str(original) in pins:
            return root / original
    return root / path


def release_path(root, name):
    """Resolve the exact input version used to build a pre-refactor release."""
    path = relocated(root, name)
    original = Path("archive/pre_slim") / name
    if str(original) in mainline_lock(root)["artifacts"]:
        return root / original
    return published_path(root, path.relative_to(root))


def client_checksums(root):
    """Check project-relative inventories and the client batches with release-relative runs/."""
    checked = {}
    for name, pin in mainline_lock(root)["artifacts"].items():
        if not name.endswith("/checksums.sha256"):
            continue
        path = root / name
        if sha256(path) != pin:
            raise ValueError(f"Client seal changed: {name}")
        pairs = path.read_text().splitlines()
        for pair in pairs:
            expected, entry = pair.split(maxsplit=1)
            if entry.startswith(("results/", "src/", "scripts/", "tests/", "configs/", "docs/")):
                file = release_path(root, entry)
            else:
                file = path.parent / entry
            if sha256(file) != expected:
                raise ValueError(f"Client artifact changed: {file}")
        checked[name] = dict(checked=len(pairs), sha256=pin, drift=[])
    return checked


def verify_mainline(root):
    """Check today's source inventory separately from the immutable experiments."""
    lock = mainline_lock(root)
    files = {str(p.relative_to(root)) for folder in lock["directories"]
             for p in (root / folder).rglob("*") if p.is_file()
             and "__pycache__" not in p.parts and p.name != ".DS_Store"}
    files.update({".python-version", "pyproject.toml", "uv.lock"})
    files -= {LOCK, "src/pavement_knowledge/core/manifests.py"}  # trust anchor
    drift = files.symmetric_difference(lock["active"])
    for section in ("active", "artifacts"):
        for name, expected in lock[section].items():
            if not (root / name).is_file() or sha256(root / name) != expected:
                drift.add(name)
    if drift:
        raise RuntimeError(f"Mainline inventory drift: {sorted(drift)}")
    # A–E are checked transitively by Phase E. The isolated PCI study has its own seal.
    study = json.loads((root / "results/research/prediction_v3_2/manifest.json").read_text())
    count = 0
    for key in ("inputs_sha256", "code_sha256", "stage2_code_sha256", "outputs_sha256"):
        for name, expected in study[key].items():
            path = published_path(root, name)
            # The diagnostic release predates the Agent's historical-evidence fix.
            # Resolve that adapter from the original diagnostic snapshot.
            if key == "stage2_code_sha256" and name == "src/pavement_knowledge/agent_v4/tools_prediction_v3_2.py":
                path = root / "archive/pre_p1_20261215" / name
            if not path.is_file() or sha256(path) != expected:
                raise RuntimeError(f"Diagnostic release drift: {name}")
            count += 1
    report = root / "results/research/agent_v4"
    artifacts = json.loads((report / "manifest.json").read_text())["artifacts"]
    if study["drift"] or any(str((report / name).relative_to(root)) not in lock["artifacts"] for name in artifacts):
        raise RuntimeError("Incomplete diagnostic or Agent V4 release")
    batches = client_checksums(root)
    return dict(active=len(files), diagnostic=count, agent_v4=len(artifacts),
                client_checksums=sum(item["checked"] for item in batches.values()), drift=[])


def _members(node, directory, section=None):
    """Yield project-relative paths. Only output/figure maps are seal-relative."""
    if isinstance(node, list):
        for item in node:
            yield from _members(item, directory, section)
    if not isinstance(node, dict):
        return
    base = directory if section in ("outputs_sha256", "figures_sha256") else Path()
    if "path" in node and isinstance(node.get("sha256"), str):
        yield str(base / node["path"]), node["sha256"]
    for key, value in node.items():
        if isinstance(value, (list, dict)):
            child = key if key in ("files", "inputs_sha256", "outputs_sha256", "figures_sha256", "sha256") else section
            yield from _members(value, directory, child)
        elif (isinstance(value, str) and key != "sha256" and re.fullmatch(r"[0-9a-fA-F]{64}", value)
              and (section or "/" in key or "." in key)):
            yield str(base / key), value


def verify_archived_manifests(root: Path) -> dict:
    docs, results = {}, {}
    for name in ARCHIVED_SEALS:
        results[name] = {"checked": 0, "drift": []}
        try:
            docs[name] = json.loads(release_path(root, name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            results[name]["drift"].append(name)

    @cache
    def digest(name):
        path = release_path(root, name)
        return sha256(path) if path.is_file() else None

    pins = docs.get(MARKOV, {}).get("inputs_sha256", {})
    versions = docs.get(S4, {}).get("protected_manifest_checks", {})
    locked = docs.get(S3, {}).get("inputs_sha256", {})
    for name, doc in docs.items():
        result = results[name]
        expected = MARKOV_SHA256 if name == MARKOV else pins.get(name)
        if digest(name) != expected:
            result["drift"].append(name)
        history = versions.get(name, {}).get("historical_input_versions", {})
        members = set(_members(doc, Path(name).parent))
        result["checked"] = len(members)
        if not members:
            result["drift"].append(name)
        for path, recorded in sorted(members):
            actual = digest(path)
            if actual == recorded:
                continue
            # Pred-S4 explicitly records each superseded S1/S2 input and its S3 replacement.
            if (name in (S1, S2) and actual and actual == locked.get(path)
                    and recorded == doc["inputs_sha256"].get(path)
                    and history.get(path) == {"historical_sha256": recorded, "pred_s3_sha256": actual}):
                continue
            result["drift"].append(path)
    return {"all_intact": all(not r["drift"] for r in results.values()), "manifests": results}
