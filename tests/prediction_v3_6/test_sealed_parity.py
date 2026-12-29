"""Artifact gates. The optional research directory is outside the tracked source tree."""

import hashlib
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_6 import CONFIG_SHA256
from pavement_knowledge.prediction_v3_6.cache import CODE_SHA256

# The worktree may be mounted apart from the registered source and ignored research outputs.
ROOT = Path(os.environ.get("ROAD_KG_ROOT", Path(sys.prefix).parent))
OUT = ROOT / "results/research/prediction_v3_6_sealed_eval_v1"
REF = OUT.parent / "prediction_selector_eval_20261229_v1/tables"


@pytest.fixture(scope="module")
def manifest():
    if not OUT.exists():
        pytest.skip("set ROAD_KG_ROOT to the local sealed evaluation workspace")
    return json.loads((OUT / "phase2_manifest.json").read_text())


def test_sealed_parity_all_metrics_and_seal(manifest):
    assert manifest["sealed_max_year"] == 2024 and manifest["zero_2025_rows"] is True
    assert (
        manifest["config_sha256"] == CONFIG_SHA256
        and manifest["code_sha256"] == CODE_SHA256
    )
    for section in ("scripts", "output_sha256"):
        for name, expected in manifest[section].items():
            assert hashlib.sha256((OUT / name).read_bytes()).hexdigest() == expected
    p = manifest["sealed_parity"]
    assert p["max_abs_diff"] <= 1e-6 and p["round3_pqi_mae_diff"] <= 1e-8
    assert p["round3_vs_round2_pqi_mae_diff"] <= 1e-8 and p["pqi_mono"] == 0
    assert p["verdict_match"] and p["shifts_exact"] and p["cal_years_exact"]
    summary = pd.read_csv(OUT / "sealed_parity_summary.csv")
    assert set(summary.table) == set(manifest["reference_sha256"])
    assert {f"scenario_{s}_metrics.csv" for s in "ABCDE"} <= set(summary.table)
    assert summary.match.all() and summary.max_abs_diff.max() <= 1e-6
    for row in summary.itertuples():
        expected = pd.read_csv(REF / row.table)
        actual = pd.read_csv(OUT / "tables" / row.table)
        assert len(actual) == row.rows
        pd.testing.assert_frame_equal(
            actual, expected, check_exact=False, rtol=0, atol=1e-6
        )
        if row.table == "round3_calibration_metrics.csv":
            assert actual.pqi_mono.eq(0).all()
            assert (actual.pqi_mae - expected.pqi_mae).abs().max() <= 1e-8
        if row.table == "round3_calibration_shifts.csv":
            keys = [
                "n_cal_nat",
                "n_cal_obs",
                "cal_max_year",
                "cal_source_years",
                "donor_routes",
            ]
            assert (
                actual[keys].equals(expected[keys])
                and actual.cal_max_year.le(actual.origin).all()
            )
        if row.table == "round3_selector_verdict_final.csv":
            assert actual.equals(expected)


def test_strict_routing_and_zero_unit_loss(manifest):
    s = pd.read_csv(OUT / "production_strict_summary.csv")
    assert manifest["production_strict"]["dropped"] == 0
    assert s.roster_n.eq(s.path_n).all() and s.maintenance_in_natural.eq(0).all()
    assert (
        s.maintenance_n.sum() > 0
        and s.masked_traffic.sum() > 0
        and s.masked_thickness.sum() > 0
    )
    assert (
        s.zero_2025_rows.all()
        and s.panel_min.ge(2020).all()
        and s.target_year.max() == 2024
    )
    assert s.train_max_year.le(s.origin).all() and s.cal_max_year.le(s.origin).all()
    assert (
        s.routing_repeat.all()
        and s[["pci_mono", "pqi_mono", "core_max_mono"]].eq(0).all().all()
    )
    assert s.loc[s.case.str.startswith("E"), "model"].eq("TwoStage(B4-H)").all()
    assert s.loc[s.case.eq("D_GD"), "route_id"].nunique() == 7
    assert (
        s.loc[s.case.eq("D_GD"), "calibration_mode"].eq("donor_loro_cross_year").all()
    )


def test_t31_yunluo_pci_heterogeneity(manifest):
    t = pd.read_csv(OUT / "t31_yunluo_pci_heterogeneity.csv")
    assert set(t.case) == {"B2_YL", "C2_YL", "E1_YL"}
    assert (
        t.passed.all()
        and t.within_age_std.gt(1e-6).all()
        and t.unique_drops.gt(1).all()
    )
    assert t.max_identical_drop_km_share.between(0, 1, inclusive="neither").all()
    assert t.within_age_spearman.between(-1, 1).all()
    assert np.isfinite(t[["pci_mae", "pci_persistence_mae"]]).all().all()
    assert (
        t.loc[t.origin.eq(2023), "warnings"]
        .str.contains("non_stationary_jump_warning")
        .all()
    )
    assert len(t) == manifest["production_strict"]["t31_passed"]
