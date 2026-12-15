"""Local, non-dialogue thesis evaluation over immutable A–D releases."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
RESEARCH = ROOT / "results/research"
A, B, C, D, OUT = (RESEARCH / name for name in (
    "knowledge_v4_1", "prediction_v3_1", "decision_v3", "ui_audit_v3", "thesis_evaluation_v3"))
K4, P3, D2 = (ROOT / "archive/legacy_results/research" / name for name in ("knowledge_v4", "prediction_v3", "decision_v2"))
CONFIG = ROOT / "configs/thesis_evaluation_v3/protocol.yaml"
BLIND_CONFIG = CONFIG.with_name("blind_protocol.yaml")


def protocol():
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8")) | yaml.safe_load(BLIND_CONFIG.read_text(encoding="utf-8"))


def relative(path):
    return str(Path(path).relative_to(ROOT))


def unique_index(frame, keys):
    """Fail closed on duplicate pairing keys, including compound unit/method IDs."""
    indexed = frame.set_index(keys)
    if not indexed.index.is_unique:
        raise ValueError(f"Duplicate keys for {keys}")
    return indexed
