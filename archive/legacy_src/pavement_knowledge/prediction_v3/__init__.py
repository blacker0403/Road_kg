"""Phase 2 annual prediction, isolated from the sealed releases."""
import json

import yaml

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from pavement_knowledge.prediction_v2 import ROOT, META, POST, regime, DATA as DATA_V2, OUT as OUT_V2

CONFIG = ROOT / "configs/prediction_v3/pred_v3.yaml"
CFG = yaml.safe_load(CONFIG.read_text())
DATA_V3 = ROOT / "data/prediction_v3"
OUT = ROOT / "results/research/prediction_v3"
PANEL_SHA = "312359b3ea037ebc3ba0457ed197e5cad1b148839260b592d45441623fecda23"


def verify_inputs():
    seals = verify_all_protected_manifests(ROOT)
    assert seals["all_intact"], seals
    manifest = DATA_V2 / "panel_manifest_v2.json"
    assert sha256(manifest) == PANEL_SHA
    digests = json.loads(manifest.read_text())["sha256"]
    for path, expected in digests.items():
        assert sha256(ROOT / path) == expected, path
    return dict(protected=seals, panel_sha256=PANEL_SHA, panel_members=len(digests),
                v2_predictions_sha256=sha256(OUT_V2 / "predictions.parquet"))
