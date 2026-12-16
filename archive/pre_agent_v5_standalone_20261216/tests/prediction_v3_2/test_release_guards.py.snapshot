"""Replay commands must stop before building or writing into a registered release."""
from argparse import ArgumentTypeError
from importlib import import_module
from pathlib import Path
import json
import sys

import pytest

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.io import ROOT
from pavement_knowledge.core.staging import staging_root


@pytest.mark.parametrize(("module", "start"), [
    ("knowledge_v4_1.run_knowledge_v4_1_pipeline", "load_config"),
    ("prediction_v3_1.run_pred_v3_1_experiments", "protect"),
    ("prediction_v3_2.run_pred_v3_2_experiments", "protect"),
    ("prediction_v3_2.run_v4_acceptance", "run_acceptance"),
    ("decision_v3.run_decision_v3_pipeline", "load_config"),
    ("audit_research_v3_ui", "ResearchRepository"),
])
def test_replay_requires_separate_output_before_any_build(module, start, tmp_path, monkeypatch):
    runner = import_module("scripts." + module)
    monkeypatch.setattr(runner, start, lambda *a, **kw: pytest.fail("Build started before checking --out"))
    alias = tmp_path/"alias"
    alias.symlink_to(ROOT/"results/research/decision_v3", target_is_directory=True)
    for args in ([], ["--out", str(ROOT)], ["--out", str(alias/"new")],
                 ["--out-dir", str(ROOT/"data/prediction_v3_2")]):
        monkeypatch.setattr(sys, "argv", [module, *args])
        with pytest.raises(SystemExit) as exc:
            runner.main()
        assert exc.value.code == 2


def test_prediction_replay_stages_data_and_report_together(tmp_path, monkeypatch):
    from scripts.prediction_v3_1 import run_pred_v3_1_experiments as runner

    stage = tmp_path/"replay"
    monkeypatch.setattr(sys, "argv", ["runner", "--out", str(stage), "--verify-replay"])
    monkeypatch.setattr(runner, "protect", lambda: {})
    artifacts = runner.Artifacts

    def staged(root):
        assert Path(root).is_relative_to(stage)
        return artifacts(root)

    monkeypatch.setattr(runner, "Artifacts", staged)
    monkeypatch.setattr(runner, "prepare", lambda build: None)

    def evaluate(build, *args):
        (build.data/"sample").write_text("forecast")
        (build.out/"sample").write_text("report")

    monkeypatch.setattr(runner, "evaluate", evaluate)
    runner.main()
    doc = json.loads((stage/"results/research/prediction_v3_1/manifest.json").read_text())
    paths = ["data/prediction_v3_1/sample", "results/research/prediction_v3_1/sample"]
    assert doc["outputs_sha256"] == {name: sha256(stage/name) for name in paths}
    with pytest.raises(ArgumentTypeError, match="empty staging"):
        staging_root(stage)


def test_diagnostic_stage_one_keeps_registered_stage_two_sources(tmp_path):
    from scripts.prediction_v3_2 import run_pred_v3_2_experiments as runner

    stage = staging_root(tmp_path)
    out = stage / runner.OUT.relative_to(ROOT)
    out.mkdir(parents=True)
    probe = out/"test.csv"
    probe.write_text("staged")
    runner.write_manifest(stage, {}, {}, {}, [probe])
    doc = json.loads((out/"manifest.json").read_text())
    original = json.loads((runner.OUT/"manifest.json").read_text())
    assert doc["stage2_code_sha256"] == original["stage2_code_sha256"]
    assert doc["outputs_sha256"] == {str(probe.relative_to(stage)): sha256(probe)}
