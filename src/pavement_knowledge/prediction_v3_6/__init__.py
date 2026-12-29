"""统一预测选择器。配置摘要参与缓存和预测溯源。"""

from hashlib import sha256
from pathlib import Path

import yaml

_CONFIG = (
    Path(__file__).resolve().parents[3] / "configs/prediction_v3_6/prediction_v3_6.yaml"
).read_bytes()
CFG = yaml.safe_load(_CONFIG)
CONFIG_SHA256 = sha256(_CONFIG).hexdigest()
META = {
    "knowledge_kind": "model_prediction",
    "advisory_only": True,
    "version": CFG["version"],
    "config_sha256": CONFIG_SHA256,
}
