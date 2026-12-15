"""Use sealed calibration assets for transfer. Only a mounted project may read the local panel."""
import json
from pathlib import Path
import pickle
from tempfile import NamedTemporaryFile
from threading import Lock

import numpy as np
import pandas as pd

from pavement_knowledge.core.forecast_primitives import ForecastUnpickler
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import mainline_lock
from pavement_knowledge.prediction_v3_1 import CFG, OUT, ROOT
from pavement_knowledge.prediction_v3_1.clustered_nex_cqr import ClusteredNexCQR
from pavement_knowledge.prediction_v3_1.forecast import ForecastBundle, fit_forecaster
from pavement_knowledge.prediction_v3_1.ood_route_gate import donor_priors
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter

from . import MOUNT, WORKSPACE

CACHE = WORKSPACE["forecast_bundle"]
CUTOFF = CFG["locked_origin"]
ORIGIN = CFG["operational_origin"]
_fit_lock = Lock()


def _restore_calibration(bundle):
    """Reuse the frozen trees and PIT correlation without rewriting the pre-remediation pickle."""
    manifest = OUT/"manifest.json"
    if sha256(manifest) != mainline_lock(ROOT)["artifacts"][str(manifest.relative_to(ROOT))]:
        raise ValueError("Unregistered Phase B calibration release")
    sealed = json.loads(manifest.read_text())["outputs_sha256"]
    selection, scores = OUT/"selection_lock.json", OUT/"forward_calibration_scores.parquet"
    for path in (selection, scores):
        if sha256(path) != sealed[str(path.relative_to(ROOT))]:
            raise ValueError("Phase B calibration asset changed")
    lock = json.loads(selection.read_text())
    if (lock["cutoff"] != CUTOFF or lock["latest_label"] > CUTOFF or lock["config"] != CFG
            or not np.array_equal(bundle.copula.corr, lock["copula_correlation"])):
        raise ValueError("Incompatible Phase B calibration")
    model = bundle.model
    model.cfg = bundle.copula.cfg = CFG
    model.tail, model.fallback_priors = CFG["tail"], lock["fallback_route_priors"]
    for row in lock["probability_maps"]:
        key = row["event"], row["mode"]
        model.maps[key] = ((row["slope"], row["intercept"]), row["prior"])
        model.mixing[key] = row["prior_weight"]
    bundle.cqr = ClusteredNexCQR(CFG).fit(pd.read_parquet(scores), cutoff=CUTOFF)


def load_frozen_bundle(cache_path=CACHE):
    with Path(cache_path).open("rb") as stream:
        bundle = ForecastUnpickler(stream).load()
    if not isinstance(bundle, ForecastBundle) or bundle.model.cutoff != CUTOFF:
        raise ValueError("Unexpected frozen model or training cutoff")
    if not hasattr(bundle.model, "fallback_priors"):
        _restore_calibration(bundle)
    return bundle


def ensure_frozen_bundle(cache_path=CACHE):
    path = Path(cache_path)
    with _fit_lock:
        if path.is_file():
            return load_frozen_bundle(path)
        history = PanelForecastAdapter().adapt(MOUNT["panel"], cutoff=CUTOFF)
        bundle, *_ = fit_forecaster(history, cutoff=CUTOFF)
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            pickle.dump(bundle, stream, protocol=pickle.HIGHEST_PROTOCOL)
        Path(stream.name).replace(path)
        return bundle


def mounted_priors(op):
    history = PanelForecastAdapter().adapt(MOUNT["panel"], cutoff=CUTOFF)
    dates = ("after_eval_year", "evidence_year", "max_child_after_eval_year")
    cases = pd.read_parquet(MOUNT["donors"], filters=[(c, "<=", CUTOFF) for c in dates])
    return donor_priors(history, op, cases, cutoff=CUTOFF)


def operational_inputs():
    return mounted_priors(PanelForecastAdapter().adapt(MOUNT["features"], origin=ORIGIN))


def verify_parity(bundle):
    fields = ["pci_standard_q50", "pci_standard_conformal_lo", "pci_standard_conformal_hi",
              "pci_standard_prob_lt_threshold_cdf", "pqi_q50", "pqi_conformal_lo", "pqi_conformal_hi"]
    inputs = operational_inputs()
    pred, _ = bundle.predict(inputs)
    archive = pd.read_parquet(MOUNT["forecasts"], columns=["segment_id", *fields])
    actual = pred[fields].set_index(inputs.segment_id)
    expected = archive.set_index("segment_id")
    if not actual.index.is_unique or not actual.index.equals(expected.index):
        raise ValueError("Forecast identities differ")
    if not actual.isna().equals(expected.isna()):
        raise ValueError("Forecast availability differs")
    errors = np.nanmax(np.abs(actual.to_numpy() - expected.to_numpy()), axis=0)
    if not np.all(errors < 1e-5):
        raise ValueError(f"Forecast parity failed: {errors}")
    return {"units": len(inputs), "max_abs_diff": dict(zip(fields, errors.tolist()))}
