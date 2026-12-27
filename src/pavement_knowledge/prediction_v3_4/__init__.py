"""Adaptive annual warnings and natural deterioration curves for local road panels."""
from hashlib import sha256
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/prediction_v3_4/prediction_v3_4.yaml"
_CONFIG_BYTES = CONFIG.read_bytes()
CFG = yaml.safe_load(_CONFIG_BYTES)
CONFIG_SHA256 = sha256(_CONFIG_BYTES).hexdigest()
META = {"knowledge_kind": "model_prediction", "advisory_only": True}
