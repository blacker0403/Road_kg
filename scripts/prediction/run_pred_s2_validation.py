"""Train Pred-S2 neural models and score the chronological validation fold."""

import json
import os
import platform
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

# Missing MPS kernels must fail explicitly during this run.
os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"

import numpy as np
import pandas as pd
import torch
import yaml
from threadpoolctl import threadpool_limits

from pavement_knowledge.evaluation.research_support import sha256_file
from pavement_knowledge.prediction.conformal import BatchForecast, QUANTILES, SplitConformalForecaster
from pavement_knowledge.prediction.evaluation import (
    PERSISTENCE, evaluate_predictions, load_panel_split, panel_row_groups, read_panel_footer, validation_predictions,
)
from pavement_knowledge.prediction.models import MODE_INDICES
from pavement_knowledge.prediction.models.gbdt_dual_mode import DualModeGBDT
from pavement_knowledge.prediction.models.hybrid_ensemble import (
    BLEND_SHRINKAGE, WEIGHT_GRID, HybridEnsemble, fit_chronological_weights, split_hybrid_calibration,
)
from pavement_knowledge.prediction.models.kg_stmtn import KGSTMTNRegressor, K3Settings, NeuralSettings
from pavement_knowledge.prediction.normative import STANDARD_URL, SUBINDICES, synthesize_pqi

ROOT = Path(__file__).resolve().parents[2]
TREE = "M1+K1"
TEMPORAL = "M2-MaskedGRU"
SEPARATE = "M3-NoK3-NoK4"
SHARED = "M3-NoK3"
NEURAL = "M3-KG-STMTN"
HYBRID = "M3+M1-Hybrid"
COMPARISONS = (
    (TEMPORAL, PERSISTENCE),
    (SEPARATE, TEMPORAL),
    (SHARED, SEPARATE),
    (NEURAL, SHARED),
    (NEURAL, TEMPORAL),
    (NEURAL, PERSISTENCE),
    (NEURAL, TREE),
    (HYBRID, TREE),
    (HYBRID, NEURAL),
)


def _probe_device(device):
    if device == "mps" and not torch.backends.mps.is_available():
        raise RuntimeError("Pred-S2 requires PyTorch MPS in the project interpreter")
    values = torch.tensor([2.0, 3.0], device=device, requires_grad=True)
    value = values.square().sum()
    value.backward()
    if value.device.type != device or value.item() != 13 or values.grad.cpu().tolist() != [4.0, 6.0]:
        raise RuntimeError("The tensor forward/backward device probe failed")
    return {
        "device": str(value.device), "torch": torch.__version__, "mps_built": torch.backends.mps.is_built(),
        "mps_available": torch.backends.mps.is_available(), "mps_cpu_fallback_enabled": False,
        "deterministic_algorithms": torch.are_deterministic_algorithms_enabled(),
        "forward_result": value.item(), "backward_gradient": values.grad.cpu().tolist(),
    }


def _load_pred_s1(path, manifest, validation, full_tree):
    source = pd.read_parquet(path, filters=[("model", "in", [PERSISTENCE, TREE])])
    interval_columns = {
        "forecast": "point", "raw_p10": "raw_p10", "raw_p90": "raw_p90",
        "p50": "p50", "conformal_p10": "p10", "conformal_p90": "p90",
    }
    forecasts = {}
    for model in (PERSISTENCE, TREE):
        selected = source.loc[source["model"].eq(model)].set_index("panel_row_id", drop=False)
        if not selected.index.is_unique or set(selected.index) != set(validation.index):
            raise ValueError(f"Pred-S1 archive does not cover this validation cohort for {model}")
        selected = selected.loc[validation.index]
        if not (
            selected["base_year"].eq(validation["as_of_year"]).all()
            and selected["segment_id"].eq(validation["segment_id"]).all()
            and selected["source_record_id"].eq(validation["source_record_id"]).all()
        ):
            raise ValueError(f"Pred-S1 archive provenance differs for {model}")
        metadata = selected[[
            "segment_id", "base_year", "source_record_ids", "panel_row_id", "prediction_mode",
            "knowledge_kind", "unavailable_subindices", "case_prior_ref_ids",
        ]].rename(columns={"base_year": "as_of_year"}).assign(
            unavailable_subindices=selected["unavailable_subindices"].map(tuple),
        )
        raw_points = {name: [] for name in (*SUBINDICES, "pqi")}
        for mode, indices in MODE_INDICES.items():
            rows = validation.loc[validation["input_mode"].eq(mode)]
            points = {}
            for name in indices:
                points[name] = (rows[f"{name}_t"].to_numpy(dtype=float) if model == PERSISTENCE
                                else full_tree.predict_unclipped_index(rows, mode, name))
            if mode == "full_5":
                points["pqi"] = synthesize_pqi(*(points[name] for name in SUBINDICES))
            for name, unclipped in points.items():
                # The archive stores clipped point values. Retain the original unclipped diagnostic.
                if name == "pqi":
                    clipped = synthesize_pqi(*(points[metric].clip(0, 100) for metric in SUBINDICES)).clip(0, 100)
                else:
                    clipped = unclipped.clip(0, 100)
                if not np.array_equal(clipped, selected.loc[rows.index, f"{name}_forecast"].to_numpy()):
                    raise ValueError(f"{model} point refit differs from the Pred-S1 archive for {mode}/{name}")
                raw_points[name].append(pd.Series(unclipped, index=rows.index))
        by_indicator = {}
        for name, series in raw_points.items():
            raw = pd.concat(series).sort_index()
            columns = {f"{name}_{suffix}": target for suffix, target in interval_columns.items()}
            by_indicator[name] = selected.loc[raw.index, list(columns)].rename(columns=columns).assign(unclipped_point=raw)
        forecasts[model] = BatchForecast(metadata, by_indicator)
    return forecasts, {model: manifest["calibration_adjustments"][model] for model in forecasts}


def _pqi_synthesis_mae(forecasts):
    errors = {}
    for model, forecast in forecasts.items():
        pqi = forecast.by_indicator["pqi"]["point"]
        expected = synthesize_pqi(*(forecast.by_indicator[name].loc[pqi.index, "point"] for name in SUBINDICES))
        errors[model] = float((pqi - expected).abs().mean())
        if errors[model] != 0.0:
            raise ValueError(f"PQI synthesis did not match the five bounded point forecasts for {model}")
    return errors


def _table(frame):
    def format_value(value):
        if pd.isna(value):
            return "—"
        return f"{value:.4f}" if isinstance(value, float) else str(value)

    rows = [list(frame.columns), ["---"] * len(frame.columns)]
    rows.extend([format_value(value) for value in row] for row in frame.itertuples(index=False, name=None))
    return "\n".join("| " + " | ".join(row) + " |" for row in rows)


def _report(metrics, bootstrap, manifest):
    operational = metrics[metrics["regime"].eq("all_operational")]
    unified = operational[operational["mode"].eq("unified_all_pci")].set_index("model")
    fallback = operational[operational["mode"].eq("pci_fallback")].set_index("model")
    full = operational[operational["mode"].eq("full_5")]
    pqi = full[full["indicator"].eq("pqi")].set_index("model")
    natural = metrics[metrics["regime"].eq("natural_evolution")]
    natural_pci = natural[natural["mode"].eq("unified_all_pci")].set_index("model")
    comparisons = bootstrap[bootstrap["regime"].eq("all_operational") & bootstrap["error"].eq("mae")]
    unified_pairs = comparisons[comparisons["mode"].eq("unified_all_pci")]
    primary_ci = comparisons[
        (comparisons["mode"].eq("pci_fallback") | comparisons["indicator"].eq("pqi"))
        & comparisons["model"].isin((SHARED, NEURAL, HYBRID))
        & comparisons["reference"].isin((SEPARATE, SHARED, TREE))
    ]
    paired_columns = ["model", "reference", "n", "n_spatial_blocks", "error_reduction", "ci_low", "ci_high"]
    k3_k4 = unified_pairs[
        (unified_pairs["model"].eq(SHARED) & unified_pairs["reference"].eq(SEPARATE))
        | (unified_pairs["model"].eq(NEURAL) & unified_pairs["reference"].eq(SHARED))
    ]
    evidence = []
    for name, comparison in zip(("K4", "K3"), k3_k4.itertuples()):
        interval = (f"95% CI [{comparison.ci_low:+.4f}, {comparison.ci_high:+.4f}]")
        direction = (
            "区间支持 MAE 下降" if comparison.ci_low > 0 else
            "区间支持 MAE 上升" if comparison.ci_high < 0 else "区间跨零"
        )
        evidence.append(f"{name} 的统一 PCI 误差下降量为 {comparison.error_reduction:+.4f}（{interval}），{direction}。")
    k3_jumps = natural[natural["model"].isin((SHARED, NEURAL))].pivot(
        index=["mode", "indicator"], columns="model", values=["positive_jump_gt_1_rate", "positive_jump_gt_2_rate"],
    )
    k3_jumps.columns = [f"{name} >{1 if rate == 'positive_jump_gt_1_rate' else 2} 分" for rate, name in k3_jumps.columns]
    folds = manifest["folds"]
    hybrid_cal = manifest["hybrid_calibration"]
    weights_fold, interval_fold = hybrid_cal["weight_fit"], hybrid_cal["conformal_cal"]
    fallback_weight = manifest["ensemble_weights"]["pci_fallback/pci_standard"]["neural"]
    score_columns = ["n", "mae", "rmse", "r2", "picp_raw", "picp_conformal", "mpiw_conformal"]
    return "\n\n".join((
        "# Pred-S2 神经预测验证报告",
        f"点模型使用 {folds['point_train']['rows']:,} 条 2020–2022 基准年过渡。分位数模型及融合权重的折外点模型使用 "
        f"{folds['subtrain']['rows']:,} 条 2020–2021 过渡。用 {folds['calibration']['rows']:,} 条 2022→2023 过渡"
        "校准单模型区间。神经模型在各自训练折内按 1 km 空间块留出 15% 选轮数，随后在各自完整训练折按选定轮数重训。"
        "全部拟合与校准结束后才读取 2023→2024 验证行组。仅计算 train 和 val 的内容摘要，"
        "封存 test 只核对页脚的行组信息。",
        f"Hybrid 在 2022→2023 折内用随机种子 {hybrid_cal['seed']} 平分空间块。"
        f"权重由 {weights_fold['n_spatial_blocks']} 个块（{weights_fold['rows']:,} 行）拟合，"
        f"区间由另外 {interval_fold['n_spatial_blocks']} 个块（{interval_fold['rows']:,} 行）校准，交集为 0。"
        f"权重在 {len(WEIGHT_GRID)} 个网格点上搜索，目标为标准化 MAE 的 0.7 倍与标准化 RMSE 的 0.3 倍之和，"
        f"另加 {BLEND_SHRINKAGE} × (w − 0.5)² 收缩项。",
        "M2 与 M3-NoK3-NoK4 的两个神经网络分别只使用各自模式的训练行。K4 把共享主干、模式与可用性掩码、"
        "条件适配器和预测头作为同一项消融。K2 空间增量在结构边界或没有可靠邻居时为零，案例先验缺失时先验增量为零。"
        "内层选轮时，两侧的案例先验均以该网络的内层拟合块为案例库，并核验引用行号。"
        "M1+K1 与 M3 的 K1 均保留稀疏的 PSSI 及其观测掩码。PCI-Fallback 会屏蔽 RQI、RDI、PBI、SRI 的值和掩码。"
        "K3 仅用基准年可见的车道养护、方向级候选和截至基准年的养护冲突标记，确定衰减约束及容忍度估计的训练样本。"
        "容忍度取这些训练过渡正部变化的 90% 分位数，最低 0.25 分。"
        "K3 分档阈值及 PQI 权重采用表 4.0.2 和表 7.4.3 的高速公路沥青路面口径。"
        f"[JTG 5210—2018 原文]({STANDARD_URL})",
        f"使用 PyTorch {manifest['runtime']['torch']} 在 {manifest['runtime']['device']} 上运行前向、反向及神经模型训练，"
        "启用确定性算法。MPS 分类嵌入使用等价的矩阵查表，以固定梯度累积顺序。",
        "## 统一 PCI",
        _table(unified[score_columns].reset_index()),
        "## PCI-Fallback",
        _table(fallback[score_columns].reset_index()),
        "## Full-5",
        _table(full.pivot(index="model", columns="indicator", values="mae").loc[unified.index].reset_index()),
        "表中为 MAE。所有模型的逐行 PQI 点值与五项点预测的加权合成完全一致（绝对误差均值为 0）。"
        "各指标的等级、覆盖率及区间宽度见 [验证指标表](val_model_comparison.csv)。",
        "## 自然演变组",
        "按面板标注排除关联车道养护、方向级候选或年份冲突。跳升率以预测点值相对实测基准值计算，"
        "表中大于 1 分及大于 2 分均用严格不等式。该组仍可能包含未记录养护及测量波动。",
        _table(natural_pci[["n", "mae", "positive_jump_gt_1_rate", "positive_jump_gt_2_rate", "picp_conformal"]].reset_index()),
        "K3 消融中各指标的跳升率如下。",
        _table(k3_jumps.reset_index()),
        "## 配对消融与基准比较",
        f"误差下降量为参考模型减去比较模型的 MAE。95% CI 由 {manifest['settings']['bootstrap_resamples']:,} 次 "
        "1 km 空间块配对重采样给出。完整的各指标、各模式、自然演变组 MAE 与 MSE 区间见 "
        "[Bootstrap 结果](val_k3_k4_ablation_bootstrap.csv)。",
        " ".join(evidence),
        _table(unified_pairs[paired_columns]),
        _table(primary_ci[["mode", "indicator", *paired_columns]]),
        f"加入 K3 后，Full-5 的 PQI MAE 从 {pqi.at[SHARED, 'mae']:.4f} 变为 {pqi.at[NEURAL, 'mae']:.4f}，"
        "自然演变组统一 PCI 的大于 2 分跳升率从 "
        f"{natural_pci.at[SHARED, 'positive_jump_gt_2_rate']:.2%} 变为 "
        f"{natural_pci.at[NEURAL, 'positive_jump_gt_2_rate']:.2%}。"
        f"PCI-Fallback 的 MAE 同期从 {fallback.at[SHARED, 'mae']:.4f} 变为 {fallback.at[NEURAL, 'mae']:.4f}。",
        f"统一 PCI 上，{NEURAL}、{TREE}、{HYBRID} 的 MAE 依次为 "
        f"{unified.at[NEURAL, 'mae']:.4f}、{unified.at[TREE, 'mae']:.4f}、{unified.at[HYBRID, 'mae']:.4f}。"
        "点值和分位数使用相同的模式 × 指标权重，分位数在专用的空间块上做 Split Conformal 校准。"
        f"权重拟合给 PCI-Fallback 分配的神经权重为 {fallback_weight:.4f}，"
        f"该模式融合 MAE 为 {fallback.at[HYBRID, 'mae']:.4f}，CatBoost 为 {fallback.at[TREE, 'mae']:.4f}。",
        "## 复核口径",
        "- CatBoost 对照使用经 SHA-256 核对的 Pred-S1 归档区间，验证集点值由重训逐行复现。"
        "神经及融合区间按相同的时间切分计算。时间漂移及空间依赖会使实际覆盖率偏离名义 80%。\n"
        "- 邻域特征、完整折重训和验证时的案例先验继承面板的年度截断。"
        "原资料入档日仍有未知，评价中的自然演变组使用回顾性标注。\n"
        "- 训练、逐行预测和追溯资料包括门控均值、区间、等级、来源索引及文件哈希。"
        "[训练曲线](training_curves.json) · [逐行预测](val_predictions.parquet) · [运行清单](manifest.json)",
    )) + "\n"


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")


def main():
    config_path = ROOT / "configs/prediction/pred_s2_neural_v1.yaml"
    config = yaml.safe_load(config_path.read_text("utf-8"))
    data_path = ROOT / config["dataset_config"]
    data = yaml.safe_load(data_path.read_text("utf-8"))
    subtrain_years = config["subtrain_years"]
    cal_year, val_year = config["calibration_year"], config["validation_year"]
    output = ROOT / config["output_dir"]
    if (
        config["stage"] != "Pred-S2" or data["base_years"]["test"] != [2024]
        or data["base_years"]["train"] != [*subtrain_years, cal_year]
        or data["base_years"]["val"] != [val_year]
        or not max(subtrain_years) < cal_year < val_year < 2024
        or output.resolve() != ROOT / "results/research/performance_prediction/pred_s2_neural"
    ):
        raise ValueError("Pred-S2 requires the sealed chronology and its dedicated output directory")
    panel_manifest = ROOT / data["manifest"]
    panel_path = ROOT / data["panel"]
    sealed = json.loads(panel_manifest.read_text("utf-8"))
    panel_digest = sealed["sha256"][data["panel"]]
    if (sealed["sha256"][config["dataset_config"]] != sha256_file(data_path)
            or any(sealed["checks"].values())):
        raise ValueError("Dataset configuration or checks differ from the successful Pred-S0 seal")
    layout = panel_row_groups(read_panel_footer(panel_path))
    if {name: sum(groups.values()) for name, groups in layout.items()} != {
        name: information["rows"] for name, information in sealed["splits"].items()
    }:
        raise ValueError("Parquet row-group counts differ from the sealed split manifest")

    pred_s1_path = ROOT / config["pred_s1_manifest"]
    pred_s1 = json.loads(pred_s1_path.read_text("utf-8"))
    seed, alpha = config["random_seed"], config["interval_alpha"]
    if pred_s1["settings"]["interval_alpha"] != alpha:
        raise ValueError("Pred-S1 and Pred-S2 interval_alpha must match to reuse archived intervals")
    prior_archive = pred_s1_path.parent / "val_predictions.parquet"
    archive_digest = sha256_file(prior_archive)
    if (
        pred_s1["stage"] != "Pred-S1" or pred_s1["backend"] != "catboost"
        or pred_s1["frozen_test_touched"] is not False
        or pred_s1["panel_sha256_from_pred_s0"] != panel_digest
        or pred_s1["panel_split_digests_verified"]["val"] != sealed["split_digests"]["val"]
        or pred_s1["outputs_sha256"][prior_archive.name] != archive_digest
    ):
        raise ValueError("Pred-S1 baseline archive or panel references failed SHA-256 verification")
    train = load_panel_split(panel_path, "train", allow_frozen_test=False, expected_digest=sealed["split_digests"]["train"])
    if len(train) != sealed["splits"]["train"]["rows"] or sorted(train["as_of_year"].unique()) != data["base_years"]["train"]:
        raise ValueError("Train row count or years differ from Pred-S0")
    subtrain = train.loc[train["as_of_year"].isin(subtrain_years)]
    calibration = train.loc[train["as_of_year"].eq(cal_year)]
    weight_fit, conformal_cal = split_hybrid_calibration(calibration, seed)
    hybrid_calibration = {
        "seed": seed, "grid_points": len(WEIGHT_GRID), "shrinkage": BLEND_SHRINKAGE,
        "objective": "0.7 * MAE / std + 0.3 * RMSE / std + shrinkage * (w - 0.5)^2",
    }
    for name, fold in (("weight_fit", weight_fit), ("conformal_cal", conformal_cal)):
        blocks = sorted(fold["spatial_block_id"].unique())
        hybrid_calibration[name] = {"rows": len(fold), "n_spatial_blocks": len(blocks), "block_ids": blocks}
    overlap = set(hybrid_calibration["weight_fit"]["block_ids"]).intersection(
        hybrid_calibration["conformal_cal"]["block_ids"],
    )
    hybrid_calibration["overlapping_spatial_blocks"] = len(overlap)
    if overlap or len(weight_fit) + len(conformal_cal) != len(calibration):
        raise ValueError("Hybrid calibration requires a disjoint, complete spatial-block partition")
    torch.use_deterministic_algorithms(True)
    runtime = _probe_device(config["device"])
    print(f"Verified the sealed footer, train content and Pred-S1 archive hashes. "
          f"PyTorch {torch.__version__} on {runtime['device']}.", flush=True)
    settings = NeuralSettings(**config["neural"])
    k3_settings = K3Settings(**config["k3"])
    adapter = config["k4"]["adapter_width"]
    common = {"settings": settings, "device": config["device"], "random_seed": seed,
              "case_prior_top_k": data["case_prior_top_k"]}
    k2_groups = ("base", "k1", "k2")
    forecasters, curves, fit_details, training_times = {}, {}, {}, {}
    designs = (
        (TEMPORAL, ("base",), None, None),
        (SEPARATE, k2_groups, None, None),
        (SHARED, k2_groups, adapter, None),
        (NEURAL, k2_groups, adapter, k3_settings),
    )
    for name, groups, adapter_width, regularization in designs:
        print(f"Fitting {name} point and quantile models with inner spatial-block holdouts.", flush=True)
        started = perf_counter()
        kwargs = {**common, "groups": groups, "adapter_width": adapter_width, "regularization": regularization}
        point = KGSTMTNRegressor(**kwargs)
        quantile = KGSTMTNRegressor(**kwargs, quantile=True)
        forecasters[name] = SplitConformalForecaster(point, quantile, alpha).fit(train, subtrain, calibration)
        fit_details[name] = {"point_train": point.fit_summary, "quantile_subtrain": quantile.fit_summary}
        curves[name] = {"point_train": point.training_curves, "quantile_subtrain": quantile.training_curves}
        training_times[name] = perf_counter() - started
        print(f"Completed {name} in {training_times[name]:.1f}s.", flush=True)

    print("Fitting hybrid weights and conformal intervals on disjoint 2022→2023 spatial blocks.", flush=True)
    started = perf_counter()
    tree_args = {
        **pred_s1["settings"]["gbdt"], "backend": "catboost", "random_seed": pred_s1["settings"]["random_seed"],
    }
    oof_neural = KGSTMTNRegressor(k2_groups, **common, adapter_width=adapter, regularization=k3_settings)
    with threadpool_limits(limits=tree_args["threads"]):
        weights, counts = fit_chronological_weights(
            oof_neural, DualModeGBDT(("base", "k1"), **tree_args), subtrain, weight_fit,
        )
        full_tree = DualModeGBDT(("base", "k1"), **tree_args).fit(train)
        quantile_tree = DualModeGBDT(("base", "k1"), **tree_args, quantiles=QUANTILES).fit(subtrain)
    proposed = forecasters[NEURAL]
    hybrid_point = HybridEnsemble(proposed.point_model, full_tree, weights)
    hybrid_quantile = HybridEnsemble(proposed.quantile_model, quantile_tree, weights, quantile=True)
    forecasters[HYBRID] = SplitConformalForecaster(hybrid_point, hybrid_quantile, alpha).calibrate(
        train, subtrain, conformal_cal,
    )
    fit_details[HYBRID] = {"weight_estimation_point_subtrain": oof_neural.fit_summary}
    curves[HYBRID] = {"weight_estimation_point_subtrain": oof_neural.training_curves}
    training_times[HYBRID] = perf_counter() - started

    val = load_panel_split(panel_path, "val", allow_frozen_test=False, expected_digest=sealed["split_digests"]["val"])
    if len(val) != sealed["splits"]["val"]["rows"] or set(val["as_of_year"]) != {val_year}:
        raise ValueError("Validation row count or year differs from Pred-S0")
    forecasts, adjustments = _load_pred_s1(prior_archive, pred_s1, val, full_tree)
    features = val.drop(columns=[name for name in val if name.startswith(("target_", "eval_only_"))
                                 or name in {"after_eval_year", "eval_target_full_5"}])
    for name, forecaster in forecasters.items():
        print(f"Predicting {name} on the validation features.", flush=True)
        forecasts[name] = forecaster.predict_frame(features, allow_frozen_test=False)
        adjustments[name] = {f"{mode}/{index}": {"adjustment": adjustment, "n": n}
                             for (mode, index), (adjustment, n) in forecaster.adjustments.items()}
    pqi_mae = _pqi_synthesis_mae(forecasts)
    print(f"Scoring all models on {len(val):,} rows and resampling 1 km spatial blocks.", flush=True)
    metrics, bootstrap = evaluate_predictions(
        val, forecasts, comparisons=COMPARISONS, repeats=config["bootstrap_resamples"], seed=seed,
    )
    metrics["pqi_synthesis_mae"] = metrics["model"].map(pqi_mae).where(metrics["indicator"].eq("pqi"))
    unified = metrics[metrics["mode"].eq("unified_all_pci") & metrics["regime"].eq("all_operational")]
    archive = validation_predictions(val, forecasts)
    if (len(unified) != len(forecasts) or not unified["n"].eq(len(val)).all()
            or len(archive) != len(val) * len(forecasts) or archive.duplicated(["model", "panel_row_id"]).any()):
        raise ValueError("Every model must cover the full validation population exactly once")
    # An expansion of the bounded raw interval leaves its median unchanged.
    for name in (*SUBINDICES, "pqi"):
        archive[f"{name}_raw_p50"] = archive[f"{name}_conformal_p50"] = archive[f"{name}_p50"]
    archive["target_source_record_id"] = val.loc[archive["panel_row_id"], "target_source_record_id"].to_numpy()
    code = ROOT / "src/pavement_knowledge/prediction"
    inputs = [config_path, data_path, panel_manifest, pred_s1_path, Path(__file__).resolve(), *sorted(code.rglob("*.py"))]
    manifest = {
        "stage": "Pred-S2", "frozen_test_touched": False, "panel_splits_read": ["train", "val"],
        "validation_loaded_after_fitting": True, "device_used": config["device"], "settings": config,
        "runtime": {
            **runtime, "python": platform.python_version(), "machine": platform.machine(), "macos": platform.mac_ver()[0],
            "packages": {name: version(name) for name in ("catboost", "duckdb", "numpy", "pandas", "pyarrow", "scikit-learn")},
        },
        "folds": {
            name: {"base_years": sorted(set(rows["as_of_year"])), "rows": len(rows)}
            for name, rows in (("point_train", train), ("subtrain", subtrain), ("calibration", calibration), ("validation", val))
        },
        "fit_details": fit_details, "training_times_seconds": training_times,
        "pqi_synthesis_mae": pqi_mae, "calibration_adjustments": adjustments,
        "hybrid_calibration": hybrid_calibration,
        "ensemble_weights": {f"{mode}/{index}": {"neural": w, "tree": 1 - w, "n": counts[mode, index]}
                             for (mode, index), w in weights.items()},
        "panel_path": data["panel"], "panel_sha256_from_pred_s0": panel_digest,
        "panel_sha256_verified": False,
        "panel_row_group_layout": {name: {"ids": list(groups), "rows": sum(groups.values())} for name, groups in layout.items()},
        "panel_split_digests_verified": {split: sealed["split_digests"][split] for split in ("train", "val")},
        "pred_s1_archive_sha256": archive_digest, "pred_s1_point_refits_array_equal": [PERSISTENCE, TREE],
        "validation_prediction_rows": len(archive), "bootstrap_comparisons": COMPARISONS,
        "inputs_sha256": {str(path.relative_to(ROOT)): sha256_file(path) for path in inputs},
    }
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as staging:
        temporary = Path(staging)
        _write_json(temporary / "training_curves.json", curves)
        _write_json(temporary / "val_metrics_summary.json", {
            "split": "val", "validation_rows": len(val), "pqi_synthesis_mae": pqi_mae,
            "metrics": json.loads(metrics.to_json(orient="records", double_precision=15)),
        })
        metrics.to_csv(temporary / "val_model_comparison.csv", index=False)
        bootstrap.to_csv(temporary / "val_k3_k4_ablation_bootstrap.csv", index=False)
        archive.to_parquet(temporary / "val_predictions.parquet", index=False, compression="zstd")
        (temporary / "pred_s2_report.md").write_text(_report(metrics, bootstrap, manifest), "utf-8")
        files = sorted(temporary.iterdir())
        manifest["outputs_sha256"] = {path.name: sha256_file(path) for path in files}
        manifest_path = temporary / "manifest.json"
        _write_json(manifest_path, manifest)
        for path in (*files, manifest_path):
            path.replace(output / path.name)
    print(unified[["model", "n", "mae", "rmse", "picp_raw", "picp_conformal"]].to_string(index=False), flush=True)
    print(f"Wrote {len(archive):,} forecasts, {len(metrics)} metric rows and {len(bootstrap)} paired intervals "
          f"to {output.relative_to(ROOT)}.", flush=True)


if __name__ == "__main__":
    main()
