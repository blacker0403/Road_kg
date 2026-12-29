"""Local one-year forecasts. The configuration is part of the cache identity."""

from hashlib import sha256
from pathlib import Path

import yaml

_CONFIG = (Path(__file__).resolve().parents[3] / "configs/prediction_v3_5/prediction_v3_5.yaml").read_bytes()
CFG = yaml.safe_load(_CONFIG)
CONFIG_SHA256 = sha256(_CONFIG).hexdigest()
META = {"knowledge_kind": "model_prediction", "advisory_only": True}
C2_TREATMENTS = CFG["c2_treatments"]
