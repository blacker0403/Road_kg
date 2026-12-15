"""Chinese research report assembled from the locked evaluation tables."""

import pandas as pd

from pavement_knowledge.prediction.normative import STANDARD_URL

PCI = "pci_standard"
UNIFIED = "unified_all_pci"
TREE = "M1+K1"
NEURAL = "M3-KG-STMTN"
HYBRID = "M3+M1-Hybrid"


def _table(headers, rows):
    def cell(value):
        if pd.isna(value):
            return "—"
        if isinstance(value, float):
            return f"{value:.4f}"
        return str(value)

    def line(values):
        return "| " + " | ".join(map(cell, values)) + " |"

    return "\n".join([line(headers), line(["---"] * len(headers)), *(line(row) for row in rows)])


def _select(frame, mode=UNIFIED, indicator=PCI, regime="all_operational"):
    return frame.loc[frame["regime"].eq(regime) & frame["mode"].eq(mode) & frame["indicator"].eq(indicator)]


def _interval(row):
    if pd.isna(row.ci_low) or pd.isna(row.ci_high):
        return "—"
    return f"{row.error_reduction:+.4f} [{row.ci_low:+.4f}, {row.ci_high:+.4f}]"


def report_text(tables, manifest):
    metrics, bootstrap = tables["test_model_comparison"], tables["test_paired_bootstrap"]
    rolling, loro = tables["rolling_origin_stability"], tables["loro_route_generalization"]
    subgroups, intervals = tables["test_subgroup_robustness"], tables["test_interval_calibration"]
    attribution, cases = tables["test_feature_attribution"], tables["test_case_trajectories"]
    counts = manifest["test_counts"]
    unified = _select(metrics).set_index("model")
    fallback = _select(metrics, "pci_fallback").set_index("model")
    pqi = _select(metrics, "full_5", "pqi").set_index("model")
    natural = _select(metrics, regime="natural_evolution").set_index("model")
    hybrid_folds = manifest["locked_test"]["fit_details"][HYBRID]
    weight, cal = hybrid_folds["weight_fit"], hybrid_folds["conformal_cal"]
    lines = [
        "# Pred-S3 锁定测试、时空稳健性与区间评价",
        "",
        f"授权解封 2024→2025。测试包含 {counts['rows']:,} 条逐年跨期记录、{counts['spatial_blocks']} 个 1 km 空间块，"
        f"其中完整五项标签 {counts['eval_target_full_5']:,} 条、PCI 降级 {counts['input_pci_fallback']:,} 条、"
        f"五项输入齐备但标签部分缺失 {counts['full_input_partial_target']} 条，自然演变口径 {counts['natural_regime']:,} 条。"
        "完整标签口径用于五项和 PQI 的横向比较。部分标签行保留五项预测并进入统一 PCI 评分。",
        "",
        "## 1. 锁定协议",
        "",
        "点模型使用 2020–2023 基准年 41,784 条跃迁，最晚标签为 2024 年。分位数模型与融合权重的外推子模型使用 "
        "2020–2022 基准年的 30,078 条跃迁，最晚标签为 2023 年。单模型 80% 区间在 "
        "2023→2024 共 11,706 条记录上按模式和可用指标校准。",
        "",
        f"融合模型用锁定种子 {hybrid_folds['seed']} 将当年空间块分为 {weight['n_spatial_blocks']} 块"
        f"（{weight['rows']:,} 条）拟合凸权重，另用 {cal['n_spatial_blocks']} 块（{cal['rows']:,} 条）校准区间。"
        "两个集合的空间块互斥。权重拟合使用更早年份模型。所有时间折和留一路折完成拟合与校准后才读取测试行组。"
        "面板文件和三组内容摘要与 Pred-S0 一致，前阶段配置和产物经只读哈希校验。",
        "",
        "PQI 按沥青高速公路五分项加权生成，依次为 PCI 0.35、RQI 0.30、RDI 0.15、PBI 0.10、SRI 0.10。"
        "分项点值限于 [0,100]，PQI 点预测逐行通过确定性合成校验。一般等级的优级从 90 分起，"
        f"高速公路专项 PCI 优级从 92 分起。预警阈值沿用前阶段实验口径。 [JTG 5210—2018 §7.4.3 与表 4.0.2]({STANDARD_URL})",
        "",
        "自然演变口径排除基准年或评价年有已标注车道养护、方向候选养护或养护时间冲突的记录。"
        "资料可用时间与年度截断是两个维度，历史养护标注仍可能遗漏。"
        "下表的 MAE、RMSE、Bias 与区间宽度以指标分计。",
        "",
        "## 2. 一次性锁定测试比较",
        "",
        _table(["模型", "统一 PCI MAE", "RMSE", "R²", "MSE Skill", "Bias", "自然演变 PCI MAE", "完整五项 PQI MAE", "降级 PCI MAE"],
               ((name, row.mae, row.rmse, row.r2, row.skill_mse_vs_persistence, row.bias,
                 natural.at[name, "mae"], pqi.at[name, "mae"], fallback.at[name, "mae"]) for name, row in unified.iterrows())),
        "",
        "完整五项标签 cohort 的各分项采用同一组记录。括号内为空间块百分位 95% 区间。",
        "",
    ]
    five = metrics.loc[metrics["mode"].eq("full_5") & metrics["regime"].eq("all_operational")]
    lines += [
        _table(["指标", "有效 n", "最低 MAE 模型", "MAE", "95% CI", "模型 PICP", "模型 MPIW", "模型 Winkler"],
               ((i, int(row.n), row.model, row.mae, f"[{row.mae_ci_low:.4f}, {row.mae_ci_high:.4f}]",
                 row.picp_conformal, row.mpiw_conformal, row.winkler_conformal)
                for i, group in five.groupby("indicator", sort=False) for row in [group.loc[group["mae"].idxmin()]])),
        "",
        "完整分母、保护性预警 F1 和召回、宏平均 F1、得分限幅前后越界率、风险尾部及区间指标见 "
        "[锁定点预测与区间指标](test_model_comparison.csv)。统计含 11 个模型、两种评价口径与八个指标×模式组合。",
        "",
        "### 知识增量与空间相关不确定性",
        "",
        "正值表示相对比较基线的 MAE 下降。按路线前缀的 1 km 块成对抽样 2,000 次，每次保留块内百米记录和同一模型配对。"
        "分位区间以记录加权均值为统计量，低于或高于零的结果在本批次给出相应方向的证据，跨零的结果方向仍不确定。"
        "这些区间为逐对、逐指标估计，未作多重比较调整。",
        "",
    ]
    all_mae = bootstrap.loc[bootstrap["regime"].eq("all_operational") & bootstrap["error"].eq("mae")]
    lookups = {f"{m}/{i}": _select(all_mae, m, i).set_index(["model", "reference"])
               for m, i in [(UNIFIED, PCI), ("full_5", "pqi"), ("pci_fallback", PCI)]}
    lines += [
        _table(["模型", "比较基线", "统一 PCI ΔMAE [95% CI]", "完整五项 PQI", "降级 PCI"],
               ((model, ref, *(_interval(frame.loc[(model, ref)]) for frame in lookups.values()))
                for model, ref in manifest["settings"]["comparisons"])),
        "",
        "K1 对应 M1+K1 相比 M1-Base，K2 对应 M1+K1+K2 相比 M1+K1，"
        "K4 对应 M3-NoK3 相比 M3-NoK3-NoK4，K3 对应 M3-KG-STMTN 相比 M3-NoK3。"
        "树模型的 K2 包含相邻单元特征和历史案例先验，两部分贡献在这组比较中合并。"
        "神经消融的轮数由各次拟合在内部空间块上选取，反映锁定训练流程整体的差异。",
        "",
        _table(["自然演变模型", "统一 PCI MAE", "预测跃升 >1 (%)", "预测跃升 >2 (%)", "尾部 n", "尾部 MAE", "尾部 Skill"],
               ((name, row.mae, 100 * row.positive_jump_gt_1_rate, 100 * row.positive_jump_gt_2_rate,
                 int(row.n_tail), row.mae_tail, row.skill_tail) for name, row in natural.iterrows())),
        "",
        "风险尾部定义为期初小于 90 分或实际跨年变化绝对值至少 2 分。"
        "该指标采用事后标签分层。自然演变跃升率描述模型行为，可能受检测波动、回归均值和漏记养护影响。"
        "完整成对结果见 [测试块 Bootstrap](test_paired_bootstrap.csv)。",
        "",
        "## 3. 三个滚动起点",
        "",
        "2022→2023 由 2020–2021 拟合，2020 子训、2021 校准。2023→2024 复用 SHA-256 验证后的 Pred-S1/S2 逐行预测，"
        "逐行核对 ID、模式与来源并复算同口径指标。2024→2025 复用锁定测试。各组均为下一年度预测。",
        "",
    ]
    trend = _select(rolling).pivot(index="model", columns="origin", values="mae")
    lines += [
        _table(["模型", "2022→2023 (11,742)", "2023→2024 (11,706)", "2024→2025 (11,706)"],
               ((name, *trend.loc[name, [2022, 2023, 2024]]) for name in manifest["settings"]["core_models"])),
        "",
        "前两个起点的标签属于已授权的开发历史，三窗之间可能共用百米单元和上下文。"
        "窗口差异同时反映年份波动、训练量变化与空间样本构成，时间稳定性按观察结果解释。"
        "分模式指标见 [滚动起点评价](rolling_origin_stability.csv)。",
        "",
        "## 4. 七条高速留一路泛化",
        "",
        "每折使用其余六条路线的历史拟合点模型、分位数模型、权重和校准。"
        "K2 的训练、校准与预测查询都改用六路参考库，逐个核对引用 ID 的池成员、评价年份、不同路线和不同空间块。"
        "内部神经选轮进一步按该折内部空间块重算案例先验。留出路线在预测时提供 2024 年及以前可见的基准检测和上下文。",
        "",
    ]
    route_scores = _select(loro.loc[loro["scope"].isin(["route", "macro", "micro"])])
    core = manifest["settings"]["core_models"]
    route_pivot = route_scores.pivot(index=["scope", "route_id", "n"], columns="model", values="mae")
    lines += [
        _table(["路线或汇总", "n", *core], ((route if scope == "route" else scope, int(n), *values[core])
                                             for (scope, route, n), values in route_pivot.iterrows())),
        "",
        "Macro 均权平均各路线的指标，Micro 汇集逐行预测。"
        "Micro Bootstrap 按实际贡献路线的空间块抽样，CSV 中 n_routes 按各模式与指标记录贡献数。",
        "",
    ]
    loro_boot = _select(loro.loc[loro["scope"].eq("micro_bootstrap") & loro["error"].eq("mae")])
    lines += [
        _table(["模型", "比较基线", "统一 PCI ΔMAE [95% CI]"],
               ((row.model, row.reference, _interval(row)) for row in loro_boot.itertuples())),
        "",
        "每折拆分与引用 ID 见 [留一路审计](loro_fold_audit.parquet)，双模式分组结果见 [留一路评价](loro_route_generalization.csv)。",
        "",
        "## 5. 校准、子组与特征诊断",
        "",
        "区间校准曲线以锁定的 q10/q50/q90 为形状，按正态中央区间分位数比缩放两侧半宽。"
        "每个名义水平在 2023→2024 独立使用有限样本共形分位数校准，保留逐水平校准规则，80% 与锁定预测逐行精确一致。"
        "校准后区间裁切至 [0,100] 并包住点预测。Winkler 分数为区间宽度加界外距离的 2/α 倍，越低越好。"
        "有限样本覆盖保证依赖可交换性，跨年变化及块内相关下以测试经验覆盖率为准。",
        "",
    ]
    i80 = unified[["picp_raw", "mpiw_raw", "winkler_raw", "picp_conformal", "mpiw_conformal", "winkler_conformal"]]
    lines += [
        _table(["统一 PCI 模型", "原始 PICP", "原始 MPIW", "原始 Winkler", "校准 PICP", "校准 MPIW", "校准 Winkler"],
               ((name, *row) for name, row in i80.iterrows())),
        "",
    ]
    curve = _select(intervals.loc[intervals["method"].eq("conformal") & intervals["model"].isin([TREE, NEURAL, HYBRID])])
    lines += [
        _table(["统一 PCI 名义覆盖率", TREE, NEURAL, HYBRID],
               ((target, *row[[TREE, NEURAL, HYBRID]]) for target, row in curve.pivot(
                   index="nominal_coverage", columns="model", values="picp").iterrows())),
        "",
        "相邻名义水平的区间可能不嵌套。高一档区间的下限抬升或上限收缩时计入非嵌套，"
        "各组的计数和比率以 non_nested_prev_count、non_nested_prev_rate 与覆盖率、宽度和 Winkler 分数一同记录。"
        " [测试区间校准](test_interval_calibration.csv)",
        "",
    ]
    summary = _select(subgroups.loc[subgroups["model"].eq(TREE)])
    summary = summary.loc[summary["subgroup"].isin(["lane_role", "structure_category", "structure_boundary", "traffic_sensitivity"])]
    traffic = summary.loc[summary["subgroup"].eq("traffic_sensitivity")].set_index("value")["n"]
    excluded = int(traffic["all_test"] - traffic["excluding_traffic_suspected_outliers"])
    lines += [
        _table([f"{TREE} 统一 PCI 子组", "分层", "n", "空间块", "MAE", "80% PICP"],
               ((row.subgroup, row.value, int(row.n), int(row.n_spatial_blocks), row.mae, row.picp_conformal)
                for row in summary.itertuples())),
        "",
        f"交通敏感性分组排除 {excluded} 条疑似异常标记，未知状态保留。"
        "结构边界分为已识别边界（boundary）、同类结构连续且至少有一个合格邻段的内部单元（confirmed_interior）、"
        "缺少可判定纵向邻段的单元（unassessable）。后者包含非标准长度单元。"
        "车道和结构混合效应随路线分布变化。小分组和相互重叠的分组按描述性结果解读。"
        "子组完整结果见 [测试子组稳健性](test_subgroup_robustness.csv)。",
        "",
    ]
    attr = attribution.loc[attribution["feature"].isna() & attribution["indicator"].eq(PCI)]
    attr = attr.pivot(index=["mode", "family"], columns="method", values="importance")
    lines += [
        _table(["PCI 模式", "特征族", "CatBoost 内置重要性", "联合置换 ΔMAE"],
               ((mode, family, row["catboost_prediction_values_change"], row["test_grouped_permutation_delta_mae"])
                for (mode, family), row in attr.iterrows())),
        "",
        "同一特征族的列按同一随机排列交换，保留族内相关性，预测残差所加的基准分固定为该段实测值。"
        "K1 总体与子族为嵌套诊断，置换增幅受相关特征和非典型组合影响。"
        "细项见 [测试特征归因](test_feature_attribution.csv)。",
        "",
        _table(["示例模式", "路线", "百米单元", "候选 n", "2025 实测 PCI", "2025 预测", "80% 下限", "80% 上限"],
               ((row.prediction_mode, row.route_id, row.segment_id, row.selection_candidates,
                 row.observed_pci, row.forecast, row.p10, row.p90) for row in cases.loc[cases["forecast"].notna()].itertuples())),
        "",
        "示例要求连续 2020–2025 实测 PCI、标准 100 m 网格、无已标注近期养护、测试年度实测下降，"
        "分别取主车道完整五项和外侧车道 PCI 降级候选中最接近各组实测下降中位数的单元，同值按 ID。"
        "两例用于解释预测区间的实际读法。逐年实测来源见 [案例轨迹](test_case_trajectories.csv)。",
        "",
    ]
    lowest = unified["mae"].idxmin()
    spatial = route_scores.loc[route_scores["scope"].eq("micro")].set_index("model")
    best_spatial = spatial["mae"].idxmin()
    lines += [
        "## 6. 结论及适用范围",
        "",
        f"- 本次观测到的最低统一 PCI MAE 为 {lowest} 的 {unified.at[lowest, 'mae']:.4f}，"
        f"完整五项 PQI 最低为 {pqi['mae'].idxmin()} 的 {pqi['mae'].min():.4f}，"
        f"外侧降级 PCI 最低为 {fallback['mae'].idxmin()} 的 {fallback['mae'].min():.4f}。"
        "同一批次的模型名次结合成对区间和任务成本解读。",
        f"- 七路留一路微平均统一 PCI 的最低 MAE 为 {best_spatial} 的 {spatial.at[best_spatial, 'mae']:.4f}，"
        f"同折持续性为 {spatial.at['M0a-Persistence', 'mae']:.4f}。空间迁移仍需路线基准观测和可追溯先验。"
        "现有七条高速与一个正式外部时间窗限制了对其他路网和年代的外推。",
        "- 评价支持下一年度工程评分与风险识别的比较。维护记录、交通质量与真实入档时点的不确定性保留，"
        "工程措施的因果收益需要独立证据。",
        "",
        "运行环境、拟合轮数、校准块 ID、输入和输出哈希见 [运行清单](manifest.json)。"
        "预测数据全部标记为 model_prediction。",
        "",
        "[论文图件目录](figures/)",
        "",
    ]
    return "\n".join(lines)
