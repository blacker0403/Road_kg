"""Pred-S3 authorization, chronological robustness, and release artifact checks."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml
from PIL import Image

from pavement_knowledge.evaluation.research_support import sha256_file
from pavement_knowledge.prediction.case_priors import PRIOR_REF_COLUMNS, compute_case_priors
from pavement_knowledge.prediction.conformal import EmpiricalResidualQuantiles, SplitConformalForecaster
from pavement_knowledge.prediction.evaluation import interval_metrics, load_panel_split
from pavement_knowledge.prediction.models.baselines import M0aPersistence
from pavement_knowledge.prediction.models.hybrid_ensemble import fit_chronological_weights, split_hybrid_calibration
from pavement_knowledge.prediction.models.kg_stmtn import KGSTMTNRegressor
from pavement_knowledge.prediction.normative import SUBINDICES, synthesize_pqi
from scripts.prediction.run_pred_s3_evaluation import factories

ROOT = Path(__file__).resolve().parents[2]
CONFIG = yaml.safe_load((ROOT / "configs/prediction/pred_s3_test_v1.yaml").read_text("utf-8"))
OUTPUT = ROOT / CONFIG["output_dir"]
PANEL_MANIFEST = "data/prediction/panel_manifest_v1.json"
PANEL_PATH = ROOT / "data/prediction/asphalt_panel_v1.parquet"
HYBRID = "M3+M1-Hybrid"


@pytest.fixture(scope="module")
def delivery():
    return json.loads((OUTPUT / "manifest.json").read_text("utf-8"))


@pytest.fixture(scope="module")
def panel():
    seal = json.loads((ROOT / PANEL_MANIFEST).read_text("utf-8"))
    return {name: load_panel_split(PANEL_PATH, name, allow_frozen_test=name == "test", expected_digest=digest)
            for name, digest in seal["split_digests"].items()}


def _fit_entries(safe):
    return {
        "point_model": lambda rows, kw: M0aPersistence().fit(rows, **kw),
        "neural_model": lambda rows, kw: KGSTMTNRegressor().fit(rows, **kw),
        "empirical_quantiles": lambda rows, kw: EmpiricalResidualQuantiles(M0aPersistence()).fit(rows, **kw),
        "conformal_fit": lambda rows, kw: SplitConformalForecaster(None, None).fit(rows, safe, safe, **kw),
        "conformal_calibrate": lambda rows, kw: SplitConformalForecaster(None, None).calibrate(safe, safe, rows, **kw),
        "hybrid_split": lambda rows, kw: split_hybrid_calibration(rows, 42, **kw),
        "hybrid_weight": lambda rows, kw: fit_chronological_weights(None, None, safe, rows, **kw),
    }


@pytest.mark.parametrize("case", [
    "default_val", "test_split", "frozen_flag", "late_base", "late_outcome", "missing_split",
    "missing_base_year", "missing_outcome_year", "unknown_outcome_year", "tampered_train",
    "stripped_frozen", "tampered_frozen",
])
def test_fit_and_calibration_only_accept_explicit_pretest_folds(case):
    safe = pd.DataFrame({"split": ["train"], "is_frozen_test": [False], "as_of_year": [2022], "after_eval_year": [2023]})
    val = safe.assign(split="val", as_of_year=2023, after_eval_year=2024)
    examples = {
        "default_val": (val, {}, "train|pre-validation"),
        "test_split": (val.assign(split="test"), {"allow_validation_in_train": True}, "Frozen test"),
        "frozen_flag": (val.assign(is_frozen_test=True), {"allow_validation_in_train": True}, "Frozen test"),
        "late_base": (val.assign(as_of_year=2024), {"allow_validation_in_train": True}, "through 2023"),
        "late_outcome": (val.assign(after_eval_year=2025), {"allow_validation_in_train": True}, "through 2024"),
        "missing_split": (val.drop(columns="split"), {}, "train|pre-validation"),
        "missing_base_year": (safe.drop(columns="as_of_year"), {}, "train|pre-validation"),
        "missing_outcome_year": (val.drop(columns="after_eval_year"), {"allow_validation_in_train": True},
                                 "train|pre-validation"),
        "unknown_outcome_year": (safe.assign(after_eval_year=np.nan), {}, "train|pre-validation"),
        "tampered_train": (val.assign(split="train"), {}, "train|pre-validation"),
        "stripped_frozen": (val.assign(as_of_year=2024, after_eval_year=2025).drop(columns=["split", "is_frozen_test"]),
                            {}, "through 2023"),
        "tampered_frozen": (val.assign(split="train", after_eval_year=2025), {}, "through 2024"),
    }
    rows, options, message = examples[case]
    for check in _fit_entries(safe).values():
        with pytest.raises(ValueError, match=message):
            check(rows, options)


def test_default_loading_and_prediction_still_refuse_frozen_test():
    with pytest.raises(ValueError, match="Frozen test"):
        load_panel_split(Path("never-opened.parquet"), "test")
    with pytest.raises(ValueError, match="Frozen test"):
        SplitConformalForecaster(None, None).predict_frame(pd.DataFrame({"split": ["test"]}))


def test_factories_reject_tampered_hybrid_recipe():
    config = deepcopy(CONFIG)
    classical, neural = (yaml.safe_load((ROOT / config[key]).read_text("utf-8"))
                         for key in ("pred_s1_config", "pred_s2_config"))
    data = yaml.safe_load((ROOT / classical["dataset_config"]).read_text("utf-8"))
    p1 = json.loads((ROOT / neural["pred_s1_manifest"]).read_text("utf-8"))
    p2 = json.loads((ROOT / neural["output_dir"] / "manifest.json").read_text("utf-8"))
    config["models"][HYBRID]["tree"] = "M1-Base"
    with pytest.raises(ValueError, match="locked hybrid recipe differs from Pred-S2"):
        factories(config, classical, neural, data, p1, p2)


def test_authorized_mixed_pretest_fold_is_accepted_by_point_and_calibration(panel):
    train = panel["train"].groupby("input_mode").head(20)
    val = panel["val"].groupby("input_mode").head(30)
    mixed = pd.concat([train, val])
    fit = SplitConformalForecaster(M0aPersistence(), EmpiricalResidualQuantiles(M0aPersistence()))
    fit.fit(mixed, train, val, allow_validation_in_train=True)
    assert fit.latest_observed_year_ == 2024
    assert fit.adjustments.keys() == {("full_5", name) for name in (*SUBINDICES, "pqi")} | {("pci_fallback", "pci_standard")}


def test_winkler_includes_both_tail_penalties():
    scores = interval_metrics(np.array([1., 6., 10.]), np.array([3., 4., 5.]), np.array([8., 6., 9.]), .20)
    assert scores == pytest.approx({"picp": 1 / 3, "mpiw": 11 / 3, "winkler": 41 / 3})


def test_locked_artifact_manifest_and_hashes(delivery):
    manifest = delivery
    assert manifest["stage"] == "Pred-S3"
    assert manifest["frozen_test_unsealed_authorized"] is True
    assert manifest["test_rows_loaded_after_all_fitting"] is True
    assert manifest["models"] == list(CONFIG["models"])
    assert manifest["scoring_options"] == {"seed": 42, "alpha": .20, "repeats": 2000}
    assert manifest["test_counts"] == {
        "rows": 11_706, "eval_target_full_5": 8_925, "input_pci_fallback": 2_780, "full_input_partial_target": 1,
        "spatial_blocks": 452, "natural_regime": 10_724,
    }
    assert manifest["test_prediction_rows"] == 128_766
    expected_files = {
        "test_predictions.parquet", "test_model_comparison.csv", "test_paired_bootstrap.csv",
        "rolling_origin_stability.csv", "loro_route_generalization.csv", "loro_fold_audit.parquet",
        "test_subgroup_robustness.csv", "test_interval_calibration.csv", "test_feature_attribution.csv",
        "test_case_trajectories.csv", "calibration_adjustments.json", "pred_s3_report.md",
    }
    assert expected_files | set(manifest["figures"]["outputs"]) == set(manifest["outputs_sha256"])
    for path, digest in manifest["inputs_sha256"].items():
        assert sha256_file(ROOT / path) == digest, path
    for name, expected in manifest["outputs_sha256"].items():
        path = OUTPUT / name
        assert path.stat().st_size > 0 and sha256_file(path) == expected, name


def test_frozen_archives_are_complete_and_exactly_synthesize_pqi(panel):
    test = panel["test"]
    rows = pd.read_parquet(OUTPUT / "test_predictions.parquet")
    assert len(rows) == 128_766
    assert set(rows["model"]) == set(CONFIG["models"])
    assert len(test) == 11_706 and not rows.duplicated(["model", "panel_row_id"]).any()
    assert rows["knowledge_kind"].eq("model_prediction").all()
    assert rows["base_year"].eq(2024).all() and rows["target_year"].eq(2025).all()
    for _, predicted in rows.groupby("model"):
        assert set(predicted["panel_row_id"]) == set(test.index)
        expected = test.loc[predicted["panel_row_id"]]
        assert np.array_equal(predicted["prediction_mode"], expected["input_mode"])
        assert np.array_equal(predicted["target_source_record_id"], expected["target_source_record_id"])
    is_full = rows["prediction_mode"].eq("full_5")
    for index in (*SUBINDICES, "pqi"):
        columns = [f"{index}_{suffix}" for suffix in ("conformal_p10", "p50", "conformal_p90", "forecast")]
        cohort = rows if index == "pci_standard" else rows.loc[is_full]
        low, median, high, point = cohort[columns].to_numpy().T
        assert ((0 <= low) & (low <= median) & (median <= high) & (high <= 100)).all()
        assert ((low <= point) & (point <= high)).all()
        raw_low, raw_high = cohort[[f"{index}_raw_p10", f"{index}_raw_p90"]].to_numpy().T
        assert ((0 <= raw_low) & (raw_low <= median) & (median <= raw_high) & (raw_high <= 100)).all()
        if index != "pci_standard":
            assert rows.loc[~is_full, columns].isna().all().all()
    full = rows.loc[is_full]
    assert len(full) == 11 * 8_926
    np.testing.assert_array_equal(full["pqi_forecast"], synthesize_pqi(*(full[f"{i}_forecast"] for i in SUBINDICES)))


def test_hybrid_receives_disjoint_weight_and_conformal_blocks(panel, delivery):
    val = panel["val"]
    lock = delivery["locked_test"]
    assert [(item["rows"], item["max_outcome_year"]) for item in lock["folds"].values()] == [
        (41_784, 2024), (30_078, 2023), (11_706, 2024),
    ]
    info = lock["fit_details"][HYBRID]
    weight, conformal = split_hybrid_calibration(val, 42, allow_validation_in_train=True)
    for manifest_key, fold in (("weight_fit", weight), ("conformal_cal", conformal)):
        assert info[manifest_key]["rows"] == len(fold)
        assert info[manifest_key]["block_ids"] == sorted(fold["spatial_block_id"].unique())
    fit, cal = (set(info[key]["block_ids"]) for key in ("weight_fit", "conformal_cal"))
    assert len(fit) == len(cal) == 226 and not fit & cal
    assert fit | cal == set(val["spatial_block_id"])


@pytest.mark.parametrize("held_out", CONFIG["loro"]["routes"])
def test_loro_excludes_expressway_from_folds_and_case_priors(held_out, panel, delivery):
    pretest = pd.concat([panel["train"], panel["val"]])
    training = pretest.loc[pretest["route_id"].ne(held_out)]
    scored = panel["test"].loc[panel["test"]["route_id"].eq(held_out)]
    combined = pd.concat([training, scored])
    saved = pd.read_parquet(OUTPUT / "loro_fold_audit.parquet", filters=[("held_out_route", "==", held_out)])
    saved = saved.set_index("panel_row_id", drop=False)
    assert saved.index.is_unique and set(saved.index) == set(combined.index)
    info = delivery["loro"][held_out]
    for name, expected in (
        ("point_train", training), ("quantile_subtrain", training.loc[training["split"].eq("train")]),
        ("calibration", training.loc[training["split"].eq("val")]),
    ):
        assert info["folds"][name]["rows"] == len(expected)
        assert set(info["folds"][name]["routes"]) == set(CONFIG["loro"]["routes"]) - {held_out}
    assert set(saved.index[saved["split"].eq("test")]) == set(scored.index)
    assert set(saved.index[saved["split"].ne("test")]) == set(training.index)

    audit_fields = ["route_id", "after_eval_year", "as_of_year", "spatial_block_id"]
    reference_context = training[audit_fields]
    query_context = combined[audit_fields]
    for column in PRIOR_REF_COLUMNS.values():
        expanded = saved[column].explode().dropna().astype(int)
        ref = reference_context.loc[expanded.to_numpy()]
        queries = query_context.loc[expanded.index]
        assert ref["route_id"].ne(held_out).all()
        assert (ref["after_eval_year"].to_numpy() <= queries["as_of_year"].to_numpy()).all()
        assert (ref["route_id"].to_numpy() != queries["route_id"].to_numpy()).all()
        assert (ref["spatial_block_id"].to_numpy() != queries["spatial_block_id"].to_numpy()).all()
    # Check actual IDs against a separate recomputation on fixed queries from both time folds.
    sample_ids = [*training.index[::max(len(training) // 12, 1)], *scored.index[:3]]
    recalculated = compute_case_priors(combined.loc[sample_ids], training, top_k=25)
    for column in PRIOR_REF_COLUMNS.values():
        assert saved.loc[sample_ids, column].map(list).tolist() == recalculated[column].tolist()
    for mode in ("point_train", "quantile_subtrain"):
        shared = info["fit_details"]["M3-KG-STMTN"][mode]["shared"]
        assert shared["inner_case_prior_audit"]["outside_pool_rows"] == 0
        assert shared["full_fold_case_prior_audit"]["pci_fallback"]["max_outcome_year"] <= 2023


def test_bootstrap_rolling_and_conformal_tables(delivery):
    bootstrap = pd.read_csv(OUTPUT / "test_paired_bootstrap.csv")
    assert len(bootstrap) == 352
    assert set(zip(bootstrap["model"], bootstrap["reference"])) == set(map(tuple, CONFIG["comparisons"]))
    assert bootstrap["repeats"].eq(2_000).all() and bootstrap["seed"].eq(42).all()
    assert bootstrap["ci_low"].le(bootstrap["ci_high"]).all()

    rolling = pd.read_csv(OUTPUT / "rolling_origin_stability.csv")
    unified = rolling.loc[rolling["mode"].eq("unified_all_pci") & rolling["regime"].eq("all_operational")]
    assert unified.groupby("origin")["n"].unique().map(list).to_dict() == {2022: [11_742], 2023: [11_706], 2024: [11_706]}
    assert unified.groupby("origin")["model"].nunique().eq(6).all()
    assert set(delivery["rolling_2023_archive_verified"]) == {
        p for p in CONFIG["protected_manifests"] if p.endswith(("pred_s1_validation/manifest.json", "pred_s2_neural/manifest.json"))
    }

    loro = pd.read_csv(OUTPUT / "loro_route_generalization.csv")
    checks = loro.loc[loro["mode"].eq("unified_all_pci") & loro["regime"].eq("all_operational")]
    assert set(checks["scope"]) == {"route", "macro", "micro", "micro_bootstrap"}
    assert checks.loc[checks["scope"].eq("micro"), "n"].eq(11_706).all()
    assert len(checks.loc[checks["scope"].eq("route")]) == 7 * 6
    for (_, _, mode, _), cohort in loro.groupby(["split", "regime", "mode", "indicator"]):
        routes = set(cohort.loc[cohort["scope"].eq("route"), "route_id"])
        if mode == "pci_fallback":
            assert routes == {"G2518_YUNLUO", "G80_GUANGYUN", "S51_YUNLUO"}
        else:
            assert routes == set(CONFIG["loro"]["routes"])
        aggregate = cohort.loc[cohort["scope"].isin(["macro", "micro", "micro_bootstrap"])]
        assert aggregate["n_routes"].eq(len(routes)).all()

    intervals = pd.read_csv(OUTPUT / "test_interval_calibration.csv")
    assert set(intervals["nominal_coverage"]) == set(CONFIG["calibration_nominal_coverages"])
    assert intervals["picp"].between(0, 1).all() and intervals["mpiw"].between(0, 100).all()
    assert intervals["winkler"].ge(intervals["mpiw"]).all()
    counts, rates = intervals["non_nested_prev_count"], intervals["non_nested_prev_rate"]
    assert counts.ge(0).all() and counts.le(intervals["n"]).all() and counts.mod(1).eq(0).all()
    assert rates.between(0, 1).all()
    np.testing.assert_allclose(rates, counts / intervals["n"], rtol=0, atol=1e-15)
    assert counts.loc[intervals["nominal_coverage"].eq(.5) | intervals["method"].eq("raw")].eq(0).all()
    assert intervals.groupby(["model", "regime", "mode", "indicator", "method"])["nominal_coverage"].apply(
        lambda levels: levels.tolist() == sorted(CONFIG["calibration_nominal_coverages"])
    ).all()
    metrics = pd.read_csv(OUTPUT / "test_model_comparison.csv")
    keys = ["model", "mode", "indicator", "regime"]
    eighty = intervals.loc[intervals["nominal_coverage"].eq(.8)]
    for method in ("raw", "conformal"):
        saved = eighty.loc[eighty["method"].eq(method)].set_index(keys)
        point = metrics.set_index(keys)
        assert len(saved) == len(point)
        for statistic in ("picp", "mpiw", "winkler"):
            np.testing.assert_array_equal(saved.loc[point.index, statistic], point[f"{statistic}_{method}"])


def test_publication_figures_exist_and_png_dpi_is_600(delivery):
    specs = CONFIG["figures"]
    assert delivery["figures"]["missing_glyph_warnings"] == 0
    assert delivery["figures"]["font_family"] in {
        "PingFang SC", "PingFang HK", "Hiragino Sans GB", "Heiti TC", "STHeiti", "Arial Unicode MS", "Songti SC",
    }
    for stem in specs["stems"]:
        for ext in ("png", "pdf", "svg"):
            path = OUTPUT / specs["directory"] / f"{stem}.{ext}"
            assert path.stat().st_size > 0
            if ext == "png":
                with Image.open(path) as image:
                    assert image.info["dpi"] == pytest.approx((600, 600), abs=.02)


def test_subgroups_attribution_and_case_source_provenance(panel):
    subgroups = pd.read_csv(OUTPUT / "test_subgroup_robustness.csv")
    base = subgroups.loc[subgroups["mode"].eq("unified_all_pci") & subgroups["regime"].eq("all_operational")
                         & subgroups["model"].eq("M1+K1")]
    assert set(base.loc[base["subgroup"].eq("route"), "value"]) == set(CONFIG["loro"]["routes"])
    assert base.loc[base["subgroup"].eq("lane_role"), "n"].sum() == 11_706
    test = panel["test"]
    boundary, neighbors = test["is_structure_boundary_t"], test["gated_neighbor_count_t"]
    masks = {"boundary": boundary, "confirmed_interior": ~boundary & neighbors.gt(0),
             "unassessable": ~boundary & neighbors.eq(0)}
    assert sum(mask.astype(int) for mask in masks.values()).eq(1).all()
    counts = base.loc[base["subgroup"].eq("structure_boundary")].set_index("value")["n"]
    assert counts.sum() == 11_706 and counts.to_dict() == {name: mask.sum() for name, mask in masks.items()}
    nonstandard = ~test["is_standard_100m"]
    assert nonstandard.sum() == 38 and masks["unassessable"].loc[nonstandard].all()
    sensitivity = base.loc[base["subgroup"].eq("traffic_sensitivity")].set_index("value")["n"]
    assert sensitivity["all_test"] == 11_706
    assert sensitivity["excluding_traffic_suspected_outliers"] == 11_706 - panel["test"]["traffic_is_suspected_outlier"].sum()

    attributions = pd.read_csv(OUTPUT / "test_feature_attribution.csv")
    families = {"base", "k1_total", *CONFIG["attribution"]["k1_families"]}
    for _, frame in attributions.loc[attributions["feature"].isna()].groupby(["method", "mode", "indicator"]):
        assert set(frame["family"]) == families

    cases = pd.read_csv(OUTPUT / "test_case_trajectories.csv")
    historical = pd.concat(panel.values())
    for _, group in cases.groupby("segment_id"):
        assert sorted(group["year"]) == list(range(2020, 2026))
        actuals = historical.loc[historical["segment_id"].eq(group["segment_id"].iat[0])].set_index("as_of_year")
        recorded = group.set_index("year")
        np.testing.assert_allclose(recorded.loc[2020:2024, "observed_pci"], actuals.loc[2020:2024, "pci_standard_t"],
                                   rtol=0, atol=1e-12)
        assert recorded.at[2025, "source_record_id"] == actuals.at[2024, "target_source_record_id"]
        assert recorded.at[2025, "observed_pci"] == pytest.approx(actuals.at[2024, "target_pci_standard_t1"])


@pytest.mark.parametrize("path", CONFIG["protected_manifests"])
def test_no_protected_manifest_or_member_drift(path, delivery):
    seal = CONFIG["protected_manifests"][path]
    target = ROOT / path
    assert sha256_file(target) == seal["sha256"]
    data = json.loads(target.read_text("utf-8"))
    key = seal["key"]
    files = data[key] if key else data
    base = target.parent if key == "outputs_sha256" else ROOT
    assert len(files) == seal["members"]
    assert [f for f, digest in files.items() if sha256_file(base / f) != digest] == []
    assert delivery["protected_manifest_audit"][path]["drift"] == []
    if path == PANEL_MANIFEST:
        assert delivery["panel_split_digests_verified"] == data["split_digests"]
        assert delivery["panel_sha256_verified"] == data["sha256"][str(PANEL_PATH.relative_to(ROOT))]
