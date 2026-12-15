"""Phase 3 research outputs, isolated from operational services."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/decision_v2/decision_v2.yaml"
CFG = yaml.safe_load(CONFIG.read_text())
H3_DIR = ROOT / "results/research/agent_h3/2e799c11c7cdaab49317d590"
KV4_DIR = ROOT / "results/research/knowledge_v4"
P2_DATA = ROOT / "data/prediction_v2/operational_features_2025.parquet"
P3_DATA = ROOT / "data/prediction_v3/operational_2025_v3.parquet"
OUT = ROOT / "results/research/decision_v2"
META = CFG["metadata"]
