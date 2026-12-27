"""Offline CLI regression on a fresh synthetic network and disposable project caches."""
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/prediction_v3_4/run_prediction_v3_4_benchmark.py"
AGE = "appendix_c_modified_s_age"
ANNUAL = "regional_three_state_v3_4"
CURVES = {AGE, "appendix_c_exponential_age", "appendix_c_piecewise_age", "legacy_decay_modified_s"}
BASELINES = CURVES | {"regional_markov", "persistence"}
ERRORS = ["q50_mae", "mean_rmse"]


def _run(out):
    subprocess.run([sys.executable, "-B", str(CLI), "--quick", "--out", str(out)], cwd=ROOT,
                   env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": ".:src"}, check=True)
    assert (out / "prediction_v3_4_report.md").read_text(encoding="utf-8").strip()
    return json.loads((out / "benchmark_summary.json").read_text(encoding="utf-8"))


def test_offline_horizontal_benchmark(tmp_path):
    summary = _run(tmp_path)
    assert summary["seed"] == 42 and summary["quick"] is True
    assert summary["knowledge_kind"] == "model_prediction" and summary["advisory_only"] is True
    assert summary["synthetic_external_testbed"] is True and summary["independent_real_external_validation"] is False
    bed = summary["testbed"]
    assert bed["routes"] == 4 and bed["years"] == list(range(2020, 2026))
    assert bed["segments"] == 80 and bed["training_pairs"] == 4 * bed["segments"]
    assert 0 < bed["pci_fallback_units"] < bed["segments"] and bed["excluded_cement_rows"] == 5
    assert summary["built_in_reference"]
    gaps = summary["year1_coupling_gap"]
    assert {(g["origin"], g["metric"]) for g in gaps} == set(product([2021, 2024], ["PCI", "PQI"]))
    assert all(g["n"] > 0 and np.isfinite(g["mean_gap"]) for g in gaps)

    scores = pd.read_csv(tmp_path / "horizontal_comparison.csv", engine="pyarrow")
    keys = ["phase", "origin", "target_year", "horizon", "metric", "model", "n", *ERRORS]
    pd.testing.assert_frame_equal(scores[keys], pd.DataFrame(summary["horizontal_comparison"])[keys])
    assert (scores.target_year == scores.origin + scores.horizon).all() and scores.trained_through.eq(scores.origin).all()
    assert np.isfinite(scores[ERRORS]).all().all() and (scores[ERRORS] >= 0).all().all()
    short = scores[scores.phase == "short_term"]
    assert len(short) == 9 and short.origin.eq(2024).all() and short.horizon.eq(1).all()
    assert short.metric.eq("PCI").all() and short.n.eq(bed["segments"]).all()
    tiers = short[short.model == ANNUAL].set_index("feature_tier")
    assert set(tiers.index) == {"tier_1_base", "tier_2_engineering", "tier_3_rich_knowledge"}
    assert set(short.model) == BASELINES | {ANNUAL}
    for col in ["coverage_80", "brier", "ece", "top10_deterioration_capture"]:
        assert short[col].between(0, 1).all()
    assert (short[["interval_width", "winkler", "zero_probability_misses", "lift"]] >= 0).all().all()
    assert (short[["fit_seconds", "cache_hit_seconds"]] > 0).all().all()
    competitors = short[short.model.isin(CURVES | {"persistence"})]
    assert (tiers.loc["tier_3_rich_knowledge", ERRORS] < competitors[ERRORS].min()).all()

    long = scores[scores.phase == "long_term"]
    models = BASELINES | {"appendix_c_sun_s_curve", "legacy_decay_exponential", "legacy_decay_piecewise"}
    assert len(long) == 72 and long.origin.eq(2021).all() and long.monotonic_rises.eq(0).all()
    assert set(zip(long.model, long.metric, long.horizon)) == set(product(models, ["PCI", "PQI"], range(1, 5)))
    assert long[long.metric == "PQI"].n.eq(bed["segments"] - bed["pci_fallback_units"]).all()

    ladder = pd.read_csv(tmp_path / "maturity_ladder_audit.csv").set_index("case")
    assert set(ladder.index) == {r["case"] for r in summary["maturity_ladder_audit"]}
    for tier in ("L0", "L3", "L2", "L1"):
        assert ladder.at[tier, "data_maturity_tier"].startswith(tier)
    assert ladder.loc[["L0", "L3", "L2", "L1", "L1_transfer"], "short_term_model"].tolist() == [
        "annual_v3_3", ANNUAL, "regional_three_state_lite_v3_4", "regional_persistence", "zero_shot_transfer_v3_4"]
    assert ladder.at["L0", "long_term_model"] == AGE
    assert ladder.at["mixed_age", "long_term_model"] == "regional_stratified"
    assert ladder.at["L1_transfer", "ood_warning_level"] == "HIGH_UNSEEN_ROUTE_MODE"
    assert ladder.at["L1_transfer", "ood_widen_factor"] == 1.25
    assert ladder.at["L1_transfer", "widening_verified"]
    assert ladder.loc["L3", ["cache_hit", "tamper_rejected"]].eq(True).all()
    assert ladder.at["L3", "speedup"] > 1
    # Wall-clock measurements live in the CSVs. All forecast scores and routing must replay exactly.
    assert _run(tmp_path) == summary
