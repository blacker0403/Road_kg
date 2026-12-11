"""Train and score Batch 1 on the chronological validation fold."""

import json
import platform
import subprocess
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import yaml
from threadpoolctl import threadpool_limits

from pavement_knowledge.evaluation.research_support import sha256_file
from pavement_knowledge.prediction.conformal import EmpiricalResidualQuantiles, QUANTILES, SplitConformalForecaster
from pavement_knowledge.prediction.evaluation import (
    PERSISTENCE, evaluate_predictions, load_panel_split, validation_predictions,
)
from pavement_knowledge.prediction.models import MODE_INDICES
from pavement_knowledge.prediction.models.baselines import M0aPersistence, M0bStratifiedDrift, M0cRidgeAR
from pavement_knowledge.prediction.models.gbdt_dual_mode import DualModeGBDT
from pavement_knowledge.prediction.normative import STANDARD_URL

ROOT = Path(__file__).resolve().parents[2]


def mps_probe(relative_path: str) -> dict:
    interpreter = ROOT / relative_path
    result = {"python": relative_path, "torch": None, "mps_available": False}
    if interpreter.is_file():
        try:
            probe = subprocess.run(
                [str(interpreter), "-c", "import torch; print(torch.__version__); print(torch.backends.mps.is_available())"],
                capture_output=True, text=True, timeout=25, check=False,
            )
        except subprocess.TimeoutExpired:
            return {**result, "status": "timed_out"}
        if probe.returncode == 0:
            torch, mps = probe.stdout.strip().splitlines()
            result.update(torch=torch, mps_available=mps == "True")
    return result


def markdown_table(frame: pd.DataFrame) -> str:
    def format_value(value):
        if pd.isna(value):
            return "—"
        return f"{value:.4f}" if isinstance(value, float) else str(value)

    lines = [
        "| " + " | ".join(frame.columns) + " |",
        "| " + " | ".join(["---"] * len(frame.columns)) + " |",
    ]
    lines.extend(
        "| " + " | ".join(map(format_value, row)) + " |" for row in frame.itertuples(index=False, name=None)
    )
    return "\n".join(lines)


def report_text(metrics, bootstrap, manifest):
    unified = metrics[metrics["mode"].eq("unified_all_pci")]
    comparison = bootstrap[
        bootstrap["mode"].eq("unified_all_pci") & bootstrap["regime"].eq("all_operational")
    ]
    full = metrics[metrics["mode"].eq("full_5") & metrics["regime"].eq("all_operational")]
    folds = manifest["folds"]
    point_train, subtrain, calibration, validation = (
        folds[name] for name in ("point_train", "quantile_subtrain", "calibration", "validation")
    )
    train_years = "、".join(map(str, point_train["base_years"]))
    subtrain_years = "、".join(map(str, subtrain["base_years"]))
    cal_year, = calibration["base_years"]
    val_year, = validation["base_years"]
    repeats = manifest["settings"]["bootstrap_resamples"]
    model_count = metrics["model"].nunique()
    return "\n\n".join((
        "# Pred-S1 路面性能预测验证报告",
        f"点模型用 {point_train['rows']:,} 条训练过渡（基准年 {train_years}）。"
        f"分位数模型使用基准年 {subtrain_years} 的 {subtrain['rows']:,} 条过渡，"
        f"用 {cal_year}→{cal_year + 1} 的 {calibration['rows']:,} 条折外过渡校准。"
        f"{model_count} 个模型均在 {val_year}→{val_year + 1} 的 {validation['rows']:,} 条过渡上验证。"
        "校验文件与切分的 SHA-256 后，只解码训练和验证行组。",
        "## 全部验证行的 PCI_standard",
        markdown_table(unified[[
            "regime", "model", "n", "mae", "rmse", "r2", "skill_mse_vs_persistence",
            "bias", "mae_tail", "skill_tail", "picp_raw", "mpiw_raw", "picp_conformal", "mpiw_conformal",
        ]]),
        "## Full-5 指标 MAE",
        markdown_table(full.pivot(index="model", columns="indicator", values="mae").reset_index()),
        "## 1 km 空间块配对 Bootstrap",
        f"表中误差下降量为参考模型误差减去比较模型误差。区间为 {repeats:,} 次空间块重采样的 95% 百分位区间。"
        "逐指标、降级模式及自然演变组的配对结果见 [Bootstrap CSV](val_paired_bootstrap.csv)。",
        markdown_table(comparison[[
            "model", "reference", "error", "n", "n_spatial_blocks", "error_reduction", "ci_low", "ci_high",
        ]]),
        "## 口径与限制",
        "- 自然演变组排除基准年或结果年有关联车道养护、方向级候选或年份冲突的单元，实际施工状态可能未知。"
        "静态结构的有效年份及各来源历史入档日未获核实。\n"
        "- 等级准确率和 Macro-F1 使用表 4.0.2 通用分级，高速公路 PCI 专项指标另按 92 分界报送。"
        "预警按实验阈值 PCI < 90、RDI < 85、SRI < 80、PQI < 90 计算。"
        f"[JTG 5210—2018 原文]({STANDARD_URL})\n"
        "- 尾部为基准分低于 90 或实测年变化绝对值至少为 2。尾部 Skill 以 Persistence 的 MAE 作分母，"
        "另列尾部 MSE Skill。Macro-F1 对实测或预测出现的等级取平均。\n"
        "- M0 区间以子训练集残差的经验分位数构造，M1 使用分位数 GBDT。PQI 点值按五项加权，"
        "区间先合成五项原始分位数，再用实测 PQI 单独校准。时间及空间依赖可能影响名义覆盖率。\n"
        "- [逐行预测](val_predictions.parquet)保留每个模型的区间、等级和面板行号。K2 预测同时保留案例行号。\n"
        "- [逐指标指标表](val_model_comparison.csv)、[K1/K2 特征重要性](val_feature_importance_k1_k2.csv)"
        "和[运行清单](manifest.json)记录实际分母、校准量与运行环境。",
    )) + "\n"


def load_sealed_splits(panel_path: Path, file_digest: str, split_digests: dict[str, str]):
    if sha256_file(panel_path) != file_digest:
        raise ValueError("Sealed panel Parquet SHA-256 mismatch. Rebuild and verify Pred-S0 before validation.")
    return {
        split: load_panel_split(panel_path, split, expected_digest=split_digests[split])
        for split in ("train", "val")
    }


def main() -> None:
    experiment_path = ROOT / "configs/prediction/experiments_v1.yaml"
    config = yaml.safe_load(experiment_path.read_text("utf-8"))
    data_path = ROOT / config["dataset_config"]
    data = yaml.safe_load(data_path.read_text("utf-8"))
    if config["stage"] != "Pred-S1" or data["base_years"]["test"] != [2024]:
        raise ValueError("This command is reserved for Pred-S1 with the 2024→2025 test sealed")
    if (
        data["base_years"]["train"] != [*config["subtrain_years"], config["calibration_year"]]
        or data["base_years"]["val"] != [config["validation_year"]]
        or config["validation_year"] >= 2024
    ):
        raise ValueError("The configured folds do not match the sealed Batch 1 chronology")

    panel_manifest = ROOT / data["manifest"]
    sealed = json.loads(panel_manifest.read_text("utf-8"))
    if sealed["sha256"][config["dataset_config"]] != sha256_file(data_path) or any(sealed["checks"].values()):
        raise ValueError("The panel requires successful Pred-S0 integrity checks for the configured dataset")
    panel_digest = sealed["sha256"][data["panel"]]
    panel_splits = load_sealed_splits(ROOT / data["panel"], panel_digest, sealed["split_digests"])
    train, val = panel_splits["train"], panel_splits["val"]
    for name, rows in (("train", train), ("val", val)):
        if len(rows) != sealed["splits"][name]["rows"] or set(rows["as_of_year"]) != set(data["base_years"][name]):
            raise ValueError(f"Unexpected split contents: {name}")
    subtrain = train[train["as_of_year"].isin(config["subtrain_years"])]
    cal = train[train["as_of_year"].eq(config["calibration_year"])]

    seed, alpha, backend = (config[name] for name in ("random_seed", "interval_alpha", "backend"))
    gbdt_args = {**config["gbdt"], "backend": backend, "random_seed": seed}
    models = [
        (PERSISTENCE, M0aPersistence(), EmpiricalResidualQuantiles(M0aPersistence())),
        ("M0b-StratifiedDrift", M0bStratifiedDrift(config["service_age_cutoffs"]),
         EmpiricalResidualQuantiles(M0bStratifiedDrift(config["service_age_cutoffs"]))),
        ("M0c-RidgeAR", M0cRidgeAR(config["ridge_alpha"]), EmpiricalResidualQuantiles(M0cRidgeAR(config["ridge_alpha"]))),
    ]
    for name, groups in (
        ("M1-Base", ("base",)), ("M1+K1", ("base", "k1")), ("M1+K1+K2", ("base", "k1", "k2")),
    ):
        models.append((
            name, DualModeGBDT(groups, **gbdt_args), DualModeGBDT(groups, quantiles=QUANTILES, **gbdt_args),
        ))

    predictions, calibration, feature_names, importance = {}, {}, {}, []
    with threadpool_limits(limits=config["gbdt"]["threads"]):
        for name, point, quantile in models:
            print(f"Fitting {name} with chronological calibration", flush=True)
            forecaster = SplitConformalForecaster(point, quantile, alpha).fit(train, subtrain, cal)
            predictions[name] = forecaster.predict_frame(val)
            feature_names[name] = {mode: point.feature_names(mode) for mode in MODE_INDICES}
            calibration[name] = {
                f"{mode}/{indicator}": {"adjustment": adjustment, "n": count}
                for (mode, indicator), (adjustment, count) in forecaster.adjustments.items()
            }
            if name in {"M1+K1", "M1+K1+K2"}:
                importance.extend(point.feature_importance(val, name))
    print(f"Scoring {len(val):,} validation rows and resampling 1 km spatial blocks", flush=True)
    metrics, bootstrap = evaluate_predictions(val, predictions, repeats=config["bootstrap_resamples"], seed=seed)
    unified = metrics[metrics["mode"].eq("unified_all_pci") & metrics["regime"].eq("all_operational")]
    if len(unified) != len(models) or not unified["n"].eq(len(val)).all():
        raise ValueError("Unified PCI scoring must include every validation row for each model")
    rows_out = validation_predictions(val, predictions)
    if len(rows_out) != len(val) * len(models) or rows_out.duplicated(["model", "panel_row_id"]).any():
        raise ValueError("Validation predictions must cover each model and validation row exactly once")
    package_names = ["duckdb", "numpy", "pandas", "pyarrow", "scikit-learn", "scipy"]
    if backend != "hist_gbdt":
        package_names.append(backend)
    output = ROOT / config["output_dir"]
    output.mkdir(parents=True, exist_ok=True)
    package = ROOT / "src/pavement_knowledge/prediction"
    code_paths = sorted([*package.rglob("*.py"), *Path(__file__).parent.glob("*.py")])
    manifest = {
        "stage": config["stage"],
        "frozen_test_touched": False,
        "panel_splits_read": ["train", "val"],
        "backend": backend,
        "settings": config,
        "folds": {
            name: {"base_years": sorted(set(rows["as_of_year"])), "rows": len(rows)}
            for name, rows in (("point_train", train), ("quantile_subtrain", subtrain), ("calibration", cal), ("validation", val))
        },
        "calibration_adjustments": calibration,
        "feature_names": feature_names,
        "runtime": {
            "python": platform.python_version(), "machine": platform.machine(),
            "packages": {name: version(name) for name in package_names},
            "mps_probe": mps_probe(config["mps_runtime"]),
        },
        "panel_path": data["panel"],
        "panel_sha256_from_pred_s0": panel_digest,
        "panel_split_digests_verified": {split: sealed["split_digests"][split] for split in panel_splits},
        "validation_prediction_rows": len(rows_out),
        "inputs_sha256": {
            str(path.relative_to(ROOT)): sha256_file(path)
            for path in [experiment_path, data_path, panel_manifest, *code_paths]
        },
    }

    with TemporaryDirectory(dir=output) as temp:
        tmpdir = Path(temp)
        (tmpdir / "val_metrics_summary.json").write_text(json.dumps({
            "split": "val", "validation_rows": len(val),
            "metrics": json.loads(metrics.to_json(orient="records", double_precision=15)),
        }, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")
        metrics.to_csv(tmpdir / "val_model_comparison.csv", index=False)
        bootstrap.to_csv(tmpdir / "val_paired_bootstrap.csv", index=False)
        pd.DataFrame(importance).to_csv(tmpdir / "val_feature_importance_k1_k2.csv", index=False)
        rows_out.to_parquet(tmpdir / "val_predictions.parquet", index=False, compression="zstd")
        (tmpdir / "pred_s1_report.md").write_text(report_text(metrics, bootstrap, manifest), "utf-8")
        files = sorted(tmpdir.iterdir())
        manifest["outputs_sha256"] = {path.name: sha256_file(path) for path in files}
        manifest_out = tmpdir / "manifest.json"
        manifest_out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")
        for file in (*files, manifest_out):
            file.replace(output / file.name)
    print(unified[["model", "n", "mae", "rmse", "picp_raw", "picp_conformal"]].to_string(index=False))
    print(f"Wrote {len(metrics)} metric rows and {len(bootstrap)} paired comparisons to {output.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
