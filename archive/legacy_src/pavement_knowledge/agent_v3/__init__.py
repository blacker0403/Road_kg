"""Isolated offline structured delivery research."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "results/research/agent_v3"
CONFIG = ROOT / "configs/agent_v3/agent_v3.yaml"
CFG = yaml.safe_load(CONFIG.read_text())
INPUTS = {k: ROOT / v for section in ("knowledge_v4", "prediction_v3", "decision_v2", "replay_inputs")
          for k, v in CFG[section].items()}
