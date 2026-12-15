"""The archived retrieval inputs must reproduce the complete Phase A ablation."""
import pytest

from pavement_knowledge.core import rules_eval
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.io import write_csv
from pavement_knowledge.knowledge_v4_1 import OUT, load_config
from pavement_knowledge.knowledge_v4_1.pcst_packer import graph_ablation


def test_candidate_replay_reproduces_recorded_ablation(tmp_path):
    replay = tmp_path / "replay.csv"
    write_csv(replay, graph_ablation(load_config()))
    assert sha256(replay) == sha256(OUT / "pcst_graph_ablation_v4_1.csv")


def test_candidate_replay_rejects_unknown_requests_and_changed_pools(tmp_path, monkeypatch):
    engine = rules_eval.OfflineEvaluatorV3()
    with pytest.raises(ValueError, match="outside the frozen PCST replay"):
        engine.execute({"text": "unregistered question"}, method="D")
    changed = tmp_path / "changed.gz"
    changed.write_bytes(b"corrupt")
    monkeypatch.setattr(rules_eval, "POOL_PATH", changed)
    with pytest.raises(ValueError, match="candidate pool changed"):
        rules_eval.OfflineEvaluatorV3()
