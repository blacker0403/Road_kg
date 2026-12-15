"""Phase B. All forecasts are advisory and isolated from the registered services."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/prediction_v3_1/pred_v3_1.yaml"
CFG = yaml.safe_load(CONFIG.read_text())
DATA = ROOT / "data/prediction_v3_1"
OUT = ROOT / "results/research/prediction_v3_1"
DATA_V2 = ROOT / "data/prediction_v2"
OUT_V3 = ROOT / "archive/legacy_results/research/prediction_v3"
META = {"knowledge_kind": "model_prediction", "advisory_only": True}
PCI = "pci_standard"
SUBINDICES = (PCI, "rqi", "rdi", "pbi", "sri")
INDICES = (*SUBINDICES, "pqi")


def qname(indicator, tau):
    return f"{indicator}_q{round(100*tau):02d}"


def require_history(rows, cutoff, *, partition=None, excluded=()):
    """Fail closed at every fitted component, including inner donor folds."""
    if (not rows.after_eval_year.le(cutoff).fillna(False).all()
            or not rows.after_eval_year.eq(rows.as_of_year+1).fillna(False).all()
            or rows.route_id.isin(excluded).any()
            or (partition is not None and not rows.partition.eq(partition).fillna(False).all())):
        raise ValueError("Ineligible outcome year, route or calibration partition")
