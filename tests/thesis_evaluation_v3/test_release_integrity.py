"""Regression checks for migrated release metadata and external verification targets."""
import json
from shutil import copyfile

import pytest

from pavement_knowledge.core import manifests
from pavement_knowledge.thesis_evaluation_v3 import OUT, ROOT, integrity


def test_historical_checksums_include_upgrade_and_evaluation(monkeypatch):
    checks = manifests.client_checksums(ROOT)
    base = "archive/legacy_results/research/"
    assert checks[base + "agent_client_upgrade/20261213/checksums.sha256"]["checked"] == 30
    assert checks[base + "agent_evaluation/20261212/checksums.sha256"]["checked"] == 40
    assert len(checks) == 6 and sum(item["checked"] for item in checks.values()) == 751

    original = manifests.sha256
    target = ROOT / "archive/legacy_scripts/agent_evaluation.py"
    monkeypatch.setattr(manifests, "sha256", lambda path: "changed" if path == target else original(path))
    with pytest.raises(ValueError, match="agent_evaluation.py"):
        manifests.client_checksums(ROOT)


@pytest.mark.parametrize("key", ["code_sha256", "inputs_sha256"])
def test_requested_phase_e_manifest_must_match_registered_digest(tmp_path, key):
    doc = json.loads((OUT / "manifest.json").read_text())
    doc[key] = {}
    (tmp_path / "manifest.json").write_text(json.dumps(doc))
    with pytest.raises(RuntimeError, match="Phase E manifest digest"):
        integrity.verify(tmp_path)


@pytest.mark.parametrize("name", ["archive/relocations.json", manifests.LOCK])
def test_archive_metadata_rechecked_within_one_process(tmp_path, name):
    for item in ("archive/relocations.json", manifests.LOCK):
        (tmp_path / item).parent.mkdir(parents=True, exist_ok=True)
        copyfile(ROOT / item, tmp_path / item)
    # Prime both lookups, then change only the temporary copy of the metadata.
    assert manifests.release_path(tmp_path, "app/index.html") == tmp_path / "archive/legacy_app/index.html"
    (tmp_path / name).write_text("{}")
    with pytest.raises(RuntimeError, match="relocation map changed|inventory seal changed"):
        manifests.verify_archived_manifests(tmp_path)


def test_unified_and_original_dependency_locks_are_independently_verified(monkeypatch):
    registered = json.loads((OUT / "manifest.json").read_text())["inputs_sha256"]
    current = manifests.mainline_lock(ROOT)["active"]
    assert current["uv.lock"] != registered["uv.lock"]
    assert manifests.relocated(ROOT, "uv.lock") == ROOT / "uv.lock"
    paths = [ROOT / "uv.lock", ROOT / "pyproject.toml"]
    for name in ("uv.lock", "environments/agent/uv.lock"):
        path = manifests.release_path(ROOT, name)
        assert path == ROOT / "archive/pre_unification_20261215" / name
        assert manifests.sha256(path) == registered[name]
        paths.append(path)
    original = manifests.sha256
    for path in paths:
        monkeypatch.setattr(manifests, "sha256", lambda p: "changed" if p == path else original(p))
        with pytest.raises(RuntimeError, match=path.name):
            manifests.verify_mainline(ROOT)
