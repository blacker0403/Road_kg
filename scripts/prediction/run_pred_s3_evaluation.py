"""Fit only pre-test folds, then score the authorized 2024→2025 panel once."""

from __future__ import annotations

import json
import os
import platform
from functools import partial
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"

import numpy as np
import pandas as pd
import torch
import yaml
from threadpoolctl import threadpool_limits

from pavement_knowledge.evaluation.research_support import sha256_file
from pavement_knowledge.prediction.case_priors import (
    PRIOR_REF_COLUMNS, audit_case_prior_references, compute_case_priors,
)
from pavement_knowledge.prediction.conformal import BatchForecast, EmpiricalResidualQuantiles, QUANTILES, SplitConformalForecaster
from pavement_knowledge.prediction.evaluation import load_panel_split, score_forecasts, validation_predictions
from pavement_knowledge.prediction.models import MODE_INDICES
from pavement_knowledge.prediction.models.baselines import M0aPersistence, M0bStratifiedDrift, M0cRidgeAR
from pavement_knowledge.prediction.models.gbdt_dual_mode import DualModeGBDT
from pavement_knowledge.prediction.models.hybrid_ensemble import (
    BLEND_SHRINKAGE, WEIGHT_GRID, HybridEnsemble, fit_chronological_weights, split_hybrid_calibration,
)
from pavement_knowledge.prediction.models.kg_stmtn import KGSTMTNRegressor, K3Settings, NeuralSettings
from pavement_knowledge.prediction.normative import SUBINDICES, synthesize_pqi

if __package__:
    from . import pred_s3_analysis as analysis
    from .pred_s3_report import report_text
else:
    import pred_s3_analysis as analysis
    from pred_s3_report import report_text

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "configs/prediction/pred_s3_test_v1.yaml"
OUTPUT = ROOT / "results/research/performance_prediction/pred_s3_locked_test"
HYBRID = "M3+M1-Hybrid"
FIT_AUTHORIZATION = {"allow_validation_in_train": True}


def read_json(path):
    return json.loads(path.read_text("utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")


def verify_protection(config):
    manifests, audit, inputs = {}, {}, {}
    for relative, seal in config["protected_manifests"].items():
        path = ROOT / relative
        digest = sha256_file(path)
        if digest != seal["sha256"]:
            raise ValueError(f"Protected manifest changed: {relative}")
        content = manifests[relative] = read_json(path)
        key = seal["key"]
        entries = content if key is None else content[key]
        base = path.parent if key == "outputs_sha256" else ROOT
        drift = [name for name, expected in entries.items()
                 if not (base / name).is_file() or sha256_file(base / name) != expected]
        if drift or len(entries) != seal["members"]:
            raise ValueError(f"Protected manifest members differ: {relative}, drift={drift}")
        audit[relative] = {"sha256": digest, "members": len(entries), "drift": drift}
        if key in {"sha256", "outputs_sha256"}:
            inputs.update({str((base / name).relative_to(ROOT)): expected for name, expected in entries.items()})
        inputs[relative] = digest
    return manifests, audit, inputs


def scoring_features(rows):
    labels = rows.columns.str.startswith(("target_", "eval_only_")) | rows.columns.isin(
        ["eval_target_full_5", "after_eval_year"],
    )
    return rows.loc[:, ~labels]


def folds_for(pretest, origin, spec):
    calibration_year = spec["calibration_year"]
    subtrain = pretest.loc[pretest["as_of_year"].isin(spec["subtrain_years"])]
    calibration = pretest.loc[pretest["as_of_year"].eq(calibration_year)]
    point_train = pretest.loc[pretest["as_of_year"].isin([*spec["subtrain_years"], calibration_year])]
    if not (
        sorted(point_train["as_of_year"].unique()) == list(range(2020, origin))
        and calibration_year == origin - 1 and subtrain["after_eval_year"].max() == calibration_year
        and point_train["after_eval_year"].max() == origin
    ):
        raise ValueError(f"Invalid expanding chronological fold for {origin}→{origin + 1}")
    return point_train, subtrain, calibration


def fold_summary(rows):
    return {"rows": len(rows), "base_years": sorted(map(int, rows["as_of_year"].unique())),
            "max_outcome_year": int(rows["after_eval_year"].max()),
            "routes": sorted(rows["route_id"].unique()), "n_spatial_blocks": rows["spatial_block_id"].nunique()}


def factories(config, classical, neural, data, pred_s1, pred_s2):
    models = config["models"]
    if models.get(HYBRID, {}).get("kind") != "blend":
        raise ValueError("The locked hybrid recipe requires M3+M1-Hybrid")
    base = {
        "persistence": M0aPersistence,
        "drift": partial(M0bStratifiedDrift, classical["service_age_cutoffs"]),
        "ridge": partial(M0cRidgeAR, classical["ridge_alpha"]),
    }
    gbdt = {**classical["gbdt"], "backend": classical["backend"], "random_seed": classical["random_seed"]}
    settings = NeuralSettings(**neural["neural"])
    regularization = K3Settings(**neural["k3"])
    result = {}
    for name, design in models.items():
        kind = design["kind"]
        if kind == "blend":
            locked = pred_s2["hybrid_calibration"]
            if (name != HYBRID or design.get("neural") != "M3-KG-STMTN" or design.get("tree") != "M1+K1"
                    or not {design["neural"], design["tree"]}.issubset(models)
                    or len(WEIGHT_GRID) != locked["grid_points"] or BLEND_SHRINKAGE != locked["shrinkage"]
                    or classical["random_seed"] != locked["seed"]):
                raise ValueError(f"The locked hybrid recipe differs from Pred-S2: {name}")
            continue
        if kind in base:
            point = base[kind]
            quantiles = lambda make=point: EmpiricalResidualQuantiles(make())
        elif kind == "tree":
            point = partial(DualModeGBDT, tuple(design["groups"]), **gbdt)
            quantiles = partial(point, quantiles=QUANTILES)
        elif kind == "neural":
            point = partial(
                KGSTMTNRegressor, tuple(design["groups"]), settings=settings, device=neural["device"],
                random_seed=neural["random_seed"], case_prior_top_k=data["case_prior_top_k"],
                regularization=regularization if design["k3"] else None,
                adapter_width=neural["k4"]["adapter_width"] if design["k4"] else None,
            )
            quantiles = partial(point, quantile=True)
        else:
            raise ValueError(f"Unknown locked estimator kind: {kind}")
        if kind == "neural":
            locked = pred_s2["fit_details"][name]["point_train"]
            if ("shared" in locked) != design["k4"] or any(bool(v["tau"]) != design["k3"] for v in locked.values()):
                raise ValueError(f"Locked K3/K4 design differs for {name}")
            feature_names = {mode: columns for details in locked.values()
                             for mode, columns in details["feature_names"].items()}
        else:
            feature_names = pred_s1["feature_names"][name]
        instance = point()
        if any(instance.feature_names(mode) != feature_names[mode] for mode in MODE_INDICES):
            raise ValueError(f"Locked feature groups differ for {name}")
        result[name] = point, quantiles
    return result


def fit_models(names, factory, design, folds, seed, alpha):
    point_train, subtrain, calibration = folds
    fitted, durations, details = {}, {}, {}
    for name in names:
        started = perf_counter()
        if name == HYBRID:
            weight_fit, conformal_cal = split_hybrid_calibration(calibration, seed, **FIT_AUTHORIZATION)
            specs = design[name]
            neural, tree = specs["neural"], specs["tree"]
            oof_neural = factory[neural][0]()
            weights, counts = fit_chronological_weights(
                oof_neural, factory[tree][0](), subtrain, weight_fit, **FIT_AUTHORIZATION,
            )
            point = HybridEnsemble(fitted[neural].point_model, fitted[tree].point_model, weights)
            quantiles = HybridEnsemble(fitted[neural].quantile_model, fitted[tree].quantile_model, weights, quantile=True)
            fitted[name] = SplitConformalForecaster(point, quantiles, alpha).calibrate(
                point_train, subtrain, conformal_cal, **FIT_AUTHORIZATION,
            )
            details[name] = {
                "weight_estimation_point_subtrain": oof_neural.fit_summary,
                "seed": seed, "grid_points": len(WEIGHT_GRID), "shrinkage": BLEND_SHRINKAGE,
                "weight_fit": {**fold_summary(weight_fit), "block_ids": sorted(weight_fit["spatial_block_id"].unique())},
                "conformal_cal": {**fold_summary(conformal_cal), "block_ids": sorted(conformal_cal["spatial_block_id"].unique())},
                "weights": {f"{mode}/{index}": {"neural": w, "tree": 1 - w, "n": counts[mode, index]}
                            for (mode, index), w in weights.items()},
            }
        else:
            point_factory, quantile_factory = factory[name]
            point, quantiles = point_factory(), quantile_factory()
            fitted[name] = SplitConformalForecaster(point, quantiles, alpha).fit(*folds, **FIT_AUTHORIZATION)
            if isinstance(point, KGSTMTNRegressor):
                details[name] = {"point_train": point.fit_summary, "quantile_subtrain": quantiles.fit_summary}
        durations[name] = perf_counter() - started
        print(f"  {name} {durations[name]:.1f}s", flush=True)
    return fitted, {"folds": {name: fold_summary(fold) for name, fold in zip(
        ("point_train", "quantile_subtrain", "calibration"), folds,
    )}, "fit_seconds": durations, "fit_details": details}


def forecast(fitted, features, *, test=False):
    return {name: model.predict_frame(features, allow_frozen_test=test) for name, model in fitted.items()}


def archived_validation(rows, names, prior_paths, score_options):
    """Verify row identities and recompute metrics from the sealed Pred-S1/S2 archives."""
    columns = {"forecast": "point", "p50": "p50", "raw_p10": "raw_p10", "raw_p90": "raw_p90",
               "conformal_p10": "p10", "conformal_p90": "p90"}
    keys = ["regime", "mode", "indicator", "model"]
    forecasts, archived_scores = {}, []
    s1_models = {"M0a-Persistence", "M1-Base", "M1+K1"}
    for path, models in zip(prior_paths, [s1_models, set(names) - s1_models]):
        directory = path.parent
        scores = pd.read_csv(directory / "val_model_comparison.csv")
        archived_scores.append(scores.loc[scores["model"].isin(models)])
        archive = pd.read_parquet(directory / "val_predictions.parquet", filters=[("model", "in", sorted(models))])
        for name in sorted(models):
            saved = archive.loc[archive["model"].eq(name)].set_index("panel_row_id", drop=False)
            if not saved.index.is_unique or set(saved.index) != set(rows.index):
                raise ValueError(f"Archived validation IDs differ for {name}")
            saved = saved.loc[rows.index]
            saved["unavailable_subindices"] = saved["unavailable_subindices"].map(tuple)
            for output, source in (("base_year", "as_of_year"), ("segment_id", "segment_id"),
                                   ("route_id", "route_id"), ("source_record_id", "source_record_id"),
                                   ("prediction_mode", "input_mode"), ("spatial_block_id", "spatial_block_id")):
                if not saved[output].eq(rows[source]).all():
                    raise ValueError(f"Archived validation provenance differs for {name}/{output}")
            by_indicator = {}
            for indicator in (*SUBINDICES, "pqi"):
                fields = {f"{indicator}_{suffix}": target for suffix, target in columns.items()}
                predictions = saved.loc[saved[f"{indicator}_forecast"].notna(), list(fields)].rename(columns=fields)
                # The old row archives stored clipped points. Restore the exact diagnostic from their metric tables.
                by_indicator[indicator] = predictions.assign(unclipped_point=predictions["point"])
            forecasts[name] = BatchForecast(saved, by_indicator)
    recomputed, _ = score_forecasts(rows, forecasts, **score_options)
    archived = pd.concat(archived_scores).set_index(keys)
    recomputed = recomputed.set_index(keys)
    if not recomputed.index.is_unique or set(recomputed.index) != set(archived.index):
        raise ValueError("Archived validation metric cohorts differ")
    archived = archived.loc[recomputed.index]
    diagnostic = "unclipped_out_of_bounds_rate"
    recomputed[diagnostic] = archived[diagnostic]
    common = [name for name in recomputed if name in archived and name != "split"]
    np.testing.assert_allclose(recomputed[common].to_numpy(dtype=float), archived[common].to_numpy(dtype=float),
                               rtol=1e-10, atol=1e-12, equal_nan=True)
    return recomputed.reset_index()


def loro_outputs(test, fitted_routes, options, comparisons, top_k):
    by_model = {}
    route_metrics, audits = [], []
    for route, (pool, fitted, metadata) in fitted_routes.items():
        cohort = test.loc[test["route_id"].eq(route)]
        features = scoring_features(cohort)
        features = features.assign(**compute_case_priors(features, pool, top_k))
        metadata["scoring_cases"] = audit_case_prior_references(features, pool)
        metadata["scored_rows"] = len(cohort)
        predictions = forecast(fitted, features, test=True)
        scores, _ = score_forecasts(cohort, predictions, allow_frozen_test=True, **options)
        route_metrics.append(scores.assign(scope="route", route_id=route, n_routes=1))
        for model, prediction in predictions.items():
            by_model.setdefault(model, []).append(prediction)
        columns = ["panel_row_id", "split", *PRIOR_REF_COLUMNS.values()]
        audits.append(pd.concat([pool[columns], features[columns]]).assign(held_out_route=route))
    pooled = {
        model: BatchForecast(
            pd.concat([f.metadata for f in items]).loc[test.index],
            {index: pd.concat([f.by_indicator[index] for f in items if index in f.by_indicator]).sort_index()
             for index in (*SUBINDICES, "pqi")},
        ) for model, items in by_model.items()
    }
    if any(not item.metadata.index.is_unique for item in pooled.values()):
        raise ValueError("LORO scores must cover each route's transitions exactly once")
    micro, bootstrap = score_forecasts(test, pooled, allow_frozen_test=True, comparisons=comparisons, **options)
    scores = pd.concat(route_metrics, ignore_index=True)
    cohort_keys = ["split", "regime", "mode", "indicator"]
    keys = [*cohort_keys, "model"]
    sums = ["n", "n_spatial_blocks", "n_tail", "warning_positive_count"]
    means = list(scores.select_dtypes("number").columns.difference([*sums, "n_routes"]))
    grouped = scores.groupby(keys, sort=False)
    macro = pd.concat([grouped[means].mean(), grouped[sums].sum(min_count=1),
                       grouped["route_id"].nunique().rename("n_routes")], axis=1).reset_index()
    route_counts = scores.groupby(cohort_keys, sort=False)["route_id"].nunique().rename("n_routes")
    micro = micro.merge(route_counts, on=cohort_keys, how="left", validate="many_to_one")
    bootstrap = bootstrap.merge(route_counts, on=cohort_keys, how="left", validate="many_to_one")
    tables = [scores, macro.assign(scope="macro", route_id="all_routes"),
              micro.assign(scope="micro", route_id="all_routes"),
              bootstrap.assign(scope="micro_bootstrap", route_id="all_routes")]
    return pd.concat(tables, ignore_index=True), pd.concat(audits, ignore_index=True)


def main():
    started = perf_counter()
    config = yaml.safe_load(CONFIG_PATH.read_text("utf-8"))
    if config["stage"] != "Pred-S3" or (ROOT / config["output_dir"]).resolve() != OUTPUT:
        raise ValueError("Pred-S3 requires its own locked-test output directory")
    p1_path, p2_path = (ROOT / config[key] for key in ("pred_s1_config", "pred_s2_config"))
    classical, neural = (yaml.safe_load(path.read_text("utf-8")) for path in (p1_path, p2_path))
    data_config = ROOT / classical["dataset_config"]
    data = yaml.safe_load(data_config.read_text("utf-8"))
    manifests, protection, inputs = verify_protection(config)
    sealed = manifests[data["manifest"]]
    prior_paths = (ROOT / neural["pred_s1_manifest"], ROOT / neural["output_dir"] / "manifest.json")
    pred_s1, pred_s2 = (manifests[str(path.relative_to(ROOT))] for path in prior_paths)
    for prior, settings_path, settings in ((pred_s1, p1_path, classical), (pred_s2, p2_path, neural)):
        relative = str(settings_path.relative_to(ROOT))
        if (sha256_file(settings_path) != prior["inputs_sha256"][relative] or prior["settings"] != settings
                or prior["frozen_test_touched"] is not False
                or prior["panel_sha256_from_pred_s0"] != sealed["sha256"][data["panel"]]
                or prior["panel_split_digests_verified"] != {k: sealed["split_digests"][k] for k in ("train", "val")}):
            raise ValueError(f"Configuration or archive differs from its locked experiment: {relative}")
    if (any(sealed["checks"].values()) or data["base_years"] != sealed["base_years"]
            or set(config["origins"]) != {2022, 2023, 2024}
            or any(classical[k] != neural[k] for k in ("dataset_config", "random_seed", "interval_alpha", "bootstrap_resamples"))):
        raise ValueError("Pred-S3 requires the locked panel, chronology, seed, interval and bootstrap settings")
    early, middle, final = (config["origins"][year] for year in (2022, 2023, 2024))
    if (middle["subtrain_years"] != classical["subtrain_years"]
            or middle["calibration_year"] != classical["calibration_year"]
            or classical["validation_year"] != 2023 or final["score_split"] != "test"):
        raise ValueError("The configured origins disagree with the archived validation or locked test")

    def load(split, *, authorized=False):
        rows = load_panel_split(ROOT / data["panel"], split, expected_digest=sealed["split_digests"][split],
                                allow_frozen_test=authorized)
        if (len(rows) != sealed["splits"][split]["rows"] or sorted(rows["as_of_year"].unique()) != data["base_years"][split]
                or not rows["after_eval_year"].eq(rows["as_of_year"] + 1).all()):
            raise ValueError(f"Panel split years or row counts differ for {split}")
        return rows

    train, val = load("train"), load("val")
    pretest = pd.concat([train, val])
    top_k = data["case_prior_top_k"]
    pretest_cases = audit_case_prior_references(pretest, pretest)
    locked_folds = folds_for(pretest, 2024, final)
    if [len(fold) for fold in locked_folds] != [41_784, 30_078, 11_706]:
        raise ValueError("Unexpected locked test fitting population")
    routes = config["loro"]["routes"]
    if set(routes) != set(pretest["route_id"]) or len(routes) != 7:
        raise ValueError("LORO requires the seven separately identified routes")
    core = config["core_models"]
    options = {"seed": classical["random_seed"], "alpha": classical["interval_alpha"],
               "repeats": classical["bootstrap_resamples"]}
    seed, alpha = options["seed"], options["alpha"]
    torch.use_deterministic_algorithms(True)
    device = neural["device"]
    probe = torch.tensor([2., 3.], device=device, requires_grad=True)
    probe.square().sum().backward()
    if probe.device.type != device or probe.grad.cpu().tolist() != [4., 6.]:
        raise RuntimeError("The configured PyTorch device failed the deterministic gradient probe")
    factory = factories(config, classical, neural, data, pred_s1, pred_s2)
    middle_score = archived_validation(val, core, prior_paths, options)
    stage_times = {"protected_inputs_and_pretest_seconds": perf_counter() - started}
    print(f"Verified protected inputs and pre-test splits. PyTorch {torch.__version__} on {probe.device}.", flush=True)
    with threadpool_limits(limits=classical["gbdt"]["threads"]):
        print("Fitting all eleven locked models on 2020–2023.", flush=True)
        main_models, main_info = fit_models(list(config["models"]), factory, config["models"], locked_folds, seed, alpha)
        weight_blocks = main_info["fit_details"][HYBRID]["weight_fit"]["block_ids"]
        cal_blocks = main_info["fit_details"][HYBRID]["conformal_cal"]["block_ids"]
        if len(weight_blocks) != 226 or len(cal_blocks) != 226 or set(weight_blocks).intersection(cal_blocks):
            raise ValueError("The locked hybrid requires disjoint halves of the 452 calibration blocks")
        main_cal = locked_folds[2]
        hybrid_cal = main_cal.loc[main_cal["spatial_block_id"].isin(cal_blocks)]
        adjustment_grid = analysis.calibration_adjustments(
            main_models, main_cal, hybrid_cal, config["calibration_nominal_coverages"],
        )

        print("Fitting the 2022 rolling origin. The archived 2023 origin has been verified.", flush=True)
        first_folds = folds_for(pretest, 2022, early)
        first_models, early_info = fit_models(core, factory, config["models"], first_folds, seed, alpha)
        origin1 = train.loc[train["as_of_year"].eq(2022)]
        if len(origin1) != early["rows"] or len(val) != middle["rows"]:
            raise ValueError("Unexpected rolling-origin scoring population")
        first_score, _ = score_forecasts(origin1, forecast(first_models, scoring_features(origin1)), **options)
        del first_models

        fitted_routes = {}
        for route in routes:
            print(f"Fitting LORO with {route} held out.", flush=True)
            pool = pretest.loc[pretest["route_id"].ne(route)]
            if pool["route_id"].nunique() != 6:
                raise ValueError(f"LORO requires six training routes for {route}")
            pool = pool.assign(**compute_case_priors(pool, pool, top_k))
            audit = audit_case_prior_references(pool, pool)
            fitted, info = fit_models(core, factory, config["models"], folds_for(pool, 2024, final), seed, alpha)
            fitted_routes[route] = (pool, fitted, {**info, "pretest_cases": audit})

        stage_times["pretest_fit_calibrate_and_rolling_seconds"] = perf_counter() - started - sum(stage_times.values())
        scoring_started = perf_counter()
        print("All fitting and calibration finished. Reading the authorized frozen test row group.", flush=True)
        test = load("test", authorized=True)
        manifest_counts = sealed["splits"]["test"]
        counts = {
            "rows": len(test), "eval_target_full_5": int(test["eval_target_full_5"].sum()),
            "input_pci_fallback": int(test["input_mode"].eq("pci_fallback").sum()),
            "full_input_partial_target": int((test["input_mode"].eq("full_5") & ~test["eval_target_full_5"]).sum()),
            "spatial_blocks": test["spatial_block_id"].nunique(),
            "natural_regime": int(test["eval_only_is_natural_regime"].sum()),
        }
        if any(n != manifest_counts[k] for k, n in counts.items()) or counts["rows"] != final["rows"]:
            raise ValueError("Test cohort counts differ from the sealed manifest")
        test_cases = audit_case_prior_references(test, pretest)
        features = scoring_features(test)
        predictions = forecast(main_models, features, test=True)
        metrics, bootstrap = score_forecasts(test, predictions, allow_frozen_test=True,
                                             comparisons=config["comparisons"], absolute_mae_ci=True, **options)
        archive = validation_predictions(test, predictions, split="test", allow_frozen_test=True)
        archive["target_source_record_id"] = test.loc[archive["panel_row_id"], "target_source_record_id"].to_numpy()
        full = archive.loc[archive["prediction_mode"].eq("full_5")]
        if (len(archive) != 128_766 or archive.duplicated(["model", "panel_row_id"]).any()
                or not np.array_equal(full["pqi_forecast"], synthesize_pqi(*(full[f"{i}_forecast"] for i in SUBINDICES)))):
            raise ValueError("Archive row coverage or deterministic PQI aggregation is invalid")
        rolling = pd.concat([
            frame.assign(origin=year, forecast_window=f"{year}→{year + 1}", source=config["origins"][year]["source"],
                         point_train_base_years=f"2020–{year - 1}")
            for year, frame in ((2022, first_score), (2023, middle_score), (2024, metrics.loc[metrics["model"].isin(core)]))
        ], ignore_index=True)
        loro, loro_audit = loro_outputs(test, fitted_routes, options, config["loro"]["comparisons"], top_k)
        subgroup = analysis.subgroup_scores(test, predictions, config["subgroups"], options)
        intervals = analysis.calibration_curve(test, predictions, adjustment_grid, alpha)
        attribution = analysis.feature_attribution(test, features, main_models, config["attribution"], seed)
        cases = analysis.case_trajectories(pretest, test, archive, config["figures"]["case_model"])
        stage_times["test_scoring_and_analysis_seconds"] = perf_counter() - scoring_started

    _, final_protection, _ = verify_protection(config)
    if final_protection != protection:
        raise ValueError("Protected inputs changed during Pred-S3")
    code = ROOT / "src/pavement_knowledge/prediction"
    inputs.update({str(path.relative_to(ROOT)): sha256_file(path) for path in [
        CONFIG_PATH, p1_path, p2_path, data_config, Path(__file__).resolve(),
        Path(__file__).with_name("pred_s3_analysis.py"), Path(__file__).with_name("pred_s3_report.py"),
        *sorted(code.rglob("*.py")), ROOT / "src/pavement_knowledge/evaluation/research_support.py", ROOT / "uv.lock",
    ]})
    manifest = {
        "stage": "Pred-S3", "frozen_test_unsealed_authorized": True, "test_rows_loaded_after_all_fitting": True,
        "panel_sha256_verified": sealed["sha256"][data["panel"]], "panel_split_digests_verified": sealed["split_digests"],
        "models": list(main_models), "settings": config, "runtime": {
            "device": str(probe.device), "mps_cpu_fallback_enabled": False, "deterministic_algorithms": True,
            "machine": platform.machine(), "macos": platform.mac_ver()[0], "python": platform.python_version(),
            "packages": {name: version(name) for name in ("torch", "catboost", "numpy", "pandas", "pyarrow", "scikit-learn")},
        }, "scoring_options": options, "test_counts": counts, "test_prediction_rows": len(archive),
        "locked_test": main_info, "rolling_2022": early_info,
        "rolling_2023_archive_verified": [str(p.relative_to(ROOT)) for p in prior_paths],
        "loro": {route: info for route, (_, _, info) in fitted_routes.items()},
        "k2_panel_audit": {"pretest": pretest_cases, "test": test_cases},
        "protected_manifest_audit": protection, "inputs_sha256": inputs,
        "timings_seconds": stage_times,
    }
    tables = {"test_model_comparison": metrics, "test_paired_bootstrap": bootstrap,
              "rolling_origin_stability": rolling, "loro_route_generalization": loro,
              "test_subgroup_robustness": subgroup, "test_interval_calibration": intervals,
              "test_feature_attribution": attribution, "test_case_trajectories": cases}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=OUTPUT) as temporary:
        staging = Path(temporary)
        for name, table in tables.items():
            table.to_csv(staging / f"{name}.csv", index=False)
        archive.to_parquet(staging / "test_predictions.parquet", index=False, compression="zstd")
        loro_audit.to_parquet(staging / "loro_fold_audit.parquet", index=False, compression="zstd")
        write_json(staging / "calibration_adjustments.json", adjustment_grid)
        (staging / "pred_s3_report.md").write_text(report_text(tables, manifest), "utf-8")
        stage_times["evaluation_total_seconds"] = perf_counter() - started
        files = sorted(staging.iterdir())
        manifest["outputs_sha256"] = {path.name: sha256_file(path) for path in files}
        write_json(staging / "manifest.json", manifest)
        for path in (*files, staging / "manifest.json"):
            path.replace(OUTPUT / path.name)
    unified = metrics.loc[metrics["mode"].eq("unified_all_pci") & metrics["regime"].eq("all_operational")]
    print(unified[["model", "n", "mae", "rmse", "picp_conformal", "winkler_conformal"]].to_string(index=False), flush=True)
    print(f"Wrote {len(archive):,} predictions and {len(bootstrap)} paired intervals to {OUTPUT.relative_to(ROOT)}.", flush=True)


if __name__ == "__main__":
    main()
