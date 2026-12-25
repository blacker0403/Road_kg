"""D1 advisory decision analysis on the pinned 2025 releases."""
from pathlib import Path

from pavement_knowledge.decision_v3 import METHOD, ROOT, UNIT, load_config as read_yaml

CONFIG = ROOT / "configs/decision_v4"
OUT = ROOT / "results/research/decision_v4/d1"
SOURCE = Path(__file__).parent
KEY = [UNIT, METHOD]


def load_config():
    # Retain the v3 grade profiles, objective, lane geometry and matched budget grid.
    return read_yaml() | read_yaml(CONFIG / "decision_v4.yaml")


def load_catalog():
    return read_yaml(CONFIG / "treatment_lcca_v4.yaml")
