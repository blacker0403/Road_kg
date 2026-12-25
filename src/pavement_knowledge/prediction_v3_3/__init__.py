"""Isolated, post-unsealing annual performance prediction research."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/prediction_v3_3/prediction_v3_3.yaml"
CFG = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
META = {"knowledge_kind": "model_prediction", "advisory_only": True}
