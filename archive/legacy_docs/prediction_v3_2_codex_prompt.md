请先阅读以下仓库上下文与依据文件（只读，禁止修改原文件）：
- AGENTS.md、PROJECT_CONTEXT.md（顶部速览）、交接文档.md
- docs/antigravity_pci_forecast_prompt.md
- results/research/pci_recovery_audit_20261214/核查报告.md
- src/pavement_knowledge/prediction/models/markov_chain.py（cutoff_maintenance_flag）
- src/pavement_knowledge/prediction_v3_1/{panel_adapter.py,forecast.py,markov_ipcw_sensitivity.py}
- scripts/prediction_v3_1/run_pred_v3_1_experiments.py

任务目标（Stage 1 — prediction_v3_2 核心建模、全量证据重建、真实数据实验与独立验证）：
在完全隔离的 `prediction_v3_2` 版本目录中（`configs/prediction_v3_2/`、`src/pavement_knowledge/prediction_v3_2/`、`scripts/prediction_v3_2/`、`data/prediction_v3_2/`、`results/research/prediction_v3_2/`、`tests/prediction_v3_2/`），完成沥青路面标准 PCI 的共享潜在状态年度与五年情景预测模型，严格区分自然衰减、养护干预与检测波动。本阶段暂不改 `agent_v4`（Stage 2 接入）。

严禁违反的硬性边界：
1. 保留现有未提交工作区改动；严禁修改 `data/raw/`、`data/standard/`、`databases/pavement_knowledge.duckdb`（始终 `read_only=True`）、`uv.lock`、`environments/agent/uv.lock`、`app/index.html`、`results/research/prediction_v3_1/`、`results/research/agent_v4/` 及 9 份核心受保护清单、`knowledge_v3_unexposed/manifest.json` 覆盖的任何文件。
2. 禁止调用任何外部 LLM API 或触碰任何 SQLite 账本；禁止替换线上默认模型或重启现有服务。
3. 使用 `environments/agent/.venv/bin/python -B`、设置 `PYTHONPATH=.:src` 与 `MPLCONFIGDIR=/private/tmp/roadkg-mpl-v3_2`，pytest 统一加 `--basetemp=/private/tmp/roadkg-v3_2 -W error::FutureWarning`。

必须落实的 6 项核心科研规范（对原 prompt 的科学强化）：

【模块 1：问题复现测试与基线对照】
- 先编写回归对照测试，核对 `G80_GUANGYUN_DOWN_B_83200_83300` 的旧版归档数值（2025 实测 88.96；独立年度模型 2026 中位数 86.48；旧五年中增长情景 2026–2030 期望 92.03、92.98、93.17、93.07、92.80；且未计入 Novachip 效果）。这些仅作回归对照，严禁写成新模型目标值或特殊分支。

【模块 2：全量年度观测对养护与病害修补证据重建（`evidence.py`）】
- 从完整清洗面板 `data/prediction_v2/asphalt_panel_v2.parquet`（沿用广云 654 条异常隔离规则）与只读 DuckDB 出发，按路线、方向、车道、桩号正重叠与时间关联：养护事件、原始病害明细、纵/横裂条状修补与块状修补，以及相邻百米单元同步变化。
- 严格区分证据类别：
  1) `same_lane_strict_order`（严格位于两次检测年之间、同车道、非回填、无冲突）
  2) `same_lane_same_year_order_unknown`（同车道同年无具体日期，先后不明）
  3) `direction_level_candidate`（仅方向级候选）
  4) `conflict`（证据冲突）
  5) `suspected_routine_patch`（纵裂或横裂上年有正值次年未见正值，且对应方向条状修补由无正值变为有正值或长度增加；空栏、零值、缺检严格分开；仅作间接线索）
  6) `no_record_found`（未见对应记录，不等于确认未养护）
  7) `history_unprovided`（未提供养护历史）
- 保留原始行号、事件 ID、证据年份、空间覆盖比例、冲突及回填状态；同一事件跨表重复出现只计一次；绝不以 PCI 回升、达到 90 分或满分本身判定发生养护。
- 复核旧版 `[85, 90)` 同档训练样本：核对 838 条、次年达 90 分 617 条、修补迹象 280 条（174 新出现 + 106 增加）；核查 `2023→2024` 集中出现（约 217/280）是否受检测批次或病害分类口径变化影响。核查目录中的两份 Parquet 仅用于对账，严禁作训练集、真值或特征；若复算有差异须报告来源不凑数。

【模块 3：共享潜在状态的受约束状态空间模型（`observation_model.py`, `decay_model.py`, `intervention_model.py`, `simulator.py`）】
共享动力学关系：
  自然演化：X⁻[t+1] = max(0, X[t] - D[t])，D[t] >= 0
  养护情景：X[t+1]  = min(100, X⁻[t+1] + R[t+1])
  检测观测：Y[t]    ~ p(Y | X[t], 批次/质量/边界信息)，取值 [0, 100]

必须落实以下数学与识别要求：
1. **满分边界（`PCI = 100`）零膨胀 / 两阶段自然衰减 (`decay_model.py`)**：
   - 将自然衰减拆分为：① 病害萌生/脱离概率 `P(D[t] > 0 | X[t], covs)`（特别处理 `X[t] = 100` 点质量），与 ② 正衰减量分布 `D[t] | (D[t] > 0, X[t], covs)`（严格非负、允许持平，单调性落在潜态转移与每条模拟路径上，禁止前端压线、累计最小值或删除所有回升观测）。
   - 主分析排除明确干预与预先定义的高疑似修补窗口；同时针对“因低分/快速退化而更容易被养护”的**信息性删失偏差**，将清洁队列衰减估计与 **稳定化 IPCW（逆概率删失加权，报告 `p95/p99` 截断与 ESS）** 耦合作为核心对照/敏感性臂，完整披露剔除前后样本构成与 `[85, 90)` / `< 90` 选择偏差，并对同年不明、冲突和漏记风险做分层/降权敏感性分析。
2. **观测误差识别与边界感知观测层 (`observation_model.py`)**：
   - 先核查库内及 `data/standard/` 是否存在同点复测、检测精度或质控资料；
   - 在清洁、非满分（`Y < 100`）、无养护/无高疑似修补的连续三年链上，使用 **一阶差分滞后 1 阶负自协方差估计量** `Cov(ΔY_t, ΔY_{t+1}) = -σ_e² + Cov(D_t, D_{t+1})` 提供 `σ_obs` 的经验锚点，同时给出低/中/高三档 `σ_obs` 敏感性网格与厚尾（Student-t / 异常批次混合）稳健性检验，明确写出**参数可识别性矩阵**（绝不把全部正残差定义为检测误差）。
   - 观测分布 `p(Y | X)` 必须正确处理 `PCI = 100` 的右删失/点质量边界与 `[0, 100]` 支撑（避免在 `X = 100` 处对称截断产生向下偏差）。
   - **基年潜在初值 `X[t_0]` 滤波**：对每个单元沿可用历史 `t <= t_0` 运行严格因果的**体制切换前向状态空间滤波（网格/粒子滤波）**——在历史明确/高疑似养护跃迁处放开潜态重置，在无干预段按单调自然转移推进并由 `p(Y[t] | X[t])` 贝叶斯更新，分别输出基年实测 `Y[t_0]` 与潜在初值后验 `X[t_0]`（兼容仅有 1 年历史的外部单元），单调约束从潜在初值开始。
3. **养护干预注册表与反防御分层估计 (`intervention_model.py`)**：
   - 从 DuckDB 与工法目录构建全库 **Treatment Evidence Registry**，优先提取严格位于两年窗口 `(t, t+2)` 中间年、同车道、非回填、无冲突、空间覆盖清晰的事件，报告**独立候选连续工程数 (`n_projects`)**（而非仅百米单元数）、百米样本数、初始 PCI 支持域及路线分布。
   - 使用聚类稳健的分层缺口修复模型 `R = rho * (100 - X_pre)`（受 `[0, 100 - X_pre]` 约束，区分两年净变化与施工瞬时恢复量，控制时间跨度、初始路况、路龄、交通与工程内相关性）。
   - **双时序假设**：对指定施工年份 `T_treat`，分别支持 `pre_inspection`（当年检测前施工，当年即体现恢复）与 `post_inspection`（当年检测后施工，次年体现恢复）两种合理时序。
   - **反防御稀疏工法处理**：当某工法本地严格实证工程数低于预设最低门槛（如 Novachip 若为 0 或极少工程），**严禁虚构恢复点值**；必须返回 `evidence_tier="insufficient_empirical_evidence"`、`point_estimate=None`、保留自然衰减轨迹并明确列出证据缺口（同时列出同类/相近工法实证现状而不混充该工法增益）；仅当调用方显式传入自定义假设参数时才额外计算带 `user_assumption` 标记的假设对照。
   - 严禁将观测前后差或组间差标为因果效果。
4. **统一 1–5 年 CRN 前向仿真与契约 (`simulator.py`)**：
   - 从同一起报与同一潜在初值分布出发，采用公共随机数（CRN）生成第 1 至第 5 年分布，同步输出潜在路况 `X[t+h]` 与预计检测值 `Y[t+h]` 的均值、分位数（`q05, q10, q25, q50, q75, q90, q95`）、阈值风险概率 `P(X < tau)` 与 `P(Y < tau)`（明确风险针对哪个变量），区分预测区间与参数/假设敏感性范围。
   - 确保自然与干预情景施工前轨迹逐路径、逐分位严格一致，施工后无新增干预时潜在路径单调不升。
   - 沿用现有交通情景（`baseline/low/medium/high`）、公路等级阈值与 `pci_fallback` 边界（缺辅助指标时不补造 PQI），全部产物标记 `knowledge_kind="model_prediction"`、`advisory_only=True`、版本、截止年、情景、证据与不确定性来源。

【模块 4：防泄漏实验设计与多维验证（`validation.py` 与 `scripts/prediction_v3_2/run_pred_v3_2_experiments.py`）】
- **严格因果切分**：按年份前推，新模型选择与调参严格截至 `2024` 年；`2024→2025` 仅作锁定后的探索性回放（标记 `exploratory_post_unsealing`）；`2025` 观测仅用于 `2025` 起报，绝不反向改历史模型；沿用广云 654 条异常隔离。
- **防泄漏校验**：次年病害/修补/养护标注仅在训练截止期内用于历史结果或事后分组，起报特征严格 <= t；按路线、1 km 空间块与候选工程防止跨组泄漏；编写**篡改未来数据后历史预测严格不变**的自动化测试。
- **完整消融与对照**：同样本、同跨度、同统计量对比：① 持续性（Persistence）、② 原年度模型（`prediction_v3_1`）、③ 原五年模型（`markov_5yr_v2_1`）、④ 仅过滤明确养护、⑤ 加入疑似修补处理、⑥ 加入潜在状态与观测误差、⑦ 加入 IPCW 删失加权、⑧ 显式养护情景。
- **多维指标与分组**：在可验证实测分布上报告 MAE、偏差、80%/90% 区间覆盖率与宽度、阈值风险 Brier 分数与校准；单列起报 `< 90`、`[85, 90)`、`= 100`、`pci_fallback`、广云及养护记录稀疏路线，附样本量与 1 km 空间块 Bootstrap 不确定性；实际可回测几年（1–4 年）就报告几年，明确第 5 年外推性质。
- **独立工程验收与合成恢复检验**：
  1) 工程约束：全部无养护潜在路径零上升、施工前两情景零偏差、恢复后无新干预零上升、观测层允许合理波动、分数在 `[0, 100]`、概率在 `[0, 1]`、分位数严格有序、单元×年度×情景键唯一。
  2) 合成潜态恢复检验：构造已知真实 `(X, D, R, σ_obs)` 的合成纵向面板，验证滤波器与参数估计能恢复真实潜在轨迹与区间覆盖。
  3) 若新模型在某些指标上未超过持续性或旧版基线，如实保留并分析原因，不强行美化或宣称可替换线上默认模型。

【模块 5：Stage 1 交付产物与验收】
- 脚本：`scripts/prediction_v3_2/run_pred_v3_2_experiments.py`（端到端可复现一键运行）。
- 数据产物：`data/prediction_v3_2/`（全量年度证据明细、2025 起报 14,090 单元 1–5 年预测与覆盖对账、Treatment Evidence Registry、模型制品）。
- 报告与图表：`results/research/prediction_v3_2/pred_v3_2_report.md`（完整中文科研报告，含数学公式、参数来源、可识别性矩阵、原曲线回升归因、新模型机制、消融与分组表、案例对照表、局限、是否具备替换旧版证据及回滚说明）、CSV 汇总表、600 DPI 论文图表（PNG/SVG）及输入输出 SHA-256 `manifest.json`。
- 测试：`tests/prediction_v3_2/` 全部通过（`-W error::FutureWarning`），且 `verify_all_protected_manifests(Path("."))` 与 `knowledge_v3_unexposed/manifest.json` 均为零漂移。
- 输出要求：在最终总结中给出真实运行命令、关键实测数值（838/617/280 复算、广云案例新旧逐年对比、云罗案例证据、消融主表、测试通过数及清单校验结果）。
