"""The local workbench needs its migrated inputs and current audit snapshots."""
from pathlib import Path

import pytest

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import release_path
from pavement_knowledge.research_v3_ui import ROOT
from pavement_knowledge.research_v3_ui.audit import seals
from pavement_knowledge.research_v3_ui.repository import ResearchRepository


@pytest.mark.parametrize("key, filename", [("h1", "units.jsonl"), ("h2", "assessments.jsonl")])
def test_missing_local_operational_input_is_fatal(monkeypatch, key, filename):
    missing = ROOT / "data/operational_inputs" / key / filename
    is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: path != missing and is_file(path))
    with pytest.raises(ValueError, match=rf"{key.upper()}.*{filename}"):
        ResearchRepository()


def test_workbench_before_snapshot_checks_current_files():
    name = "configs/knowledge_v4_1/knowledge_v4_1.yaml"
    active = {name: sha256(ROOT / name)}
    original = {name: sha256(release_path(ROOT, name))}
    assert active != original
    assert seals(active)["drift"] == []
    with pytest.raises(RuntimeError, match=name):
        seals(original)
    assert seals(original, historical=True)["drift"] == []
