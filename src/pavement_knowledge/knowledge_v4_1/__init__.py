"""Phase A. Local research only, with a separate rule set and output directory."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/knowledge_v4_1/knowledge_v4_1.yaml"
RULES = ROOT / "ontology/rules/verified_standard_rules_v4_1.yaml"
OUT = ROOT / "results/research/knowledge_v4_1"


def load_config(path=CONFIG):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
