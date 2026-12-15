"""Verify the nine F0 seals, including previously recorded input version transitions."""

import hashlib
import json
import re
from functools import cache
from pathlib import Path

PRED = "results/research/performance_prediction"
S1, S2, S3, S4, MARKOV = (
    f"{PRED}/{stage}/manifest.json" for stage in (
        "pred_s1_validation", "pred_s2_neural", "pred_s3_locked_test", "pred_s4_delivery", "markov_5yr_planning"
    )
)
PROTECTED = (
    "results/research/four_module_evaluation/freeze.json",
    "results/research/four_module_evaluation_v2/stage2_manifest.json",
    "results/research/four_module_evaluation/assessment_code_manifest.json",
    "data/prediction/panel_manifest_v1.json",
    S1, S2, S3, S4, MARKOV,
)
# F0 trust anchor. Its inputs pin the other eight manifests.
MARKOV_SHA256 = "e40a91f24ee2d68e8a4359b4f0a2b121c9db23a9fcea697b0742ff8da4e57b7d"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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


def verify_all_protected_manifests(root: Path) -> dict:
    docs, results = {}, {}
    for name in PROTECTED:
        results[name] = {"checked": 0, "drift": []}
        try:
            docs[name] = json.loads((root / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            results[name]["drift"].append(name)

    @cache
    def digest(name):
        path = root / name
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
