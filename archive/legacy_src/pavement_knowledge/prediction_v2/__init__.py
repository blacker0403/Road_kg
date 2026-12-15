"""Isolated, post-unsealing prediction experiments."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/prediction_v2/pred_v2.yaml"
CFG = yaml.safe_load(CONFIG.read_text())
DATA = ROOT / "data/prediction_v2"
OUT = ROOT / "results/research/prediction_v2"
META = {"knowledge_kind": "model_prediction", "advisory_only": True}
POST = "exploratory_post_unsealing"


def regime(year):
    return POST if year == 2024 else "operational_forecast" if year == 2025 else "rolling_historical"
