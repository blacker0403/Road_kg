"""Phase C. Independent, read-only analysis of a network and its treatment options."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/decision_v3"
OUT = ROOT / "results/research/decision_v3"
UNIT, METHOD = "segment_id", "treatment_id"
LANE = ["route_id", "direction", "lane"]


def load_config(path=CONFIG / "decision_v3.yaml"):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def load_catalog(path=CONFIG / "treatment_lcca_catalog.yaml"):
    return load_config(path)
