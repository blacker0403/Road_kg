"""Stage 1 advisory PCI research. No live service registrations."""
from pathlib import Path

import yaml

from pavement_knowledge.prediction_v3_1 import CFG as LEGACY

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT/"configs/prediction_v3_2/stage1.yaml"
CFG = yaml.safe_load(CONFIG.read_text())
DATA = ROOT/"data/prediction_v3_2"
OUT = ROOT/"results/research/prediction_v3_2"
TRAJECTORIES = ROOT/"archive/legacy_results/research/performance_prediction/pred_s4_delivery/segment_trajectories_2020_2025.parquet"
PANEL = ROOT/"data/prediction_v2/asphalt_panel_v2.parquet"
OP = ROOT/"data/prediction_v2/operational_features_2025.parquet"
DB = ROOT/"databases/pavement_knowledge.duckdb"
GROWTH = LEGACY["markov"]["growth"]
META = dict(knowledge_kind="model_prediction", advisory_only=True, version="prediction_v3_2")
KEYS = ["route_id", "segment_id"]
QUANTILES = [5, 10, 25, 50, 75, 90, 95]
