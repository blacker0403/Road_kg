"""Regression and integrity checks for the locally reproduced F0 diagnostics."""

import json
from pathlib import Path

import pandas as pd
import pytest

from pavement_knowledge.audits import manifest_guard
from pavement_knowledge.audits.manifest_guard import PROTECTED, _members, sha256, verify_all_protected_manifests

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "results/research/design_audit_f0"


def read(name):
    return pd.read_csv(OUT / f"{name}.csv")


def test_protected_manifests():
    audit = verify_all_protected_manifests(ROOT)
    assert audit["all_intact"] is True
    assert len(audit["manifests"]) == len(PROTECTED) == 9
    assert [audit["manifests"][m]["checked"] for m in PROTECTED] == [135, 25, 12, 3, 21, 23, 69, 256, 286]
    assert all(m["drift"] == [] for m in audit["manifests"].values())


def test_nested_hash_entries_and_paths():
    digest = "a" * 64
    doc = {"nested": [{"files": [{"path": "data/x", "sha256": digest}]}],
           "figures_sha256": {"figures/a.svg": digest}, "outputs_sha256": {"a.csv": digest},
           "inputs_sha256": {"uv.lock": digest}, "split_digests": {"train": digest}}
    assert set(_members(doc, Path("run"))) == {
        ("data/x", digest), ("run/figures/a.svg", digest), ("run/a.csv", digest), ("uv.lock", digest),
    }


def test_unregistered_change_is_drift(monkeypatch):
    name = "src/pavement_knowledge/prediction/conformal.py"
    monkeypatch.setattr(manifest_guard, "sha256", lambda p: "0" * 64 if p == ROOT / name else sha256(p))
    audit = verify_all_protected_manifests(ROOT)
    assert not audit["all_intact"]
    for seal in (manifest_guard.S1, manifest_guard.S2, manifest_guard.S3):
        assert name in audit["manifests"][seal]["drift"]


def test_guangyun_cross_year_and_workbooks():
    rows = read("guangyun_duplicate_audit")
    assert len(rows) == 7 * 15
    assert rows.y1.lt(rows.y2).all()
    assert not rows.duplicated(["route_id", "y1", "y2"]).any()
    pair = rows.query("y1 == 2020 and y2 == 2025")
    focus = pair.loc[pair.route_id.eq("G80_GUANGYUN")].iloc[0]
    assert focus.matched == focus.raw_matched == 1412
    assert focus.exact_non100 == focus.raw_non100 == 654
    assert focus.raw_r_an_exact == 640
    assert pair.exact_non100.sum() == 656
    assert rows.loc[rows.matched.eq(0), "mean_abs_diff"].isna().all()
    meta = json.loads((OUT / "summary.json").read_text())["duplicates"]["workbooks"]
    for year in ("2020", "2025"):
        assert meta[year]["evaluation_years"] == [int(year)]
        assert meta[year]["header_rows"][3][41] == "规范PCI"
        assert all(meta[year][key] for key in ("created", "modified", "creator", "sheet_title"))


def test_sensitivity_pairs_and_multiscale_bootstrap():
    data = read("s3_guangyun_sensitivity")
    assert len(data) == 6 * 3 * 3
    unified = data.loc[data["mode"].eq("unified")]
    assert unified.groupby("sample").n.first().to_dict() == {
        "all": 11706, "exclude_guangyun": 10294, "exclude_equal_non100": 11050,
    }
    errors = unified.pivot(index="sample", columns="model", values="mae")
    assert (errors["M3-KG-STMTN"] < errors["M0a-Persistence"]).to_dict() == {
        "all": True, "exclude_guangyun": False, "exclude_equal_non100": False,
    }
    boot = read("s3_persistence_multiscale_bootstrap")
    subset = boot.loc[boot["mode"].eq("unified")]
    assert len(subset) == 9 and subset.routes.eq(7).all()
    assert subset.groupby("block_km").blocks.first().to_dict() == {1: 452, 5: 95, 10: 51}
    assert subset.seed.eq(42).all() and subset.resamples.eq(2000).all()
    m3 = subset.loc[subset.model.eq("M3-KG-STMTN")]
    assert m3.route_wins_mae.eq(3).all() and m3.route_wins_rmse.eq(6).all()
    assert (m3.mae_ci_low.lt(0) & m3.mae_ci_high.gt(0) & m3.rmse_ci_high.lt(0)).all()


def test_markov_comparisons_on_common_rows():
    data = read("markov_5yr_persistence_comparison")
    main = data.loc[data.cohort.eq("uncensored")]
    for exp, h in {"A1": 4, "A2": 3, "A3": 2, "B": 5}.items():
        group = main.loc[main.experiment.eq(exp)]
        assert len(group) == h * 3 * 2
        assert set(group.horizon) == set(range(1, h + 1))
        assert set(group.indicator) == {"pci_standard", "pqi", "sri"}
        assert not group.duplicated(["horizon", "indicator", "sample"]).any()
    five = main.query("experiment == 'B' and horizon == 5 and indicator == 'pci_standard'").set_index("sample")
    row = five.loc["all"]
    assert row.n == 4568 and row.routes == 6
    assert row.persistence_rps == pytest.approx(.0678, abs=.00005)
    assert row.persistence_mae == pytest.approx(1.1994, abs=.00005)
    assert row.macro_delta_rps < 0 < row.rps_ci_low
    assert five.loc["exclude_guangyun", "n"] == 4290


def test_retention_and_weighting():
    table = read("censoring_retention_ipcw")
    paths = table.loc[table.analysis.eq("retention")]
    assert len(paths) == 15 * 3
    assert (paths.retained_n + paths.missing_n + paths.maintenance_n + paths.unknown_n).eq(paths.baseline_n).all()
    b5 = paths.loc[paths.horizon.eq(5)].set_index("stratum")
    assert b5.at["all", "retained_n"] == 4568
    assert b5.at["pci_lt90", "retention_rate"] == pytest.approx(69 / 518)
    assert b5.at["pci_lt90", "recovered_n"] == 9
    assert b5.at["all", "jump_gt2_n"] == 50
    weights = table.loc[table.analysis.ne("retention")].set_index("analysis")
    raw, cap = weights.loc["ipcw"], weights.loc["ipcw_p99"]
    assert raw.weight_max > raw.weight_p99 == pytest.approx(cap.weight_max)
    assert raw.ess < cap.ess <= cap.retained_n
    assert raw.warning_rate > cap.warning_rate > weights.at["unweighted", "warning_rate"]


def test_one_year_natural_recoveries_against_panel():
    panel = pd.read_parquet(ROOT / "data/prediction/asphalt_panel_v1.parquet",
                            columns=["pci_standard_t", "target_pci_standard_t1", "eval_only_is_natural_regime"])
    natural = panel.loc[panel.eval_only_is_natural_regime]
    low = natural.pci_standard_t.lt(90)
    annual = json.loads((OUT / "summary.json").read_text())["annual_natural"]
    assert annual["natural_n"] == len(natural)
    assert annual["natural_low_n"] == low.sum()
    assert annual["recovered_n"] == (low & natural.target_pci_standard_t1.ge(90)).sum()
    assert annual["jump_gt2_n"] == (natural.target_pci_standard_t1 - natural.pci_standard_t).round(10).gt(2).sum()


def test_hybrid_warning_and_coverage():
    data = read("warning_recall_and_tail_coverage")
    hybrid = data.loc[data.model.eq("M3+M1-Hybrid")]
    fallback = hybrid.query("mode == 'pci_fallback' and indicator == 'pci_standard'").set_index("method")
    assert fallback.at["point", "tp"] == 1 and fallback.at["point", "positives"] == 452
    assert fallback.at["point", "recall"] == pytest.approx(1 / 452)
    assert fallback.at["conformal_p10", "recall"] == pytest.approx(368 / 452)
    assert fallback.at["conformal_p10", "workload"] == pytest.approx(1391 / 2780)
    joint = hybrid.query("mode == 'full_5' and indicator == 'joint_5'").iloc[0]
    assert joint.coverage == pytest.approx(.4222, abs=.00005)
    assert joint.covered_n == 3768 and joint.n == 8925


def test_report_and_manifest_consistency():
    manifest = json.loads((OUT / "manifest.json").read_text())
    assert manifest["protected_before"] == manifest["protected_after"] == verify_all_protected_manifests(ROOT)
    assert set(PROTECTED) <= set(manifest["inputs_sha256"])
    assert len(manifest["outputs_sha256"]) == 8
    for directory, key in [(ROOT, "inputs_sha256"), (OUT, "outputs_sha256")]:
        for name, digest in manifest[key].items():
            assert sha256(directory / name) == digest, name
    summary = json.loads((OUT / "summary.json").read_text())
    report = (OUT / "f0_audit_report.md").read_text()
    for text in ("654", "640", "1/452", f"{summary['hybrid_joint']['coverage']:.2%}",
                 f"{summary['b5']['pci_standard']['persistence_rps']:.4f}",
                 f"{summary['ipcw']['ipcw_p99']['warning_rate']:.2%}"):
        assert text in report
