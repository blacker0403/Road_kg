"""Reproduce the sealed forecasts and package the read-only Pred-S4 delivery."""

from __future__ import annotations

import json
import os
import pickle
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"

import duckdb
import numpy as np
import pandas as pd
import torch
import yaml
from threadpoolctl import threadpool_limits

from pavement_knowledge.evaluation.research_support import sha256_file
from pavement_knowledge.prediction.case_priors import PRIOR_REF_COLUMNS, audit_case_prior_references, compute_case_priors
from pavement_knowledge.prediction.conformal import SplitConformalForecaster
from pavement_knowledge.prediction.evaluation import load_panel_split
from pavement_knowledge.prediction.models.hybrid_ensemble import (
    HybridEnsemble, fit_chronological_weights, split_hybrid_calibration,
)
from pavement_knowledge.prediction.normative import SUBINDICES
from pavement_knowledge.prediction.panel_builder import (
    CONTEXT_SQL, INDEX_COLUMNS, INSPECTION_MATCHES_SQL, KEY, _add_history, _record_ids,
    _select_annual_inspections, add_spatial_features,
)
from pavement_knowledge.prediction.service import (
    HISTORICAL_SNAPSHOT, RULE_INPUTS, SNAPSHOT, TRAJECTORIES, TRAJECTORY_COLUMNS, PredictionService,
)

if __package__:
    from .run_pred_s1_validation import markdown_table
    from .run_pred_s3_evaluation import factories, fit_models, folds_for, fold_summary, scoring_features
else:
    from run_pred_s1_validation import markdown_table
    from run_pred_s3_evaluation import factories, fit_models, folds_for, fold_summary, scoring_features

ROOT = Path(__file__).resolve().parents[2]
CONFIG = "configs/prediction/pred_s4_delivery_v1.yaml"
EXPERIMENTS = Path("results/research/performance_prediction")
OUTPUT = EXPERIMENTS / "pred_s4_delivery"
S1 = EXPERIMENTS / "pred_s1_validation"
S2 = EXPERIMENTS / "pred_s2_neural"
S3 = EXPERIMENTS / "pred_s3_locked_test"
S3_CONFIG = "configs/prediction/pred_s3_test_v1.yaml"
HYBRID = "M3+M1-Hybrid"
NEURAL = "M3-KG-STMTN"
TREE = "M1+K1"
SEED = 42
ATOL = 1e-5


def read_json(path):
    return json.loads(path.read_text("utf-8"))


def read_yaml(path):
    return yaml.safe_load(path.read_text("utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")


def verify_protection(root, config):
    """Enforce the same six seals as Pred-S3 and both sides of the Pred-S3 seal."""
    seals = config["protected_manifests"]
    keys = set(read_yaml(root / S3_CONFIG)["protected_manifests"]) | {str(S3 / "manifest.json")}
    if set(seals) != keys:
        raise ValueError("Pred-S4 requires all seven protected manifests")
    manifests, audit, inputs = {}, {}, {}
    for relative, seal in seals.items():
        path = root / relative
        digest = sha256_file(path)
        if digest != seal["sha256"]:
            raise ValueError(f"Protected manifest changed: {relative}")
        manifests[relative] = manifest = read_json(path)
        selectors = seal["key"]
        entries = {}
        for key in selectors if isinstance(selectors, list) else [selectors]:
            contents = manifest if key is None else manifest[key]
            base = path.parent.relative_to(root) if key == "outputs_sha256" else Path(".")
            entries.update({str(base / name): expected for name, expected in contents.items()})
        drift = []
        for name, expected in entries.items():
            if name not in inputs:
                candidate = root / name
                inputs[name] = sha256_file(candidate) if candidate.is_file() else None
            if inputs[name] != expected:
                drift.append(name)
        if drift or len(entries) != seal["members"]:
            raise ValueError(f"Protected manifest members differ: {relative}, drift={drift}")
        audit[relative] = {"sha256": digest, "members": len(entries), "drift": drift}
        inputs[relative] = digest

    # S1/S2 sealed their six outputs. Their older code hashes are historical versions.
    # Any difference in those inputs must be accounted for by the exact Pred-S3 seal.
    s3_inputs = manifests[str(S3 / "manifest.json")]["inputs_sha256"]
    for directory in (S1, S2):
        relative = str(directory / "manifest.json")
        superseded = {}
        for name, historical in manifests[relative]["inputs_sha256"].items():
            if name not in inputs:
                inputs[name] = sha256_file(root / name)
            current = inputs[name]
            if current != historical:
                if current != s3_inputs.get(name):
                    raise ValueError(f"Unaccounted historical input change: {relative}, {name}")
                superseded[name] = {"historical_sha256": historical, "pred_s3_sha256": current}
        audit[relative]["historical_input_versions"] = superseded
    return manifests, audit, inputs


def fit_validation_models(factory, folds, alpha):
    """Pred-S1/S2 fit authorization is deliberately narrower than the locked-test fit."""
    train, subtrain, calibration = folds
    fitted = {
        name: SplitConformalForecaster(point(), quantile(), alpha).fit(train, subtrain, calibration)
        for name, (point, quantile) in factory.items()
        if name in (NEURAL, TREE, "M0a-Persistence")
    }
    weight_fit, conformal_cal = split_hybrid_calibration(calibration, SEED)
    weights, counts = fit_chronological_weights(factory[NEURAL][0](), factory[TREE][0](), subtrain, weight_fit)
    neural, tree = fitted[NEURAL], fitted[TREE]
    fitted[HYBRID] = SplitConformalForecaster(
        HybridEnsemble(neural.point_model, tree.point_model, weights),
        HybridEnsemble(neural.quantile_model, tree.quantile_model, weights, quantile=True),
        alpha,
    ).calibrate(train, subtrain, conformal_cal)
    hybrid = {
        name: {**fold_summary(fold), "block_ids": sorted(fold["spatial_block_id"].unique())}
        for name, fold in (("weight_fit", weight_fit), ("conformal_cal", conformal_cal))
    }
    hybrid["weights"] = {
        f"{mode}/{index}": {"neural": w, "tree": 1 - w, "n": counts[mode, index]}
        for (mode, index), w in weights.items()
    }
    return fitted, {
        "folds": {name: fold_summary(fold) for name, fold in zip(
            ("point_train", "quantile_subtrain", "calibration"), folds,
        )},
        "fit_details": {HYBRID: hybrid},
    }


def verify_hybrid_split(actual, locked, block_count):
    for key in ("weight_fit", "conformal_cal"):
        if actual[key]["block_ids"] != locked[key]["block_ids"] or actual[key]["n_spatial_blocks"] != block_count:
            raise ValueError(f"Hybrid {key} differs from the sealed {block_count}-block fold")
    if set(actual["weight_fit"]["block_ids"]) & set(actual["conformal_cal"]["block_ids"]):
        raise ValueError("Hybrid weight and interval blocks overlap")
    if actual["weights"] != locked["weights"]:
        raise ValueError("Hybrid weights differ from the sealed weights")


def serialize_cpu_bundle(staging, origin, fitted):
    # The hybrid shares these exact fitted estimator instances.
    neural = fitted[NEURAL]
    for estimator in (neural.point_model, neural.quantile_model):
        for _, module in estimator.fitted.values():
            if next(module.parameters()).device.type != "mps":
                raise ValueError("Neural training must take place on MPS")
            module.to("cpu").eval()
        estimator.device = torch.device("cpu")
    if any(model.latest_observed_year_ != origin for model in fitted.values()):
        raise ValueError(f"Unexpected model cutoff for {origin}")
    path = staging / f"runtime_models_{origin}.pkl"
    with path.open("wb") as handle:
        pickle.dump(fitted, handle, protocol=pickle.HIGHEST_PROTOCOL)
    with path.open("rb") as handle:
        return pickle.load(handle)


def verify_parity(fitted, rows, archive_paths, *, frozen):
    """Check the deserialized CPU bundle against every archived row and interval."""
    columns = {"point": "forecast", "p10": "conformal_p10", "p50": "p50", "p90": "conformal_p90"}
    features = scoring_features(rows)
    parity = {}
    for name, model in fitted.items():
        archive_path = archive_paths[name]
        saved = pd.read_parquet(archive_path, filters=[("model", "==", name)]).set_index("panel_row_id")
        if not saved.index.is_unique or set(saved.index) != set(features.index):
            raise ValueError(f"Archived row IDs differ for {name} in {archive_path}")
        saved = saved.loc[features.index]
        forecast = model.predict_frame(features, allow_frozen_test=frozen)
        if not (
            saved["segment_id"].eq(forecast.metadata["segment_id"]).all()
            and saved["base_year"].eq(forecast.metadata["as_of_year"]).all()
            and saved["prediction_mode"].eq(forecast.metadata["prediction_mode"]).all()
        ):
            raise ValueError(f"Archived row identities or modes differ for {name}")
        errors = {}
        for indicator in (*SUBINDICES, "pqi"):
            estimated = forecast.by_indicator[indicator].reindex(saved.index)
            errors[indicator] = {}
            for column, suffix in columns.items():
                expected = saved[f"{indicator}_{suffix}"].to_numpy(dtype=float)
                actual = estimated[column].to_numpy(dtype=float)
                np.testing.assert_allclose(actual, expected, atol=ATOL, rtol=0, equal_nan=True,
                                           err_msg=f"{name} {indicator} {column} in {archive_path}")
                valid = np.isfinite(expected)
                errors[indicator][column] = float(np.max(np.abs(actual[valid] - expected[valid])))
        maximum = max(error for indicator in errors.values() for error in indicator.values())
        parity[name] = {
            "rows": len(saved), "max_abs_error": maximum, "by_indicator_and_field": errors,
            "archive": str(archive_path.relative_to(ROOT)),
        }
        print(f"  {name}: {len(saved):,} CPU rows, max |Δ| = {maximum:.3g}", flush=True)
    return parity


def build_runtime(staging, config, manifests):
    s1, s2, s3 = (manifests[str(path / "manifest.json")] for path in (S1, S2, S3))
    locked = read_yaml(ROOT / S3_CONFIG)
    classical, neural = s1["settings"], s2["settings"]
    if classical["random_seed"] != SEED or neural["random_seed"] != SEED or neural["device"] != "mps":
        raise ValueError("Pred-S4 requires the sealed MPS and seed settings")
    data = read_yaml(ROOT / classical["dataset_config"])
    sealed = manifests[data["manifest"]]
    if any(sealed["checks"].values()):
        raise ValueError("Pred-S0 panel checks failed")
    alpha = classical["interval_alpha"]
    names = [name for name in locked["models"] if name in config["supported_models"]]
    if set(names) != set(config["supported_models"]):
        raise ValueError("Every deployed model must have a sealed experiment recipe")
    factory = factories(locked, classical, neural, data, s1, s2)

    def load(split):
        return load_panel_split(ROOT / data["panel"], split, allow_frozen_test=split == "test",
                                expected_digest=sealed["split_digests"][split])

    torch.use_deterministic_algorithms(True)
    torch.manual_seed(SEED)
    probe = torch.ones(1, device="mps:0", requires_grad=True)
    probe.square().sum().backward()
    if probe.device != torch.device("mps:0") or probe.grad.item() != 2.0:
        raise RuntimeError("Deterministic MPS gradient probe failed")

    train = load("train")
    fitting, parity = {}, {}
    with threadpool_limits(limits=classical["gbdt"]["threads"]):
        print("Fitting 2023-cutoff models on train only (base years 2020–2022).", flush=True)
        models, fitting[2023] = fit_validation_models(factory, folds_for(train, 2023, locked["origins"][2023]), alpha)
        hybrid = fitting[2023]["fit_details"][HYBRID]
        verify_hybrid_split(hybrid, s2["hybrid_calibration"] | {"weights": s2["ensemble_weights"]}, 227)
        models = serialize_cpu_bundle(staging, 2023, models)
        validation = load("val")
        print("Verifying all 2023→2024 forecasts from the CPU bundle.", flush=True)
        parity[2023] = verify_parity(
            models, validation,
            {name: ROOT / (S1 if name in ("M0a-Persistence", TREE) else S2) / "val_predictions.parquet"
             for name in names},
            frozen=False,
        )
        del models

        print("Fitting 2024-cutoff models on train and validation (base years 2020–2023).", flush=True)
        folds = folds_for(pd.concat([train, validation]), 2024, locked["origins"][2024])
        models, fitting[2024] = fit_models(names, factory, locked["models"], folds, SEED, alpha)
        hybrid = fitting[2024]["fit_details"][HYBRID]
        verify_hybrid_split(hybrid, s3["locked_test"]["fit_details"][HYBRID], 226)
        models = serialize_cpu_bundle(staging, 2024, models)
        test = load("test")
        print("Verifying all 2024→2025 forecasts from the CPU bundle.", flush=True)
        parity[2024] = verify_parity(
            models, test, {name: ROOT / S3 / "test_predictions.parquet" for name in names}, frozen=True,
        )
    return pd.concat([train, validation, test]), fitting, parity, {
        "training_device": str(probe.device), "inference_device": "cpu",
        "deterministic_algorithms": torch.are_deterministic_algorithms_enabled(),
        "seed": SEED, "torch": torch.__version__, "test_rows_loaded_after_all_fitting": True,
    }


def build_operational(staging, panel, data):
    years = (2023, 2024, 2025)
    minimum = data["min_inspection_coverage_ratio"]
    with duckdb.connect(str(ROOT / data["database"]), read_only=True) as db:
        matches = db.execute(INSPECTION_MATCHES_SQL, [2020, max(years)]).df()
        annual, winners, selection = _select_annual_inspections(matches, minimum)
        bases = annual.loc[annual["evaluation_year"].isin(years)]
        db.register("prediction_bases", bases)
        db.register("prediction_inspection_winners", winners)
        context = db.execute(CONTEXT_SQL).df()

    annual = annual.assign(input_mode=np.where(annual[INDEX_COLUMNS].notna().all(axis=1), "full_5", "pci_fallback"))
    trajectory = annual.rename(columns={
        **{f"{name}_t": name for name in SUBINDICES}, "eval_only_pqi_t": "pqi",
    })[list(TRAJECTORY_COLUMNS)].sort_values(["segment_id", "evaluation_year"])
    history = _add_history(annual.drop(columns=["pci_repaired_t", "seg_insp_map_id", "source_coverage_ratio"]))
    current = history.loc[history["evaluation_year"].isin(years)].merge(context, on=KEY, validate="one_to_one")
    current = add_spatial_features(current.assign(
        as_of_year=current["evaluation_year"], panel_row_id=pd.Series(pd.NA, index=current.index, dtype="Int32"),
        patch_gap_t=current["pci_repaired_t"] - current["pci_standard_t"],
        mask_pssi_t=current["pssi_t"].notna(), is_main_driving_lane=current["lane_code"].isin(("A", "B")),
        spatial_block_id=[
            f"{route}_KM{int(stake // 1000):04d}" for route, stake in zip(current["route_id"], current["start_stake_m"])
        ],
    ))
    source_fields = [
        "source_record_id", "distress_source_record_id", "route_source_record_id", "traffic_source_record_id",
        "structure_source_record_ids", "maint_source_record_ids", "history_source_record_ids_le_t",
        "neighbor_source_record_ids_t",
    ]
    current["source_record_ids"] = [
        _record_ids(*values) for values in current[source_fields].itertuples(index=False, name=None)
    ]
    current = scoring_features(current).sort_values(["as_of_year", "segment_id"]).reset_index(drop=True)
    current_keys = pd.MultiIndex.from_frame(current[KEY])
    scored_keys = pd.MultiIndex.from_frame(panel.loc[panel["as_of_year"].isin(years), KEY])
    if len(current) != len(bases) or not scored_keys.isin(current_keys).all():
        raise ValueError("Canonical bases, feature contexts and sealed scoring rows disagree")

    source_year = annual.set_index("source_record_id")["evaluation_year"].to_dict()
    source_segment = annual.set_index("source_record_id")["segment_id"].to_dict()
    grid = ["route_id", "direction_code", "lane_code", "evaluation_year"]
    spans = annual.sort_values([*grid, "start_stake_m"])
    previous_end = spans.groupby(grid)["end_stake_m"].shift()
    selection_checks = {
        "duplicate_trajectory_segment_years": int(trajectory.duplicated(KEY).sum()),
        "duplicate_source_record_ids": int(trajectory["source_record_id"].duplicated().sum()),
        "overlapping_canonical_segments": int(spans["start_stake_m"].lt(previous_end).sum()),
        "noncanonical_or_low_coverage_rows": int((
            ~annual["is_canonical_non_overlapping_grid"] | annual["inspection_coverage_ratio"].lt(minimum)
        ).sum()),
        "missing_base_year_rows": len(bases) - len(current),
    }
    if any(selection_checks.values()):
        raise ValueError(f"Canonical inspection selection failed: {selection_checks}")

    # Build spatial context using all base-year observations before removing scored rows.
    unscored = current.loc[~current_keys.isin(scored_keys)]
    snapshots, audits = {}, {}
    for year in years:
        cohort = unscored.loc[unscored["as_of_year"].eq(year)].reset_index(drop=True)
        pool = panel.loc[panel["after_eval_year"].le(year)]
        snapshots[year], audits[year] = add_audited_case_priors(
            cohort, pool, year, data["case_prior_top_k"], source_year, source_segment,
        )

    operational = snapshots.pop(2025)
    operational_audit = audits.pop(2025)
    if operational.empty:
        raise ValueError("No canonical observations found for the 2025 operational snapshot")
    historical = pd.concat(snapshots.values(), ignore_index=True)
    operational.to_parquet(staging / SNAPSHOT, index=False, compression="zstd")
    historical.to_parquet(staging / HISTORICAL_SNAPSHOT, index=False, compression="zstd")
    trajectory.to_parquet(staging / TRAJECTORIES, index=False, compression="zstd")
    return {
        **operational_audit,
        "trajectory_rows": len(trajectory), "trajectory_year_counts": trajectory["evaluation_year"].value_counts().sort_index().to_dict(),
        "nonstandard_length_canonical_units_2025": int((~operational["is_standard_100m"]).sum()),
        "observation_selection": selection, "checks": selection_checks | operational_audit["checks"],
    }, {
        "artifact": HISTORICAL_SNAPSHOT, "rows": len(historical), "by_year": audits,
    }


def add_audited_case_priors(current, pool, year, top_k, source_year, source_segment):
    prior = compute_case_priors(current, pool, top_k=top_k)
    current = current.assign(**prior)
    case_audit = audit_case_prior_references(current, pool)
    checks = {
        "missing_pci_or_provenance": int((
            current["pci_standard_t"].isna() | current["source_record_ids"].map(len).eq(0)
        ).sum()),
        "future_traffic_rows": int(current["traffic_year"].gt(year).sum()),
        "future_maintenance_source_rows": int(current["maint_max_source_year_t"].gt(year).sum()),
        "future_maintenance_conflict_rows": int(current["maint_max_conflict_year_t"].gt(year).sum()),
        "wrong_year_spatial_references": sum(
            source_year.get(source) != year for ids in current["neighbor_source_record_ids_t"] for source in ids
        ),
        "wrong_segment_or_future_history_references": sum(
            source_segment.get(source) != segment or source_year[source] > year
            for segment, ids in zip(current["segment_id"], current["history_source_record_ids_le_t"]) for source in ids
        ),
        "lag_year_errors": sum(
            int((current[f"lag{lag}_evaluation_year"].notna() & current[f"lag{lag}_evaluation_year"].ne(year - lag)).sum())
            for lag in (1, 2)
        ),
        "target_or_evaluation_only_columns": sum(name.startswith(("target_", "eval_only_")) for name in current),
        "excess_case_prior_references": sum(
            int(current[name].map(len).gt(top_k).sum()) for name in PRIOR_REF_COLUMNS.values()
        ),
    }
    if any(checks.values()):
        raise ValueError(f"{year} prediction feature leakage or integrity errors: {checks}")
    return current, {
        "as_of_year": year, "rows": len(current), "routes": int(current["route_id"].nunique()),
        "input_modes": current["input_mode"].value_counts().to_dict(),
        "checks": checks,
        "case_prior_audit": {"reference_pool_rows": len(pool), "violations": 0, **case_audit},
        "availability_date_verified": False,
    }


def thesis_table(staging, name, data, markdown):
    data.to_csv(staging / f"thesis_table_{name}.csv", index=False)
    (staging / f"thesis_table_{name}.md").write_text(markdown + "\n", "utf-8")


def compare_rows(table, mode="unified_all_pci", indicator="pci_standard", regime="all_operational"):
    return table.loc[table["mode"].eq(mode) & table["indicator"].eq(indicator) & table["regime"].eq(regime)]


def write_thesis_tables(staging, metrics, pairs, rolling, loro, subgroups, calibration):
    unified = compare_rows(metrics).set_index("model")
    pqi = compare_rows(metrics, "full_5", "pqi").set_index("model")
    fallback = compare_rows(metrics, "pci_fallback").set_index("model")
    natural = compare_rows(metrics, regime="natural_evolution").set_index("model")
    headline = pd.DataFrame({
        "统一 PCI MAE": unified["mae"], "统一 PCI RMSE": unified["rmse"],
        "统一 PCI R²": unified["r2"], "自然演变 PCI MAE": natural["mae"],
        "完整五项 PQI MAE": pqi["mae"], "降级 PCI MAE": fallback["mae"],
        "统一 PCI 80% PICP": unified["picp_conformal"],
    }).rename_axis("模型").reset_index()
    thesis_table(staging, "main_dual_mode", metrics.assign(forecast_window="2024→2025"), "\n\n".join([
        "# 锁定测试的双模式主结果（2024→2025）",
        f"统一 PCI 为 n = {unified['n'].iat[0]:,}，完整五项标签为 n = {pqi['n'].iat[0]:,}，"
        f"降级 PCI 为 n = {fallback['n'].iat[0]:,}，自然演变统一 PCI 为 n = {natural['n'].iat[0]:,}。"
        "MAE 和 RMSE 的单位为指标分，PICP 为经验覆盖率。",
        markdown_table(headline),
        "CSV 保留原始精度、样本量、空间块数、等级与预警评价、尾部误差、区间宽度和 Winkler 分数。"
        "[锁定测试逐指标表](../pred_s3_locked_test/test_model_comparison.csv)",
    ]))
    designs = {
        "K1": (TREE, "M1-Base"), "K2": ("M1+K1+K2", TREE),
        "K3": (NEURAL, "M3-NoK3"), "K4": ("M3-NoK3", "M3-NoK3-NoK4"),
    }
    validation_files = {
        S1 / "val_paired_bootstrap.csv": ("K1", "K2"),
        S2 / "val_k3_k4_ablation_bootstrap.csv": ("K3", "K4"),
    }
    selected = []
    for source, keys in (*validation_files.items(), (S3 / "test_paired_bootstrap.csv", tuple(designs))):
        table = pairs if source.parent == S3 else pd.read_csv(ROOT / source)
        window = "2024→2025" if source.parent == S3 else "2023→2024"
        for key in keys:
            model, ref = designs[key]
            selected.append(table.loc[table["model"].eq(model) & table["reference"].eq(ref)].assign(
                knowledge=key, forecast_window=window, source=str(source),
            ))
    ablation = pd.concat(selected, ignore_index=True)
    summary = ablation.loc[
        ablation["regime"].eq("all_operational") & ablation["error"].eq("mae")
        & (ablation["mode"].isin(["unified_all_pci", "pci_fallback"]) | ablation["indicator"].eq("pqi"))
    ].copy()
    summary["95% CI"] = [f"[{r.ci_low:+.4f}, {r.ci_high:+.4f}]" for r in summary.itertuples()]
    summary["评价指标"] = summary["mode"].map({"unified_all_pci": "统一 PCI", "pci_fallback": "降级 PCI", "full_5": "完整五项 PQI"})
    summary = summary[["forecast_window", "knowledge", "评价指标", "n", "error_reduction", "95% CI"]].rename(
        columns={"forecast_window": "时间窗", "knowledge": "知识成分", "error_reduction": "MAE 降幅（分）"},
    )
    thesis_table(staging, "knowledge_ablation", ablation, "\n\n".join([
        "# K1–K4 知识消融与配对 Bootstrap",
        "增量以基线误差减加入该知识成分后的误差计。采用 1 km 空间块成对重抽样，95% 区间为逐项估计。"
        "K2 将结构门控邻域与异路线案例先验作为整体比较。CSV 给出各配对模型、统计口径、种子和抽样次数。",
        markdown_table(summary),
        "[Pred-S1 配对结果](../pred_s1_validation/val_paired_bootstrap.csv) · "
        "[Pred-S2 消融](../pred_s2_neural/val_k3_k4_ablation_bootstrap.csv) · "
        "[Pred-S3 配对结果](../pred_s3_locked_test/test_paired_bootstrap.csv)",
    ]))

    diagnostics = {
        "rolling_origin_stability": rolling, "loro_route_generalization": loro,
        "test_subgroup_robustness": subgroups, "test_interval_calibration": calibration,
    }
    robust = pd.concat(
        [frame.assign(analysis=name, source_file=str(S3 / f"{name}.csv")) for name, frame in diagnostics.items()],
        ignore_index=True,
    )
    rolled = compare_rows(rolling).pivot(index="model", columns="forecast_window", values="mae").reset_index()
    routes = compare_rows(loro)
    route_scores = routes.loc[routes["scope"].ne("micro_bootstrap")]
    cross = route_scores.loc[route_scores["scope"].eq("route")].pivot(index="route_id", columns="model", values="mae")
    aggregate = route_scores.loc[route_scores["route_id"].eq("all_routes")].pivot(index="scope", columns="model", values="mae")
    cross = pd.concat([cross, aggregate]).rename_axis("路线或汇总").reset_index()
    selected_groups = compare_rows(subgroups)
    groups = selected_groups.loc[
        selected_groups["model"].eq(TREE) & selected_groups["subgroup"].isin(
            ["lane_role", "structure_category", "structure_boundary", "traffic_sensitivity"]
        ), ["subgroup", "value", "n", "n_spatial_blocks", "mae", "picp_conformal"],
    ].rename(columns={"subgroup": "分层", "value": "子组", "n_spatial_blocks": "空间块", "picp_conformal": "80% PICP"})
    thesis_table(staging, "spatiotemporal_robustness", robust, "\n\n".join([
        "# 时间稳定性、跨路泛化及子组稳健性",
        "## 扩展训练窗的统一 PCI MAE（分）",
        markdown_table(rolled.rename(columns={"model": "模型"})),
        "## 七路留一评估的统一 PCI MAE（分）",
        markdown_table(cross),
        "## M1+K1 的锁定测试子组",
        markdown_table(groups),
        "CSV 还包含各折分母、宏／微平均、留一路配对区间以及各名义覆盖率的原始和共形校准结果。"
        "[滚动起点](../pred_s3_locked_test/rolling_origin_stability.csv) · "
        "[留一路](../pred_s3_locked_test/loro_route_generalization.csv) · "
        "[子组](../pred_s3_locked_test/test_subgroup_robustness.csv) · "
        "[区间校准](../pred_s3_locked_test/test_interval_calibration.csv)",
    ]))
    return unified, pqi, fallback, ablation, routes


def write_thesis_pack(staging, panel_manifest, locked, operational, historical, parity):
    def read_table(name):
        return pd.read_csv(ROOT / S3 / f"{name}.csv")

    metrics, pairs, rolling, loro, subgroups, calibration = (
        read_table(name) for name in ("test_model_comparison", "test_paired_bootstrap", "rolling_origin_stability",
                                      "loro_route_generalization", "test_subgroup_robustness", "test_interval_calibration")
    )
    unified, pqi, fallback, ablation, routes = write_thesis_tables(staging, metrics, pairs, rolling, loro, subgroups, calibration)
    counts = locked["test_counts"]
    natural = compare_rows(metrics, regime="natural_evolution").set_index("model")
    micro = routes.loc[routes["scope"].eq("micro")].set_index("model")
    cross_test = routes.loc[
        routes["scope"].eq("micro_bootstrap") & routes["model"].eq(TREE) & routes["reference"].eq("M1-Base")
        & routes["error"].eq("mae")
    ].iloc[0]
    val1 = compare_rows(pd.read_csv(ROOT / S1 / "val_model_comparison.csv")).set_index("model")
    val2 = compare_rows(pd.read_csv(ROOT / S2 / "val_model_comparison.csv")).set_index("model")
    cases = read_table("test_case_trajectories")
    case_counts = cases.groupby("prediction_mode")["selection_candidates"].first()
    case_years = cases.groupby("prediction_mode")["year"].count()
    attribution = read_table("test_feature_attribution")[["mode", "n"]].drop_duplicates().set_index("mode")["n"]
    if not attribution.index.is_unique or set(attribution.index) != {"full_5", "pci_fallback"}:
        raise ValueError("The sealed feature attribution must identify one sample size per mode")
    rolling_counts = compare_rows(rolling).groupby("forecast_window")["n"].first()

    def effect(stage, knowledge, mode="unified_all_pci", indicator="pci_standard"):
        group = compare_rows(ablation, mode, indicator)
        row = group.loc[group["forecast_window"].eq(stage) & group["knowledge"].eq(knowledge) & group["error"].eq("mae")].iloc[0]
        return f"{row.error_reduction:+.4f} [{row.ci_low:+.4f}, {row.ci_high:+.4f}]"

    counts_by_mode = (
        f"统一 PCI {counts['rows']:,}，完整五项标签 {counts['eval_target_full_5']:,}，"
        f"降级 PCI {counts['input_pci_fallback']:,}"
    )
    figures = {
        "fig1": ("锁定测试的统一 PCI、双模式及五项分项 MAE。横线为 1 km 空间块 Bootstrap 95% 区间。",
                 counts_by_mode,
                 f"时空网络统一 PCI MAE 为 {unified.at[NEURAL, 'mae']:.4f}，融合模型 PQI MAE 为 {pqi.at[HYBRID, 'mae']:.4f}。"),
        "fig2": ("K1–K4 知识增量的配对 MAE 差值及自然演变下的预测跃升率。",
                 f"{counts_by_mode}，自然演变 {counts['natural_regime']:,}",
                 f"锁定测试 K1 的统一 PCI 改善为 {effect('2024→2025', 'K1')}，平铺 K2 的区间跨零。"),
        "fig3": ("融合模型校准前后的 80% 区间覆盖与宽度，以及自然演变尾部的统一 PCI 误差。",
                 f"{counts_by_mode}，自然演变风险尾部 {int(natural['n_tail'].iat[0]):,}",
                 f"融合模型统一 PCI 的经验覆盖率由 {unified.at[HYBRID, 'picp_raw']:.2%} 变为 "
                 f"{unified.at[HYBRID, 'picp_conformal']:.2%}，各模式覆盖率有差异。"),
        "fig4": ("三个滚动预测起点下的统一 PCI MAE 与七条高速留一路评估。",
                 "，".join(f"{window} {n:,}" for window, n in rolling_counts.items()) + f"，留一路合计 {counts['rows']:,}",
                 f"留一路统一 PCI 微平均仍以持续性最低，为 {micro.at['M0a-Persistence', 'mae']:.4f}。"),
        "fig5": ("K1 工程特征族归因与两段真实百米 PCI 轨迹。菱形及误差线表示融合模型点预测和 80% 区间。",
                 f"归因完整五项 {attribution['full_5']:,}，PCI 降级 {attribution['pci_fallback']:,}。"
                 f"轨迹各取一段，年度观测 {case_years['full_5']}／{case_years['pci_fallback']} 条"
                 f"（候选 {case_counts['full_5']:,}／{case_counts['pci_fallback']:,} 段）。",
                 "联合置换显示特征族贡献随模式变化。两段轨迹用于展示区间读法与实测溯源。"),
    }
    figure_rows = []
    for path in locked["figures"]["outputs"]:
        asset = Path(path)
        key = asset.stem.split("_", 1)[0]
        caption, ns, takeaway = figures[key]
        figure_rows.append({
            "figure_id": key, "format": asset.suffix.lstrip("."), "path": str(S3 / asset),
            "sha256": locked["outputs_sha256"][path], "caption_cn": caption,
            "n": int(attribution.sum()) if key == "fig5" else counts["rows"],
            "panel_sample_sizes_cn": ns, "takeaway_cn": takeaway,
        })
    pd.DataFrame(figure_rows).to_csv(staging / "thesis_figure_manifest.csv", index=False)

    split_rows = pd.DataFrame([
        {"切分": k, "基准年": "、".join(map(str, panel_manifest["base_years"][k])),
         "跨年记录": v["rows"], "五项输入齐备": v["input_full_5"], "PCI 降级": v["input_pci_fallback"],
         "五项标签齐备": v["eval_target_full_5"], "空间块": v["spatial_blocks"]}
        for k, v in panel_manifest["splits"].items()
    ])
    hybrid = locked["locked_test"]["fit_details"][HYBRID]
    bounds = {year: max(model["max_abs_error"] for model in values.values()) for year, values in parity.items()}
    chapter = f"""# 高速公路沥青路面下一年度性能预测

## 1 研究问题与预测对象

以同一路线、行向、车道和百米桩号区间为观测单元。给定基准年 $t$ 可见的实测状态、历年观测、工程结构、交通与养护标注，估计 $t+1$ 的路面性能。基准年五项齐备时预测 $PCI_{{standard}}$、RQI、RDI、PBI、SRI，按 JTG 5210—2018 第 7.4.3 条高速公路沥青路面口径合成 PQI。基准年只要有 PCI 且其余四项任一缺测，模型切至单指标模式。主任务是年度性能预测和风险识别。养护措施的因果效果需要相应设计与独立数据。

$$
\\widehat{{PQI}}_{{t+1}}=0.35\\widehat{{PCI}}_{{t+1}}+0.30\\widehat{{RQI}}_{{t+1}}+0.15\\widehat{{RDI}}_{{t+1}}+0.10\\widehat{{PBI}}_{{t+1}}+0.10\\widehat{{SRI}}_{{t+1}}.
$$

等级依据 JTG 5210—2018 表 4.0.2，预防性预警沿用本实验预设阈值。测得的原表 PQI 用作标签，区间先合成五项原始分位数再对 PQI 独立校准。

## 2 Pred-S0 面板与防泄漏协议

Pred-S0 从七条高速的结构化工程事实选择沥青路面、车道精确匹配、覆盖率至少 80% 的规范百米网格观测，保留有效边界短长单元，按有效匹配去重。共有 {panel_manifest['unique_segment_years']:,} 条独立路段年度观测及 {panel_manifest['rows']:,} 条连续跨年过渡。封存清单里的 {len(panel_manifest['checks'])} 项完整性和泄漏核验均为零。

{markdown_table(split_rows)}

年度截断限定历史滞后量、滚动统计、养护来源年度和交通统计年度。空间邻域只用 $t$ 年同时截面，并用同结构门控纵向连续单元。K2 引用要求案例结果年不晚于 $t$，同时排除同路线和同 1 km 空间块。自然演变分组另排除 $t$ 或 $t+1$ 存在本车道养护、方向候选或时间冲突的记录，用于事后评估。路面结构有效日期与检测资料实际可用日仍缺证。年度截断支持回顾性预测比较，严格历史可用性需另有凭据。[面板与切分清单](../../../../data/prediction/panel_manifest_v1.json)

## 3 方法与知识消融

| 系列 | 估计方式 |
| --- | --- |
| M0 | 持续性令下一年点值等于基准值。分层漂移按预定分层估计残差，自回归用岭回归估计历史残差。 |
| M1 | CatBoost 学习下一年相对基准年的变化。M1-Base、M1+K1、M1+K1+K2 依次增加特征组。 |
| M2 | 掩码 GRU 编码时间序列，分别拟合五项和单项残差。 |
| M3 | 时空门控网络融合序列、工程上下文和案例先验。独立消融对照去掉 K3 和 K4，融合模型按模式与指标组合 M3 和 M1+K1。 |

K1 对齐病害、结构、交通和养护记录，保留原有粒度、缺测掩码、异常与冲突。K2 在同年结构门控邻域和跨路线近邻案例中构造时空先验，案例加权分位数描述历史观测变化。K3 在残差损失上加入确定性 PQI 耦合、指标分档边界和对自然演变异常正跳升的软惩罚。K4 通过可用性掩码、共享主干、条件适配器及分模式预测头利用两种输入的共同表征。空间门控、案例先验及 K1 工程属性均用于模型拟合和推理，特征归因按相关性诊断解读。

点模型用当期之前的完整训练折，分位数模型只用较早子训练折。神经模型在各自训练折内留出空间块选轮，随后用同折重训。融合权重由更早拟合的子模型在权重块上估计，另用互斥空间块校准。锁定测试协议划分 {hybrid['weight_fit']['n_spatial_blocks']} 个权重块和 {hybrid['conformal_cal']['n_spatial_blocks']} 个区间校准块。[Pred-S2 方法与消融](../pred_s2_neural/pred_s2_report.md) · [Pred-S3 锁定协议](../pred_s3_locked_test/pred_s3_report.md)

## 4 验证集与锁定测试

2023→2024 验证集中，M1+K1 的统一 PCI MAE 为 {val1.at[TREE, 'mae']:.4f}，持续性为 {val1.at['M0a-Persistence', 'mae']:.4f}，融合为 {val2.at[HYBRID, 'mae']:.4f}。K1 的统一 PCI 配对 MAE 降幅及 95% 区间为 {effect('2023→2024', 'K1')} 分。K4 在降级 PCI 上改善 {effect('2023→2024', 'K4', 'pci_fallback')} 分，K3 在完整五项 PQI 上改善 {effect('2023→2024', 'K3', 'full_5', 'pqi')} 分。K3 对验证集统一 PCI 的差值为 {effect('2023→2024', 'K3')} 分，表现随任务口径变化。[Pred-S1 验证](../pred_s1_validation/pred_s1_report.md) · [Pred-S2 验证](../pred_s2_neural/pred_s2_report.md)

2024→2025 锁定测试覆盖 {counts['rows']:,} 条记录和 {counts['spatial_blocks']} 个空间块。M3-KG-STMTN 的统一 PCI 和降级 PCI MAE 分别为 {unified.at[NEURAL, 'mae']:.4f} 和 {fallback.at[NEURAL, 'mae']:.4f}，融合的完整五项 PQI MAE 为 {pqi.at[HYBRID, 'mae']:.4f}。统一 PCI 上，K1 的 ΔMAE 为 {effect('2024→2025', 'K1')} 分，K2 为 {effect('2024→2025', 'K2')} 分，K3 为 {effect('2024→2025', 'K3')} 分，K4 为 {effect('2024→2025', 'K4')} 分。K2 的统一 PCI 区间跨零。加入 K3 后，锁定自然演变样本的预测正跳升超过 2 分的比例由 {natural.at['M3-NoK3', 'positive_jump_gt_2_rate']:.2%} 降至 {natural.at[NEURAL, 'positive_jump_gt_2_rate']:.2%}。这些结果是基于 {int(cross_test.repeats):,} 次 1 km 空间块配对 Bootstrap 的逐项分析。置信区间未作多重比较调整。[双模式主表](thesis_table_main_dual_mode.md) · [知识消融表](thesis_table_knowledge_ablation.md)

## 5 年度与跨路线外推、共形覆盖边界

三起点采用扩展训练窗口。各起点的实体和空间块可能部分重合，结果反映年份变化、训练覆盖和样本组成的共同影响。七路留一（LORO）每次用其余六路拟合、设定权重并校准，K2 的案例池也限定在该六路。统一 PCI 微平均中，持续性 MAE 为 {micro.at['M0a-Persistence', 'mae']:.4f}，M1+K1 为 {micro.at[TREE, 'mae']:.4f}。M1+K1 相比 M1-Base 的降幅为 {cross_test.error_reduction:+.4f} [{cross_test.ci_low:+.4f}, {cross_test.ci_high:+.4f}] 分。跨年滚动与跨路留出具有不同的外推难度，结论限于试验中的七条高速与对应年代。[时空稳健性表](thesis_table_spatiotemporal_robustness.md)

以校准集观测相对两端原始分位数的外部距离构造共形分数，取有限样本分位数扩展区间。最终区间限制在 [0,100] 内并包含点值。锁定统一 PCI 的 80% 区间中，M1+K1 和融合的经验覆盖分别为 {unified.at[TREE, 'picp_conformal']:.2%} 和 {unified.at[HYBRID, 'picp_conformal']:.2%}，融合的 Winkler 分数为 {unified.at[HYBRID, 'winkler_conformal']:.4f}。覆盖保证依赖可交换性。空间相关、年度分布变化和低样本子组需要以实测覆盖率、区间宽度与 Winkler 联合解释。2025→2026 暂无实际观测得分可用于误差或覆盖评价。[锁定区间诊断](../pred_s3_locked_test/test_interval_calibration.csv)

## 6 Pred-S4 可追溯服务与情景推演

两个运行时模型包分别截至 2023 与 2024 年度结果训练、校准。模型在 MPS 确定性训练后保存为 CPU 推理制品。四个模型在验证窗和锁定测试窗的序列化回放，每模型各核验 {counts['rows']:,} 条，点值与区间端点的最大绝对差分别为 {bounds[2023]:.3g} 和 {bounds[2024]:.3g}。2025 年运营快照覆盖 {operational['routes']} 条路线的 {operational['rows']:,} 个单元，含 {operational['input_modes']['full_5']:,} 个五项输入和 {operational['input_modes']['pci_fallback']:,} 个 PCI 降级单元。K2 参考引用经年度、异路线和异空间块审计，违规数为 {operational['case_prior_audit']['violations']}。

历史查询额外覆盖有基准年实测、缺次年检测的单元，2023 年 {historical['by_year'][2023]['rows']:,} 个，2024 年 {historical['by_year'][2024]['rows']:,} 个。它们以只读快照提供预测，验证与测试分母沿用锁定面板。

预测接口与 Demo 提供基准实测、下一年点值和区间、原始检测单元格、可用年份及 K2 引用。无截止日的回顾性评估可对照已有目标年实测。指定截止日或修改基准指标时，实测轨迹截至基准年。所有预测标记为 `model_prediction`，实测轨迹标记为 `engineering_fact`。严格历史截面遇到未核实入档日期返回无数据。前瞻适用性预筛仅以模型预测点值校核已审核规则，保留现场条件缺项、来源定位与跨版本差异。工程采用仍需现场核验。[预测实录](sample_prediction_traces.json) · [接口文档](../../../../docs/api_documentation.md) · [交付清单](manifest.json)

## 7 论文插图索引

[图件清单](thesis_figure_manifest.csv) 逐个登记 PNG、PDF、SVG 的路径、SHA-256、中文图注和各分面分母。正文可依次插入图 1 误差、图 2 消融、图 3 校准、图 4 稳健性、图 5 工程归因与实际轨迹。图 5 的两段案例按预设流程从连续观测、近期无已标注养护且测试年实测下降的候选中选取。
"""
    (staging / "thesis_prediction_chapter_pack.md").write_text(chapter, "utf-8")


def write_traces(staging, config, operational):
    service = PredictionService(ROOT, artifact_dir=staging)
    examples = config["sample_segments"]
    full = {"segment_id": next(row["segment_id"] for row in examples if row["mode"] == "full_5")}
    fallback = {"segment_id": next(row["segment_id"] for row in examples if row["mode"] == "pci_fallback")}
    requests = {
        "full_5_locked_test": full | {"as_of_year": 2024, "include_rule_preview": False},
        "dated_retrospective": full | {"as_of_year": 2024, "as_of_date": "2024-12-31"},
        "pci_fallback_locked_test": fallback | {"as_of_year": 2024},
        "force_pci_fallback": full | {"as_of_year": 2024, "force_mode": "pci_fallback"},
        "operational_2025": full | {"as_of_year": 2025},
        "strict_as_of_refusal": full | {"as_of_year": 2024, "knowledge_time_mode": "strict_as_of", "as_of_date": "2024-12-31"},
        "proactive_jtg_rule_preview": full | {"as_of_year": 2024, "candidate_treatment_ids": config["rule_preview_treatments"]},
    }
    unscored = pd.read_parquet(staging / HISTORICAL_SNAPSHOT, columns=["segment_id", "as_of_year"])
    if not unscored.empty:
        sample = unscored.iloc[0]
        requests["historical_without_target_observation"] = {
            "segment_id": sample["segment_id"], "as_of_year": int(sample["as_of_year"]),
        }
    try:
        traces = {key: {"request": payload, "response": service.predict(payload).model_dump(mode="json")}
                  for key, payload in requests.items()}
        for key, trace in traces.items():
            expected = "no_data" if key == "strict_as_of_refusal" else "ok"
            if trace["response"]["status"] != expected:
                raise ValueError(f"Unexpected sample prediction status: {key}")
        write_json(staging / "sample_prediction_traces.json", traces)

        lookup = service._trajectories
        timings = []
        for segment in list(lookup)[:1_000]:
            start = perf_counter_ns()
            result = tuple(lookup[segment].values())
            timings.append((perf_counter_ns() - start) / 1_000_000)
            if not result:
                raise ValueError(f"Empty trajectory: {segment}")
        operational["warm_trajectory_lookup_ms"] = {
            "segments": len(timings), "p95": float(np.percentile(timings, 95)), "max": max(timings),
        }
    finally:
        service.knowledge.close()


def main():
    config = read_yaml(ROOT / CONFIG)
    manifests, protection, inputs = verify_protection(ROOT, config)
    output = ROOT / config["output_dir"]
    if config["stage"] != "Pred-S4" or output.resolve() != ROOT / OUTPUT:
        raise ValueError("Pred-S4 requires its own delivery directory")
    print(f"Verified {len(protection)} protected manifests (drift=[]).", flush=True)
    for name in (
        CONFIG, "scripts/prediction/package_pred_s4_delivery.py", "src/pavement_knowledge/prediction/service.py",
        "src/pavement_knowledge/prediction/api.py", *RULE_INPUTS,
    ):
        if name not in inputs:
            inputs[name] = sha256_file(ROOT / name)
    s1 = manifests[str(S1 / "manifest.json")]
    s3 = manifests[str(S3 / "manifest.json")]
    dataset = read_yaml(ROOT / s1["settings"]["dataset_config"])
    sealed = manifests[dataset["manifest"]]
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output, prefix=".staging-") as temporary:
        staging = Path(temporary)
        panel, fitting, parity, runtime = build_runtime(staging, config, manifests)
        print("Building operational and unscored historical features and measured trajectories read-only.", flush=True)
        operational, historical = build_operational(staging, panel, dataset)
        write_thesis_pack(staging, sealed, s3, operational, historical, parity)
        release = {
            "stage": "Pred-S4", "runtime": runtime, "runtime_model_fitting": fitting,
            "runtime_model_parity_atol": ATOL, "runtime_model_parity": parity,
            "case_prior_top_k": dataset["case_prior_top_k"], "operational_feature_audit": operational,
            "historical_base_feature_audit": historical,
            "protected_manifest_checks": protection, "inputs_sha256": dict(sorted(inputs.items())),
            "outputs_sha256": {path.name: sha256_file(path) for path in sorted(staging.iterdir())},
        }
        write_json(staging / "manifest.json", release)
        write_traces(staging, config, operational)
        if any(sha256_file(ROOT / name) != expected for name, expected in inputs.items()):
            raise ValueError("Pred-S4 inputs changed before publication")
        release["outputs_sha256"]["sample_prediction_traces.json"] = sha256_file(staging / "sample_prediction_traces.json")
        write_json(staging / "manifest.json", release)
        for name in (*release["outputs_sha256"], "manifest.json"):
            (staging / name).replace(output / name)
    _, after, _ = verify_protection(ROOT, config)
    if after != protection:
        raise ValueError("Protected manifest checks changed during Pred-S4")
    print(f"Published {len(release['outputs_sha256'])} artifacts under {OUTPUT}. All seven protections have drift=[].", flush=True)


if __name__ == "__main__":
    main()
