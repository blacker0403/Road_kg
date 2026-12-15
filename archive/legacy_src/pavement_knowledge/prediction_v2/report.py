"""Generate the report from persisted comparisons, then seal inputs and outputs."""
import json

import pandas as pd

from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests
from . import CFG, CONFIG, DATA, OUT, ROOT, META, POST
from .models_v2 import MAIN, PERSIST, ALIGNED, PCI


def table(frame, headers):
    lines = ["| " + " | ".join(headers) + " |", "|"+ "---|"*len(headers)]
    for row in frame.itertuples(index=False, name=None):
        lines.append("| " + " | ".join("—" if pd.isna(x) else f"{x:.4f}" if isinstance(x, float)
                                      else str(x) for x in row) + " |")
    return "\n".join(lines)


def report(devices, elapsed):
    def load(stem):
        return pd.read_csv(OUT/f"pred_v2_{stem}.csv")

    audit = json.loads((DATA/"panel_manifest_v2.json").read_text())["audit"]
    perf = load("model_comparison")
    unified = perf[perf["mode"].eq("unified")]
    window = unified[unified.as_of_year.eq(2024)].set_index("model")
    point = unified.pivot(index="model", columns="as_of_year", values="mae").reindex(window.index)
    point["rmse"] = window.rmse
    point["brier"] = window.full_score_brier
    loro = load("loro_comparison").pivot(index="route_id", columns="model", values="mae")[[PERSIST, ALIGNED, MAIN]]
    delta = load("k1_k4_ablation")
    delta = delta[delta["mode"].eq("unified")]
    ladder = delta.pivot(index="added", columns="as_of_year", values="delta_mae").reindex(delta.added.unique())
    warning = load("risk_warning_metrics")
    risk = warning[(warning["mode"] == "pci_fallback") & (warning.indicator == PCI) & (warning.as_of_year == 2024)].iloc[0]
    warnings = warning[warning.n > 0][["as_of_year", "mode", "indicator", "positives", "tp", "alerts",
                                      "threshold_recall", "precision", "f1", "pr_auc", "brier", "recall_top_5pct",
                                      "recall_top_10pct"]].copy()
    for key in ["tp", "alerts"]:
        warnings[key] = warnings[key].astype(int)
    cover = []
    for name, stem in [("空间留块", "conformal_spatial_only"), ("历年前推合并", "conformal_forward_pooled"),
                       ("最近前推", "conformal_tail_joint")]:
        c = load(stem)
        joint = c[(c.indicator == "joint_5") & (c.baseline_score_tier == "all")]
        cover.append(joint.assign(method=name)[["method", "as_of_year", "n", "coverage", "mean_width",
                                                 "coverage_pci_lt90", "coverage_abs_delta_ge2"]])
    joint24 = joint[joint.as_of_year == 2024].iloc[0]
    tail = c[(c["mode"] == "pci_fallback") & (c.as_of_year == 2024) & (c.baseline_score_tier == "all")].iloc[0]
    sensitivity = load("guangyun_sensitivity")
    samples = sensitivity[(sensitivity["mode"] == "unified") & sensitivity.model.isin([PERSIST, MAIN])]
    counts = samples[samples.model == MAIN].set_index("sample").n
    boot = load("bootstrap")
    boot = boot[(boot.model == MAIN) & (boot["sample"] == "all")]
    diag = load("mixture_diagnostics")
    dev = ", ".join(sorted({d["device"] for d in devices}))
    return f"""# 路面性能预测 v2 实验报告

## 核心发现

2024→2025 已经解封，本报告涉及该窗口的全部比较、消融、留一、敏感性及区间评价均标记为 `regime_tag = "{POST}"`。这是探索性复核，不能替代新留出集。前两窗为滚动历史验证。以下误差单位均为指数分，差值按新模型减参照计算，负值代表误差下降。

完整两阶段模型的统一 PCI MAE 为 {window.loc[MAIN,'mae']:.4f}，持续性为 {window.loc[PERSIST,'mae']:.4f}。RMSE 从 {window.loc[PERSIST,'rmse']:.4f} 降至 {window.loc[MAIN,'rmse']:.4f}。七路留一时，完整模型的微、宏平均 MAE 分别为 {loro.loc["micro", MAIN]:.4f}、{loro.loc["macro", MAIN]:.4f}，持续性为 {loro.loc["micro", PERSIST]:.4f}、{loro.loc["macro", PERSIST]:.4f}。降级车道预警命中 {int(risk.tp)}/{int(risk.positives)}，需检查 {int(risk.alerts)} 个单元。最近前推校准的五项联合覆盖率为 {joint24.coverage:.2%}，低 PCI 子集为 {joint24.coverage_pci_lt90:.2%}。

## 面板、证据与隔离

按 v1 相同的路段、方向、车道、年度、覆盖率与来源优先级，从只读 DuckDB 重建年度记录。广云 G80 有 {audit['dropped_guangyun_segment_count']} 个单元的 2020 年 PCI 低于 100 且与 2025 年相等。在空间邻居计算前丢弃其 {audit['dropped_guangyun_equal_non100_2025_rows']} 条 2025 年观测，保留这些单元在 2020–2024 年的有效历史。清洗后共 {audit['annual_rows']:,} 条年度记录，{audit['transitions']:,} 条跃迁与剔除相同目标后的 v1 逐行核对了来源、单元、模式和标签。相同记录区间不能证明五个单项的实际观测范围完全一致。2025 运营快照共 {audit['operational_rows']:,} 个单元，其中 S6 外侧车道 {audit['cold_starts']:,} 个单元缺少上年 PCI。其预测年份为 2026，尚无真值。

按实测车道编码核对上行 A/C/E、下行 B/D/F 的配置，只取当年同方向、桩号区间相同的直接邻道。{audit['lateral_rows']:,} 行有横向观测，其中 {audit['lateral_gated_rows']:,} 行通过结构与分区检查。{audit['mixed_structure_rows']:,} 行的主导结构覆盖率低于 100%，不参与跨单元聚合。纵向两侧分别检查，{audit['retained_boundary_rows']:,} 行在结构边界仍有有效同结构邻居。相邻车道未测时保留缺失。交通量仅取不晚于基准年的记录，{audit['traffic_masked']:,} 行异常值统一屏蔽，原值与截顶值单列。表层养护龄仅取有非回填证据、无当时已知冲突且严格早于检测年的车道级表面工法标注。结构实际生效时间与资料实际可用时间未核实，年度截断不能证明当时已取得资料。

按路线和 1 km 块固定散列分配拟合、概率校准和区间校准，比例约 7∶1∶2。每窗只用截至基准年的结果。所有方法采用同一拟合块。K2a、K2b 只允许同年、同分区、同一结构完整覆盖的单元交换观测，历史和运营行均执行此限制。已对全部年份交叉核对邻居来源与异分区目标记录，重合数为零。K2c 按 PCI 分箱、结构和模式匹配已完成跃迁，块内最多 3 条、每路最多 8 条，按 0.8 的年衰减加权。K2d 读取 P6 父案例，筛选 A/B 级、已审核表层工法和明确前后观测，保留 {audit['p6_eligible_parents']} 个候选。两类先验均排除本路、本块及校准块。父案例的后测年、首次非回填证据年、所有贡献 PCI 的子案例中最晚后测年均不得晚于基准年。子案例日期不全时排除父案例。在同结构且初始 PCI 距分箱中心不超过 3 分的样本上，以 8 个等效样本向合格池均值收缩。该差值跨越养护前后，不能当作因果效应。

严格截断后，最早可用 P6 证据在 2024 基准年出现。截止 2024 年结果的训练行只到 2023 基准年，K2d 无变异，模型会剔除常量列。零增量表示尚不可识别。另有 {audit['dropped_guangyun_p6_parents']} 个 P6 父案例的汇总差值涉及被丢弃的 2025 年后测，已从 v2 先验池排除。

## 三窗统一 PCI 点预测

第一阶段用 CatBoost 估计满分事件并在独立块上做 Platt 校准。第二阶段拟合未满分样本的残差，再按满分概率计算条件均值的加权和。满分 Brier 越低越好。五项齐备时按项目 JTG 5210—2018 权重合成 PQI。统一 PCI 包含所有基准行，分项 Full-5 仅评价次年五项均可用者，故末窗两种分组数相加少一行。

{table(point.reset_index(), ["模型","2022→23 MAE","2023→24 MAE","2024→25 MAE","末窗 RMSE","末窗满分 Brier"])}

### 逐级增量

K1 参照普通工程字段，K2a 至 K2d 依次加入纵向、横向、面板和工程案例。神经组从同样的 K1、K2 输入起步，依次加入 PQI 耦合、等级边界损失、无当年养护证据且无已知冲突时的上升惩罚、分历史长度的降级适配及可用辅助指标。末窗降级行当期四项辅助指标均缺失，不能据此单独证明保留辅助指标的收益。

{table(ladder.reset_index(), ["新增项","2022→23 ΔMAE","2023→24 ΔMAE","2024→25 ΔMAE"])}

### 逐路线留一

每折剔除目标路线的训练行、校准行和先验供体。微平均按单元等权，宏平均按路线等权。表中均为 2024→2025 统一 PCI MAE。

{table(loro.reset_index(), ["路线","持续性","两阶段 K1","两阶段 K1+K2abcd"])}

## 预警与未记录养护时的变化

PCI 预警覆盖两种模式，PQI 预警仅用 Full-5 样本拟合、校准和推理。概率阈值在校准块按 F2 选择。PR-AUC 用精确率与召回率曲线梯形积分，平均精确率另列在 CSV。末窗降级 PCI 阈值为 {risk.threshold:.4f}，误报 {int(risk.fp)}，固定 0.5 阈值召回为 {risk.recall_at_05:.2%}。F0 的 1/452 来自 Hybrid 点预测低于 90，两次评估的样本范围、判警规则和检查量均不同。三个窗口的降级车道均无次年 PQI 实测标签。降级模式的 PQI 风险概率和阈值均留空，状态为 `unavailable_pci_only`，不触发 PQI 预警。

{table(warnings, ["基准年","模式","指标","阳性","命中","预警","召回","精确率","F1","PR-AUC","Brier","前 5% 召回","前 10% 召回"])}

两个诊断头仅用截至基准年未见当年养护证据、且无已知冲突的样本训练和校准，分别识别 ΔPCI 小于 −2 和大于 2，其余为稳定区。两概率之和超过 1 时归一化。未记录不代表确认未养护。下表按事后记录筛选基准年和次年均未标注养护的子集。次年标注仅用于评价，不进入拟合、校准或推理。

{table(diag[["as_of_year","event","n","observed","probability","brier"]], ["基准年","事件","样本","观测比例","平均概率","Brier"])}

## 五指标同时覆盖

原始 10% 和 90% 分位数由训练块上的分位数回归估计。以半分位距和 0.5 分中较大值作局部尺度，取五项标准化绝对误差最大值，按模式、基准 PCI 档（低于 90、90 至不足 96、至少 96）、历史长度（1 年、至少 2 年）计算有限样本 80% 分位数。不足 25 条时先退回模式与分数档，再退回模式。联合区间围绕点预测构造。平均宽度是每行五项区间宽度的算术均值。

空间留块结果初次出现欠覆盖，随后增加两种历史前推复核，均只取独立区间块。合并法汇集历年预测误差，最近法按模式和历史长度取最近可用前推窗，避免早期单年训练误差长期主导。交付包使用最近法。该比较是在解封后开展，未用 2025 标签拟合半径。目标为 80%，时间漂移和空间相关下不能保证达到。F0 的 42.22% 是原 Hybrid 五个边际区间同时命中的比例，模型和区间宽度均有变化。

{table(pd.concat(cover), ["校准","基准年","样本","联合覆盖","平均宽度","PCI<90 覆盖","绝对变化≥2 覆盖"])}

降级车道的单项 PCI 区间仍然欠覆盖。2024→2025 的总体覆盖率为 {tail.coverage:.2%}，实测 PCI 低于 90 的 {int(tail.low_n)} 行仅为 {tail.coverage_pci_lt90:.2%}。不宜将该区间当作低分风险的可靠筛查工具。五项联合结果不能外推至降级模式。

## 广云敏感性与成对空间重抽样

统一 PCI 的 `all` 为清洗后的 {counts['all']:,} 行。另两种口径各自从 `all` 出发。`exclude_guangyun` 再排除广云剩余 {counts['all']-counts['exclude_guangyun']:,} 行，保留 {counts['exclude_guangyun']:,} 行。`exclude_equal_non100` 仅再排除其他路线的 {counts['all']-counts['exclude_equal_non100']} 条非满分同值记录，保留 {counts['exclude_equal_non100']:,} 行。

{table(samples[["sample","model","n","mae","rmse"]], ["口径","模型","样本","MAE","RMSE"])}

按路线和桩号分块，块内双向与各车道共同抽取。全量下相对持续性的 2,000 次成对 Bootstrap 百分位 95% 区间如下。

{table(boot[["metric","block_km","blocks","delta","ci_low","ci_high"]], ["指标","块长 km","块数","差值","下限","上限"])}

## 复现与用途

随机种子 42，神经训练设备 {dev}，按 Full-5 和 PCI 降级、单年冷启动和多年历史四组抽查。评分年缺少冷启动时用历史拟合行补足，仅用于设备核对。两端均检查有限性，CPU 回放最大绝对差 {max(x['cpu_max_diff'] for x in devices):.3g}。实验计时 {elapsed:.1f} 秒，含七路重拟合，不含面板重建、报告及最终哈希。逐行结果见 `predictions.parquet`、`loro_predictions.parquet`，历史校准分数见 `forward_calibration_scores.parquet`。用 `forecast_bundle` 加载已反序列化的 2024 截止包和 v2 特征行推理。全部预测仅供辅助，未写回实测库。
"""


def finalize(devices, elapsed):
    (OUT/"pred_v2_report.md").write_text(report(devices, elapsed))
    guard = verify_all_protected_manifests(ROOT)
    if not guard["all_intact"]:
        raise RuntimeError("Protected file drift")
    sources = [CONFIG, ROOT/"src/pavement_knowledge/audits/manifest_guard.py",
               ROOT/"results/research/design_audit_f0/summary.json"]
    for folder in ("src/pavement_knowledge", "scripts", "tests"):
        sources.extend((ROOT/folder/"prediction_v2").glob("*.py"))
    sources.extend(DATA.glob("*.parquet"))
    sources.append(DATA/"panel_manifest_v2.json")
    manifest = dict(**META, regime_tag=POST, config=CFG, elapsed_seconds=elapsed,
                    verify_all_protected_manifests=guard, neural_runs=devices,
                    inputs_sha256={str(p.relative_to(ROOT)): sha256(p) for p in sorted(sources)},
                    outputs_sha256={p.name: sha256(p) for p in sorted(OUT.iterdir())
                                    if p.is_file() and p.suffix in [".csv", ".md", ".parquet", ".pkl"]})
    (OUT/"manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"Finished in {elapsed:.1f}s. Protected manifests intact: {guard['all_intact']}")
