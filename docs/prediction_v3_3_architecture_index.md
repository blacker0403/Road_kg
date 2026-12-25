| Prediction v3.3 | P1–P5 · Modules A–D |
|---|---|
| 入口 | [run_prediction_v3_3.py](../scripts/prediction_v3_3/run_prediction_v3_3.py) · [YAML](../configs/prediction_v3_3/prediction_v3_3.yaml) |
| 数据边界 | DuckDB `read_only=True` · `traffic_year ≤ t` · `evaluation_year ≤ t` · 实际可用时间未知 |
| 训练 / 运营 | 标签 ≤ 2024 · 2025 起报 · 2026–2030 |
| 评价 | 2025 标签 `exploratory_post_unsealing` · 2026 规范事后参照 |
| 输出 | `knowledge_kind=model_prediction` · `advisory_only=True` · `registered_mainline_release=true` |
| P5 | [主线锁](../configs/thesis_evaluation_v3/mainline_prediction_v3_3_sha256.json) · [发布测试](../tests/prediction_v3_3/test_v3_3_release.py) · [验收记录](progress.md#prediction-v3-3) |
| 复算 | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src .venv/bin/python -B scripts/prediction_v3_3/run_prediction_v3_3.py` |

```mermaid
flowchart TD
    DB[(DuckDB · 只读)] --> FE[年度截断 · ESAL · EB PSSI]
    V2[沥青面板 / 运营快照] --> FE
    FE --> A[ThreeState · 局部非对称 CQR · 风险校准]
    A --> C[全局高斯秩 Copula]
    C --> Y1[年度观测分布]
    FE --> S[附录 C · 路龄修正 S]
    FE --> M[机理联合衰减 · IPCW]
    S --> Y5[自然衰减 1–5 年]
    M --> Y5
    Y1 --> AU[首年同址差异审计]
    Y5 --> AU
    Y1 --> R[确定性选择器]
    Y5 --> R
    L[地区项目本地配对] --> R
    R --> V6[DomainAdapter · v3_3]
    R --> D[v3.2 · 隔离诊断]
```

| 模块 | 代码 | 证据 |
|---|---|---|
| A · 因果特征 | [feature_enrichment](../src/pavement_knowledge/prediction_v3_3/feature_enrichment.py) | [水泥路面分列](../results/research/prediction_v3_3/p1/cement.json) |
| A · 年度预测 | [annual_model_v3_3](../src/pavement_knowledge/prediction_v3_3/annual_model_v3_3.py) | [六臂与 LORO](../results/research/prediction_v3_3/annual_ablation_and_loro.csv) · [Pred-S3](../results/research/prediction_v3_3/p1/pred_s3_metrics.csv) |
| B · 多指标自然衰减 | [mechanistic_decay](../src/pavement_knowledge/prediction_v3_3/mechanistic_decay.py) | [系数](../results/research/prediction_v3_3/p2/mechanistic_coefficients.json) · [收缩](../results/research/prediction_v3_3/p2/mechanistic_shrinkage.csv) |
| B · 年龄曲线 | [appendix_c_benchmark](../src/pavement_knowledge/prediction_v3_3/appendix_c_benchmark.py) | [分期回测](../results/research/prediction_v3_3/horizon_backtest.csv) · [运营标定](../results/research/prediction_v3_3/operational_age_fit.json) |
| C · 联合风险 | [regime_copula](../src/pavement_knowledge/prediction_v3_3/regime_copula.py) | [五臂](../results/research/prediction_v3_3/p2/copula_summary.csv) · [配对检验](../results/research/prediction_v3_3/p2/copula_bootstrap.csv) |
| D · 工程评价 | [engineering_metrics](../src/pavement_knowledge/prediction_v3_3/engineering_metrics.py) | [分级、预养窗口、捕获率](../results/research/prediction_v3_3/p1/engineering.json) |
| 选择器 | [model_selector](../src/pavement_knowledge/prediction_v3_3/model_selector.py) | [选择矩阵](../results/research/prediction_v3_3/model_selection_matrix.json) · [首年审计](../results/research/prediction_v3_3/year1_coupling_audit.csv) |
| V6 | [domain_adapter](../src/pavement_knowledge/agent_v6/domain_adapter.py) · [transport](../src/pavement_knowledge/agent_v6/transport.py) | [路由与外发测试](../tests/prediction_v3_3/test_model_selector_and_v6_opt_in.py) |

| 输入条件 | 模型 / 状态 | 依据 |
|---|---|---|
| 内置路网 · 1 年 | annual_v3_3 · global_gaussian | JTG/T 5310-2026 §5.5.3–5.5.5 · PDF 21–22 |
| 内置路网 · 2–5 年 · 基准/低增长 | appendix_c_modified_s_age | JTG 5421-2018 式(C.2.5-1) · PDF 43 · 九窗等权 RMSE · 第 5 年外推 |
| 2–5 年 · medium/high / stress_test / ipcw | mechanistic_multi_index_v3_3 | C.2.1、C.2.4(2) · PCI Bias −1.17 · 5 估计量敏感性范围 |
| project_parquet · 相邻年配对 | 可用路龄 → 年龄修正 S · 缺龄 → 地区 Markov / 指数 | 同管理区段、方向、车道、桩号、版本 · 混合路龄 partial / model_coverage_counts |
| project_parquet · 无同址相邻年配对 | 持平初筛 · insufficient_local_pairs · HIGH_UNSEEN_ROUTE_MODE | 原分值与持平序列仅本地可见 |
| 单元潜在噪声 / 反事实情景 | prediction_v3_2 · advisory_diagnostic_only | 隔离诊断 |
| M3-KG-STMTN | benchmark_only | 清洁 11,052 · q50 MAE 1.6778 · K1_v4_1 1.3803 · 归档 LORO 11,706 |

| 数据契约 | 值 |
|---|---|
| [年度 Parquet](../data/prediction_v3_3/operational_annual_2025_v3_3.parquet) | 14,090 行 · 均值 / q50 / CQR · PCI 降级 5,456 · 完整 8,634 |
| [多年 Parquet](../data/prediction_v3_3/operational_5yr_multi_index_v3_3.parquet) | 352,250 行 · segment_id × model × scenario × horizon · 年龄基准 1 + 机理 4 |
| 首年差值 | 自然曲线 − 年度条件均值 · 基准情景 · 同单位、同起点 · 两条路径分别保留 |
| 年度风险 | prob_lt_threshold = P(PCI < 90) · joint_any_exceed_prob = P(PCI < 92 或 RQI/RDI/SRI 任一 < 90) |
| 联合支撑 | full_5 · JTG 5210-2018 表4.0.2 注1（pending_review，研究参照）· pci_fallback 无 PQI / 联合概率 |
| 运营联合概率 | max(全局高斯联合频率, 已校准 PCI < 90 概率) · 原频率 joint_any_exceed_prob_raw |
| 缓存与快照 | [P1 来源](../results/research/prediction_v3_3/p1/provenance.json) · [P2 来源](../results/research/prediction_v3_3/p2/provenance.json) · 运营快照 SHA-256 / 训练截止年 / 起报年核验 |
| V6 | forecast_version 默认 v3_1 · 显式 v3_3 · scope.metric = PCI/RQI/RDI/SRI/PQI · 内置快照仅 2025 |
| 版本边界 | 工具 schema 原样 · 压力测试参数限宿主适配器 · 项目未挂载内置预测 |
| [技术数表](../results/research/prediction_v3_3/prediction_v3_3_report.md) | [清单](../results/research/prediction_v3_3/manifest.json) · [图形校验](../results/research/prediction_v3_3/figure_validation.json) |

| [绘图模块](../src/pavement_knowledge/prediction_v3_3/figures_v3_3.py) | 600 DPI | SVG |
|---|---|---|
| 消融与 LORO | [PNG](../results/research/prediction_v3_3/figures/fig_p33_1_knowledge_ablation_and_loro.png) | [矢量](../results/research/prediction_v3_3/figures/fig_p33_1_knowledge_ablation_and_loro.svg) |
| 五年机理曲线 | [PNG](../results/research/prediction_v3_3/figures/fig_p33_2_mechanistic_multi_index_5yr.png) | [矢量](../results/research/prediction_v3_3/figures/fig_p33_2_mechanistic_multi_index_5yr.svg) |
| 附录 C 与分期回测 | [PNG](../results/research/prediction_v3_3/figures/fig_p33_3_appendix_c_and_horizon_backtest.png) | [矢量](../results/research/prediction_v3_3/figures/fig_p33_3_appendix_c_and_horizon_backtest.svg) |
| Copula 与工程捕获率 | [PNG](../results/research/prediction_v3_3/figures/fig_p33_4_copula_and_engineering_capture.png) | [矢量](../results/research/prediction_v3_3/figures/fig_p33_4_copula_and_engineering_capture.svg) |
